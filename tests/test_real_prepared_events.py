"""The scorer's prepared inputs accept what prepare_events returns."""
import json
from pathlib import Path

from dopplergeist import matching


def test_prepared_events_receive_score_snapshots():
    workload = json.loads((Path(__file__).parent / "data" / "real-search-workloads.json").read_text())
    events, measurements = matching.prepare_events(workload["events"])

    @matching._cache_ridge_fits
    def tokens():
        chosen, measured = matching._prepare_score_inputs(events, measurements)
        assert list(chosen) == list(events)
        return [matching._prepared_score_input(measurement, event) is not None
                for event, measurement in zip(chosen, measured)]

    assert tokens() == [True] * len(events)
