"""Optional packed aggregation of unchanged canonical ridge-clock trials."""
from dataclasses import dataclass
import builtins
import hashlib
from itertools import chain
import math
import os
from pathlib import Path

import numpy as np


_backend_choice = os.environ.get("DOPPLERGEIST_TRIALS_BACKEND", "auto")
if _backend_choice not in {"auto", "python"}:
    raise ValueError("DOPPLERGEIST_TRIALS_BACKEND must be 'auto' or 'python'")
_native = None
if _backend_choice == "auto":
    try:
        from . import _native_trials as _native
    except ImportError:
        pass

if _native is None:
    TRIALS_BACKEND = "python-trials-v1"
else:
    _binary_hash = hashlib.sha256(Path(_native.__file__).read_bytes()).hexdigest()
    TRIALS_BACKEND = f"native-c-trials-v1:{_binary_hash}"

PACKED_WIDTH = 14
_REASONS = (
    "partial_group_score_below_retention_floor",
    "incomplete_ridge_or_trajectory_support",
    "nonfinite_fit_evidence",
    "invalid_fit_evidence",
    "failed_optimizer",
    "inconsistent_event_fit_evidence",
    "fit_outside_declared_frequency_domain",
    "fit_outside_declared_drift_domain",
    "inconsistent_source_drift",
    "nonfinite_residual_score",
    "acoustic_loss_exceeds_limit",
)
_EMPTY_FITS = np.empty((0, PACKED_WIDTH), dtype=np.float64)
_EMPTY_FITS.setflags(write=False)
_ORIGINAL_SUM = builtins.sum
_CANONICAL_NATIVE = (_native, *(getattr(_native, name, None)
                               for name in ("create", "screen", "advance", "summarize")))


def runtime_supported():
    """Whether the built-in sum() adds floats the way the kernel does.

    The kernel tracks the rounding error of each addition, as recent Python
    versions do. An older sum() loses the 1 here, and its results would differ.
    """
    return builtins.sum((1e16, 1.0, -1e16)) == 1.0


def canonical_backend():
    return (_native is not None and runtime_supported() and builtins.sum is _ORIGINAL_SUM
            and all(current is original for current, original in zip(
                (_native, *(getattr(_native, name, None)
                            for name in ("create", "screen", "advance", "summarize"))),
                _CANONICAL_NATIVE)))


@dataclass(slots=True)
class PackedTrialSummary:
    best_result: dict | None
    best_trial: int
    evaluated_trials: int
    rejected_trials: int
    unknown_trials: int
    reasons: list
    bounded_unknown_trials: int
    bounded_unknown_rejections: int
    unknown_score_upper_bound: float | None
    partial_prunes: int
    rejected_count: int
    floor_count: int
    processed_events: int
    pruned_outcomes: list | None


@dataclass(slots=True)
class TrialFallback:
    # Replay already-consumed *full* batches. The remaining original generator
    # retains its sample budget and physical support checks without restarting.
    replay_batches: object


@dataclass(slots=True)
class FreshTrialAttempt:
    reusable: object
    cached: object = None
    result: object = None


def _ordinary_array(value, ndim, dtype=np.float64):
    return (type(value) is np.ndarray and value.dtype == dtype and value.ndim == ndim
            and value.flags.c_contiguous and value.flags.aligned)


def _materialize_row(row):
    if row[0] == 0.0:
        return {"score": -np.inf, "f0_hz": np.nan, "support_fraction": 0.0}
    return {
        "score": float(row[1]), "f0_hz": float(row[2]),
        "source_drift_hz": float(row[3]), "source_drift_hz_s": float(row[4]),
        "source_reference_emission_time_s": float(row[5]), "source_span_s": float(row[6]),
        "drift_bound_hz": float(row[7]), "drift_at_bound": bool(row[12]),
        "rmse_hz": float(row[8]), "support_fraction": float(row[13]),
        "sample_count": int(row[10]), "independent_sample_count": int(row[11]),
        "outlier_fraction": float(row[9]),
    }


