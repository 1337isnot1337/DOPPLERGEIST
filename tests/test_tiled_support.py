import json

import numpy as np
import pytest

from dopplergeist import tiled_search, tracks as track_import
from dopplergeist.geometry import AcousticSupportError, Track
from dopplergeist.terrain import Terrain
from dopplergeist.tiled_search import SearchBudget, _score, search_national, tile_points
from test_tiled_search import COMPETING, compact, real_index, real_ridges, real_scenario, scenario


def with_unsupported_flight(tmp_path):
    """Two real flights compete for one ridge. The tests make the model fail for ``a8080a``."""
    index, tracks, events, measurements, bounds, times, origin = real_scenario(
        tmp_path, groups=("0013",), flights=("a18a1d", "a1e3ae"))
    mixed = real_index(tmp_path / "mixed.sqlite", ("a18a1d", "a1e3ae", "a8080a"), times)
    bad = next(t for t in mixed.query(mixed.report["coverage"]["bounds"], times) if t.id == "a8080a")
    return index, mixed, tracks, bad, events, measurements, bounds, times, origin


def test_typed_legacy_candidate_failure_preserves_clean_rows_and_resume_diagnostics(tmp_path, monkeypatch):
    index, mixed, _, bad, events, measurements, bounds, times, origin = with_unsupported_flight(tmp_path)
    settings = {"mode": "ridge", "time_origin": origin, "time_sweep_s": 0}
    budget = SearchBudget(spacing_m=2000, tile_cells=4, refine_spacing_m=2000)
    kwargs = dict(time_range_s=times, bounds=bounds, budget=budget, scoring=settings, filters=COMPETING, workers=1)
    clean = search_national([index], Terrain(constant_m=228), events, measurements,
                            output_dir=tmp_path / "clean", **kwargs)
    assert clean["ranked"] and clean["status"] == "complete"
    acoustic = Track.acoustic

    def guarded(self, *args, **kwargs):
        if self.id == bad.id:
            raise AcousticSupportError(self.id, "non_monotone_arrival")
        return acoustic(self, *args, **kwargs)

    monkeypatch.setattr(Track, "acoustic", guarded)
    output = tmp_path / "mixed-search"
    result = search_national([mixed], Terrain(constant_m=228), events, measurements, output_dir=output, **kwargs)
    assert compact(result["ranked"]) == compact(clean["ranked"])
    assert result["tiles_completed"] == result["tiles_total"] and not result["tile_failures"]
    assert result["data_scope_complete"] and not result["model_support_complete"]
    assert result["status"] == "partial" and not result["finite_search_evidence"]["complete"]
    assert result["finite_search_evidence"]["best_discarded_score"] is None
    assert result["model_support"]["unclassified_score_candidates"] > 0
    assert result["model_support"]["unreported_trial_envelopes"] > 0
    diagnostics = [json.loads(p.read_text()) for p in (output / "support").glob("*.json")]
    failed = [r for d in diagnostics for r in d["unclassified_candidate_assessments"]]
    assert failed and all(r["support_failure"] == {"track_id": bad.id, "reason": "non_monotone_arrival"}
                          for r in failed)
    assert all(bad.id in r["flight_ids"] for r in failed)
    kept = next(t for t in mixed.query(mixed.report["coverage"]["bounds"], times) if t.id == bad.id)
    np.testing.assert_array_equal(kept.xyz, bad.xyz, err_msg="Source is retained unchanged")
    replay = search_national([mixed], Terrain(constant_m=228), events, measurements, output_dir=output, **kwargs)
    assert replay["tiles_resumed"] == replay["tiles_total"]
    assert replay["model_support"] == result["model_support"]
    assert compact(replay["ranked"]) == compact(result["ranked"])


