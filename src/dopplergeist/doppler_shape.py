"""Evidence-based Doppler shape validation for measured ridges.

A constant-frequency source on a straight, constant-speed pass has a received
frequency that is monotonically non-increasing over the observed interval: the
source is first approaching (positive radial velocity, high received frequency)
and then receding (negative radial velocity, low received frequency).  A
sustained U-turn, an inverted-U turn, or a monotonically increasing line cannot
be a valid single straight-pass Doppler curve, even when a detector can track
its samples.

This module rejects only *sustained* turns with a measurable excursion.  Tiny
plateau jitter, isolated spikes and genuinely short fragments stay usable.  It
is a software gate over measured evidence, not a calibrated probability and not
a substitute for a physical fit.
"""
import math

import numpy as np
from scipy.ndimage import median_filter

#: Discovery stores 1 / ``DiscoverySettings.window_s`` as the frequency
#: resolution (0.5 Hz for the production 2 s window).
DEFAULT_RESOLUTION_HZ = 0.5
#: Fewer observed samples than this cannot support a turn judgement.
DEFAULT_MIN_POINTS = 5
#: Median-filter width in samples; removes one- and two-sample spikes.
_SMOOTH_SAMPLES = 5
#: A counter-movement must span at least this many observed samples (1.5 s at
#: the production 0.5 s hop) before it counts as a sustained reversal.
_DEFAULT_PERSIST_STEPS = 3
#: A decreasing pass may retrace this fraction of its own net motion before the
#: dominant motion is no longer a single sweep.
_DEFAULT_MAX_MONOTONIC_FRACTION = 0.85
#: Minimum excursion in units of the frequency resolution (three resolution
#: cells keep single-bin noise from registering as a turn).
_RESOLUTION_MULTIPLE = 3.0
#: Minimum excursion relative to the ridge's median frequency.  Low-frequency
#: ridges have a small absolute band, so an absolute-only threshold would miss
#: their real turns.
_RELATIVE_EXCURSION = 0.03
#: Absolute floor for the minimum excursion in hertz.
_ABSOLUTE_EXCURSION_HZ = 1.0
#: A group is not one Doppler curve when at least this fraction of its measured
#: samples lie on strongly invalid ridges.  The two reviewed real groups that
#: must stay usable carry 11% (one misfit fragment); the rejected U groups carry
#: 29-96%.
_GROUP_INVALID_FRACTION = 0.25


def _as_float_array(values, name):
    array = np.asarray(values, dtype=float)
    if array.ndim != 1:
        raise ValueError(f"{name} must be one-dimensional")
    return array


def _weighted_median(values, weights):
    """Return the weighted median, or the plain median for invalid weights."""
    if weights is None:
        return float(np.median(values))
    weights = np.asarray(weights, dtype=float)
    if weights.shape != values.shape or not np.all(np.isfinite(weights)) or np.any(weights < 0):
        return float(np.median(values))
    total = float(weights.sum())
    if total <= 0:
        return float(np.median(values))
    order = np.argsort(values, kind="stable")
    ordered = values[order]
    cumulative = np.cumsum(weights[order])
    index = int(np.searchsorted(cumulative, 0.5 * total, side="left"))
    return float(ordered[min(index, len(ordered) - 1)])


def _zigzag_legs(smoothed, threshold, steps):
    """Return alternating leg amplitudes confirmed by ``threshold``.

    Only a retracement of at least ``threshold`` confirms a turn, and only legs
    covering at least ``steps`` observed samples are retained.  This is the
    "reversal persistence" rule: jitter below the threshold or lasting one or
    two samples never creates a leg.
    """
    if len(smoothed) < 2:
        return []
    pivots = [0]
    direction = 0
    extreme = float(smoothed[0])
    extreme_index = 0
    for index in range(1, len(smoothed)):
        value = float(smoothed[index])
        if direction == 0:
            if value > extreme:
                extreme, extreme_index = value, index
                if value - float(smoothed[0]) >= threshold:
                    direction = 1
            elif value < extreme:
                extreme, extreme_index = value, index
                if float(smoothed[0]) - value >= threshold:
                    direction = -1
        elif direction > 0:
            if value >= extreme:
                extreme, extreme_index = value, index
            elif extreme - value >= threshold:
                pivots.append(extreme_index)
                direction = -1
                extreme, extreme_index = value, index
        else:
            if value <= extreme:
                extreme, extreme_index = value, index
            elif value - extreme >= threshold:
                pivots.append(extreme_index)
                direction = 1
                extreme, extreme_index = value, index
    pivots.append(len(smoothed) - 1)
    ordered = []
    for pivot in pivots:
        if not ordered or pivot > ordered[-1]:
            ordered.append(pivot)
    legs = []
    for first, second in zip(ordered, ordered[1:]):
        if second - first + 1 < steps:
            continue
        legs.append(float(smoothed[second] - smoothed[first]))
    return legs


