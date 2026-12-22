"""Use immutable measured inputs for the existing full-clock acoustic bound."""
import math
import sys

import numpy as np

from . import acoustic_screen, matching, native_screen


_ENABLED = True


def canonical_functions():
    current = (acoustic_screen.ridge_trial_rejections, acoustic_screen._cached_loss_lower_bounds,
               acoustic_screen._validated_loss_lower_bounds, acoustic_screen._loss_lower_bounds,
               acoustic_screen._frequency_scale, acoustic_screen._loss_lower_bounds_numpy,
               native_screen.try_loss_lower_bounds, native_screen._native,
               getattr(native_screen._native, "loss_lower_bounds", None))
    return (all(now is original for now, original in zip(
                current, acoustic_screen._CANONICAL_SCREEN_FUNCTIONS))
            and acoustic_screen._frequency_scale is matching._CANONICAL_SCORE_INPUT_FUNCTIONS[0]
            and native_screen.try_trial_decisions is native_screen._CANONICAL_DECISION_FUNCTIONS[0]
            and all(now is original for now, original in zip(
                (native_screen._native, getattr(native_screen._native, "loss_lower_bounds", None),
                 getattr(native_screen._native, "apply_trial_decisions", None)),
                native_screen._CANONICAL_DECISION_NATIVE)))


def try_ridge_trial_rejections(private, factors, emissions, *, score_floor, group_count):
    """Return unchanged screen decisions, or None for the public screen.

    The packed scorer already owns an immutable measured-input token. Checking
    its identity and layout avoids rehashing every acoustic array and selecting
    the same measured samples again. The full original clock batch still enters
    the original bound kernel, including its NumPy fallback and reduction order.
    No screening evidence is cached here; public calls retain the general memo.
    """
    if (not _ENABLED or canonical_functions is not _CANONICAL_FUNCTIONS[0]
            or try_ridge_trial_rejections is not _CANONICAL_FUNCTIONS[1]
            or _prepared_decisions is not _CANONICAL_FUNCTIONS[2]
            or not canonical_functions()
            or type(score_floor) is not float or not math.isfinite(score_floor)
            or type(group_count) is not int or group_count < 1):
        return None
    from .scoring_inputs import _PreparedScoreInput

    owner = matching._ridge_fit_cache.get()
    if (type(owner) is not matching._RidgeFitCache or type(private) is not _PreparedScoreInput
            or matching._prepared_score_input(private.measurement, private.event) is not private
            or private.sample_count < 10):
        return None
    return _prepared_decisions(private, factors, emissions, score_floor=score_floor,
                               group_count=group_count, owner=owner)


def _prepared_decisions(private, factors, emissions, *, score_floor, group_count, owner):
    """Private entry after the packed traversal validates one immutable scope.

    The caller owns the token, function-identity and numerical-policy checks.
    Acoustic array validation and the original lower-bound fallback stay here.
    Standalone calls use try_ridge_trial_rejections and its complete guards.
    """
    if (not _ENABLED or private.sample_count < 10
            or native_screen.try_trial_decisions is not native_screen._CANONICAL_DECISION_FUNCTIONS[0]
            or native_screen._native is not native_screen._CANONICAL_DECISION_NATIVE[0]
            or any(now is not original for now, original in zip(
                (getattr(native_screen._native, "loss_lower_bounds", None),
                 getattr(native_screen._native, "apply_trial_decisions", None)),
                native_screen._CANONICAL_DECISION_NATIVE[1:]))):
        return None
    if (any(type(value) is not np.ndarray or value.dtype != np.float64
            or not value.flags.c_contiguous or not value.flags.aligned
            for value in (factors, emissions))
            or factors.ndim != 2 or emissions.shape != factors.shape
            or factors.shape[1] != private.sample_count):
        return None
    times, ridge, weight = private.selected
    if any(type(value) is not np.ndarray or value.dtype != np.float64
           or value.shape != (private.sample_count,) or not value.flags.c_contiguous
           or not value.flags.aligned for value in (times, ridge, weight)):
        return None
    # Respect a lowered public memo budget even when this call adds no entry.
    # Normally this dictionary is empty throughout a packed scoring traversal.
    entries = owner.screen_entries
    if owner.screen_limit <= 0 or owner.max_entries <= 0:
        entries.clear()
        owner.screen_bytes = 0
    else:
        while entries and (len(entries) > owner.max_entries
                           or owner.screen_bytes + sys.getsizeof(entries) > owner.screen_limit):
            _, (_, removed) = entries.popitem(last=False)
            owner.screen_bytes -= removed
    sigma, fraction = private.sigma, private.fraction
    decisions = native_screen.try_trial_decisions(
        times, ridge, weight, factors, emissions, sigma, fraction, private.bound_values[1],
        score_floor=score_floor, group_count=group_count)
    if decisions is not None:
        return decisions
    rejected = np.zeros(len(factors), dtype=bool)
    upper = np.full(len(factors), np.nan)
    evidence = acoustic_screen._loss_lower_bounds(
        times, ridge, weight, factors, emissions, sigma, fraction, private.bound_values[1])
    if evidence is None:
        return rejected, upper
    active, valid, lower = evidence
    # Preserve the public screen's exact operation order and outward margins.
    # In particular, its powers are Python scalar powers, not array squaring.
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        residual_rejections = valid & np.isfinite(lower) & (lower > (3*sigma)**2*(1+1e-8)+1e-9)
    rejected[active] = residual_rejections
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        if 0 <= group_count-score_floor < 1:
            threshold = (3*sigma*(group_count-score_floor))**2*(1+1e-8)+1e-9
            ceiling = group_count-np.sqrt(lower)/(3*sigma)
            ceiling = np.maximum(0., np.nextafter(
                ceiling + 64*np.finfo(float).eps*(1+group_count+np.abs(ceiling)), np.inf))
            bounded = (valid & np.isfinite(lower) & (lower > threshold) & ~rejected[active]
                       & np.isfinite(ceiling) & (ceiling < score_floor))
            upper[active] = np.where(bounded, ceiling, np.nan)
    return rejected, upper


_CANONICAL_FUNCTIONS = (canonical_functions, try_ridge_trial_rejections, _prepared_decisions)
