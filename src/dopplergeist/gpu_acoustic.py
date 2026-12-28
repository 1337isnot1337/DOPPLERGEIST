"""Batched CUDA propagation for parallel tile search.

One spawned process owns the device. Each worker uses one bounded slot. No
recordings, coordinates or flight data are sent over the network or to disk.
Noncanonical buffers, small batches, device errors and unsupported epochs
return to the same native CPU solver. Only private solver inputs enter here.
"""
import ctypes as ct
import math
import os
import sys
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .gpu_median import _Driver, _D, _P

MAX_SAMPLES = 32768
MAX_KNOTS = 4096
MAX_INPUT = 14 + MAX_SAMPLES + 38 * MAX_KNOTS
MAX_BATCH = 8
MIN_SAMPLES = 3072


def _pack(buf, t, observer, p, x, packed, px, origin, start, end, c, arrival_start, arrival_end):
    # The enclosing Python adapter already checks the track type, spline
    # policy, observer and NumPy FP mode. Keep the C buffer/shape checks too.
    if not (1073741824 <= start <= end < 2147483648 and 0 < c < math.inf
            and all(map(math.isfinite, (origin, arrival_start, arrival_end)))
            and type(t) is np.ndarray and t.ndim == 1 and MIN_SAMPLES <= t.size <= MAX_SAMPLES
            and all(type(a) is np.ndarray and a.dtype == np.float64 and a.flags.c_contiguous
                    and a.flags.aligned for a in (t, observer, p, x, packed, px))
            and observer.shape == (3,) and np.isfinite(observer).all()
            and x.ndim == px.ndim == 1 and 2 <= x.size <= MAX_KNOTS+1
            and 2 <= px.size <= MAX_KNOTS+1
            and p.shape == (4, x.size-1, 3) and packed.shape == (4, px.size-1, 6)):
        return 0
    for knots in (x,) if x is px else (x, px):
        if not (math.isfinite(knots[0]) and math.isfinite(knots[-1])
                and (knots[:-1] < knots[1:]).all()):
            return 0
    buf[:9] = t.size, x.size-1, px.size-1, origin, start, end, c, arrival_start, arrival_end
    buf[9:12] = observer
    offset = 12
    for a in (t, p, x, packed, px):
        buf[offset:offset+a.size] = a.ravel()
        offset += a.size
    return offset


class _Solver:
    """Reuse a bounded allocation across batches in the GPU process."""
    def __init__(self):
        self.driver = _Driver("acoustic.ptx", ((0, b"dg_solve"),))
        self.device = _D()
        try:
            self.source = np.empty((MAX_INPUT+2) * MAX_BATCH)
            self.result = np.empty(3 * MAX_SAMPLES * MAX_BATCH)
            with self.driver._current():
                self.driver.lib.cuMemAlloc_v2(ct.byref(self.device), self.source.nbytes + self.result.nbytes)
            self.output = _D(self.device.value + self.source.nbytes)
            self.params = (_P*2)(ct.addressof(self.device), ct.addressof(self.output))
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            if self.device.value:
                with self.driver._current():
                    self.driver.lib.cuMemFree_v2(self.device)
                self.device = _D()
        finally:
            self.driver.close()

    def batch(self, inputs):
        if not 1 <= len(inputs) <= MAX_BATCH:
            raise ValueError("Invalid CUDA batch size")
        offset = 2 * len(inputs)
        used = longest = 0
        results = []
        for i, request in enumerate(inputs):
            n, m, k = map(int, request[:3])
            grid = n < 0
            n = abs(n)
            if not (MIN_SAMPLES <= n <= MAX_SAMPLES and 1 <= m <= MAX_KNOTS and 1 <= k <= MAX_KNOTS):
                raise ValueError("Invalid acoustic request shape")
            if grid:
                if k < 10 or n % k or n // k <= 1:
                    raise ValueError("Invalid acoustic matrix")
                size = 13 + n // k + k + 25*m
            else:
                size = n + 13*m + 25*k + 14
            words = (2 if grid else 3) * n
            self.source[i*2:i*2+2] = offset, used
            self.source[offset:offset+size] = request[:size]
            results.append(self.result[used:used+words])
            used += words
            longest = max(longest, n)
            offset += size
        lib = self.driver.lib
        with self.driver._current():
            lib.cuMemcpyHtoD_v2(self.device, self.source.ctypes.data, offset*8)
            lib.cuLaunchKernel(self.driver.functions[0], (longest+127)//128, len(inputs),
                               1, 128, 1, 1, 0, None, self.params, None)
            lib.cuMemcpyDtoH_v2(self.result.ctypes.data, self.output, used*8)
        return results


