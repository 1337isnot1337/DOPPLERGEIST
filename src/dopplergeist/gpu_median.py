"""Optional exact 31-bin discovery filter for 64-bit Windows and Linux.

The PTX beside this module is loaded by the system NVIDIA driver. No CuPy,
CUDA runtime DLL, compiler or per-machine path is needed. Unsupported layouts,
small inputs, unavailable devices and driver errors retain the SciPy filter.
"""
import atexit
import ctypes as ct
from contextlib import contextmanager
import os
import sys
from pathlib import Path
import threading

import numpy as np


_MIN_BINS = 16384
_MAX_BYTES = 64 * 1024 * 1024
_F32, _F64 = np.dtype("float32"), np.dtype("float64")
_P, _I, _U, _D = ct.c_void_p, ct.c_int, ct.c_uint, ct.c_uint64
_PP = ct.POINTER(_P)
_SYSTEM32 = 0x00000800  # LOAD_LIBRARY_SEARCH_SYSTEM32


def _cpu(image):
    from .advanced_discovery import _cpu_median
    return _cpu_median(image)


class _Driver:
    def __init__(self, ptx_name="gpu_median.ptx",
                 kernels=((_F32, b"median31f"), (_F64, b"median31d"))):
        if ct.sizeof(_P) != 8 or (os.name != "nt" and sys.platform != "linux"):
            raise OSError("CUDA kernels require 64-bit Windows or Linux")
        ptx = Path(__file__).with_name(ptx_name).read_bytes()
        lib = self.lib = (ct.WinDLL("nvcuda.dll", winmode=_SYSTEM32) if os.name == "nt"
                          else ct.CDLL("libcuda.so.1"))
        signatures = {
            "cuInit": (_U,),
            "cuDeviceGet": (ct.POINTER(_I), _I),
            "cuDeviceGetName": (_P, _I, _I),
            "cuDevicePrimaryCtxRetain": (_PP, _I),
            "cuDevicePrimaryCtxRelease_v2": (_I,),
            "cuCtxPushCurrent_v2": (_P,),
            "cuCtxPopCurrent_v2": (_PP,),
            "cuModuleLoadData": (_PP, _P),
            "cuModuleGetFunction": (_PP, _P, ct.c_char_p),
            "cuModuleUnload": (_P,),
            "cuMemAlloc_v2": (ct.POINTER(_D), ct.c_size_t),
            "cuMemFree_v2": (_D,),
            "cuMemcpyHtoD_v2": (_D, _P, ct.c_size_t),
            "cuMemcpyDtoH_v2": (_P, _D, ct.c_size_t),
            "cuLaunchKernel": (_P, _U, _U, _U, _U, _U, _U, _U, _P, _PP, _PP),
        }
        for name, arguments in signatures.items():
            call = getattr(lib, name)
            call.argtypes, call.restype, call.errcheck = arguments, _I, self._check
        lib.cuInit(0)
        self.device, self.context, self.module = _I(), _P(), _P()
        self.functions, self.checked = {}, set()
        lib.cuDeviceGet(ct.byref(self.device), 0)
        name = ct.create_string_buffer(256)
        lib.cuDeviceGetName(name, len(name), self.device)
        self.name = name.value.decode("utf-8", errors="replace")
        lib.cuDevicePrimaryCtxRetain(ct.byref(self.context), self.device)
        try:
            with self._current():
                lib.cuModuleLoadData(ct.byref(self.module), ptx)
                for dtype, name in kernels:
                    function = _P()
                    lib.cuModuleGetFunction(ct.byref(function), self.module, name)
                    self.functions[dtype] = function
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _check(code, function, arguments):
        if code:
            raise RuntimeError(f"{function.__name__} failed with CUDA status {code}")

    @contextmanager
    def _current(self):
        # The calling thread may already have an unrelated CUDA context.
        self.lib.cuCtxPushCurrent_v2(self.context)
        try:
            yield
        finally:
            self.lib.cuCtxPopCurrent_v2(ct.byref(_P()))

    def close(self):
        if not self.context:
            return
        try:
            if self.module:
                with self._current():
                    self.lib.cuModuleUnload(self.module)
        finally:
            self.context = None
            self.lib.cuDevicePrimaryCtxRelease_v2(self.device)

    def _run(self, image):
        source = np.ascontiguousarray(image)
        result = np.empty_like(source)
        nbytes = source.nbytes
        device = _D()
        lib = self.lib
        # A single bounded allocation for input and output, released after the
        # synchronous host copy. Nothing persists between chunks except code.
        lib.cuMemAlloc_v2(ct.byref(device), 2 * nbytes)
        try:
            target = _D(device.value + nbytes)
            lib.cuMemcpyHtoD_v2(device, source.ctypes.data, nbytes)
            values = (device, target, _U(source.shape[0]), _U(source.shape[1]))
            params = (_P * 4)(*(ct.addressof(x) for x in values))
            lib.cuLaunchKernel(self.functions[source.dtype], (source.size + 127) // 128,
                               1, 1, 128, 1, 1, 0, None, params, None)
            lib.cuMemcpyDtoH_v2(result.ctypes.data, target, nbytes)
        finally:
            lib.cuMemFree_v2(device)
        return result

    def median(self, image):
        with self._current():
            if image.dtype not in self.checked:
                # Check this device's JIT against real incoming data once per dtype.
                sample = image[:128, :64]
                if self._run(sample).tobytes() != _cpu(sample).tobytes():
                    raise RuntimeError("CUDA median parity check failed")
                self.checked.add(image.dtype)
            return self._run(image)


_lock = threading.RLock()
_driver = None
_error = None
_calls = _fallbacks = 0


def shutdown():
    """Release our primary-context reference without resetting other clients."""
    global _driver, _error
    with _lock:
        driver, _driver = _driver, None
        if driver is not None:
            try:
                driver.close()
            except Exception as exc:
                _error = str(exc)


atexit.register(shutdown)


def available():
    """Try loading the kernel once. No discovery work happens at import time."""
    global _driver, _error
    with _lock:
        if _driver is None and _error is None:
            try:
                _driver = _Driver()
            except Exception as exc:
                _error = str(exc)
        return _driver is not None


def info():
    """Inspect this process's actual dispatch without initializing CUDA."""
    with _lock:
        return {"device": _driver.name if _driver is not None else None,
                "calls": _calls, "fallbacks": _fallbacks, "error": _error}


def _eligible(image):
    if (type(image) is not np.ndarray or image.ndim != 2
            or image.dtype not in (_F32, _F64) or image.size < _MIN_BINS
            or image.nbytes > _MAX_BYTES or not np.isfinite(image).all()):
        return False
    # SciPy need not preserve the sign of an equal-key zero. Keep these cases
    # on the CPU so the result agrees bit-for-bit, including that tie behavior.
    bits, sign = ((np.uint32, 1 << 31) if image.dtype == _F32 else (np.uint64, 1 << 63))
    return not np.any(image.view(bits) == sign)


def local_median(image):
    """Drop-in filter for advanced_discovery.dp_front, with CPU fallback."""
    global _calls, _fallbacks, _error
    with _lock:
        if _error is None and _eligible(image) and available():
            try:
                result = _driver.median(image)
            except Exception as exc:
                _error = str(exc)
                shutdown()
            else:
                _calls += 1
                if _calls == 1:
                    print(f"CUDA audio filter active on {_driver.name}", file=sys.stderr, flush=True)
                return result
        _fallbacks += 1
    return _cpu(image)
