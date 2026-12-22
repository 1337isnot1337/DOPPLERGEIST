"""Receive-grid parity on every recorded ridge group and its real clock range."""
import json
from pathlib import Path

import numpy as np
import pytest

from dopplergeist import matching, native_clock_grid as grid

pytestmark = pytest.mark.skipif(grid._unique_receive_grid is None, reason="optional native clock-grid helper is not built")
WORKLOAD = json.loads((Path(__file__).parent / "data" / "real-search-workloads.json").read_text())
_, MEASUREMENTS = matching.prepare_events(WORKLOAD["events"])
WINDOW = WORKLOAD["recording_start_window_s"]
STARTS = np.linspace(*WINDOW, 61)


def reference(starts, times):
    receive = starts[:, None] + times[None, :]
    unique, inverse = np.unique(receive, return_inverse=True)
    return unique.tobytes(), inverse.astype(np.intp).tobytes(), receive.shape


@pytest.mark.parametrize("index", range(len(MEASUREMENTS)))
def test_recorded_group_grids_match_numpy(index):
    times = np.asarray(MEASUREMENTS[index][0].time, dtype=np.float64)
    for starts in (STARTS, STARTS[:1].copy(), STARTS[::-1].copy()):
        unique, inverse, shape = matching._receive_grid(starts, times)
        assert grid.try_unique_receive_grid(starts, times) is not None
        assert (unique.tobytes(), inverse.tobytes(), shape) == reference(starts, times)


def test_unusual_values_and_layouts_use_numpy():
    times = np.asarray(MEASUREMENTS[0][0].time, dtype=np.float64)
    broken = STARTS.copy()
    broken[1] = np.nan
    for starts in (broken, STARTS[::2], STARTS.astype(np.float32), -np.full(1, times[0])):
        assert grid.try_unique_receive_grid(starts, times) is None
    with np.errstate(over="raise"):
        assert grid.try_unique_receive_grid(STARTS, times) is None
