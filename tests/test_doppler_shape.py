"""Focused checks for the evidence-based Doppler shape gate.

The numeric arrays here are software fixtures for the validator itself, not
synthetic audio or accuracy data. The real-data checks read the saved jobs under
``/tmp/opencode/dg-challenge-test/jobs`` and are skipped when those jobs are not
present.
"""
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
import pytest

from dopplergeist.doppler_shape import classify_event, classify_group, classify_ridge
from dopplergeist.matching import PreparedEvents, UnreconciledHarmonicGroup, prepare_events

JOB_ROOT = Path("/tmp/opencode/dg-challenge-test/jobs")
DISCOVERY_JOB = JOB_ROOT / "740fe5b99ddd46e580968f77661ea329" / "discovery" / "discovery.json"
REVIEW_JOB = JOB_ROOT / "3990427f3da74592b417c3ab08168f0b" / "reviewed-events"


def ridge_event(event_id, start_s, frequencies, group=None, step_s=0.5, weight=1.0):
    times = start_s + step_s * np.arange(len(frequencies))
    return {
        "event_id": event_id,
        "harmonic_group_id": group or f"group-{event_id}",
        "start_s": float(times[0]), "end_s": float(times[-1]),
        "band_hz": [float(np.min(frequencies)) - 1.0, float(np.max(frequencies)) + 1.0],
        "ridge": [{"time_s": float(t), "frequency_hz": float(f), "weight": float(weight)}
                  for t, f in zip(times, frequencies)],
        "quality": {"frequency_resolution_hz": 0.5},
    }


def decreasing(start_hz=120.0, slope_hz_s=-2.0, points=80):
    times = 0.5 * np.arange(points)
    return start_hz + slope_hz_s * times


def u_turn(start_hz=80.0, depth_hz=0.5, half_width_s=15.0, points=61):
    times = 0.5 * np.arange(points)
    return start_hz + depth_hz * np.abs(times - half_width_s)


def inverted_u(start_hz=80.0, height_hz=0.5, half_width_s=15.0, points=61):
    times = 0.5 * np.arange(points)
    return start_hz - height_hz * np.abs(times - half_width_s)


def small_u(start_hz=80.0, points=10, half_width_s=2.25):
    times = 0.5 * np.arange(points)
    return start_hz + 2.0 * np.abs(times - half_width_s)


def test_monotonic_decreasing_is_valid():
    result = classify_ridge(np.arange(60) * 0.5, decreasing(points=60))
    assert result["valid"] is True
    assert result["reason"] == "monotonic_decreasing"
    assert result["direction_reversals"] == 0
    assert result["excursion_hz"] == 0.0
    assert result["band_hz"] > 50.0
    assert result["monotonic_fraction"] == 1.0


def test_monotonic_increasing_is_not_a_straight_pass():
    result = classify_ridge(np.arange(60) * 0.5, 60.0 + 1.0 * np.arange(60) * 0.5)
    assert result["valid"] is False
    assert result["reason"] == "increasing_not_straight_pass"


def test_short_fragment_is_unjudged_not_rejected():
    times = np.arange(4) * 0.5
    result = classify_ridge(times, 70.0 + 2.0 * np.abs(times - 0.75))
    assert result["valid"] is True
    assert result["reason"] == "too_few_points"
    assert result["points"] == 4


def test_noise_plateau_is_not_a_false_turn():
    rng = np.random.default_rng(11)
    times = np.arange(120) * 0.5
    frequencies = 72.0 + rng.normal(0.0, 0.35, len(times))
    result = classify_ridge(times, frequencies)
    assert result["valid"] is True
    assert result["reason"] in {"flat_or_noise", "increasing_weak"}
    assert result["excursion_hz"] < result["min_excursion_hz"]


def test_sustained_u_turn_is_rejected():
    result = classify_ridge(np.arange(61) * 0.5, u_turn())
    assert result["valid"] is False
    assert result["reason"] in {"u_turn", "turn_shape"}
    assert result["direction_reversals"] >= 1
    assert result["excursion_hz"] >= result["min_excursion_hz"]


def test_sustained_inverted_u_turn_is_rejected():
    result = classify_ridge(np.arange(61) * 0.5, inverted_u())
    assert result["valid"] is False
    assert result["reason"] in {"u_turn", "turn_shape"}
    assert result["direction_reversals"] >= 1


def test_isolated_spike_is_not_a_turn():
    frequencies = decreasing(points=80)
    frequencies[40] += 40.0
    result = classify_ridge(np.arange(80) * 0.5, frequencies)
    assert result["valid"] is True
    assert result["direction_reversals"] == 0


