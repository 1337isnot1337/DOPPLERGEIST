"""Rows chosen for refinement must not all belong to one aircraft and one place."""
import json
from pathlib import Path

from dopplergeist.tiled_search import _distance_m, spread_rows

DATA = json.loads((Path(__file__).parent / "data/real-coarse-rows-n2933a.json").read_text())
ROWS = [{"flight_ids": [flight] * curves, "lat": lat, "lon": lon, "score": score}
        for flight, curves, lat, lon, score in DATA["rows"]]
RECORDED = "a30361:7"


def test_the_recorded_aircraft_is_refined_although_another_one_fills_the_first_places():
    assert all(row["flight_ids"][0] != RECORDED for row in ROWS[:10])
    chosen = spread_rows(ROWS, 10, 2100.0)
    assert len(chosen) == 10 and chosen[0] is ROWS[0]
    assert [row["score"] for row in chosen] == sorted((row["score"] for row in chosen), reverse=True)
    receiver = dict(zip(("lat", "lon"), DATA["published_position"]))
    recorded = [row for row in chosen if row["flight_ids"][0] == RECORDED]
    assert recorded and min(_distance_m(row, receiver) for row in recorded) < 1000


def test_rows_of_one_aircraft_keep_their_distance():
    chosen = spread_rows(ROWS, 10, 2100.0)
    for index, row in enumerate(chosen):
        for other in chosen[:index]:
            assert row["flight_ids"] != other["flight_ids"] or _distance_m(row, other) > 2100
    # Every row left out is close to a chosen place or came after the last free slot.
    everything = spread_rows(ROWS, len(ROWS), 2100.0)
    assert all(any(row["flight_ids"] == other["flight_ids"] and _distance_m(row, other) <= 2100
                   for other in everything) for row in ROWS)


def test_start_times_and_flyovers_beyond_the_refinement_stay_separate():
    best = dict(ROWS[0], recording_start_time_s=100.0, pass_emission_times_s=[130.0])
    moved = dict(best, lat=best["lat"] + 0.002)
    assert spread_rows([best, moved], 5, 500.0, clock_s=5.0) == [best]
    for change in ({"recording_start_time_s": 110.0}, {"pass_emission_times_s": [190.0]}):
        other = dict(moved, **change)
        assert spread_rows([best, other], 5, 500.0, clock_s=5.0) == [best, other]
        assert spread_rows([best, other], 5, 500.0) == [best]


def test_small_limits():
    assert spread_rows(ROWS, 0, 500.0) == []
    assert spread_rows(ROWS, 1, 500.0) == [ROWS[0]]
    assert spread_rows([], 5, 500.0) == []
