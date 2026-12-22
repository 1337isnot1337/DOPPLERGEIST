"""Blind whole-recording moving-tone proposals, with harmonic deduplication.

Only decoded audio is read. Proposals are acoustic evidence, not proof of an
aircraft identity. No straight-pass speed/slant fit is required for acceptance.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import logging
import math
from pathlib import Path
import re
from statistics import median
from tempfile import TemporaryDirectory

import numpy as np
from scipy import ndimage, optimize, signal

from .audio import Spectrum, band_power
from .contracts import validate_event
from .doppler_shape import classify_event, classify_group

_HARMONIC_RATIOS = sorted({a / b for a in range(2, 9) for b in range(1, a) if a / b >= 1.2})
_NORMALIZATION_FUNCTIONS = (np.median, np.abs, np.maximum, np.clip, np.isfinite)


@dataclass(frozen=True)
class DiscoverySettings:
    chunk_s: float = 120.0
    overlap_s: float = 60.0
    min_frequency_hz: float = 40.0
    max_frequency_hz: float = 1600.0
    window_s: float = 2.0
    hop_s: float = 0.5
    min_contrast: float = 2.5
    min_duration_s: float = 12.0
    min_support: float = 0.65
    min_drop_hz: float = 4.0
    min_fractional_drop: float = 0.03
    max_gap_s: float = 2.0
    max_fragment_gap_s: float = 20.0
    max_peaks_per_frame: int = 60

    def __post_init__(self):
        values = asdict(self)
        if any(not np.isfinite(value) or value <= 0 for value in values.values()):
            raise ValueError("Discovery settings must be finite and positive")
        if self.overlap_s >= self.chunk_s or self.overlap_s < self.min_duration_s + self.window_s:
            raise ValueError("Overlap must cover an event acceptance window and be shorter than a chunk")
        if not self.hop_s <= self.window_s < self.chunk_s or self.min_support > 1:
            raise ValueError("Invalid spectral window/hop/support")
        if self.min_frequency_hz >= self.max_frequency_hz or type(self.max_peaks_per_frame) is not int:
            raise ValueError("Invalid frequency range or peak limit")


def _spectrum(data, sr, start, settings, *, source_nyquist_hz=None):
    n, hop = round(sr * settings.window_s), round(sr * settings.hop_s)
    if len(data) < n:
        return None
    upper = min(settings.max_frequency_hz, sr * 0.48)
    if source_nyquist_hz is not None:
        upper = min(upper, source_nyquist_hz)
    f, t, power = band_power(data, sr, n, hop, settings.min_frequency_hz, upper)
    if len(f) < 2:
        return None
    db = 10 * np.log10(power + np.finfo(np.float32).tiny)
    whitened = db - np.median(db, axis=1, keepdims=True)
    contiguous_columns = (
        type(whitened) is np.ndarray and whitened.dtype == np.float32
        and whitened.ndim == 2 and whitened.size > 0 and whitened.flags.c_contiguous
        and all(current is original for current, original in zip(
            (np.median, np.abs, np.maximum, np.clip, np.isfinite), _NORMALIZATION_FUNCTIONS))
        and np.isfinite(whitened).all()
    )
    axis = 0
    if contiguous_columns:
        # Keep each frequency column contiguous for both partition reductions.
        whitened = whitened.T.copy(order="C")
        axis = 1
    center = np.median(whitened, axis=axis, keepdims=True)
    scale = 1.4826 * np.median(np.abs(whitened - center), axis=axis, keepdims=True)
    contrast = np.clip((whitened - center) / np.maximum(scale, 1.0), -4, 12)
    if contiguous_columns:
        contrast = contrast.T.copy(order="C")
    return Spectrum(t + start, f, db, contrast)


def _paths(spec, settings):
    """Link local spectral maxima with bounded motion and short missing spans."""
    active, completed = [], []
    for column, time in enumerate(spec.time):
        peaks, info = signal.find_peaks(spec.contrast[:, column], height=settings.min_contrast,
                                       prominence=1.5, distance=2)
        order = np.argsort(info["peak_heights"])[-settings.max_peaks_per_frame:]
        peaks = peaks[order]
        frequencies = spec.frequency[peaks]
        weights = spec.contrast[peaks, column]
        # Sub-bin interpolation measures a local maximum without zero-padding.
        if len(peaks):
            a, b, c = (spec.db[peaks + offset, column] for offset in (-1, 0, 1))
            denominator = a - 2 * b + c
            offset = np.divide(0.5 * (a - c), denominator, out=np.zeros_like(a), where=np.abs(denominator) > 1e-9)
            frequencies = frequencies + np.clip(offset, -0.5, 0.5) * np.diff(spec.frequency[:2])[0]
        live = []
        for path in active:
            if time - path[-1][0] <= settings.max_gap_s:
                live.append(path)
            else:
                completed.append(path)
        active = live
        used = set()
        if active and len(peaks):
            last = np.array([path[-1] for path in active])
            dt = time - last[:, 0]
            delta = frequencies[None, :] - last[:, 1, None]
            speed = delta / dt[:, None]
            slopes = []
            for path in active:
                tail = path[-8:]
                if len(tail) >= 3:
                    slopes.append(float(median(
                        (right[1] - left[1]) / (right[0] - left[0])
                        for left, right in zip(tail, tail[1:])
                    )))
                else:
                    slopes.append(0.0)
            allowed = (speed >= -np.maximum(8, last[:, 1, None] * 0.08)) & (speed <= np.maximum(1.0, last[:, 1, None] * 0.008))
            predicted_delta = np.asarray(slopes)[:, None] * dt[:, None]
            costs = np.abs(delta - predicted_delta) / np.maximum(1.0, last[:, 1, None] * 0.01)
            costs = np.where(allowed, costs, 1e6)
            rows, cols = optimize.linear_sum_assignment(costs)
            for row, col in zip(rows, cols):
                if costs[row, col] < 1e6:
                    active[row].append((float(time), float(frequencies[col]), float(weights[col])))
                    used.add(col)
        active.extend([(float(time), float(frequency), float(weight))]
                      for j, (frequency, weight) in enumerate(zip(frequencies, weights)) if j not in used)
    return completed + active


def _usable(path, settings):
    points = np.asarray(path)
    t, f, weight = points.T
    duration = t[-1] - t[0]
    if duration < settings.min_duration_s:
        return False
    support = len(t) / (duration / settings.hop_s + 1)
    edge = max(3, len(t) // 6)
    drop = np.median(f[:edge]) - np.median(f[-edge:])
    if support < settings.min_support:
        return False
    if drop < max(settings.min_drop_hz, np.median(f) * settings.min_fractional_drop):
        return False
    # Reject stationary tracks and random wandering. Local frequency jitter is
    # permitted; no compulsory straight-flight geometry or speed bound is used.
    smooth = ndimage.median_filter(f, size=5, mode="nearest")
    monotone = np.mean(np.diff(smooth) <= 0.5)
    slopes = -np.diff(smooth) / np.diff(t)
    moving_fraction = np.mean(slopes > max(0.05, drop / duration * 0.2))
    # A path can otherwise jump between two stationary tones and manufacture
    # an apparent Doppler drop. Require distributed, resolved frequency motion.
    jump = np.max(np.abs(np.diff(smooth)))
    return bool(monotone >= 0.75 and moving_fraction >= 0.35
                and jump <= max(2 / settings.window_s, drop * 0.25)
                and np.median(np.abs(f - smooth)) <= max(1, np.median(f) * 0.01))


def _overlap(a, b):
    first, last = max(a[0, 0], b[0, 0]), min(a[-1, 0], b[-1, 0])
    if last <= first:
        return None
    t = np.arange(first, last + 0.001, 0.5)
    supported = np.ones(len(t), dtype=bool)
    for path in (a, b):
        following = np.clip(np.searchsorted(path[:, 0], t), 0, len(path) - 1)
        previous = np.maximum(0, following - 1)
        supported &= np.minimum(np.abs(t - path[following, 0]), np.abs(t - path[previous, 0])) <= 1.0
    t = t[supported]
    if len(t) < 3:
        return None
    return t, np.interp(t, a[:, 0], a[:, 1]), np.interp(t, b[:, 0], b[:, 1])


def _merge_duplicates(paths):
    merged = []
    for path in sorted(paths, key=lambda p: p[0][0]):
        current = np.asarray(path)
        for i, previous in enumerate(merged):
            shared = _overlap(current, previous)
            if shared is None:
                continue
            t, f, g = shared
            if len(t) >= 8 and np.mean(np.abs(f - g) <= max(1.0, np.median(f) * 0.006)) >= 0.85:
                points = np.concatenate((current, previous))
                # A time bin observed in both chunks retains its strongest peak.
                points = points[np.lexsort((-points[:, 2], points[:, 0]))]
                _, unique = np.unique(points[:, 0], return_index=True)
                merged[i] = points[np.sort(unique)]
                break
        else:
            merged.append(current)
    return merged


def _harmonic_groups(paths):
    groups = []
    for path in sorted(paths, key=lambda p: np.median(p[:, 1])):
        for group in groups:
            base = group[0]
            shared = _overlap(base, path)
            if shared is None:
                continue
            t, f, g = shared
            if len(t) * 0.5 < 0.6 * min(np.ptp(base[:, 0]), np.ptp(path[:, 0])):
                continue
            ratio = g / f
            # Rational ratios also cover a missing fundamental (e.g. 2f, 3f).
            harmonic = min(_HARMONIC_RATIOS, key=lambda value: abs(value - np.median(ratio)))
            if np.quantile(np.abs(ratio - harmonic) / harmonic, 0.9) < 0.008:
                group.append(path)
                break
        else:
            groups.append([path])
    return sorted(groups, key=lambda group: group[0][0, 0])


def _stitch_fragments(paths, settings, diagnostics=None):
    """Join only reciprocal-unique, locally compatible tonal continuations.

    Missing samples remain missing. A stitch is an acoustic hypothesis, not a
    flight identity or an independent event. Competing continuations stay split.
    """
    paths = sorted(paths, key=lambda path: path[0, 0])
    incoming = [[] for _ in paths]
    outgoing = [[] for _ in paths]
    for i, left in enumerate(paths):
        tail = left[left[:, 0] >= left[-1, 0] - 6]
        rate_left = -np.polyfit(tail[:, 0] - tail[0, 0], tail[:, 1], 1)[0]
        for j in range(i + 1, len(paths)):
            right = paths[j]
            gap = right[0, 0] - left[-1, 0]
            if gap <= 0 or gap > settings.max_fragment_gap_s:
                continue
            if gap / (right[-1, 0] - left[0, 0]) > 0.35:
                continue
            head = right[right[:, 0] <= right[0, 0] + 6]
            rate_right = -np.polyfit(head[:, 0] - head[0, 0], head[:, 1], 1)[0]
            drop = left[-1, 1] - right[0, 1]
            rate = drop / gap
            tolerance = max(2 / settings.window_s, 0.015 * left[-1, 1])
            if min(rate_left, rate_right) <= 0.05 or drop < -tolerance or drop > left[-1, 1] * 0.3:
                continue
            if not 0.4 * min(rate_left, rate_right) - tolerance / gap <= rate <= 2.5 * max(rate_left, rate_right) + tolerance / gap:
                continue
            outgoing[i].append(j)
            incoming[j].append(i)
    following = {i: targets[0] for i, targets in enumerate(outgoing)
                 if len(targets) == 1 and len(incoming[targets[0]]) == 1}
    if diagnostics is not None:
        for i, targets in enumerate(outgoing):
            for j in targets:
                accepted = following.get(i) == j
                diagnostics.append({"from_start_s": float(paths[i][0, 0]), "from_end_s": float(paths[i][-1, 0]),
                    "to_start_s": float(paths[j][0, 0]), "to_end_s": float(paths[j][-1, 0]),
                    "gap_s": float(paths[j][0, 0] - paths[i][-1, 0]), "accepted": accepted,
                    "reason": "reciprocal_unique_continuation" if accepted else "ambiguous_continuation"})
    consumed, result = set(), []
    for first in range(len(paths)):
        if first in consumed:
            continue
        chain, current = [paths[first]], first
        while current in following:
            current = following[current]
            chain.append(paths[current])
            consumed.add(current)
        result.append(np.concatenate(chain))
    return result


_QUALITY_SMOOTH_SIZE = 5
_QUALITY_GROUP_BIN_S = 0.5
_QUALITY_HARMONIC_TOLERANCE = 0.008
_QUALITY_HARMONIC_MIN_SHARED_SAMPLES = 5
_QUALITY_FLAG_SUPPORT = 0.75
_QUALITY_FLAG_CONTINUITY = 0.6
_QUALITY_FLAG_PLATEAU = 0.6
_QUALITY_FLAG_REVERSALS = 2


def _ridge_array(event):
    """Return one event's measured ridge as an ``(n, 2)`` time/frequency array."""
    points = [[point["time_s"], point["frequency_hz"]] for point in event.get("ridge", [])]
    return np.asarray(points, dtype=float) if points else np.empty((0, 2))