def test_group_with_one_u_ridge_is_not_one_doppler_curve():
    good = ridge_event("good", 0.0, decreasing())
    bad = ridge_event("u", 0.0, u_turn(points=80), group="group-good")
    group = classify_group([good, bad])
    assert group["valid"] is False
    assert group["invalid_sample_fraction"] == pytest.approx(0.5)
    assert "u" in group["invalid_ridges"]


def test_minority_turn_fragment_does_not_reject_a_supported_group():
    good = [ridge_event(f"good-{index}", 0.0, decreasing()) for index in range(9)]
    fragment = ridge_event("turn-fragment", 0.0, small_u(),
                           group=good[0]["harmonic_group_id"])
    group = classify_group(good + [fragment])
    assert group["valid"] is True
    assert group["reason"] == "mixed_but_monotonic"
    assert group["invalid_ridges"] == ["turn-fragment"]
    assert group["invalid_sample_fraction"] < 0.25


def test_discovery_event_quality_reports_numeric_shape_gate():
    from dopplergeist.discovery import DiscoverySettings, _event_quality_evidence

    settings = DiscoverySettings()
    good = _event_quality_evidence(ridge_event("good", 0.0, decreasing()), settings)
    bad = _event_quality_evidence(ridge_event("u", 0.0, u_turn()), settings)
    for quality in (good, bad):
        for name in ("doppler_shape_valid", "doppler_shape_code", "doppler_reversals",
                     "doppler_excursion_hz", "doppler_monotonic_fraction"):
            assert isinstance(quality[name], float)
    assert good["doppler_shape_valid"] == 1.0
    assert good["doppler_shape_code"] == 0.0
    assert bad["doppler_shape_valid"] == 0.0
    assert bad["doppler_shape_code"] in {1.0, 2.0}
    assert bad["doppler_reversals"] >= 1.0
    assert bad["doppler_excursion_hz"] > 0.0


def test_prepare_events_excludes_u_group_and_keeps_decreasing_group():
    good = ridge_event("good", 0.0, decreasing(), group="anc-good")
    bad = ridge_event("bad", 1.0, u_turn(), group="anc-bad")
    prepared, measurements = prepare_events([good, bad], filter_shapes=True)
    assert isinstance(prepared, PreparedEvents)
    assert [event["event_ids"] for event in prepared] == [["good"]]
    assert len(measurements) == 1
    assert len(prepared.shape_exclusions) == 1
    exclusion = prepared.shape_exclusions[0]
    assert exclusion["group_id"] == "anc-bad"
    assert exclusion["kind"] == "group"
    assert exclusion["invalid_ridges"] == ["bad"]
    assert prepared.all_event_groups_considered is False
    assert prepared.shape_limitations() == ["anc-bad (group): turn_shape"]


def test_prepare_events_reports_all_turn_input_as_incomplete():
    bad = ridge_event("bad", 0.0, u_turn())
    with pytest.raises(UnreconciledHarmonicGroup, match="Doppler shape gate rejected every"):
        prepare_events([bad], filter_shapes=True)


def test_prepare_events_drops_one_turn_ridge_inside_usable_group():
    good = [ridge_event(f"good-{index}", 0.0, decreasing(), group="anc-mixed")
            for index in range(9)]
    fragment = ridge_event("turn-fragment", 0.0, small_u(), group="anc-mixed")
    prepared, _ = prepare_events(good + [fragment], filter_shapes=True)
    assert len(prepared) == 1
    assert "turn-fragment" not in prepared[0]["event_ids"]
    assert prepared.shape_exclusions[0]["kind"] == "ridge"
    assert prepared.shape_exclusions[0]["invalid_ridges"] == ["turn-fragment"]