class _Slot:
    def __init__(self, context, wake, capacity, failed):
        self.storage = context.RawArray("d", max(MAX_INPUT, 3*MAX_SAMPLES))
        self.request = context.Semaphore(0)
        self.reply = context.Semaphore(0)
        self.wake = wake
        self.capacity = capacity
        self.failed = failed


class _Client:
    def __init__(self, slot):
        self.slot = slot
        self.buf = np.frombuffer(slot.storage)
        self.verified = self.calls = self.grid_checks = self.grid_calls = 0
        self.disabled = False
        # Keep the same rounding policy as the native extension.
        try:
            runtime = ct.CDLL("ucrtbase.dll", winmode=0x800) if os.name == "nt" else ct.CDLL(None)
            self._rounding = runtime.fegetround
            self._rounding.restype = ct.c_int
        except (AttributeError, OSError):
            self.disabled = True

    def solve(self, native, args, outputs):
        # At high CPU concurrency a deep queue to a single graphics device
        # can be slower than the new CPU kernel. Never queue behind four
        # requests. An unserved lane immediately does its own work on CPU.
        if (self.disabled or args[0].size < MIN_SAMPLES or self.slot.failed.is_set()
                or self._rounding() != 0 or not self.slot.capacity.acquire(False)):
            return False
        try:
            return self._dispatch(native, args, outputs)
        finally:
            self.slot.capacity.release()

    def _exchange(self):
        self.slot.request.release()
        self.slot.wake.release()
        # Never reuse a timed-out slot. A late GPU reply cannot overwrite a
        # later input. All subsequent calls on this worker take the CPU path.
        if not self.slot.reply.acquire(timeout=3):
            self.disabled = True
            print("GPU search timed out. Continuing on CPU.", file=sys.stderr, flush=True)
            return False
        if self.buf[0] == 0 and self.buf[1] == 0 and self.buf[2] == 0:
            self.disabled = True
            return False
        return True

    def grid(self, native, starts, times, observer, p, packed, x, origin, start, end, c, a, b):
        """Submit a compact outer sum. No expanded receive matrix crosses IPC."""
        rows, columns = starts.size, times.size
        n = rows * columns
        if (self.disabled or n < MIN_SAMPLES or n > MAX_SAMPLES or self.slot.failed.is_set()
                or self._rounding() != 0 or not self.slot.capacity.acquire(False)):
            return None
        try:
            m = x.size - 1
            if not (1073741824 <= start <= end < 2147483648
                    and all(map(math.isfinite, (origin, a, b))) and 0.0 < c < math.inf
                    and 1 <= m <= MAX_KNOTS and 1 < rows and 10 <= columns <= MAX_KNOTS
                    and all(type(arr) is np.ndarray and arr.dtype == np.float64
                            and arr.flags.c_contiguous and arr.flags.aligned
                            for arr in (starts, times, observer, p, packed, x))
                    and starts.ndim == times.ndim == x.ndim == 1
                    and observer.shape == (3,) and np.isfinite(observer).all()
                    and p.shape == (4, m, 3) and packed.shape == (4, m, 6)
                    and math.isfinite(x[0]) and math.isfinite(x[-1]) and (x[:-1] < x[1:]).all()
                    and np.array_equal(p, packed[:, :, :3])):
                return None
            buf = self.buf
            buf[:9] = -n, m, columns, origin, start, end, c, a, b
            buf[9:12] = observer
            offset = 12
            for arr in (starts, times, packed, x):
                buf[offset:offset+arr.size] = arr.ravel()
                offset += arr.size
            if not self._exchange():
                return None
            result = buf[:2*n].reshape(2, rows, columns)
            if not result[0].all():
                return None
            if self.grid_checks < 3:
                # The public native solve also checks all original support,
                # bounds, convergence and double precision requirements.
                t = (starts[:, None] + times[None, :]).ravel()
                reference = tuple(np.empty(n) for _ in range(3))
                if not native(t, observer, p, x, packed, x, origin, start, end, c, a, b, *reference):
                    return None
                if any(dst.tobytes() != src.tobytes() for dst, src in zip(reference, result)):
                    self.disabled = True
                    print("GPU clock grid did not match CPU. Continuing on CPU.", file=sys.stderr, flush=True)
                    return None
                self.grid_checks += 1
                if self.grid_checks == 3:
                    print("CUDA clock grid verified against CPU. Using GPU for eligible batches.",
                          file=sys.stderr, flush=True)
            self.grid_calls += 1
            # The next request owns the shared buffer. Return two independent
            # arrays, including all entries for unsupported trials.
            return result[0].copy(), result[1].copy()
        finally:
            self.slot.capacity.release()

    def _dispatch(self, native, args, outputs):
        if not _pack(self.buf, *args):
            return False
        n = args[0].size
        if not self._exchange():
            return False
        result = self.buf[:3*n].reshape(3,n)
        if not result[0].all():
            return False
        if self.verified < 3:
            # Validate against real input on the actual device before relying
            # on this driver/JIT. Compare raw bits, including unsupported NaNs.
            if not native(*args, *outputs):
                return False
            if any(not np.array_equal(dst.view(np.uint64), src.view(np.uint64))
                   for dst, src in zip(outputs, result)):
                self.disabled = True
                print("GPU search parity check failed. Continuing on CPU.", file=sys.stderr, flush=True)
                return True  # outputs already contain the native result
            self.verified += 1
        else:
            for dst, src in zip(outputs, result):
                dst[:] = src
        self.calls += 1
        if self.calls == 4:
            print("CUDA propagation verified against CPU. Using GPU for eligible calls.",
                  file=sys.stderr, flush=True)
        return True