def _unjudged(reason, points):
    return {"valid": True, "reason": reason, "direction_reversals": 0,
            "excursion_hz": 0.0, "band_hz": 0.0, "monotonic_fraction": 1.0,
            "points": int(points), "median_frequency_hz": 0.0,
            "min_excursion_hz": 0.0}


def classify_ridge(times, frequencies, weights=None, *, min_points=DEFAULT_MIN_POINTS,
                   resolution_hz=None, max_monotonic_fraction=_DEFAULT_MAX_MONOTONIC_FRACTION,
                   min_persist_steps=_DEFAULT_PERSIST_STEPS):
    """Classify one measured ridge as a usable straight-pass shape or a turn.

    ``times`` and ``frequencies`` are equal-length one-dimensional sequences in
    seconds and hertz.  ``weights`` are optional per-sample detector weights and
    only affect the median-frequency estimate.  The returned dictionary has
    exactly these stable, JSON-safe fields:

    - ``valid``: ``False`` only for sustained U/turn shapes or a clearly
      increasing line; short and flat fragments remain ``True``.
    - ``reason``: one of ``too_few_points``, ``flat_or_noise``,
      ``monotonic_decreasing``, ``increasing_weak``, ``increasing_not_straight_pass``,
      ``u_turn`` (a U with a decreasing net trend) or ``turn_shape`` (a turn
      whose net trend is not clearly decreasing).
    - ``direction_reversals``: alternating sustained legs minus one.
    - ``excursion_hz``: the smaller of the largest sustained upward and
      downward legs, in hertz.  This is the retracement against the dominant
      motion, not the total band.
    - ``band_hz``: smoothed maximum minus minimum frequency.
    - ``monotonic_fraction``: ``|net| / (|net| + 2 * excursion)`` in [0, 1].
      ``1.0`` is a single sweep; symmetric turns approach ``0``.
    - ``points``: number of finite observations judged.
    - ``median_frequency_hz``: weighted median measured frequency.
    - ``min_excursion_hz``: the excursion threshold used for this ridge.

    The model is decreasing, so a clearly increasing ridge is invalid.  A weak
    increasing tendency below the excursion threshold is left usable because a
    short fragment cannot establish a turn.
    """
    if min_points < 2 or min_persist_steps < 1:
        raise ValueError("min_points must be at least two and min_persist_steps at least one")
    times = _as_float_array(times, "times")
    frequencies = _as_float_array(frequencies, "frequencies")
    if times.shape != frequencies.shape:
        raise ValueError("times and frequencies must have the same shape")
    order = np.argsort(times, kind="stable")
    if weights is not None:
        weights = _as_float_array(weights, "weights")
        if weights.shape != times.shape:
            weights = None
        else:
            weights = weights[order]
    times, frequencies = times[order], frequencies[order]
    keep = np.isfinite(times) & np.isfinite(frequencies)
    times, frequencies = times[keep], frequencies[keep]
    if weights is not None:
        weights = weights[keep]
    points = len(frequencies)
    if points < max(2, int(min_points)):
        return _unjudged("too_few_points", points)

    median_hz = _weighted_median(frequencies, weights)
    if resolution_hz is None:
        resolution_hz = DEFAULT_RESOLUTION_HZ
    resolution_hz = float(resolution_hz)
    if not math.isfinite(resolution_hz) or resolution_hz <= 0:
        resolution_hz = DEFAULT_RESOLUTION_HZ
    plateau_hz = max(0.5 * resolution_hz, 0.001 * median_hz, 0.25)
    min_excursion_hz = max(_RESOLUTION_MULTIPLE * resolution_hz,
                           _RELATIVE_EXCURSION * median_hz, _ABSOLUTE_EXCURSION_HZ)

    smoothed = median_filter(frequencies, size=min(_SMOOTH_SAMPLES, points), mode="nearest")
    band_hz = float(smoothed.max() - smoothed.min())
    net_hz = float(smoothed[-1] - smoothed[0])
    threshold_hz = max(min_excursion_hz, min_persist_steps * plateau_hz)
    legs = _zigzag_legs(smoothed, threshold_hz, int(min_persist_steps))
    upward = [leg for leg in legs if leg > 0]
    downward = [-leg for leg in legs if leg < 0]
    excursion_hz = min(max(upward, default=0.0), max(downward, default=0.0))
    denominator = abs(net_hz) + 2.0 * excursion_hz
    monotonic_fraction = abs(net_hz) / denominator if denominator > 0 else 1.0
    result = {"valid": True, "reason": "flat_or_noise",
              "direction_reversals": max(0, len(legs) - 1),
              "excursion_hz": float(excursion_hz), "band_hz": band_hz,
              "monotonic_fraction": float(monotonic_fraction), "points": int(points),
              "median_frequency_hz": float(median_hz),
              "min_excursion_hz": float(min_excursion_hz)}

    if band_hz < min_excursion_hz and excursion_hz < min_excursion_hz:
        return result
    if net_hz >= min_excursion_hz and monotonic_fraction >= 0.9:
        result["valid"] = False
        result["reason"] = "increasing_not_straight_pass"
        return result
    if excursion_hz >= min_excursion_hz and monotonic_fraction <= max_monotonic_fraction:
        result["valid"] = False
        result["reason"] = "u_turn" if net_hz < 0 else "turn_shape"
        return result
    if net_hz < 0:
        result["reason"] = "monotonic_decreasing"
    elif band_hz < min_excursion_hz:
        result["reason"] = "flat_or_noise"
    else:
        result["reason"] = "increasing_weak"
    return result


