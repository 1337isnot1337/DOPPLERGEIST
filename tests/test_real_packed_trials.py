"""Tile scores on recorded ridges and flights are the same with and without the packed kernels."""
import cProfile
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from dopplergeist import matching, native_clock_grid, native_screen, native_trials, scoring_inputs
from dopplergeist.geometry import Track
from dopplergeist.tiled_search import SearchBudget, _score

DATA = Path(__file__).parent / "data"
WORKLOAD = json.loads((DATA / "real-search-workloads.json").read_text())


def tile_score(floor=None):
    tracks = []
    for case in json.loads((DATA / "real-cpa-clock-tracks.json").read_text())["cases"][:3]:
        saved = case["track"]
        track = Track(saved["id"], *(np.asarray(saved[key], dtype=float)
                      for key in ("time", "lat", "lon", "altitude")), saved["typecode"],
                      None if saved["velocity"] is None else np.asarray(saved["velocity"], dtype=float))
        track.altitude_basis = saved["altitude_basis"]
        tracks.append(track)
    points = pd.DataFrame([dict(WORKLOAD["cases"][name]["point"], point_id=index)
                           for index, name in enumerate(("previous-fit", "offset"))])
    events, measurements = matching.prepare_events(WORKLOAD["events"])
    first = min(track.time[0] for track in tracks) - 2700
    rows, counts = _score(points, tracks, events, measurements, SearchBudget(),
                          dict(WORKLOAD["scoring"], c=343.0), {"association": "subsets", "max_events": 2,
                           "_aircraft_type_classes": {"P28A": "piston"}},
                          [first, first + 3600], score_floor=None if floor is None else {"": floor})
    return json.dumps([rows, counts], sort_keys=True, default=lambda value: value.item()), rows, counts


@pytest.mark.skipif(not native_trials._packed_functions(), reason="optional packed kernels are not available")
def test_packed_kernels_keep_every_row_and_count(monkeypatch):
    # Observe the call without replacing a function: patched kernels are not used.
    profile = cProfile.Profile()
    packed, rows, counts = profile.runcall(tile_score)
    assert "_consume_validated_trials" in {getattr(entry.code, "co_name", "") for entry in profile.getstats()}
    assert len(rows) > 10 and counts["evaluated_trials"] and counts["rejected_trials"] and counts["unknown_trials"]
    floor = rows[len(rows) // 2]["score"]
    floors = floor, math.nextafter(floor, math.inf)
    packed_floors = [tile_score(value)[0] for value in floors]
    for module, name in ((native_trials, "_native"), (native_screen, "_native"),
                         (native_clock_grid, "_native"), (scoring_inputs, "_native_inputs")):
        monkeypatch.setattr(module, name, None)
    assert tile_score()[0] == packed
    assert [tile_score(value)[0] for value in floors] == packed_floors
