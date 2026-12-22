"""What a person reads about finished searches of real recordings."""
import gzip
import json
from pathlib import Path

import pytest

from dopplergeist import automatic
from dopplergeist.confidence import decide_location
from dopplergeist.guidance import guidance
from dopplergeist.job_summary import result_lines, time_window_text
from dopplergeist.jobs import status_for_display, write_json

CASES = json.loads(gzip.decompress((Path(__file__).parent / "data/real-finished-searches.json.gz").read_bytes()))["cases"]
ONE_FLYOVER = "one flyover can fit several places."
MESSAGES = {
    "one_flyover": f"The best fit is not confirmed, because only one flyover was matched, and {ONE_FLYOVER}",
    "partial_flight_data": "The best fit is not confirmed, because the flight data are not complete for this time and area. "
                           f"It also rests on only one flyover, and {ONE_FLYOVER}",
}


def finished(name):
    """Describe a saved search again, as at the end of an analysis."""
    case = CASES[name]
    coverage = automatic._coverage({"search": {"coverage": "conus"}}, case["search"], {})
    matching = dict(case["matching"], search_incomplete_cause=automatic._incomplete_cause(case["search"]))
    decision = decide_location(case["events"], case["candidates"], coverage, matching_diagnostics=matching)
    decision.setdefault("candidates", case["candidates"])
    return {"schema_version": 1, "job_id": "0" * 32, "status": decision["status"], "reason_code": decision["reason_code"],
            "message": decision["message"], "events": case["events"], "candidates": decision["candidates"],
            "recording": case["recorded"], "coverage": coverage}, decision


@pytest.mark.parametrize("name", CASES)
def test_result_says_in_plain_words_what_is_missing(name):
    result, decision = finished(name)
    assert (result["reason_code"], result["coverage"]["search_complete"]) == (
        CASES[name]["reason_code"], CASES[name]["search_complete"])
    assert result["message"] == MESSAGES[name]
    steps = guidance(result, decision)
    read = [result["message"], *result["coverage"]["limitations"],
            *(step[key] for step in steps for key in ("observation", "suggestion"))]
    details = result["coverage"]["technical_details"]
    assert len({*read, *details}) == len(read) + len(details)
    for word in ("CPA", "trial", "candidate", "hypothes", "unsupported", "operator", "envelope", "assess", "budget"):
        assert not any(word in text for text in read), word
    if name == "one_flyover":
        assert any("unknown clock trials: 15686" in text for text in details)


def test_advice_fits_the_result():
    codes = {name: [step["code"] for step in guidance(*finished(name))] for name in CASES}
    assert codes["one_flyover"] == ["more_events", "narrower_search"]


def test_list_shows_the_fit_for_each_flyover(tmp_path):
    for name, fit in (("partial_flight_data", 0.90), ("one_flyover", 0.88)):
        result, _ = finished(name)
        write_json(tmp_path / "result.json", result)
        assert status_for_display(tmp_path)["places"][0] == {"rank": 1, "distance_m": 0, "fit": fit}


def test_terminal_numbers_the_places_and_gives_whole_commands():
    result, _ = finished("one_flyover")
    lines = result_lines(result, jobs="cli-jobs")
    assert [line.split(".")[0].strip() for line in lines if "aircraft N" in line] == list("123456")
    assert any(line.startswith("    1. 37.") and "  fit 0.88  aircraft N" in line for line in lines)
    assert f"then open http://127.0.0.1:8765/?job={'0' * 32}" in "\n".join(lines)
    untimed = dict(result, status="needs_input", reason_code="recording_time_required", required_fields=["time_window"], candidates=[])
    assert any(line.startswith("Next: ") and line.endswith("--online") for line in result_lines(untimed))
    assert time_window_text(CASES["one_flyover"]["recorded"]["time_window"]) == (
        "started between 2026-05-17 20:06:38.69 and 2026-05-17 20:06:48.69 UTC")
