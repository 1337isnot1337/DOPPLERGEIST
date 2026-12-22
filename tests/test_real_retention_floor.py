"""The kept list and its cut-off, replayed on rows of real searches."""
import json
from pathlib import Path

from dopplergeist.tiled_search import _keep_best, _RetainedScoreFloor, _retained_score_floor, merge_candidates

HERE = Path(__file__).parent / "data"
KIND = "matched_group_support_minus_normalized_residual"
FITS = json.loads((HERE / "reference-retention-real.json").read_text())["rows"]
SEARCH = [{"flight_ids": [flight] * curves, "event_indices": list(range(curves)), "lat": lat, "lon": lon,
           "score": score, "score_kind": KIND, "core_assessment_complete": True, "recording_start_time_s": 0.0}
          for flight, curves, lat, lon, score in
          json.loads((HERE / "real-coarse-rows-n2933a.json").read_text())["rows"]]


def order(row):
    return -row["score"], row["mode_id"]


def test_one_aircraft_cannot_fill_the_list():
    ranked = merge_candidates(SEARCH, len(SEARCH))
    best = [max(row["score"] for row in SEARCH if row["flight_ids"] == flight)
            for flight in {tuple(row["flight_ids"]): row["flight_ids"] for row in SEARCH}.values()]
    assert len(best) > 1
    kept = merge_candidates(SEARCH, 2 * len(best))
    assert len(kept) == 2 * len(best) and kept == [row for row in ranked if row in kept]
    assert {tuple(row["flight_ids"]) for row in kept} == {tuple(row["flight_ids"]) for row in SEARCH}
    assert set(best) <= {row["score"] for row in kept}
    assert kept[0] == ranked[0] == merge_candidates(SEARCH, 1)[0]


def test_merging_in_pieces_keeps_the_same_rows():
    for rows in (SEARCH, FITS):
        for top_k in (1, 2, 3, 5, 8, 20):
            whole = merge_candidates(rows, top_k)
            for size in (1, 4, 7):
                for sequence in (rows, rows[::-1]):
                    kept = []
                    for start in range(0, len(sequence), size):
                        kept = merge_candidates(kept + sequence[start:start + size], top_k)
                    assert kept == whole


def test_a_row_below_the_cut_off_never_enters_the_list():
    for rows in (SEARCH, FITS):
        for top_k in (1, 2, 3, 5, 8, 20):
            floor, seen = _RetainedScoreFloor(top_k), []
            for row in rows[::-1] + rows:
                limit = floor.value(row)
                kept = merge_candidates(seen + [row], top_k)
                if row["score"] < limit:
                    assert not any(other is row for other in kept)
                # The cut-off is exact: any better row does enter.
                better = sorted([dict(row, mode_id="better", score=limit + 1e-9), *merge_candidates(seen, top_k)], key=order)
                assert any(other["mode_id"] == "better" for other in _keep_best(better, top_k))
                seen.append(row)
                floor.observe(dict(row))
                assert floor.floors == _retained_score_floor(kept, top_k)
                assert len(floor.kept) == len(kept)


def test_the_list_so_far_sets_the_first_cut_off():
    kept = merge_candidates(SEARCH, 8)
    assert _retained_score_floor(kept, 9) is None
    initial = _retained_score_floor(kept, 8)
    assert initial == json.loads(json.dumps(initial))
    floor = _RetainedScoreFloor(8, initial)
    for row in SEARCH:
        assert floor.value(row) >= initial.get(row["flight_ids"][0], initial[""])
        floor.observe(dict(row))
    unfinished = [dict(kept[0], core_assessment_complete=False), *kept[1:]]
    assert _retained_score_floor(unfinished, 8) is None
