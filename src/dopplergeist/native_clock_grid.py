"""Exact bounded deduplication of every clock/sample receive-time pair."""
import numpy as np

from . import native_acoustic


MAX_GRID_VALUES = 262144
_ERROR_POLICY = {"divide": "warn", "over": "warn", "under": "ignore", "invalid": "warn"}
_native = native_acoustic._native
_unique_receive_grid = getattr(_native, "unique_receive_grid", None)
_CANONICAL_NATIVE = (_native, _unique_receive_grid)
_CANONICAL_NUMPY = (np.unique, np.add, np.frombuffer)


def canonical_backend():
    """Recognize the original native and NumPy operations this helper replaces."""
    from . import matching

    return (_native is not None and _unique_receive_grid is not None
            and _native is _CANONICAL_NATIVE[0]
            and _unique_receive_grid is _CANONICAL_NATIVE[1]
            and native_acoustic._native is _native
            and native_acoustic._CANONICAL_NATIVE is _native
            and getattr(_native, "unique_receive_grid", None) is _unique_receive_grid
            and all(current is original for current, original in zip(
                (np.unique, np.add, np.frombuffer), _CANONICAL_NUMPY))
            and all(current is original for current, original in zip(
                _CANONICAL_NUMPY, matching._CANONICAL_GRID_NUMPY)))


def try_unique_receive_grid(starts, times):
    """Return sorted values and a flat C-order inverse, or None for NumPy.

    Every original clock/sample sum participates. The caller retains its full
    grid size, propagation budget, sorted acoustic solve and support checks.
    The native function rejects nonfinite or signed-zero receive values rather
    than changing NumPy's warning, ordering or floating-point error semantics.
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
        result = _unique_receive_grid(starts, times)
    except (BufferError, TypeError, ValueError, OverflowError):
        return None
    if result is None:
        return None
    return (np.frombuffer(result[0], dtype=np.float64),
            np.frombuffer(result[1], dtype=np.intp))


_CANONICAL_FUNCTIONS = (canonical_backend, try_unique_receive_grid)