class TrialAccumulator:
    """Private numeric trial history; materialize only a strictly best result."""

    __slots__ = ("_state", "association", "event_count")

    def __init__(self, state, association, event_count):
        self._state, self.association, self.event_count = state, association, event_count

    @classmethod
    def create(cls, settings, trial_count, score_floor, *, association=True):
        if (not canonical_backend() or not _ordinary_array(settings, 2)
                or settings.shape[1] != 4 or type(trial_count) is not int
                or type(association) is not bool
                or score_floor is not None and (type(score_floor) is not float or not math.isfinite(score_floor))):
            return None
        state = _native.create(settings, trial_count, 0.0 if score_floor is None else score_floor,
                               association, score_floor is not None)
        return None if state is None else cls(state, association, len(settings))

    def screen(self, rejected=None, upper=None):
        if rejected is not None and not _ordinary_array(rejected, 1, np.bool_):
            return None
        if upper is not None and not _ordinary_array(upper, 1):
            return None
        result = _native.screen(self._state, rejected, upper)
        return None if result is None else np.frombuffer(result, dtype=np.intp)

    def advance(self, event_index, indices, fits):
        if (type(event_index) is not int or not _ordinary_array(indices, 1, np.intp)
                or not _ordinary_array(fits, 2) or fits.shape[1] != PACKED_WIDTH):
            return None
        result = _native.advance(self._state, event_index, indices, fits)
        return None if result is None else np.frombuffer(result, dtype=np.intp)

    def finish(self):
        summary = _native.summarize(self._state)
        if summary is None:
            return None
        result = None
        if summary["best_trial"] >= 0:
            rows = np.frombuffer(summary["best_rows"], dtype=np.float64).reshape(self.event_count, PACKED_WIDTH)
            diagnostics = [_materialize_row(row) for row in rows]
            result = {
                "score": summary["best_score"],
                "event_scores": [fit["score"] for fit in diagnostics],
                "f0_hz": [fit["f0_hz"] for fit in diagnostics],
                "event_diagnostics": diagnostics,
                "score_kind": "negative_robust_ridge_loss_hz",
            }
            if self.association:
                result.update(residual_score=summary["best_residual"],
                              score_kind="matched_group_support_minus_normalized_residual")
        pruned = summary["pruned_bounds"]
        outcomes = (None if pruned is None else
                    [(None, float(value), None) for value in np.frombuffer(pruned, dtype=np.float64)])
        return PackedTrialSummary(
            best_result=result, best_trial=summary["best_trial"],
            evaluated_trials=summary["evaluated_trials"], rejected_trials=summary["rejected_trials"],
            unknown_trials=summary["unknown_trials"],
            reasons=sorted(name for bit, name in enumerate(_REASONS) if summary["reason_mask"] & (1 << bit)),
            bounded_unknown_trials=summary["bounded_unknown_trials"],
            bounded_unknown_rejections=summary["bounded_unknown_rejections"],
            unknown_score_upper_bound=summary["unknown_score_upper_bound"],
            partial_prunes=summary["partial_prunes"], rejected_count=summary["rejected_count"],
            floor_count=summary["floor_count"], processed_events=summary["processed_events"],
            pruned_outcomes=outcomes,
        )


def _packed_functions():
    """Check once before entering the private, unchanged packed traversal."""
    current = (canonical_backend, runtime_supported, try_batched_trial_summary,
               try_fresh_batched_trial_summary, _packed_functions, _consume_validated_trials,
               _ordinary_array, _materialize_row, TrialAccumulator, TrialAccumulator.__init__,
               getattr(TrialAccumulator.create, "__func__", None), TrialAccumulator.screen,
               TrialAccumulator.advance, TrialAccumulator.finish)
    if (any(value is not original for value, original in zip(current, _CANONICAL_FUNCTIONS))
            or not canonical_backend()):
        return False
    from . import native_ridge_batch, native_screen, prepared_screen

    return (not any(current is not original for current, original in zip(
                (native_ridge_batch.canonical_backend, native_ridge_batch.try_fit_acoustic_batch,
                 native_ridge_batch.materialize_row, native_ridge_batch._fit_prepared_acoustic_batch),
                native_ridge_batch._CANONICAL_FUNCTIONS))
            and not any(current is not original for current, original in zip(
                (prepared_screen.canonical_functions, prepared_screen.try_ridge_trial_rejections,
                 prepared_screen._prepared_decisions), prepared_screen._CANONICAL_FUNCTIONS))
            and native_screen.try_trial_decisions is native_screen._CANONICAL_DECISION_FUNCTIONS[0]
            and all(current is original for current, original in zip(
                (native_screen._native, getattr(native_screen._native, "loss_lower_bounds", None),
                 getattr(native_screen._native, "apply_trial_decisions", None)),
                native_screen._CANONICAL_DECISION_NATIVE))
            and native_ridge_batch.canonical_backend())