def test_cpa_support_failure_records_conservative_whole_track_loss_and_keeps_other_tracks(tmp_path, monkeypatch):
    _, _, tracks, bad, events, measurements, bounds, _, origin = with_unsupported_flight(tmp_path)
    points = tile_points((293, 1069, 295, 1071), 2000, bounds, Terrain(constant_m=228), "EPSG:5070")
    settings = {"mode": "ridge", "time_origin": origin, "time_sweep_s": 0}
    # Small enough to split the receivers of one track into several chunks.
    budget = SearchBudget(max_cpa_rows=200)
    expected, expected_counts = _score(points, tracks, events, measurements, budget, settings, COMPETING)
    original = tiled_search._PreparedCPATrack.raw_rows
    chunks = []

    def guarded(self, *args, **kwargs):
        rows = original(self, *args, **kwargs)
        if self.track.id == bad.id:
            chunks.append(len(rows))
            if len(chunks) > 1:
                raise AcousticSupportError(bad.id, "non_monotone_arrival")
        return rows

    monkeypatch.setattr(tiled_search._PreparedCPATrack, "raw_rows", guarded)
    ranked, counts = _score(points, [bad]+tracks, events, measurements, budget, settings, COMPETING)
    assert len(chunks) == 2 and chunks[0] > 0, "The source must fail after it already gave some rows"
    assert compact(ranked) == compact(expected) and ranked
    assert counts["cpa_rows"] == expected_counts["cpa_rows"], "Partial rows from failed source are not counted as covered"
    failure, = counts["unsupported_cpa_tracks"]
    assert failure["track_id"] == bad.id and failure["reason"] == "non_monotone_arrival"
    assert failure["emission_time_range_s"] == [bad.time[0], bad.time[-1]]
    assert failure["receiver_point_count"] == len(points)
    assert failure["coverage_envelope"] == "whole_track_whole_stage_conservative"
    empty, counts = _score(points, [bad], events, measurements, budget, settings, COMPETING)
    assert not empty and len(counts["unsupported_cpa_tracks"]) == 1


def test_all_unsupported_cpa_sources_return_empty_partial_search_with_diagnostics(tmp_path, monkeypatch):
    index, _, events, measurements, bounds, times, origin = real_scenario(tmp_path)

    def unsupported(self, *args, **kwargs):
        raise AcousticSupportError(self.track.id, "non_monotone_arrival")

    monkeypatch.setattr(tiled_search._PreparedCPATrack, "raw_rows", unsupported)
    output = tmp_path / "all-unsupported"
    result = search_national([index], Terrain(constant_m=228), events, measurements, time_range_s=times,
        output_dir=output, bounds=bounds, budget=SearchBudget(spacing_m=2000, tile_cells=4, refine_spacing_m=2000),
        scoring={"mode": "ridge", "time_origin": origin, "time_sweep_s": 0}, workers=1)
    assert not result["ranked"] and result["status"] == "partial"
    assert result["tiles_completed"] == result["tiles_total"] and not result["tile_failures"]
    assert result["data_scope_complete"] and not result["model_support_complete"]
    assert result["model_support"]["unsupported_cpa_track_evaluations"] > 0
    assert not result["finite_search_evidence"]["complete"]
    assert list((output / "support").glob("coarse-*.json"))


def test_actual_classified_robust_scorer_supplies_finite_core_ids(tmp_path):
    index, _, events, measurements, bounds, times, origin = scenario(tmp_path)
    result = search_national([index], Terrain(constant_m=0), events, measurements, time_range_s=times,
        output_dir=tmp_path / "classified", bounds=bounds,
        budget=SearchBudget(spacing_m=1000, tile_cells=4, top_k=2, refine_spacing_m=1000),
        scoring={"mode": "robust_ridge", "recording_start_window_s": [origin, origin], "time_sweep_s": 0})
    assert result["ranked"] and result["status"] == "complete" and result["model_assessment_complete"]
    assert not result["model_support_complete"]
    assert result["finite_search_evidence"]["complete"]
    assert result["core_assessed_mode_ids"] == [r["mode_id"] for r in result["ranked"]]
    assert result["model_support"]["evaluated_trials"] > 0
    assert result["model_support"]["unknown_trials"] > 0
    assert result["model_support"]["unbounded_score_candidates"] == result["model_support"]["unreported_trial_envelopes"] == 0
    assert result["finite_search_evidence"]["best_unknown_score_upper_bound"] < min(r["score"] for r in result["ranked"])

    # A retention limit larger than this existing scenario's candidate set
    # leaves its original fully fitted support check intact.
    exhaustive = search_national([index], Terrain(constant_m=0), events, measurements, time_range_s=times,
        output_dir=tmp_path / "classified-exhaustive", bounds=bounds,
        budget=SearchBudget(spacing_m=1000, tile_cells=4, top_k=100, refine_spacing_m=1000),
        scoring={"mode": "robust_ridge", "recording_start_window_s": [origin, origin], "time_sweep_s": 0})
    assert exhaustive["ranked"] and exhaustive["status"] == "complete" and exhaustive["model_support_complete"]
    assert exhaustive["finite_search_evidence"]["complete"]
    assert exhaustive["core_assessed_mode_ids"] == [r["mode_id"] for r in exhaustive["ranked"]]
    assert exhaustive["model_support"]["unknown_trials"] == exhaustive["model_support"]["unreported_trial_envelopes"] == 0