def _quality_float(quality, name, default):
    """Read one finite numeric quality value without trusting external JSON."""
    try:
        value = float(quality.get(name, default))
    except (TypeError, ValueError):
        return float(default)
    return value if math.isfinite(value) else float(default)


def _quality_median_frequency(points):
    if points.ndim != 2 or len(points) == 0:
        return 0.0
    value = float(np.median(points[:, 1]))
    return value if math.isfinite(value) and value > 0 else 0.0


_SHAPE_REASON_CODES = {"u_turn": 1, "turn_shape": 2, "increasing_not_straight_pass": 3}


def _apply_shape_evidence(quality, shape):
    """Add report-only Doppler shape fields without replacing supplied keys.

    Event quality values must be finite numbers under the event contract, so the
    qualitative reason is encoded: 1 sustains a U with a decreasing net trend,
    2 is another turn shape, 3 is a clearly increasing line, and 0 means usable
    or unjudged.
    """
    quality.setdefault("doppler_shape_valid", 1.0 if shape["valid"] else 0.0)
    quality.setdefault("doppler_shape_code", float(_SHAPE_REASON_CODES.get(shape["reason"], 0)))
    quality.setdefault("doppler_reversals", float(shape["direction_reversals"]))
    quality.setdefault("doppler_excursion_hz", float(shape["excursion_hz"]))
    quality.setdefault("doppler_monotonic_fraction", float(shape["monotonic_fraction"]))
    return quality