def _serve(slots, wake, stop, started):
    import multiprocessing
    owner = multiprocessing.parent_process()
    solver = None
    total = batches = 0
    try:
        solver = _Solver()
        views = [np.frombuffer(slot.storage) for slot in slots]
        print(f"CUDA acoustic search ready on {solver.driver.name}", file=sys.stderr, flush=True)
        started.set()
        while not stop.is_set() and owner.is_alive():
            if not wake.acquire(timeout=1):
                continue
            while wake.acquire(False):
                pass
            ready = [i for i, slot in enumerate(slots) if slot.request.acquire(False)]
            for first in range(0, len(ready), MAX_BATCH):
                indices = ready[first:first+MAX_BATCH]
                results = solver.batch([views[i] for i in indices])
                batches += 1
                total += len(indices)
                for i, result in zip(indices, results):
                    views[i][:result.size] = result
                    slots[i].reply.release()
    except Exception as exc:
        print(f"GPU unavailable. Continuing on CPU. {exc}", file=sys.stderr, flush=True)
    finally:
        if not stop.is_set():
            slots[0].failed.set()
            # Only ever write a slot after acquiring a published request.
            # An in-flight request at failure otherwise times out safely.
            for slot in slots:
                if slot.request.acquire(False):
                    np.frombuffer(slot.storage)[:3] = 0
                    slot.reply.release()
        if solver is not None:
            solver.close()
            print(f"CUDA search processed {total} requests in {batches} batches.", file=sys.stderr, flush=True)


@contextmanager
def accelerator(lanes, enabled=True):
    """Start one local solver, with per-process CPU fallback and no CUDA IPC."""
    import multiprocessing
    if (not enabled or (os.name != "nt" and sys.platform != "linux")
            or not Path(__file__).with_name("acoustic.ptx").is_file()):
        yield ()
        return
    proc = None
    active = ()
    try:
        try:
            ctx = multiprocessing.get_context("spawn")
            wake, stop, started = ctx.Semaphore(0), ctx.Event(), ctx.Event()
            capacity, failed = ctx.BoundedSemaphore(4), ctx.Event()
            slots = [_Slot(ctx, wake, capacity, failed) for _ in range(min(lanes, 32))]
            proc = ctx.Process(target=_serve, args=(slots, wake, stop, started),
                               daemon=True, name="DOPPLERGEIST CUDA")
            proc.start()
            for _ in range(100):
                if started.wait(0.1):
                    active = slots
                    break
                if not proc.is_alive():
                    break
        except (OSError, MemoryError, RuntimeError) as exc:
            print(f"GPU startup skipped. Continuing on CPU. {exc}", file=sys.stderr, flush=True)
        yield active
    finally:
        if proc is not None and proc.pid is not None:
            stop.set()
            wake.release()
            proc.join(4)
            if proc.is_alive():
                proc.terminate()
                proc.join()
            proc.close()


def initialize(slot, initializer, args):
    from . import native_acoustic
    initializer(*args)
    native_acoustic._gpu_client = _Client(slot)
