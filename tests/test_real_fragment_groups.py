"""A fragment beside a full pass is left out and reported. Real flyovers at other times stay."""
import gzip
import json
from pathlib import Path

import pytest

from dopplergeist.automatic import _coverage
from dopplergeist.matching import prepare_events

HERE = Path(__file__).parent


@pytest.fixture(scope="module")
def recordings():
    return json.loads(gzip.decompress((HERE / "fixtures/real_livermore_fragment_groups.json.gz").read_bytes()))


def coverage(prepared):
    # The rest of the search is complete, so only the fragment can change the answer.
    report = {"status": "complete", "tiles_total": 1, "tiles_completed": 1, "data_scope_complete": True,
              "all_event_groups_considered": True, "shape_exclusions": list(prepared.shape_exclusions)}
    return _coverage({"search": {"coverage": "conus"}}, report, {})


def test_a_fragment_inside_the_pass_is_left_out_and_the_search_stays_complete(recordings):
    events = recordings["N248LF_R14"]
    assert len(prepare_events(events, skip_unusable_groups=True)) == 2
    prepared, measurements = prepare_events(events, skip_unusable_groups=True, leave_out_fragments=True)
    assert len(prepared) == len(measurements) == 1
    assert prepared[0]["end_s"] - prepared[0]["start_s"] > 100
    [fragment] = prepared.shape_exclusions
    assert fragment["kind"] == "fragment" and fragment["inside_group"]
    assert sorted(fragment["invalid_ridges"] + prepared[0]["event_ids"]) == sorted(e["event_id"] for e in events)
    assert prepared.all_event_groups_considered
    result = coverage(prepared)
    assert result["search_complete"] is True
    assert "1 short group of Doppler curves during a longer flyover was left out" in " ".join(result["limitations"])


def test_a_flat_fragment_at_another_time_is_left_out_but_the_search_is_incomplete(recordings):
    prepared, _ = prepare_events(recordings["N67WL_R59"], skip_unusable_groups=True, leave_out_fragments=True)
    assert len(prepared) == 1
    [fragment] = prepared.shape_exclusions
    assert fragment["inside_group"] is None and "falls too little" in fragment["reason"]
    result = coverage(prepared)
    assert result["search_complete"] is False
    assert "It could be another flyover." in " ".join(result["limitations"])


def test_a_flat_group_alone_is_still_searched(recordings):
    whole, _ = prepare_events(recordings["N67WL_R59"])
    flat = min(whole, key=lambda event: event["end_s"] - event["start_s"])["event_ids"]
    alone = [event for event in recordings["N67WL_R59"] if event["event_id"] in flat]
    prepared, _ = prepare_events(alone, leave_out_fragments=True)
    assert len(prepared) == 1 and not prepared.shape_exclusions


def test_separate_flyovers_stay_whatever_their_length():
    events = json.loads((HERE.parent / "evidence/audio/w1-20261102/reference-v3/discovery/discovery.json").read_text())["events"]
    expected, _ = prepare_events(events)
    prepared, _ = prepare_events(events, leave_out_fragments=True)
    lengths = [event["end_s"] - event["start_s"] for event in prepared]
    assert len(prepared) == len(expected) == 8 and max(lengths) > 3 * min(lengths)
    assert not prepared.shape_exclusions
