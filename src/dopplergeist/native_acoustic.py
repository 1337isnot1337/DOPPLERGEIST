"""Optional exact-order acceleration for the emission-time acoustic solver."""
import hashlib
import math
import os
import sys
from pathlib import Path

import numpy as np
from scipy.interpolate import CubicHermiteSpline

_backend_choice = os.environ.get("DOPPLERGEIST_ACOUSTIC_BACKEND", "auto")
if _backend_choice not in {"auto", "python"}:
    raise ValueError("DOPPLERGEIST_ACOUSTIC_BACKEND must be 'auto' or 'python'")
_native = None
if _backend_choice == "auto":
    try:
        from . import _native_acoustic as _native
    except ImportError:
        _native = None

if _native is None:
    ACOUSTIC_BACKEND = "python-acoustic-v1"
else:
    _binary_hash = hashlib.sha256(Path(_native.__file__).read_bytes()).hexdigest()
    ACOUSTIC_BACKEND = f"native-c-acoustic-v1:{_binary_hash}"

_ERROR_POLICY = {"divide": "warn", "over": "warn", "under": "ignore", "invalid": "warn"}
# Only a worker assigned a shared slot installs a CUDA client.
_gpu_client = None


def _try_gpu(method, *args):
    if _gpu_client is not None and not _gpu_client.disabled:
        try:
            return getattr(_gpu_client, method)(_native.solve, *args)
        except Exception as exc:
            _gpu_client.disabled = True
            print(f"GPU search paused. Continuing on CPU. {exc}", file=sys.stderr, flush=True)
    return None


def try_acoustic(track, t, observer, c, start, end, arrival_start, arrival_end, packed_factory):
    """Return exact outputs, or None to continue through the Python solver.

    Arrival endpoints retain NumPy's scalar BLAS norm. The existing packed
    spline object preserves its bounded cache and mutable-coefficient behavior.
    Motion-support validation stays in Python, including its diagnostic data.
    """
    if (_native is None or type(observer) is not np.ndarray
            or observer.dtype != np.float64 or observer.shape != (3,)
            or not t.size or not t.flags.c_contiguous or not observer.flags.c_contiguous
            or type(c) not in (float, int, np.float64)
            or type(track.origin) not in (float, np.float64)
            or any(type(value) not in (float, np.float64)
                   for value in (start, end, arrival_start, arrival_end))
            or type(track.spline) is not CubicHermiteSpline
            or type(track.derivative) is not CubicHermiteSpline
            or type(track.spline.axis) is not int or type(track.derivative.axis) is not int
            or track.spline.axis != 0 or track.derivative.axis != 0
            or track.spline.extrapolate is not False or track.derivative.extrapolate is not False
            or np.geterr() != _ERROR_POLICY):
        return None
    source = (track.spline.c, track.spline.x, track.derivative.c)
    if any(type(array) is not np.ndarray or array.dtype != np.float64
           or not array.flags.c_contiguous or not array.flags.aligned for array in source):
        return None
    packed = packed_factory(track.spline, track.derivative)
    arrays = (track.spline.c, track.spline.x, packed.c, packed.x)
    if (type(packed.axis) is not int or packed.axis != 0 or packed.extrapolate is not False
            or any(type(array) is not np.ndarray for array in arrays)):
        return None
    output = tuple(np.empty(t.shape) for _ in range(3))
    args = (t, observer, *arrays, track.origin, start, end, c, arrival_start, arrival_end)
    success = _try_gpu("solve", args, output) or _native.solve(*args, *output)
    if not success:
        return None
    track._check_motion_support(t, observer, c)
    return output


_CANONICAL_NATIVE = _native
_CANONICAL_SOLVE = getattr(_native, "solve", None)
_CANONICAL_GRID_SOLVE = getattr(_native, "solve_grid", None)


def try_clock_grid(track, observer, starts, sample_times, c):
    """Try one canonical, private immutable score request. No public grid changes."""
    if (type(starts) is not np.ndarray or type(sample_times) is not np.ndarray
            or starts.ndim != 1 or sample_times.ndim != 1
            or starts.size < 4 or sample_times.size < 10
            or not 512 <= starts.size*sample_times.size <= 262144
            or type(observer) is not np.ndarray or observer.shape != (3,)
            or any(a.dtype != np.float64 or not a.flags.c_contiguous or not a.flags.aligned
                   for a in (starts, sample_times, observer))):
        return None
    from . import geometry, matching, native_clock_grid
    # Preserve all custom tracks and numerical hooks, including motion errors.
    methods = ("acoustic", "position", "speed_vector", "_position_velocity",
               "_check_motion_support", "_check_motion_support_scalar", "_unsupported_motion_intervals")
    if (type(track) is not geometry.Track or any(name in track.__dict__ for name in methods)
            or tuple(getattr(geometry.Track, name) for name in methods) + (
                geometry._try_native_acoustic, geometry._packed_kinematics) != geometry._CANONICAL_ACOUSTIC_FUNCTIONS
            or _native is None or _native is not _CANONICAL_NATIVE
            or _native.solve is not _CANONICAL_SOLVE
            or geometry._EMISSION_ITERATION_TOLERANCE_S != 1e-7
            or matching._receive_grid is not matching._CANONICAL_RECEIVE_GRID
            or native_clock_grid.try_receive_grid is not native_clock_grid._CANONICAL_FUNCTIONS[1]
            or not native_clock_grid.canonical_backend()
            or type(c) is not float or not 0 < c < math.inf
            or np.geterr() != _ERROR_POLICY
            or type(track.origin) not in (float, np.float64)
            or type(track.spline) is not CubicHermiteSpline or type(track.derivative) is not CubicHermiteSpline
            or track.spline.axis != 0 or track.derivative.axis != 0
            or track.spline.extrapolate is not False or track.derivative.extrapolate is not False
            or len(track.time)-1 > geometry._PACKED_KINEMATICS_MAX_INTERVALS
            or type(track._speed_upper) is not np.ndarray
            or not (track._speed_upper < c * (1-1e-10)).all()):
        return None
    start, end = track.time[0], track.time[-1]
    a = start + np.linalg.norm(track.xyz[0] - observer) / c
    b = end + np.linalg.norm(track.xyz[-1] - observer) / c
    packed = geometry._packed_kinematics(track.spline, track.derivative)
    if packed.x is not track.spline.x or packed.axis != 0 or packed.extrapolate is not False:
        return None
    arguments = (starts, sample_times, observer, track.spline.c, packed.c, packed.x,
                 track.origin, start, end, c, a, b)
    result = _try_gpu("grid", *arguments)
    if result is not None:
        return result
    # Avoid solving an expanded grid when adjacent rows are likely to
    # share samples. The ordinary receive_grid path deduplicates those.
    solve = getattr(_native, "solve_grid", None)
    if (solve is None or solve is not _CANONICAL_GRID_SOLVE
            or not 1073741824 <= start <= end < 2147483648
            or sample_times[1]-sample_times[0] <= starts[1]-starts[0]):
        return None
    output = tuple(np.empty((starts.size, sample_times.size)) for _ in range(2))
    try:
        if solve(*arguments, *output):
            return output
    except (TypeError, ValueError, OverflowError, BufferError):
        pass
    return None