def _event_quality_evidence(event, settings):
    """Return deterministic inspectability fields for one measured ridge.

    Existing quality keys are preserved. Missing legacy fields are added from
    the measured ridge only; the legacy scores below are report-only and no
    threshold, acceptance decision, search, scoring or ranking uses them. The
    separately named ``doppler_shape_*`` fields are informational by default.
    They report numeric evidence,
    not probabilities or calibrated detector confidences.

    Let ``d`` be the spacing between consecutive measured samples and
    ``resolution_hz`` the event's frequency resolution:

    - ``max_gap_s``: largest ``d``.
    - ``fragment_count``: 1 plus the number of ``d`` above
      ``DiscoverySettings.max_gap_s``.
    - ``max_frequency_jump_hz``: largest absolute frequency change between
      consecutive measured samples. Missing spans are not interpolated, so a
      steep real Doppler sweep can also produce a large value.
    - ``direction_reversals``: sign changes in a five-sample median-filtered
      frequency series, counting only smoothed changes at least
      ``plateau_threshold_hz``.
    - ``plateau_fraction``: fraction of smoothed changes below
      ``max(0.5 * resolution_hz, 0.001 * median frequency, 0.25 Hz)``.
    - ``continuity_score``: ``support / fragment_count / (1 + excess_gap_s /
      settings.max_gap_s)``, where ``excess_gap_s = max(0, max_gap_s - median
      spacing)``, clipped to [0, 1].
    - ``shape_score``: ``0.30 * (1 - plateau_fraction) + 0.30 *
      dominant_direction_fraction + 0.15 / (1 + direction_reversals) + 0.25 /
      (1 + (max_frequency_jump_hz / jump_scale_hz)**2)``, clipped to [0, 1].
      ``jump_scale_hz = max(2 * resolution_hz, 0.01 * median frequency)`` and the
      direction fraction counts significant smoothed changes sharing the
      dominant sign.
    - ``doppler_shape_valid``: 1.0 when the ridge is a usable monotonic
      decreasing or unjudged fragment, 0.0 for a sustained U/turn or a clearly
      increasing line. The default search retains these ridges.
    - ``doppler_shape_code``: 0 for usable/unjudged, 1 for a U with a
      decreasing net trend, 2 for another turn shape and 3 for a clearly
      increasing line. Numeric because event-quality values are numbers.
    - ``doppler_reversals``, ``doppler_excursion_hz`` and
      ``doppler_monotonic_fraction``: the matching :mod:`doppler_shape`
      evidence. ``doppler_reversals`` counts persistent alternating legs, so
      flat jitter and isolated spikes do not inflate it.
    """
    quality = dict(event.get("quality") or {})
    shape = classify_event(event)
    points = _ridge_array(event)
    fallback = {"max_gap_s": 0.0, "fragment_count": 1, "max_frequency_jump_hz": 0.0,
                "direction_reversals": 0, "plateau_fraction": 1.0,
                "continuity_score": 0.0, "shape_score": 0.0}
    if points.ndim != 2 or len(points) < 2:
        for name, value in fallback.items():
            quality.setdefault(name, value)
        return _apply_shape_evidence(quality, shape)

    order = np.argsort(points[:, 0], kind="stable")
    t, f = points[order, 0], points[order, 1]
    dt = np.diff(t)
    positive_dt = dt[dt > 0]
    nominal_s = float(np.median(positive_dt)) if len(positive_dt) else max(settings.hop_s, 1e-6)
    max_gap_s = float(np.max(dt)) if len(dt) else 0.0
    fragment_count = int(1 + np.count_nonzero(dt > settings.max_gap_s))
    max_jump_hz = float(np.max(np.abs(np.diff(f)))) if len(f) > 1 else 0.0

    resolution_hz = _quality_float(
        quality, "frequency_resolution_hz", 1.0 / max(settings.window_s, 1e-6))
    if resolution_hz <= 0:
        resolution_hz = 1.0 / max(settings.window_s, 1e-6)
    median_hz = _quality_median_frequency(points)
    plateau_threshold_hz = max(0.5 * resolution_hz, 0.001 * median_hz, 0.25)
    smooth = ndimage.median_filter(f, size=_QUALITY_SMOOTH_SIZE, mode="nearest")
    changes = np.diff(smooth)
    plateau_fraction = (float(np.mean(np.abs(changes) < plateau_threshold_hz))
                        if len(changes) else 1.0)
    significant = changes[np.abs(changes) >= plateau_threshold_hz]
    signs = np.sign(significant)
    signs = signs[signs != 0]
    direction_reversals = (int(np.count_nonzero(np.diff(signs) != 0))
                           if len(signs) > 1 else 0)

    support = _quality_float(quality, "support_fraction", float("nan"))
    if not 0.0 <= support <= 1.0:
        span_s = float(t[-1] - t[0])
        support = (len(t) / (span_s / max(nominal_s, 1e-9) + 1)
                   if span_s > 0 else 0.0)
    support = float(np.clip(support, 0.0, 1.0))
    excess_gap_s = max(0.0, max_gap_s - nominal_s)
    gap_factor = 1.0 / (1.0 + excess_gap_s / max(float(settings.max_gap_s), 1e-9))
    continuity_score = float(np.clip(
        support * gap_factor / max(fragment_count, 1), 0.0, 1.0))

    if len(significant):
        motion_fraction = 1.0 - plateau_fraction
        direction_consistency = float(max(np.count_nonzero(signs > 0),
                                          np.count_nonzero(signs < 0))) / len(significant)
        reversal_term = 1.0 / (1.0 + direction_reversals)
        jump_scale_hz = max(2.0 * resolution_hz, 0.01 * median_hz, 1e-9)
        jump_ratio = max_jump_hz / jump_scale_hz
        jump_term = 1.0 / (1.0 + jump_ratio * jump_ratio)
        shape_score = float(np.clip(
            0.30 * motion_fraction + 0.30 * direction_consistency
            + 0.15 * reversal_term + 0.25 * jump_term, 0.0, 1.0))
    else:
        shape_score = 0.0

    metrics = {"max_gap_s": max_gap_s, "fragment_count": fragment_count,
               "max_frequency_jump_hz": max_jump_hz,
               "direction_reversals": direction_reversals,
               "plateau_fraction": plateau_fraction,
               "continuity_score": continuity_score, "shape_score": shape_score}
    for name, value in metrics.items():
        quality.setdefault(name, value)
    return _apply_shape_evidence(quality, shape)


def _event_with_quality_evidence(event, settings):
    """Copy an event and fill missing quality fields; never replaces existing keys."""
    enriched = dict(event)
    enriched["quality"] = _event_quality_evidence(event, settings)
    return enriched


def _group_time_bins(group, step_s=_QUALITY_GROUP_BIN_S):
    """Return per-bin measured-ridge counts over the group's full time span."""
    times = [_ridge_array(event)[:, 0] for event in group if event.get("ridge")]
    if not times:
        return None
    start = min(float(values.min()) for values in times)
    end = max(float(values.max()) for values in times)
    count = max(1, int(math.floor(max(0.0, end - start) / step_s)) + 1)
    bins = np.zeros(count, dtype=np.int32)
    for values in times:
        indices = np.floor((values - start) / step_s).astype(int)
        indices = indices[(indices >= 0) & (indices < count)]
        bins[np.unique(indices)] += 1
    return bins