def _ridge_arrays(event):
    ridge = event.get("ridge") or []
    times = [point.get("time_s") for point in ridge]
    frequencies = [point.get("frequency_hz") for point in ridge]
    weights = [point.get("weight", 1.0) for point in ridge]
    return times, frequencies, weights


def classify_event(event, **kwargs):
    """Classify one validated event dictionary from its measured ``ridge``.

    The discovered event contract supplies ``ridge`` points and a ``quality``
    record.  A finite positive ``quality.frequency_resolution_hz`` becomes the
    excursion scale; otherwise the production 0.5 Hz default applies.  The
    event id and harmonic group id are copied into the result when present.
    Malformed ridges are left unjudged (``valid`` ``True``) instead of being
    silently discarded; the event contract reports the malformed structure.
    """
    try:
        times, frequencies, weights = _ridge_arrays(event)
        if not times:
            result = _unjudged("too_few_points", 0)
        else:
            quality = event.get("quality") or {}
            resolution = quality.get("frequency_resolution_hz")
            if resolution is not None:
                try:
                    resolution = float(resolution)
                except (TypeError, ValueError):
                    resolution = None
                if resolution is not None and (not math.isfinite(resolution) or resolution <= 0):
                    resolution = None
            result = classify_ridge(times, frequencies, weights, resolution_hz=resolution, **kwargs)
    except (TypeError, ValueError):
        result = _unjudged("unjudged_malformed", 0)
    if "event_id" in event:
        result["event_id"] = event["event_id"]
    group_id = event.get("harmonic_group_id")
    if group_id is not None:
        result["group_id"] = group_id
    return result


def classify_group(events, **kwargs):
    """Classify a harmonic-proposal group as one usable Doppler curve or not.

    Each member ridge is classified with :func:`classify_event`.  A group is
    invalid when at least :data:`_GROUP_INVALID_FRACTION` (25%) of its measured
    samples belong to strongly invalid ridges.  This keeps a monotonic group
    usable when one misfit fragment is a turn, while rejecting groups whose
    principal trajectory is itself a U/turn (the real U groups carry 29-96%
    invalid samples, the two reviewed-good groups 11%).  A single-ridge group is
    exactly that ridge's judgement.

    The result carries ``valid``, ``reason``, ``ridge_count``,
    ``invalid_ridges`` (event ids), ``invalid_sample_fraction``,
    ``direction_reversals``, ``excursion_hz`` and ``band_hz``.  ``reason`` is
    the representative invalid reason for a rejected group, otherwise
    ``monotonic_decreasing``, ``mixed_but_monotonic`` or ``too_few_points``.
    """
    events = list(events)
    if not events:
        return {"valid": True, "reason": "empty", "ridge_count": 0, "invalid_ridges": [],
                "invalid_sample_fraction": 0.0, "direction_reversals": 0,
                "excursion_hz": 0.0, "band_hz": 0.0}
    classified = [(event, classify_event(event, **kwargs)) for event in events]
    total_samples = 0
    invalid_samples = 0
    invalid = []
    for event, result in classified:
        samples = int(result["points"]) or len(event.get("ridge") or [])
        total_samples += samples
        if not result["valid"]:
            invalid_samples += samples
            invalid.append((event, result))
    fraction = invalid_samples / total_samples if total_samples else 0.0
    if len(classified) == 1:
        event, result = classified[0]
        return {"valid": result["valid"], "reason": result["reason"], "ridge_count": 1,
                "invalid_ridges": [] if result["valid"] else [event.get("event_id")],
                "invalid_sample_fraction": 0.0 if result["valid"] else 1.0,
                "direction_reversals": result["direction_reversals"],
                "excursion_hz": result["excursion_hz"], "band_hz": result["band_hz"]}
    valid = fraction < _GROUP_INVALID_FRACTION
    if not valid:
        ordering = {"u_turn": 0, "turn_shape": 1, "increasing_not_straight_pass": 2}
        representative = min(invalid, key=lambda item: ordering.get(item[1]["reason"], 9))[1]
        reason = representative["reason"]
    elif invalid:
        reason = "mixed_but_monotonic"
    else:
        reason = "monotonic_decreasing"
    reversals = max((result["direction_reversals"] for _, result in classified), default=0)
    excursion = max((result["excursion_hz"] for _, result in classified), default=0.0)
    band = max((result["band_hz"] for _, result in classified), default=0.0)
    return {"valid": valid, "reason": reason, "ridge_count": len(events),
            "invalid_ridges": sorted(str(event.get("event_id")) for event, _ in invalid),
            "invalid_sample_fraction": float(fraction),
            "direction_reversals": reversals, "excursion_hz": excursion, "band_hz": band}
