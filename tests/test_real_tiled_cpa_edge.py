"""Regression for real flyovers near a track's first or final sample."""
import os
from pathlib import Path

import pytest

from dopplergeist.aircraft_types import load_classes, track_class
from dopplergeist.data_access import FlightIndex
from dopplergeist.search import cpa_table
from test_real_cpa_edge import AIRCRAFT_TYPES, RADIUS_M, edge_passages, recorded_receivers


@pytest.fixture(scope="module")
def recorded_day():
    source = os.environ.get("DOPPLERGEIST_REAL_REFERENCE_ROOT")
    index_path = os.environ.get("DOPPLERGEIST_REAL_FLIGHT_INDEX")
    if not source or not index_path:
        pytest.skip("set the real reference root and all-type flight index paths")
    classes = load_classes(AIRCRAFT_TYPES)[0]
    index = FlightIndex(index_path)
    coverage = index.report["coverage"]
    tracks = [track for track in index.query(coverage["bounds"], coverage["time_range_s"])
              if track_class(track, classes) in ("piston", "turbine")]
    return tracks, recorded_receivers(Path(source))


def check(passages):
    for track, receiver, lo, hi, minimum in passages:
        rows = cpa_table([track], receiver, RADIUS_M)
        matching = rows[(rows.emission_time >= lo) & (rows.emission_time <= hi)]
        assert len(matching) == 1
        assert matching.iloc[0].emission_time == pytest.approx(lo + minimum.x, abs=0.01)
        assert matching.iloc[0].distance_m == pytest.approx(minimum.fun ** 0.5, abs=0.1)


def test_real_tiled_cpa_preserves_final_interval_passage(recorded_day):
    check(edge_passages(*recorded_day, final=True))


def test_real_tiled_cpa_preserves_first_interval_passage(recorded_day):
    check(edge_passages(*recorded_day, final=False))