def try_batched_trial_summary(tracks, events, measurements, observer, starts, c,
                              acoustic_batches, score_floor, use_dual, legacy_first_batch=False,
                              *, reusable=None):
    """Revalidate an externally supplied request before consuming any batch.

    An old request is never a reusable numerical proof: hooks, policies and
    snapshots may have changed. Later numerical fallback replays every already
    consumed full batch and preserves the original generator's sample budget.
    """
    if (reusable is None or legacy_first_batch or _packed_functions is not _CANONICAL_PACKED_GATE
            or not _packed_functions()):
        return None
    from . import matching, trial_prefix

    if (type(reusable) is not trial_prefix._Request
            or reusable.owner is not matching._ridge_fit_cache.get()
            or trial_prefix._fresh_request_functions is not trial_prefix._CANONICAL_REQUEST_FUNCTIONS[-1]
            or not trial_prefix._fresh_request_functions(measurements)
            or not trial_prefix._canonical()
            or type(use_dual) is not bool or not _ordinary_array(starts, 1)
            or type(score_floor) is not float or not math.isfinite(score_floor)
            or len(events) != len(measurements) or len(events) != len(tracks)
            or not len(starts) or len(events) * len(starts) > 4096):
        return None
    tokens = matching._prepared_score_tokens(measurements, events)
    if tokens is None or len(tokens) != len(reusable.pairs) or any(
            token is not pair[1] for token, pair in zip(tokens, reusable.pairs)):
        return None
    return _consume_validated_trials(events, measurements, starts, acoustic_batches,
                                     score_floor, use_dual, reusable, tokens)


def try_fresh_batched_trial_summary(tracks, events, measurements, observer, starts, c,
                                   acoustic_batches, score_floor, use_dual, legacy_first_batch=False):
    """Prepare and consume one canonical request without exposing its proof.

    Only the original request/lookup implementation enters this private path.
    It checks the physical hooks, policy and immutable tokens once, then calls
    private prepared-input kernels. Standalone helpers retain full validation.
    No trusted flag or externally supplied request can skip those guards.
    """
    if (legacy_first_batch or _packed_functions is not _CANONICAL_PACKED_GATE
            or not _packed_functions() or not _ordinary_array(starts, 1)
            or type(events) not in (list, tuple) or not len(events) or not len(starts)
            or len(events) * len(starts) > 4096):
        return None
    from . import trial_prefix

    if (trial_prefix._fresh_request_functions is not trial_prefix._CANONICAL_REQUEST_FUNCTIONS[-1]
            or not trial_prefix._fresh_request_functions(measurements)):
        return None
    reusable = trial_prefix.request(tracks, events, measurements, observer, starts, c,
                                    acoustic_batches, score_floor, use_dual, legacy_first_batch)
    if reusable is None:
        return FreshTrialAttempt(None)
    cached = reusable.lookup()
    if cached is not None:
        return FreshTrialAttempt(reusable, cached=cached)
    tokens = tuple(pair[1] for pair in reusable.pairs)
    result = _consume_validated_trials(events, measurements, starts, acoustic_batches,
                                       score_floor, use_dual, reusable, tokens)
    return FreshTrialAttempt(reusable, result=result)


def _consume_validated_trials(events, measurements, starts, acoustic_batches,
                              score_floor, use_dual, reusable, tokens):
    """Private continuation of the immediately validated canonical scope."""
    from . import acoustic_screen, native_ridge_batch, prepared_screen

    settings = np.asarray([(token.bounds[0], token.bounds[1], token.fraction, 3 * token.sigma)
                           for token in tokens], dtype=np.float64)
    # Settings, dimensions and backend were established by the same entry's
    # request and provider checks. The C constructor still validates its domain.
    state = _native.create(settings, len(starts), score_floor, True, True)
    if state is None:
        return None
    accumulator = TrialAccumulator(state, True, len(events))
    consumed, iterator = [], iter(acoustic_batches)

    def fallback():
        return TrialFallback(chain(consumed, iterator))

    active_count = len(starts)
    for index, (event, measurement) in enumerate(zip(events, measurements)):
        if not active_count:
            break
        batch = next(iterator)
        consumed.append(batch)
        if batch is None:
            return fallback()
        if use_dual:
            decisions = prepared_screen._prepared_decisions(
                tokens[index], *batch, score_floor=score_floor, group_count=len(events), owner=reusable.owner)
            if decisions is None:
                decisions = acoustic_screen.ridge_trial_rejections(
                    measurement, event, *batch, score_floor=score_floor, group_count=len(events))
            rejected, upper = decisions
            eligible = accumulator.screen(rejected, upper)
        else:
            eligible = accumulator.screen()
        if eligible is None:
            return fallback()
        if len(eligible):
            # The native accumulator emits strictly increasing active rows.
            # A complete selection is the original batch in its original order.
            if len(eligible) == len(starts) == len(batch[0]) == len(batch[1]):
                factors, emissions = batch
            else:
                factors, emissions = batch[0][eligible], batch[1][eligible]
            fits = native_ridge_batch._fit_prepared_acoustic_batch(tokens[index], factors, emissions)
            if fits is None:
                return fallback()
        else:
            fits = _EMPTY_FITS
        active = accumulator.advance(index, eligible, fits)
        if active is None:
            return fallback()
        active_count = len(active)
    summary = accumulator.finish()
    return fallback() if summary is None else summary