@pytest.mark.skipif(not DISCOVERY_JOB.exists(), reason="saved challenge job is not present")
def test_real_challenge_job_shape_gate_identifies_u_turns():
    data = json.loads(DISCOVERY_JOB.read_text())
    groups = defaultdict(list)
    for event in data["events"]:
        groups[event["harmonic_group_id"]].append(event)
    assert len(groups) == 19
    verdicts = {group_id: classify_group(members) for group_id, members in groups.items()}

    expected_invalid = {
        "anchored-67e94a7c339fa530",   # flat jitter around 180 Hz, 59% invalid samples
        "anchored-6f61bbf76e63e717",   # descending pass with a sustained end U-turn, 37%
        "anchored-e964ea793182c010",   # rise then fall around 70 Hz, 56%
        "anchored-7c69d7665d1d63b0",   # the clearest U: 73 -> 64.5 -> 73 Hz, 73%
        "anchored-af9bf6b1ba7527da",   # rise then fall around 80 Hz, 96%
        "anchored-41265f9efb219514",   # rise then fall around 250 Hz, 29%
    }
    assert {group_id for group_id, verdict in verdicts.items() if not verdict["valid"]} == expected_invalid
    for group_id, verdict in verdicts.items():
        if group_id in expected_invalid:
            assert verdict["invalid_sample_fraction"] >= 0.25
            assert verdict["direction_reversals"] >= 1
    # The reviewed-good groups and the strong monotonic sweep must stay usable.
    for group_id in ("anchored-c08268ead12a7b7c", "anchored-53b0f53941a3bc65",
                     "anchored-0b40e163c55455a0"):
        assert verdicts[group_id]["valid"] is True, (group_id, verdicts[group_id])

    # Before the gate these U groups were prepared as valid events. After it a
    # single-group preparation is rejected as an incomplete-shape proposal.
    for group_id in ("anchored-7c69d7665d1d63b0", "anchored-e964ea793182c010"):
        with pytest.raises(UnreconciledHarmonicGroup, match="Doppler shape gate rejected every"):
            prepare_events(groups[group_id], filter_shapes=True)


@pytest.mark.skipif(not DISCOVERY_JOB.exists(), reason="saved challenge job is not present")
def test_real_challenge_job_prepare_before_after_counts():
    data = json.loads(DISCOVERY_JOB.read_text())
    groups = defaultdict(list)
    for event in data["events"]:
        groups[event["harmonic_group_id"]].append(event)

    def preparation_outcome(members):
        try:
            prepared, _ = prepare_events(members, filter_shapes=True)
        except UnreconciledHarmonicGroup as error:
            return "shape-rejected" if "Doppler shape gate" in str(error) else "unreconciled"
        except ValueError:
            return "invalid"
        return "prepared" if prepared else "empty"

    outcomes = {group_id: preparation_outcome(members) for group_id, members in groups.items()}
    # Measured on the saved job. Before the gate, the six groups that could be
    # prepared were {0b40, a5d5, e964, 7c69, 6f95, 3fb3}; 7c69 and e964 were the
    # real U/turn groups accepted as valid events. After the gate they are
    # shape-rejected, and dropping their turn fragments also lets the monotonic
    # 09ddd and 0ef808 groups reconcile.
    shape_rejected = {group_id for group_id, value in outcomes.items() if value == "shape-rejected"}
    assert shape_rejected == {
        "anchored-67e94a7c339fa530", "anchored-6f61bbf76e63e717",
        "anchored-e964ea793182c010", "anchored-7c69d7665d1d63b0",
        "anchored-af9bf6b1ba7527da", "anchored-41265f9efb219514"}
    prepared = {group_id for group_id, value in outcomes.items() if value == "prepared"}
    assert prepared == {
        "anchored-0b40e163c55455a0", "anchored-a5d59dd763ba3985",
        "anchored-09ddd037219e0d59", "anchored-6f95b5bff4480349",
        "anchored-0ef808956f9d8e21", "anchored-3fb3eb217aa1f30e"}


@pytest.mark.skipif(not REVIEW_JOB.exists(), reason="saved reviewed-events job is not present")
def test_real_reviewed_good_groups_are_not_falsely_rejected():
    events = []
    for name, group_id in (("group-1", "anchored-53b0f53941a3bc65"),
                           ("group-2", "anchored-c08268ead12a7b7c")):
        path = REVIEW_JOB / f"{name}.npz"
        if not path.exists():
            pytest.skip(f"{path} is not present")
        data = np.load(path)
        times, frequencies = data["time"], data["ridge"]
        events.append({
            "event_id": name, "harmonic_group_id": group_id,
            "start_s": float(times[0]), "end_s": float(times[-1]),
            "band_hz": [float(frequencies.min()) - 1.0, float(frequencies.max()) + 1.0],
            "ridge": [{"time_s": float(t), "frequency_hz": float(f), "weight": float(w)}
                      for t, f, w in zip(times, frequencies, data["weight"])],
            "quality": {"frequency_resolution_hz": 0.5},
        })
    for event in events:
        verdict = classify_event(event)
        assert verdict["valid"] is True, (event["event_id"], verdict)
        assert verdict["direction_reversals"] == 0
    prepared, measurements = prepare_events(events, filter_shapes=True)
    assert len(prepared) == 2
    assert len(measurements) == 2
    assert prepared.shape_exclusions == ()
