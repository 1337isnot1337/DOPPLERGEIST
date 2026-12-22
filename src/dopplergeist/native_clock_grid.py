"""Exact bounded reuse of receive times shared by clock/sample pairs."""
import numpy as np

from . import native_acoustic


MAX_GRID_VALUES = 262144
_ERROR_POLICY = {"divide": "warn", "over": "warn", "under": "ignore", "invalid": "warn"}
_native = native_acoustic._native
_native_receive_grid = getattr(_native, "receive_grid", None)
_CANONICAL_NATIVE = (_native, _native_receive_grid)
_CANONICAL_NUMPY = (np.unique, np.add, np.frombuffer)


def canonical_backend():
    """Recognize the original native and NumPy operations this helper replaces."""
    from . import matching

    return (_native is not None and _native_receive_grid is not None
            and _native is _CANONICAL_NATIVE[0]
            and _native_receive_grid is _CANONICAL_NATIVE[1]
            and native_acoustic._native is _native
            and native_acoustic._CANONICAL_NATIVE is _native
            and getattr(_native, "receive_grid", None) is _native_receive_grid
            and all(current is original for current, original in zip(
                (np.unique, np.add, np.frombuffer), _CANONICAL_NUMPY))
            and all(current is original for current, original in zip(
                _CANONICAL_NUMPY, matching._CANONICAL_GRID_NUMPY)))


def try_receive_grid(starts, times):
    """Return the times to solve and a flat C-order inverse, or None for NumPy.

    Every original clock/sample sum is covered exactly. Times are not sorted
    and a few may repeat; each is solved separately, so results do not depend
    on either. The caller retains its full grid size, propagation budget and
    support checks. The native function rejects nonfinite or signed-zero
    receive values rather than changing NumPy's warning or error semantics.
    """
    if not canonical_backend() or np.geterr() != _ERROR_POLICY:
        return None
    if any(type(array) is not np.ndarray or array.dtype != np.float64
           or array.ndim != 1 or not array.flags.c_contiguous or not array.flags.aligned
           or not array.size for array in (starts, times)):
        return None
    if starts.size * times.size > MAX_GRID_VALUES:
        return None
    try:
        result = _native_receive_grid(starts, times)
    except (BufferError, TypeError, ValueError, OverflowError):
        return None
    if result is None:
        return None
    return (np.frombuffer(result[0], dtype=np.float64),
            np.frombuffer(result[1], dtype=np.intp))


_CANONICAL_FUNCTIONS = (canonical_backend, try_receive_grid)