_CANONICAL_FUNCTIONS = (canonical_backend, runtime_supported, try_batched_trial_summary,
                        try_fresh_batched_trial_summary, _packed_functions, _consume_validated_trials,
                        _ordinary_array, _materialize_row, TrialAccumulator, TrialAccumulator.__init__,
                        TrialAccumulator.create.__func__, TrialAccumulator.screen,
                        TrialAccumulator.advance, TrialAccumulator.finish)
_CANONICAL_PACKED_GATE = _packed_functions


def _try_unpruned_association(tracks, events, measurements, observer, starts, c, batches):
    """Fully score already propagated clocks, with no floor and no pruning.

    This is only used for the private eager association path. Caller-owned
    batches are never consumed or mutated. If any guard or packed fit fails,
    the original code still receives the entire unmodified batch list.
    """
    if (_packed_functions is not _CANONICAL_PACKED_GATE or not _packed_functions()
            or type(tracks) is not list or type(events) is not list
            or type(measurements) is not list or type(batches) is not list
            or not len(tracks) == len(events) == len(measurements) == len(batches)
            or not len(events) or not _ordinary_array(starts, 1)
            or len(starts) < 4 or len(events) * len(starts) > 4096
            or type(c) is not float or not math.isfinite(c) or c <= 0
            or not _ordinary_array(observer, 1) or observer.shape != (3,)
            or not np.isfinite(observer).all() or not np.isfinite(starts).all()):
        return None
    from . import geometry, matching, native_ridge_batch, trial_prefix

    owner = matching._ridge_fit_cache.get()
    if (matching.batch_acoustic_trials is not matching._CANONICAL_BATCH_ACOUSTIC_TRIALS
            or matching._native_fit_diagnostics is not matching._CANONICAL_NATIVE_DIAGNOSTICS
            or getattr(matching._native_ridge_module, "fit_diagnostics", None)
               is not matching._CANONICAL_NATIVE_DIAGNOSTICS
            or trial_prefix._fresh_request_functions is not trial_prefix._CANONICAL_REQUEST_FUNCTIONS[-1]
            or trial_prefix._canonical is not trial_prefix._CANONICAL_REQUEST_FUNCTIONS[1]
            or not trial_prefix._fresh_request_functions(measurements)
            or not trial_prefix._canonical() or owner.max_entries < 1
            or any(name in owner.__dict__ for name in ("fit", "acoustic_batch"))
            or any(type(track) is not geometry.Track
                   or any(name in track.__dict__ for name in trial_prefix._TRACK_METHODS)
                   for track in tracks)):
        return None
    tokens = matching._prepared_score_tokens(measurements, events)
    if tokens is None or len(tokens) != len(events):
        return None
    trials = len(starts)
    # Preserve support and custom hooks on the scalar fallback. In particular,
    # a None group can report a distinct acoustic error for each clock.
    total = 0
    for token, batch in zip(tokens, batches):
        if (type(batch) is not tuple or len(batch) != 2 or token.sample_count < 10
                or not all(_ordinary_array(a, 2) and a.shape == (trials, token.sample_count)
                           for a in batch)):
            return None
        total += trials * token.sample_count
        if total > native_ridge_batch.MAX_ACOUSTIC_VALUES:
            return None
    settings = np.asarray([(token.bounds[0], token.bounds[1], token.fraction, 3 * token.sigma)
                           for token in tokens], dtype=np.float64)
    accumulator = TrialAccumulator.create(settings, trials, None, association=True)
    if accumulator is None:
        return None
    for index, (token, batch) in enumerate(zip(tokens, batches)):
        indices = accumulator.screen()
        if indices is None or len(indices) != trials:
            return None
        fits = native_ridge_batch._fit_prepared_acoustic_batch(token, *batch)
        if fits is None or accumulator.advance(index, indices, fits) is None:
            return None
    summary = accumulator.finish()
    if (summary is None or summary.processed_events != len(events)
            or summary.partial_prunes or summary.rejected_count or summary.floor_count):
        return None
    return summary


_CANONICAL_UNPRUNED = _try_unpruned_association
