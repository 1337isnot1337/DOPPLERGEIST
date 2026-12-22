"""One group of curves that cannot be reconciled must not stop the search with another."""
import gzip
import json
from pathlib import Path

import numpy as np
import pytest

from dopplergeist.matching import UnreconciledHarmonicGroup, prepare_events

HERE = Path(__file__).parent


@pytest.fixture(scope="module")
def measured():
    unusable = json.loads(gzip.decompress(
        (HERE / "fixtures/real_unreconciled_guidance_result.json.gz").read_bytes()))["events"]
    usable = json.loads((HERE / "data/real-search-workloads.json").read_text())["events"]
    return usable, unusable


def test_usable_groups_are_kept_and_the_other_group_is_reported(measured):
    usable, unusable = measured
    expected, expected_samples = prepare_events(usable)
    with pytest.raises(UnreconciledHarmonicGroup):
        prepare_events(usable + unusable)
    prepared, samples = prepare_events(usable + unusable, skip_unusable_groups=True)
    assert [event["event_ids"] for event in prepared] == [event["event_ids"] for event in expected]
    for actual, wanted in zip(samples, expected_samples):
        assert np.array_equal(actual[0].time, wanted[0].time) and np.array_equal(actual[1], wanted[1])
    [exclusion] = prepared.shape_exclusions
    assert exclusion["kind"] == "unusable_group"
    assert exclusion["group_id"] == unusable[0]["harmonic_group_id"]
    assert len(exclusion["invalid_ridges"]) == len(unusable)
    assert not prepared.all_event_groups_considered


def test_a_recording_without_any_usable_group_still_stops(measured):
    with pytest.raises(UnreconciledHarmonicGroup, match="Harmonic group"):
        prepare_events(measured[1], skip_unusable_groups=True)