def _harmonic_pair_support(first, second):
    """Return whether two measured ridges share a rational frequency ratio.

    Both orientations are checked so a measured sub-harmonic can support its
    fundamental. The tolerance matches the baseline harmonic grouping rule.
    ``None`` means there were too few shared measured samples to judge.
    """
    shared = _overlap(first, second)
    if shared is None or len(shared[0]) < _QUALITY_HARMONIC_MIN_SHARED_SAMPLES:
        return None
    _, f, g = shared
    ratio = g / f
    ratio = ratio[np.isfinite(ratio) & (ratio > 0)]
    if len(ratio) < _QUALITY_HARMONIC_MIN_SHARED_SAMPLES:
        return None
    median_ratio = float(np.median(ratio))
    if not math.isfinite(median_ratio) or median_ratio <= 0:
        return None
    if median_ratio < 1.0:
        ratio = 1.0 / ratio
        median_ratio = 1.0 / median_ratio
    harmonic = min(_HARMONIC_RATIOS, key=lambda value: abs(value - median_ratio))
    deviation = np.abs(ratio - harmonic) / harmonic
    return bool(np.quantile(deviation, 0.9) < _QUALITY_HARMONIC_TOLERANCE)


def _group_quality_evidence(group, settings):
    """Return deterministic evidence for one exported group.

    The group is a set of measured ridges, not an aircraft or an independently
    confirmed flyover. All values are heuristics. The legacy plausibility and
    support fields and ``doppler_shape_*`` are informational in automatic searches.

    - ``ridge_count``: number of exported ridges.
    - ``shared_observation_fraction``: fraction of group time bins containing
      measured samples from at least two ridges, divided by bins containing a
      measured sample from any ridge. Bins are 0.5 s wide and are populated only
      by actual ridge samples, not interpolation.
    - ``harmonic_support``: fraction of comparable ridge pairs whose shared
      measured-overlap median frequency ratio matches a rational ratio of 1.2
      or more within the baseline harmonic tolerance. Pairs with fewer than
      five shared measured samples are not comparable.
    - ``time_overlap_fraction``: fraction of the group's full time span that
      contains a measured ridge sample in any ridge.
    - ``frequency_span_ratio``: highest per-ridge median frequency divided by
      the lowest; 1.0 for an empty or single-ridge group.
    - ``flagged_ridges``: event IDs recommended for manual review because at
      least one heuristic is extreme: support below 0.75, continuity below 0.6,
      plateau fraction above 0.6, at least two direction reversals, or a maximum
      jump above ``max(10 Hz, 5% of the ridge median frequency)``. This is a
      review priority, not a reject.
    - ``plausibility_score``: ``0.30 * mean(0.5 * continuity + 0.5 * shape) +
      0.20 * harmonic_support + 0.20 * shared_observation_fraction + 0.15 *
      time_overlap_fraction + 0.15 * unflagged fraction``, clipped to [0, 1]. It
      is not a probability or a physical validation.
    - ``doppler_shape_valid``: 1.0 when the group's measured ridges support one
      monotonic decreasing curve, 0.0 when at least 25% of its samples lie on
      strongly U/turn-shaped ridges. ``doppler_shape_reason``,
      ``doppler_shape_invalid_ridges`` and
      ``doppler_shape_invalid_sample_fraction`` report the same evidence.
    """
    events = list(group)
    group_shape = classify_group(events)
    empty = {"ridge_count": 0, "shared_observation_fraction": 0.0,
             "harmonic_support": 0.0, "time_overlap_fraction": 0.0,
             "frequency_span_ratio": 1.0, "flagged_ridges": [],
             "plausibility_score": 0.0}
    if not events:
        empty["doppler_shape_valid"] = 1.0 if group_shape["valid"] else 0.0
        empty["doppler_shape_reason"] = str(group_shape["reason"])
        empty["doppler_shape_invalid_ridges"] = []
        empty["doppler_shape_invalid_sample_fraction"] = 0.0
        return empty

    qualities = [_event_quality_evidence(event, settings) for event in events]
    bins = _group_time_bins(events)
    if bins is None or not np.any(bins):
        shared_observation_fraction = 0.0
        time_overlap_fraction = 0.0
    else:
        observed = int(np.count_nonzero(bins))
        shared_observation_fraction = (float(np.count_nonzero(bins >= 2) / observed)
                                       if observed else 0.0)
        time_overlap_fraction = float(observed / len(bins))

    paths = [_ridge_array(event) for event in events]
    measured = [path for path in paths if len(path)]
    comparable = supported = 0
    for index, first in enumerate(measured):
        for second in measured[index + 1:]:
            judgement = _harmonic_pair_support(first, second)
            if judgement is None:
                continue
            comparable += 1
            supported += int(judgement)
    harmonic_support = supported / comparable if comparable else 0.0

    medians = [value for value in (_quality_median_frequency(path) for path in measured)
               if value > 0]
    frequency_span_ratio = (max(medians) / min(medians)) if len(medians) > 1 else 1.0

    flagged = []
    continuity_values, shape_values = [], []
    for event, quality, path in zip(events, qualities, paths):
        median_hz = _quality_median_frequency(path)
        jump_limit_hz = max(10.0, 0.05 * median_hz)
        continuity = float(np.clip(
            _quality_float(quality, "continuity_score", 0.0), 0.0, 1.0))
        shape = float(np.clip(_quality_float(quality, "shape_score", 0.0), 0.0, 1.0))
        continuity_values.append(continuity)
        shape_values.append(shape)
        if (_quality_float(quality, "support_fraction", 1.0) < _QUALITY_FLAG_SUPPORT
                or continuity < _QUALITY_FLAG_CONTINUITY
                or _quality_float(quality, "plateau_fraction", 0.0) > _QUALITY_FLAG_PLATEAU
                or int(_quality_float(quality, "direction_reversals", 0.0)) >= _QUALITY_FLAG_REVERSALS
                or _quality_float(quality, "max_frequency_jump_hz", 0.0) > jump_limit_hz):
            flagged.append(str(event["event_id"]))
    flagged.sort()

    ridge_count = len(events)
    ridge_quality = float(np.mean([0.5 * continuity + 0.5 * shape
                                   for continuity, shape in zip(continuity_values, shape_values)]))
    clean_fraction = 1.0 - len(flagged) / ridge_count
    plausibility_score = float(np.clip(
        0.30 * ridge_quality + 0.20 * harmonic_support
        + 0.20 * shared_observation_fraction + 0.15 * time_overlap_fraction
        + 0.15 * clean_fraction, 0.0, 1.0))
    return {"ridge_count": ridge_count,
            "shared_observation_fraction": shared_observation_fraction,
            "harmonic_support": harmonic_support,
            "time_overlap_fraction": time_overlap_fraction,
            "frequency_span_ratio": float(frequency_span_ratio),
            "flagged_ridges": flagged, "plausibility_score": plausibility_score,
            "doppler_shape_valid": 1.0 if group_shape["valid"] else 0.0,
            "doppler_shape_reason": str(group_shape["reason"]),
            "doppler_shape_invalid_ridges": list(group_shape["invalid_ridges"]),
            "doppler_shape_invalid_sample_fraction": float(group_shape["invalid_sample_fraction"])}


def _group_proposal_metadata(group_metadata, group_id):
    """Select JSON-safe proposal descriptions for one exported group."""
    proposal = group_metadata.get(group_id) if isinstance(group_metadata, dict) else None
    if not isinstance(proposal, dict):
        return {}
    return {name: proposal[name] for name in ("grouping_basis", "physical_source_multiplicity")
            if isinstance(proposal.get(name), str) and proposal[name]}


