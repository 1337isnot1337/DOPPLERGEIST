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


def test_small_limits():
    assert spread_rows(ROWS, 0, 500.0) == []
    assert spread_rows(ROWS, 1, 500.0) == [ROWS[0]]
    assert spread_rows([], 5, 500.0) == []
