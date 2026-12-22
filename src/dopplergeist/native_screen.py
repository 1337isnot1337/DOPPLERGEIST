"""Optional bounded native evaluation of the existing acoustic dual bound."""
import hashlib
import math
import os
from pathlib import Path

import numpy as np


_backend_choice = os.environ.get("DOPPLERGEIST_SCREEN_BACKEND", "auto")
if _backend_choice not in {"auto", "python"}:
    raise ValueError("DOPPLERGEIST_SCREEN_BACKEND must be 'auto' or 'python'")
_native = None
if _backend_choice == "auto":
    try:
        from . import _native_screen as _native
    except ImportError:
        pass

if _native is None:
    SCREEN_BACKEND = "python-screen-v1"
else:
    _binary_hash = hashlib.sha256(Path(_native.__file__).read_bytes()).hexdigest()
    SCREEN_BACKEND = f"native-c-screen-v1:{_binary_hash}"


def try_loss_lower_bounds(times, ridge, weight, factors, emissions, sigma, fraction, high):
    """Return the existing bound, or None for unsupported inputs and policies.

    The native path is restricted to ordinary contiguous float64 inputs and
    nondecreasing measured times. Repeated times keep the same first-occurrence
    sample selection as NumPy. Other layouts, unordered times, nonfinite
    intermediate arithmetic, and requested underflow reporting
    continue through the original NumPy implementation.
    """
    if _native is None or np.geterr()["under"] != "ignore":
        return None
    arrays = times, ridge, weight, factors, emissions
    if any(type(value) is not np.ndarray or value.dtype != np.float64
           or not value.flags.c_contiguous or not value.flags.aligned for value in arrays):
        return None
    if (times.ndim != 1 or ridge.shape != times.shape or weight.shape != times.shape
            or factors.ndim != 2 or emissions.shape != factors.shape
            or factors.shape[1] != len(times)
            or any(type(value) not in (float, int) for value in (sigma, fraction, high))):
        return None
    result = _native.loss_lower_bounds(*arrays, sigma, fraction, high)
    if result is None:
        return None
    active, valid, lower, count = result
    return (np.frombuffer(active, dtype=np.intp, count=count),
            np.frombuffer(valid, dtype=np.bool_, count=count),
            np.frombuffer(lower, dtype=np.float64, count=count))


_CANONICAL_DECISION_NATIVE = (_native, getattr(_native, "loss_lower_bounds", None),
                             getattr(_native, "apply_trial_decisions", None))


def try_trial_decisions(times, ridge, weight, factors, emissions, sigma, fraction, high,
                        *, score_floor, group_count):
    """Apply unchanged prepared-screen decisions without NumPy array plumbing.

    Compute the bound before the scalar thresholds, preserving the original
    Python power/overflow behavior. Unsupported bound arithmetic or controls
    return None so the caller runs the original NumPy/public implementation.
    """
    if (_native is None or _CANONICAL_DECISION_NATIVE[2] is None
            or _native is not _CANONICAL_DECISION_NATIVE[0]
            or try_trial_decisions is not _CANONICAL_DECISION_FUNCTIONS[0]
            or any(now is not original for now, original in zip(
                (getattr(_native, "loss_lower_bounds", None),
                 getattr(_native, "apply_trial_decisions", None)), _CANONICAL_DECISION_NATIVE[1:]))
            or np.geterr()["under"] != "ignore"
            or type(score_floor) is not float or not math.isfinite(score_floor)
            or type(group_count) is not int or not 1 <= group_count <= 1073741823
            or any(type(value) is not float for value in (sigma, fraction, high))):
        return None
    arrays = times, ridge, weight, factors, emissions
    if any(type(value) is not np.ndarray or value.dtype != np.float64
           or not value.flags.c_contiguous or not value.flags.aligned for value in arrays):
        return None
    if (times.ndim != 1 or ridge.shape != times.shape or weight.shape != times.shape
            or factors.ndim != 2 or emissions.shape != factors.shape
            or factors.shape[1] != len(times)):
        return None
    evidence = _native.loss_lower_bounds(*arrays, sigma, fraction, high)
    if evidence is None:
        return None
    limit = 3*sigma
    residual_threshold = limit**2*(1+1e-8)+1e-9
    floor_threshold = -1.0
    if 0 <= group_count-score_floor < 1:
        floor_threshold = (3*sigma*(group_count-score_floor))**2*(1+1e-8)+1e-9
    result = _native.apply_trial_decisions(evidence, len(factors), limit, residual_threshold,
                                          score_floor, group_count, floor_threshold)
    if result is None:
        return None
    return np.frombuffer(result[0], dtype=np.bool_), np.frombuffer(result[1], dtype=np.float64)


_CANONICAL_DECISION_FUNCTIONS = (try_trial_decisions,)