def test_real_interior_supersonic_track_is_partial_before_cpa_filters_and_preserves_clean_rows(tmp_path, monkeypatch):
    # Two saved position reports of ad340b, 0.01 s apart, imply an impossible speed.
    # The index would repair them. Keep the reports, as it does for less consistent tracks.
    monkeypatch.setattr(track_import, "_OUTLIER_SIGMAS", 0.)
    glitch = 1788905661.145
    times = [1788891000., 1788909000.]
    bounds = (-73.72, 40.74, -73.66, 40.78)
    index = real_index(tmp_path / "clean.sqlite", ("a46d03",), times)
    mixed = real_index(tmp_path / "mixed.sqlite", ("a46d03", "ad340b"), times)
    raw = next(t for t in mixed.query(mixed.report["coverage"]["bounds"], times) if t.id == "ad340b")
    assert np.linalg.norm(raw.speed_vector(np.array([glitch]))) > 343
    events, measurements = real_ridges("0013", max_distance_m=30000.)
    kwargs = dict(time_range_s=times, bounds=bounds,
                  budget=SearchBudget(spacing_m=2000, tile_cells=4, refine_spacing_m=2000),
                  scoring={"mode": "ridge", "time_origin": 1788888900., "time_sweep_s": 0},
                  filters={"offset_tolerance_s": 600.}, workers=1)
    clean = search_national([index], Terrain(constant_m=0), events, measurements,
                            output_dir=tmp_path / "actual-clean", **kwargs)
    assert clean["ranked"] and clean["status"] == "complete"
    output = tmp_path / "actual-mixed"
    result = search_national([mixed], Terrain(constant_m=0), events, measurements, output_dir=output, **kwargs)
    assert compact(result["ranked"]) == compact(clean["ranked"])
    assert result["status"] == "partial" and not result["model_support_complete"]
    assert result["data_scope_complete"] and not result["tile_failures"]
    assert result["model_support"]["unsupported_cpa_track_evaluations"] > 0
    assert not result["finite_search_evidence"]["complete"]
    failures = [f for p in (output / "support").glob("*.json")
                for f in json.loads(p.read_text())["unsupported_cpa_tracks"]]
    assert failures and all(f["track_id"] == raw.id and f["reason"] == "non_subsonic_motion" for f in failures)
    assert all(f["emission_time_range_s"] == [raw.time[0], raw.time[-1]] for f in failures)
    assert all(any(start <= glitch <= end for start, end in f["reported_intervals"]["emission_intervals_s"])
               for f in failures)
    assert all("receive_intervals_s" not in f["reported_intervals"] for f in failures)


def test_cpa_programming_error_is_not_relabelled_as_source_support(tmp_path, monkeypatch):
    _, tracks, events, measurements, bounds, _, origin = real_scenario(tmp_path)
    points = tile_points((294, 1070, 295, 1071), 2000, bounds, Terrain(constant_m=228), "EPSG:5070")
    assert len(points) == 1

    def broken(*args, **kwargs):
        raise ValueError("configuration defect")

    monkeypatch.setattr(tiled_search._PreparedCPATrack, "raw_rows", broken)
    with pytest.raises(ValueError, match="configuration defect"):
        _score(points, tracks, events, measurements, SearchBudget(), {"mode": "ridge", "time_origin": origin}, {})


def test_refinement_support_loss_is_persisted_and_cannot_be_complete(tmp_path, monkeypatch):
    index, _, events, measurements, bounds, times, origin = real_scenario(tmp_path)
    original = tiled_search._score

    def fine_failure(*args, **kwargs):
        rows, counts = original(*args, **kwargs)
        if kwargs.get("stage", "").startswith("fine:"):
            counts["unsupported_cpa_tracks"] = [{"track_id": "unknown-fine-competitor", "reason": "non_monotone_arrival"}]
        return rows, counts

    kwargs = dict(time_range_s=times, bounds=bounds, budget=SearchBudget(spacing_m=2000, tile_cells=4,
        refine_spacing_m=1000, refine_finalists=1), scoring={"mode": "ridge", "time_origin": origin, "time_sweep_s": 0},
        workers=1)
    clean = search_national([index], Terrain(constant_m=228), events, measurements,
                            output_dir=tmp_path / "clean", **kwargs)
    assert clean["status"] == "complete"
    monkeypatch.setattr(tiled_search, "_score", fine_failure)
    output = tmp_path / "fine"
    result = search_national([index], Terrain(constant_m=228), events, measurements, output_dir=output, **kwargs)
    assert result["ranked"] and result["refinement_points_searched"] > 0
    assert result["status"] == "partial" and not result["model_support_complete"]
    assert result["model_support"]["unsupported_cpa_track_evaluations"] > 0
    assert list((output / "support").glob("fine-*.json"))
    assert result["finite_search_evidence"]["best_discarded_score"] is None