def _discover_baseline_events(recording, *, output_dir=None, settings=None, plot_summary=True, plot_event_details=False):
    """Return shared DetectedEvent dictionaries from a disk-backed recording.

    Fixed defaults scan 40–1600 Hz in overlapping chunks; no event hints, flight
    data or truth paths are accepted. Each measured ridge gets a record; a
    shared harmonic_group_id makes those records one independent proposal.
    Optional diagnostics retain all measured harmonic ridges and chunk counts.
    Per-event spectrograms are expensive and are rendered only when requested.
    """
    settings = settings or DiscoverySettings()
    sr = recording.metadata["sample_rate_hz"]
    if settings.min_frequency_hz >= min(settings.max_frequency_hz, sr * 0.48):
        raise ValueError("Frequency range is above the decoded Nyquist limit")
    paths, chunks = [], []
    output = Path(output_dir) if output_dir is not None else None
    if output:
        output.mkdir(parents=True, exist_ok=True)
        if (output / "discovery.json").exists():
            raise FileExistsError("Discovery output exists; use a new output directory")
    source_nyquist_hz = getattr(recording, "source_nyquist_hz", sr * 0.48)
    for start, data in recording.iter_chunks(settings.chunk_s, settings.overlap_s):
        spec = _spectrum(data, sr, start, settings, source_nyquist_hz=source_nyquist_hz)
        if spec is None:
            chunks.append({"start_s": start, "duration_s": len(data) / sr, "usable_paths": 0})
            continue
        found = [path for path in _paths(spec, settings) if _usable(path, settings)]
        paths.extend(found)
        chunks.append({"start_s": start, "duration_s": len(data) / sr, "usable_paths": len(found)})
    paths = _merge_duplicates(paths)
    fragment_links = []
    paths = _stitch_fragments(paths, settings, fragment_links)
    groups = _harmonic_groups(paths)
    events, event_groups = [], []
    for index, group in enumerate(groups):
        orders = {1.0}
        for harmonic in group[1:]:
            _, base_f, harmonic_f = _overlap(group[0], harmonic)
            ratio = np.median(harmonic_f / base_f)
            orders.add(min(_HARMONIC_RATIOS, key=lambda value: abs(value - ratio)))
        for harmonic_index, points in enumerate(group):
            t, f, weight = points.T
            margin = 2 / settings.window_s
            smooth = ndimage.median_filter(f, size=5, mode="nearest")
            frequency_scale = float(max(1 / settings.window_s, 1.4826 * np.median(np.abs(f - smooth))))
            event_id = f"event-{index + 1:04d}"
            if harmonic_index:
                event_id += f"-harmonic-{harmonic_index + 1}"
            event = {"event_id": event_id, "harmonic_group_id": f"harmonics-{index + 1:04d}",
                 "start_s": max(0.0, float(t[0] - settings.window_s / 2)),
                 "end_s": min(recording.metadata["duration_s"], float(t[-1] + settings.window_s / 2)),
                 "band_hz": [max(0.01, float(f.min() - margin)),
                             min(source_nyquist_hz, float(f.max() + margin))],
                 "ridge": [{"time_s": float(a), "frequency_hz": float(b), "weight": float(c)} for a, b, c in points],
                 "quality": {"median_contrast": float(np.median(weight)), "harmonic_count": float(len(orders)),
                             "support_fraction": min(1.0, len(t) / (np.ptp(t) / settings.hop_s + 1)),
                             "frequency_resolution_hz": 1 / settings.window_s,
                             "time_uncertainty_s": settings.window_s / 2,
                             "frequency_uncertainty_hz": frequency_scale,
                             "frequency_sigma_hz": frequency_scale,
                             "fragment_count": float(1 + np.sum(np.diff(t) > settings.max_gap_s)),
                             "max_observed_gap_s": float(np.max(np.diff(t))),
                             "frequency_drop_hz": float(np.median(f[:max(3, len(f) // 6)]) - np.median(f[-max(3, len(f) // 6):]))}}
            event = _event_with_quality_evidence(event, settings)
            events.append(validate_event(event))
            event_groups.append(group)
    if output:
        diagnostics = {"source_sha256": recording.metadata["source_sha256"], "settings": asdict(settings),
                       "events": events, "chunks": chunks, "ridge_count": len(paths),
                       "fragment_links": fragment_links,
                       "harmonic_ridges": [[points.tolist() for points in group] for group in groups],
                       "scope": "automatic acoustic moving-tone proposals; aircraft identity unconfirmed"}
        (output / "discovery.json").write_text(json.dumps(diagnostics, indent=2, allow_nan=False) + "\n")
        if plot_summary:
            _plot_groups(groups, output / "discovery.png", recording.metadata["duration_s"], settings.max_gap_s)
        for event, group in zip(events, event_groups):
            points = np.array([[p["time_s"], p["frequency_hz"], p["weight"]] for p in event["ridge"]])
            np.savetxt(output / f"{event['event_id']}.csv", points, delimiter=",",
                       header="time_s,frequency_hz,weight", comments="")
            if plot_event_details:
                _plot_event(recording, group, event, settings, output / f"{event['event_id']}.png")
    return events


def _export_group_frequency_scales(events):
    """Carry successful whole-group scales to the existing preparation contract."""
    if not events:
        return events, {}
    from .advanced_discovery import joint_pass_evidence
    from .matching import prepare_events, UnreconciledHarmonicGroup, InsufficientRidgeSamples

    groups = {}
    for index, event in enumerate(events):
        key = event.get('harmonic_group_id') or event['event_id']
        groups.setdefault(key, []).append((index, event))
    exported, evidence = list(events), {}
    for key, indexed in groups.items():
        members = [event for _, event in indexed]
        # Preserve existing producer scales and every already-supported group.
        if len(members) == 1 or any('episode_frequency_scale' in event.get('quality', {})
                                    for event in members):
            continue
        try:
            prepare_events(members)
        except InsufficientRidgeSamples:
            continue
        except UnreconciledHarmonicGroup as exc:
            record = {'applied': False, 'legacy_preparation_reason': str(exc),
                      'model': 'joint_pass_evidence'}
        else:
            continue
        evidence[key] = record
        try:
            model = joint_pass_evidence(members)
            json.dumps(model, allow_nan=False)
        except (ValueError, FloatingPointError, TypeError) as exc:
            record.update(reason='joint_fit_failed', error_type=type(exc).__name__, message=str(exc))
            continue
        record['joint_fit'] = model
        if model.get('compatible') is not True:
            record['reason'] = 'incompatible_joint_fit'
            continue
        try:
            rows = model['track_residuals']
            scales = {row['event_id']: float(row['scale_hz']) for row in rows}
            complete = (len(rows) == len(members) == len(scales)
                        and set(scales) == {event['event_id'] for event in members})
            valid = all(math.isfinite(scale) and scale > 0 for scale in scales.values())
        except (KeyError, TypeError, ValueError):
            complete = valid = False
        if not complete or not valid:
            record['reason'] = 'incomplete_or_invalid_joint_scales'
            continue
        reference = min(scales.values())
        normalized = {name: scale / reference for name, scale in scales.items()}
        if not all(math.isfinite(scale) and scale > 0 for scale in normalized.values()):
            record['reason'] = 'invalid_normalized_joint_scales'
            continue
        for index, event in indexed:
            quality = dict(event.get('quality', {}),
                           episode_frequency_scale=normalized[event['event_id']])
            exported[index] = validate_event(dict(event, quality=quality))
        record.update(applied=True, reason='complete_joint_fit',
                      scale_reference_hz=reference,
                      scope='Shared acoustic shape only; source identity and physical motion unverified')
    return exported, evidence


def discover_events(recording, *, output_dir=None, settings=None, plot_summary=True, plot_event_details=False,
                    plot_group_curves=False, event_audio=False, progress_callback=None, auxiliary=None):
    """Discover acoustic proposals; ``progress_callback(phase=..., **counts)`` reports activity only.

    ``auxiliary`` is the 24 kHz copy of the same source from ``intake_pair``;
    without it the source is decoded again.

    ``plot_event_details`` draws one spectrogram per ridge, which can take longer
    than detection. ``plot_group_curves`` draws only the ridges of each group.
    """
    from .advanced_discovery import discover, extend_group, reconcile_group
    from .intake import intake_recording

    settings = settings or DiscoverySettings()
    if settings != DiscoverySettings():
        raise ValueError("Custom discovery settings are not supported")
    if recording.metadata["sample_rate_hz"] != 4000 or recording.source_path is None:
        raise ValueError("Discovery requires a 4000 Hz intake recording with its original audio source")
    if auxiliary is not None and auxiliary.metadata["sample_rate_hz"] != 24000:
        raise ValueError("The auxiliary recording must have a 24000 Hz sample rate")

    def run(output):
        output.mkdir(parents=True, exist_ok=True)
        if (output / "discovery.json").exists():
            raise FileExistsError("Discovery output exists; use a new output directory")
        def report(phase, **fields):
            if progress_callback:
                progress_callback(phase=phase, **fields)

        high_rate = auxiliary or intake_recording(
            recording.source_path, output / "intake_high", sample_rate_hz=24000,
            progress_callback=(lambda **fields: report("decoding_high_rate", **fields)) if progress_callback else None)
        if high_rate.metadata["source_sha256"] != recording.metadata["source_sha256"]:
            raise ValueError("Audio source changed between intake and discovery")
        report("tracking_ridges")
        result = discover(recording, output, "ridge_dp_accel_broad_final_v25",
                          progress=lambda done, total: report("tracking_ridges", done_s=done, duration_s=total),
                          aux_recording=high_rate)
        report("grouping_proposals")
        tracks = {event["event_id"]: event for event in result["raw_events"]}
        tracks.update({event["event_id"]: event for event in result["verified_tracks"]})
        events, groups = [], []
        for proposal in result["events"]:
            group = []
            members = [{key: tracks[event_id][key] for key in ("event_id", "start_s", "end_s", "band_hz", "ridge", "quality")}
                       for event_id in proposal["raw_event_ids"]]
            reconciled = reconcile_group(members) if len(members) > 1 else None
            if reconciled is not None:
                members, proposal["shared_curve"] = reconciled
                members, proposal["shared_curve"]["followed_frames"] = extend_group(members, recording)
                proposal.update(start_s=min(event["start_s"] for event in members),
                                end_s=max(event["end_s"] for event in members),
                                band_hz=[min(event["band_hz"][0] for event in members),
                                         max(event["band_hz"][1] for event in members)])
            for event in members:
                event["harmonic_group_id"] = proposal["event_id"]
                event["quality"] = dict(event["quality"])
                event["quality"].setdefault("harmonic_count", float(len(proposal["raw_event_ids"])))
                frequencies = [point["frequency_hz"] for point in event["ridge"]]
                event["band_hz"] = [min(event["band_hz"][0], min(frequencies)),
                                    min(recording.source_nyquist_hz,
                                        max(event["band_hz"][1], max(frequencies)))]
                event = _event_with_quality_evidence(event, settings)
                events.append(validate_event(event))
                group.append(np.array([[p["time_s"], p["frequency_hz"], p["weight"]] for p in event["ridge"]]))
            groups.append(group)
        events, frequency_models = _export_group_frequency_scales(events)
        for proposal in result['events']:
            if proposal['event_id'] in frequency_models:
                proposal['frequency_scale_model'] = frequency_models[proposal['event_id']]
        if output_dir is not None:
            baseline_diagnostics = json.loads((output / "baseline-tracks/discovery.json").read_text())
            (output / "discovery.json").write_text(json.dumps({"source_sha256": recording.metadata["source_sha256"],
                "settings": asdict(settings), "sequence_settings": result["sequence_settings"],
                "sequence_diagnostics": result.get("sequence_diagnostics", []),
                "events": events, "proposals": result["events"], "chunks": baseline_diagnostics["chunks"],
                "fragment_links": baseline_diagnostics["fragment_links"],
                "harmonic_ridges": [[points.tolist() for points in group] for group in groups],
                "scope": "automatic acoustic proposals; aircraft identity unconfirmed"}, indent=2, allow_nan=False) + "\n")
            report("writing_plots")
            with _bundled_plot_fonts():
                if plot_summary:
                    _plot_groups(groups, output / "discovery.png", recording.metadata["duration_s"], settings.max_gap_s)
                _write_event_media(high_rate, events, output, settings,
                                   plot_event_details=plot_event_details, plot_group_curves=plot_group_curves,
                                   event_audio=event_audio,
                                   group_metadata={proposal["event_id"]: proposal
                                                   for proposal in result["events"]})
        return events

    if output_dir is not None:
        return run(Path(output_dir))
    with TemporaryDirectory(prefix="doppler-discovery-") as temporary:
        return run(Path(temporary))


_EVENT_AUDIO_PADDING_S = 1.5
_EVENT_AUDIO_MAX_S = 60.0


def _event_clip_bounds(event, duration_s):
    """Return an audio-relative interval for a bounded playback excerpt."""
    duration_s = float(duration_s)
    wanted_start = max(0.0, event["start_s"] - _EVENT_AUDIO_PADDING_S)
    wanted_end = min(duration_s, event["end_s"] + _EVENT_AUDIO_PADDING_S)
    wanted_length = wanted_end - wanted_start
    length = min(_EVENT_AUDIO_MAX_S, duration_s, wanted_length)
    center = (wanted_start + wanted_end) / 2
    start = max(0.0, min(center - length / 2, duration_s - length))
    end = start + length
    truncated = wanted_length > length + 1e-9
    return start, end, truncated


def _band_limited(data, sample_rate_hz, band_hz):
    """Isolate an event's measured band for listening only, not for analysis."""
    if len(data) < 64:
        return None
    nyquist = sample_rate_hz / 2
    low, high = float(band_hz[0]), float(band_hz[1])
    center = max(1.0, math.sqrt(max(low, 1.0) * max(high, 1.0)))
    width = max(high - low, 0.25 * center, 20.0)
    low = max(20.0, low - 0.1 * width)
    high = min(nyquist * 0.98, high + 0.1 * width)
    if not 0 < low < high < nyquist or high - low < 10.0:
        return None
    sos = signal.butter(3, [low, high], btype="bandpass", fs=sample_rate_hz, output="sos")
    return np.asarray(signal.sosfiltfilt(sos, data), dtype=np.float32)


def _write_event_audio(recording, event, path, *, band_limited=False):
    """Write one bounded recording excerpt, optionally band-limited."""
    sample_rate_hz = int(recording.metadata["sample_rate_hz"])
    start, end, truncated = _event_clip_bounds(event, recording.metadata["duration_s"])
    samples = np.memmap(recording.samples_path, dtype="<f4", mode="r")
    first = max(0, int(round(start * sample_rate_hz)))
    last = min(len(samples), int(round(end * sample_rate_hz)))
    data = np.asarray(samples[first:last], dtype=np.float32).copy()
    if len(data) == 0:
        raise ValueError("Event excerpt is empty")
    if band_limited:
        filtered = _band_limited(data, sample_rate_hz, event["band_hz"])
        if filtered is None:
            return None
        data = filtered
    fade = min(len(data), max(1, int(round(0.01 * sample_rate_hz))))
    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    data[:fade] *= ramp
    data[-fade:] *= ramp[::-1]
    peak = float(np.max(np.abs(data)))
    if not math.isfinite(peak):
        raise ValueError("Event excerpt contains a non-finite sample")
    if band_limited and peak > 0:
        data = data * (0.95 / peak)
    elif peak > 1.0:
        data = data / peak
    from soundfile import write
    write(path, data, sample_rate_hz, subtype="PCM_16")
    return {"path": path.name, "start_s": first / sample_rate_hz,
            "end_s": last / sample_rate_hz, "truncated": truncated}


def _event_gap_threshold(event, settings):
    try:
        hop = float(event.get("quality", {}).get("hop_s", settings.hop_s))
    except (TypeError, ValueError):
        hop = settings.hop_s
    if not math.isfinite(hop) or hop <= 0:
        hop = settings.hop_s
    return max(0.5, min(1.5, 2.0 * hop))


@contextmanager
def _bundled_plot_fonts():
    """Look for plot fonts only among those shipped with Matplotlib.

    The plots use Matplotlib's default font. Each new text style is otherwise
    compared with every font on the computer, a second or more per job.
    """
    import matplotlib
    from matplotlib import font_manager

    manager, installed = font_manager.fontManager, font_manager.fontManager.ttflist
    bundled = [font for font in installed if font.fname.startswith(matplotlib.get_data_path())]
    manager.ttflist = bundled or installed
    try:
        yield
    finally:
        manager.ttflist = installed


def _group_plot_name(group_id):
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(group_id)).strip(".-")[:60] or "group"
    digest = hashlib.sha1(str(group_id).encode("utf-8")).hexdigest()[:8]
    return f"group-{slug}-{digest}.png"


def _plot_group_curves(recording, group_id, events, path, settings):
    """Draw every measured ridge in one group on a shared time/frequency axis."""
    from matplotlib import pyplot as plt
    from matplotlib import cm

    curves = []
    for event in events:
        points = np.array([[point["time_s"], point["frequency_hz"]]
                           for point in event.get("ridge", [])], dtype=float)
        if len(points) >= 2:
            curves.append((event, points))
    if not curves:
        raise ValueError("The group has no drawable ridge points")
    starts = [float(points[:, 0].min()) for _, points in curves]
    ends = [float(points[:, 0].max()) for _, points in curves]
    first = max(0.0, min(starts) - 3.0)
    last = min(recording.metadata["duration_s"], max(ends) + 3.0)
    if last - first < 1.0:
        last = min(recording.metadata["duration_s"], first + 1.0)
    frequencies = np.concatenate([points[:, 1] for _, points in curves])
    low, high = float(frequencies.min()), float(frequencies.max())
    pad = max(1.0, (high - low) * 0.05)
    low, high = max(1.0, low - pad), high + pad
    if high - low < 10.0:
        center = (low + high) / 2
        low, high = max(1.0, center - 5.0), center + 5.0

    fig, ax = plt.subplots(figsize=(14, 5), layout="constrained")
    fig.patch.set_facecolor("#0d1517")
    ax.set_facecolor("#0d1517")
    colors = cm.turbo(np.linspace(0.08, 0.92, len(curves)))
    for color, (event, points) in zip(colors, curves):
        gap = _event_gap_threshold(event, settings)
        for segment in np.split(points, np.flatnonzero(np.diff(points[:, 0]) > gap) + 1):
            if len(segment) >= 2:
                ax.plot(segment[:, 0], segment[:, 1], color=color, lw=1.1, alpha=0.88)
    scale = "log" if high / low > 8.0 else "linear"
    if scale == "log":
        ax.set_yscale("log")
    ax.set(xlim=(first, last), ylim=(low, high),
           xlabel="Recording-relative time (s)",
           ylabel="Frequency (Hz, log scale)" if scale == "log" else "Frequency (Hz)")
    ax.set_title(f"{group_id}: {len(curves)} measured ridges\n"
                 "Each colour is one measured ridge; gaps are not connected.",
                 fontsize=10, color="#f3f8f5")
    ax.tick_params(colors="#a6b8bd")
    ax.xaxis.label.set_color("#a6b8bd")
    ax.yaxis.label.set_color("#a6b8bd")
    for spine in ax.spines.values():
        spine.set_color("#334247")
    ax.grid(True, color="#334247", alpha=0.35, linewidth=0.5)
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return {"start_s": first, "end_s": last, "frequency_hz": [low, high],
            "scale": scale, "ridges": int(len(curves)),
            "sample_rate_hz": recording.metadata["sample_rate_hz"]}


def _write_event_media(recording, events, output, settings, *, plot_event_details, event_audio,
                       plot_group_curves=False, group_metadata=None):
    """Write per-event plot, ridge and audio evidence without failing discovery.

    ``group_metadata`` maps a group ID to its advanced proposal. When supplied,
    ``grouping_basis`` and ``physical_source_multiplicity`` are copied for
    inspectability; they do not affect grouping or scoring.
    """
    media = {"schema_version": 1, "version": 7,
             "clip": {"padding_s": _EVENT_AUDIO_PADDING_S, "max_duration_s": _EVENT_AUDIO_MAX_S},
             "scope": "illustrative excerpts from the preserved recording; band-limited audio is not used for detection or scoring",
             "events": {}, "groups": {}}
    for event in events:
        event_id = event["event_id"]
        entry = {}
        errors = []
        points = np.array([[point["time_s"], point["frequency_hz"], point.get("weight", 1.0)]
                           for point in event["ridge"]])
        try:
            np.savetxt(output / f"{event_id}.csv", points, delimiter=",",
                       header="time_s,frequency_hz,weight", comments="")
            entry["ridge_csv"] = f"{event_id}.csv"
        except (OSError, ValueError) as exc:
            errors.append(f"ridge_csv: {type(exc).__name__}: {exc}")
        if plot_event_details:
            try:
                entry["plot"] = _plot_event(recording, [points], event, settings,
                                            output / f"{event_id}.png")
                entry["image"] = f"{event_id}.png"
            except Exception as exc:  # A diagnostic render must not fail analysis.
                errors.append(f"image: {type(exc).__name__}: {exc}")
        if event_audio:
            try:
                raw = _write_event_audio(recording, event, output / f"{event_id}-audio.wav")
                audio = {"raw": raw["path"], "start_s": raw["start_s"],
                         "end_s": raw["end_s"], "truncated": raw["truncated"],
                         "sample_rate_hz": recording.metadata["sample_rate_hz"]}
                band = _write_event_audio(recording, event, output / f"{event_id}-band.wav",
                                          band_limited=True)
                if band:
                    audio["band_limited"] = band["path"]
                entry["audio"] = audio
            except Exception as exc:
                errors.append(f"audio: {type(exc).__name__}: {exc}")
        if errors:
            entry["errors"] = errors
        media["events"][event_id] = entry
    groups = {}
    for event in events:
        group_id = event.get("harmonic_group_id", event["event_id"])
        groups.setdefault(group_id, []).append(event)
    for group_id, group in groups.items():
        entry = {"ridges": len(group),
                 "quality": _group_quality_evidence(group, settings)}
        entry.update(_group_proposal_metadata(group_metadata, group_id))
        if plot_event_details or plot_group_curves:
            try:
                path = output / _group_plot_name(group_id)
                entry["plot"] = _plot_group_curves(recording, group_id, group, path, settings)
                entry["image"] = path.name
            except Exception as exc:  # A diagnostic render must not fail analysis.
                entry["errors"] = [f"group_image: {type(exc).__name__}: {exc}"]
        media["groups"][group_id] = entry
    try:
        (output / "event-media.json").write_text(
            json.dumps(media, indent=2, allow_nan=False) + "\n")
    except OSError as exc:
        logging.getLogger(__name__).warning("Could not write event-media index: %s", exc)
    return media


def _plot_groups(groups, path, duration, max_gap_s=2.0):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    fig, ax = plt.subplots(figsize=(12, 5), layout="constrained")
    for index, group in enumerate(groups):
        for harmonic, points in enumerate(group):
            segments = np.split(points, np.flatnonzero(np.diff(points[:, 0]) > max_gap_s) + 1)
            for segment_index, segment in enumerate(segments):
                ax.plot(segment[:, 0], segment[:, 1], color=f"C{index % 10}", lw=0.8, alpha=0.8,
                        label=f"Event {index + 1}" if harmonic == 0 and segment_index == 0 else None)
    ax.set(xlim=(0, duration), xlabel="Recording-relative time (s)", ylabel="Measured frequency (Hz)",
           title="Automatic whole-recording moving-tone proposals (harmonics grouped)")
    if groups:
        ax.legend(loc="upper right", fontsize="small", ncols=2)
    fig.savefig(path, dpi=130)
    plt.close(fig)


_EVENT_PLOT_MAX_S = 80.0
_EVENT_PLOT_MAX_COLUMNS = 400


def _ridge_display_fit(points):
    """Return a smooth display-only approximation through measured ridge points."""
    if len(points) < 6:
        return None
    times = np.asarray(points[:, 0], dtype=float)
    frequencies = np.asarray(points[:, 1], dtype=float)
    if not np.isfinite(times).all() or not np.isfinite(frequencies).all() or np.ptp(times) <= 0:
        return None
    center = float(times.mean())
    scale = max(float(np.ptp(times)) / 2.0, 1e-9)
    normalized = (times - center) / scale
    degree = min(3, len(times) - 1)
    coefficients = np.polyfit(normalized, frequencies, degree)
    grid = np.linspace(float(times.min()), float(times.max()), 240)
    approximation = np.polyval(coefficients, (grid - center) / scale)
    return grid, approximation, degree


def _event_plot_geometry(recording, event, settings):
    """Bound display work in sample units without changing detector settings."""
    # Long merged ridges remain complete in JSON/CSV; the image is bounded.
    span = max(0.0, event["end_s"] - event["start_s"])
    margin = max(3.0, min(10.0, span * 0.25))
    first = max(0.0, event["start_s"] - margin)
    last = min(recording.metadata["duration_s"], event["end_s"] + margin)
    if last - first > _EVENT_PLOT_MAX_S:
        center = (first + last) / 2
        first = max(0.0, center - _EVENT_PLOT_MAX_S / 2)
        last = min(recording.metadata["duration_s"], first + _EVENT_PLOT_MAX_S)
    if last - first < 1.0:
        last = min(recording.metadata["duration_s"], first + 1.0)
    quality = event.get("quality", {})
    window_s = settings.window_s
    try:
        candidate_window = float(quality.get("window_s", window_s))
        candidate_hop = float(quality.get("hop_s", settings.hop_s))
        if 0 < candidate_window < settings.chunk_s and 0 < candidate_hop <= candidate_window:
            window_s = candidate_window
    except (TypeError, ValueError):
        pass
    # Oversample the plot to at most 400 time columns. This adds no detector
    # information, but it makes the measured window/hop visible and keeps a
    # short crop from collapsing into a handful of wide blocks.
    sr = recording.metadata["sample_rate_hz"]
    samples = round(last * sr) - round(first * sr)
    window_samples = round(window_s * sr)
    hop_samples = max(math.ceil(0.05 * sr), math.ceil((samples - window_samples)
                       / (_EVENT_PLOT_MAX_COLUMNS - 1)))
    if hop_samples > window_samples:
        raise ValueError("The display window is too short for a bounded event crop")
    return {"start_s": first, "end_s": last, "window_s": window_s,
            "hop_s": hop_samples / sr, "gap_s": _event_gap_threshold(event, settings),
            "sample_rate_hz": sr,
            "truncated": first > event["start_s"] or last < event["end_s"]}


def _plot_event(recording, group, event, settings, path):
    # The service also draws this from request threads, where pyplot's global
    # state and its default window backend are unsafe.
    from matplotlib.figure import Figure
    geometry = _event_plot_geometry(recording, event, settings)
    first, last = geometry["start_s"], geometry["end_s"]
    window_s, display_hop = geometry["window_s"], geometry["hop_s"]
    plot_gap_s = geometry["gap_s"]
    low = min(points[:, 1].min() for points in group)
    high = max(points[:, 1].max() for points in group)
    # Some curves lie below the search band. Limits from that band would leave their image blank.
    floor = settings.min_frequency_hz if low >= settings.min_frequency_hz else low * 0.9
    plot_settings = replace(settings, min_frequency_hz=floor, max_frequency_hz=8000., window_s=window_s, hop_s=display_hop)
    sr = geometry["sample_rate_hz"]
    data = np.memmap(recording.samples_path, dtype="<f4", mode="r")
    spec = _spectrum(np.array(data[round(first * sr):round(last * sr)]), sr, first, plot_settings)
    if spec is None:
        raise ValueError("The event crop is shorter than one display window")
    limits = (max(plot_settings.min_frequency_hz, low * 0.9), high * 1.1)
    # Only visible cells can affect the image. Keep an extra frequency bin on
    # each side so pcolormesh reconstructs the same boundary-cell coordinates.
    # Whitening still uses the full spectrum and all measured ridges are kept.
    lower = max(0, np.searchsorted(spec.frequency, limits[0]) - 1)
    upper = min(len(spec.frequency), np.searchsorted(spec.frequency, limits[1], side="right") + 1)
    visible = slice(lower, upper)
    fig = Figure(figsize=(14, 5), layout="constrained")
    ax = fig.subplots()
    ax.pcolormesh(spec.time, spec.frequency[visible], spec.contrast[visible], shading="auto", cmap="magma", vmin=0, vmax=6,
                  rasterized=True)
    measured_label_used = False
    for points in group:
        for segment in np.split(points, np.flatnonzero(np.diff(points[:, 0]) > plot_gap_s) + 1):
            ax.plot(segment[:, 0], segment[:, 1], color="cyan", lw=1.0,
                    label=None if measured_label_used else "measured")
            measured_label_used = True
    fit_points = np.array([[point["time_s"], point["frequency_hz"]] for point in event["ridge"]])
    fit = _ridge_display_fit(fit_points)
    if fit is not None:
        fit_time, fit_frequency, _ = fit
        ax.plot(fit_time, fit_frequency, color="#f1dfaf", linestyle="--", lw=1.25,
                label="approximate display fit (not measured)")
        ax.legend(loc="best", fontsize=7, framealpha=0.25)
    ax.set(xlim=(first, last), ylim=limits,
           xlabel="Recording-relative time (s)", ylabel="Frequency (Hz)",
           title=f"{event['event_id']}: measured ridges; acoustic proposal, identity unconfirmed")
    fig.savefig(path, dpi=170, format="png")
    return {**geometry, "columns": int(len(spec.time)),
            "fit": ({"method": "polynomial", "degree": fit[2], "display_only": True}
                    if fit is not None else None)}
