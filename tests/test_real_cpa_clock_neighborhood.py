"""Clock-neighborhood regression using complete observed ADS-B segments.

The receiver points are existing search-grid hypotheses, not microphone truth.
Only query windows change; aircraft positions/times are never generated or cut.
"""
from contextlib import nullcontext
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from dopplergeist.geometry import AcousticSupportError, Track, ecef
from dopplergeist.search import _PreparedCPATrack, _ordered_cpa_rows


CASES = json.loads((Path(__file__).parent / "data/real-cpa-clock-tracks.json").read_text())["cases"]


def prepare(case):
    d, point = case["track"], case["point"]
    track = Track(d["id"], *(np.asarray(d[k]) for k in ("time", "lat", "lon", "altitude")),
                  d["typecode"], None if d["velocity"] is None else np.asarray(d["velocity"]))
    track.altitude_basis = d["altitude_basis"]
    observer = np.asarray([ecef(point["lat"], point["lon"], point["elev_m"])])
    prepared = _PreparedCPATrack(track, case["c"], 2.,
                                 motion_observers=observer, max_distance=case["radius_m"])
    assert bool(prepared.motion_support) == case.get("interval_supported", False)
    return prepared, observer


def rows(prepared, observers, radius, bounds=None):
    return _ordered_cpa_rows(prepared.raw_rows(observers, np.array([0]), radius,
                                              receive_time_bounds=bounds), 2.)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["track"]["id"])
@pytest.mark.parametrize("python_edges", [False, True])
def test_real_clock_edges_keep_every_eligible_cpa_and_restore_full_cache(case, python_edges):
    # Both implementations must preserve their own full-path arithmetic/order.
    with patch("dopplergeist.search.try_cpa_edges", return_value=None) if python_edges else nullcontext():
        prepared, observer = prepare(case)
        full = rows(prepared, observer, case["radius_m"])
        assert full
        original_time, original_position = prepared.time.copy(), prepared.position.copy()
        original_step = prepared.max_step
        for cpa in full:
            arrival = cpa[3]
            for bounds in [(arrival, arrival),
                           (np.nextafter(arrival, -np.inf), np.nextafter(arrival, np.inf)),
                           (arrival - .1, arrival + .1)]:
                clipped = rows(prepared, observer, case["radius_m"], bounds)
                assert [r for r in full if bounds[0] <= r[3] <= bounds[1]] == [
                    r for r in clipped if bounds[0] <= r[3] <= bounds[1]]
                assert np.array_equal(prepared.time, original_time)
                assert np.array_equal(prepared.position, original_position)
                assert prepared.max_step == original_step
        assert rows(prepared, observer, case["radius_m"]) == full
        assert prepared.tree.n == len(prepared.time)
        # Windows entirely before/after the observations cannot invent a pass
        # by treating the cropped boundary as a trajectory endpoint.
        for bounds in [(prepared.time[0] - 1000, prepared.time[0] - 900),
                       (prepared.time[-1] + 900, prepared.time[-1] + 1000)]:
            assert rows(prepared, observer, case["radius_m"], bounds) == []


@pytest.mark.parametrize("case", [c for c in CASES if "endpoint" in c], ids=lambda case: case["track"]["id"])
def test_real_true_trajectory_endpoints_survive_clock_clipping(case):
    prepared, observer = prepare(case)
    full = rows(prepared, observer, case["radius_m"])
    lo, hi = prepared.time[-2:] if case["endpoint"] == "final" else prepared.time[:2]
    edge = [r for r in full if lo < r[2] < hi]
    assert len(edge) == 1
    arrival = edge[0][3]
    clipped = rows(prepared, observer, case["radius_m"], (arrival, arrival))
    assert [r for r in clipped if r[3] == arrival] == edge


def test_real_clock_crop_keeps_interval_motion_proof_guards():
    case = next(case for case in CASES if case.get("interval_supported"))
    prepared, observer = prepare(case)
    with pytest.raises(AcousticSupportError):
        prepared.track.validate_motion_support(case["c"])
    # Even an irrelevant clock window cannot bypass the receiver/radius proof.
    outside_clock = (prepared.time[-1] + 900, prepared.time[-1] + 1000)
    with pytest.raises(AcousticSupportError):
        prepared.raw_rows(observer, np.array([0]), case["radius_m"] + 1,
                          receive_time_bounds=outside_clock)


def test_stream_and_two_event_traversal_match_the_reference():
    """Use complete P28A segments and two recorded groups to check enumeration."""
    import pandas as pd
    from dopplergeist import matching, native_cpa, search

    if native_cpa._native is None:
        pytest.skip("optional CPA extension is not built")
    first, second, queries = [prepare(c)[0] for c in CASES if c["track"]["typecode"] == "P28A"]
    # The third track supplies observed query positions for a geometry check.
    # These points are unrelated to the actual position of the microphone.
    observers = np.ascontiguousarray(queries.track.xyz)
    ids = np.arange(len(observers))

    def passages():
        raw = [row for track in (first, second) for row in track.raw_rows(observers, ids, 20000.)]
        return pd.DataFrame(_ordered_cpa_rows(raw, 2.), columns=search._CPA_COLUMNS)

    with patch.object(native_cpa, "_native", None):
        original = passages()
    for track in (first, second):
        radius = 20000. + 2 * track.max_step
        assert native_cpa.try_cpa_stream(track.position, observers, radius) is not None
        boundary = np.linalg.norm(track.position[0] - observers[0])
        assert native_cpa.try_cpa_stream(track.position, observers, boundary) is None
    table = passages()
    pd.testing.assert_frame_equal(table, original, check_exact=True)
    for field in search._CPA_COLUMNS[2:]:
        assert table[field].to_numpy().tobytes() == original[field].to_numpy().tobytes()

    workload = json.loads((Path(__file__).parent / "data/real-search-workloads.json").read_text())
    groups, _ = matching.prepare_events(workload["events"])
    events = [groups[3], groups[6]]
    # Bound the clock by the observed passes and the recording duration.
    origin = float(table.receive_time.median() - np.median([e["cpa_receive_s"] for e in groups]))
    width = float(table.receive_time.max() - table.receive_time.min() + max(e["cpa_receive_s"] for e in groups))

    def enumerate_with(cap):
        return matching.association_candidates(table, events, time_origin=origin,
                                               time_tolerance_s=width, max_candidates=cap)

    with patch.object(native_cpa, "_native", None):
        expected = enumerate_with(20000)
    assert {len(c["passes"]) for c in expected[0]} == {1, 2}
    direct = matching._pair_assignments(table, events, 5., origin, width, 20000, search.filter_association_event)
    assert direct == enumerate_with(20000) == expected
    for cap in (10, len(expected[0]) - 1):
        with patch.object(native_cpa, "_native", None), pytest.raises(ValueError) as reference:
            enumerate_with(cap)
        with pytest.raises(ValueError) as actual:
            enumerate_with(cap)
        assert str(actual.value) == str(reference.value)
