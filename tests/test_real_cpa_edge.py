"""Optional regression using real archived flights and regional search results."""
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy.optimize import minimize_scalar

from dopplergeist.geometry import AcousticSupportError, ecef
from dopplergeist.search import cpa_table
from dopplergeist.tracks import load_tracks

# The type codes of this day's flights; the recorded file and index store no engine types.
AIRCRAFT_TYPES = Path(__file__).parent / "data/icao_aircraft_types-2026-09-08.json"
RADIUS_M = 20000.0


def recorded_receivers(root):
    """Return every receiver position in the archived regional ranking."""
    ranked = json.loads((root / "results/reference-faint-alltypes-local/ranked.json").read_text())
    return pd.DataFrame(ranked).drop_duplicates("point_id")[["point_id", "lat", "lon", "elev_m", "x", "y"]]


def edge_passages(tracks, receivers, *, final):
    """Return (track, receiver, lo, hi, minimum) for passages at the end of a record.

    Take every flying aircraft and receiver whose distance has its minimum strictly
    inside the first or last 2 s sample interval while the end sample is the closer one.
    The distance is read at 41 instants there, without the code under test.
    """
    observers = ecef(*(receivers[name].to_numpy() for name in ("lat", "lon", "elev_m")))
    passages = []
    for track in tracks:
        try:
            track.validate_motion_support(343.0)
        except AcousticSupportError:
            continue
        samples = np.unique(np.r_[np.arange(track.time[0], track.time[-1], 2), track.time[-1]])
        lo, hi = samples[-2:] if final else samples[:2]
        instants = np.linspace(0, hi - lo, 41)
        positions = track.position(lo + instants)
        # A parked or taxiing aircraft can turn several times within millimetres.
        if np.linalg.norm(positions[-1] - positions[0]) < 20 * (hi - lo):
            continue
        ends = np.linalg.norm(positions[[0, -1], None] - observers, axis=2)
        end, neighbour = ends[::-1] if final else ends
        near = np.flatnonzero((end < neighbour) & (end < RADIUS_M))
        distance = np.linalg.norm(positions[:, None] - observers[near], axis=2)
        for index in near[distance.min(axis=0) < ends[:, near].min(axis=0)]:
            minimum = minimize_scalar(lambda dt: np.sum((track.position(lo + dt) - observers[index]) ** 2),
                                      bounds=(0, hi - lo), method="bounded", options={"xatol": 0.0001})
            assert 0 < minimum.x < hi - lo and minimum.fun < ends[:, index].min() ** 2
            passages.append((track, receivers.iloc[[index]], lo, hi, minimum))
    assert passages, "The real flights contain no passage in this interval"
    return passages


@pytest.fixture(scope="module")
def final_passages():
    source = os.environ.get("DOPPLERGEIST_REAL_REFERENCE_ROOT")
    if not source:
        pytest.skip("set DOPPLERGEIST_REAL_REFERENCE_ROOT to the real reference data checkout")
    root = Path(source)
    clock = json.loads((root / "results/reference-local/ranked.json").read_text())[0]["recording_start_time_s"]
    tracks, _ = load_tracks(root / "data/adsb/2026-09-08/reference-region.parquet", type_database=AIRCRAFT_TYPES,
                            time_range=(clock - 120, clock + 3720))
    return edge_passages(tracks, recorded_receivers(root), final=True)


def test_real_flight_cpa_inside_final_sample_interval(final_passages):
    for track, receiver, lo, hi, minimum in final_passages:
        observer = ecef(*(receiver[name].iloc[0] for name in ("lat", "lon", "elev_m")))
        matches = [event for event in track.closest_approaches(observer, max_distance=RADIUS_M)
                   if lo < event["emission_time"] < hi]
        assert len(matches) == 1
        assert matches[0]["emission_time"] == pytest.approx(lo + minimum.x, abs=0.01)
        assert matches[0]["distance_m"] == pytest.approx(minimum.fun ** 0.5, abs=0.01)


def test_real_national_cpa_table_keeps_the_final_interval_pass(final_passages):
    for track, receiver, lo, hi, _ in final_passages:
        observer = ecef(*(receiver[name].iloc[0] for name in ("lat", "lon", "elev_m")))
        reference = [event for event in track.closest_approaches(observer, max_distance=RADIUS_M)
                     if lo < event["emission_time"] < hi]
        assert len(reference) == 1
        table = cpa_table([track], receiver, RADIUS_M)
        near_end = table[(table.emission_time > lo) & (table.emission_time < hi)]
        assert len(near_end) == 1
        assert near_end.iloc[0].emission_time == pytest.approx(reference[0]["emission_time"], abs=0.001)
        assert near_end.iloc[0].distance_m == pytest.approx(reference[0]["distance_m"], abs=0.01)
