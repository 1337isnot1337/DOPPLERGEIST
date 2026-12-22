"""Bound certificates must describe how actual observations were screened."""
import copy
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from dopplergeist.data_access import FlightIndex
from dopplergeist.finite_search import bounded_assessment
from dopplergeist.matching import association_candidates, prepare_events
from dopplergeist.search import score_candidate
from test_real_batch_ridge import clock_options


def test_real_bound_methods_and_independent_verifier():
    source = os.environ.get("DOPPLERGEIST_REAL_CPA_FIXTURE")
    if not source:
        pytest.skip("set DOPPLERGEIST_REAL_CPA_FIXTURE to the real reference diagnostic")
    fixture = json.loads(Path(source).read_text())
    events, measurements = prepare_events(fixture["events"])
    candidates, _ = association_candidates(pd.DataFrame(fixture["cpa_rows"]), events, max_candidates=20000,
                                           **clock_options(fixture))
    point = SimpleNamespace(**{"x": 0.0, "y": 0.0, **fixture["point"]})
    spec = importlib.util.spec_from_file_location("upload_verifier", Path(__file__).resolve().parents[1] / "scripts/verify_upload_http.py")
    verifier = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(verifier)

    singleton = next(c for c in candidates if len(c["event_indices"]) == 1)
    ceiling = score_candidate(singleton, point, {}, events, measurements, mode="robust_ridge", score_floor=2.0)
    detail = dict(ceiling, finite_best=False)
    assert bounded_assessment(ceiling)
    assert verifier.bounded_finite_clock_assessment(detail, len(events))

    tracks = {track.id: track for track in FlightIndex(fixture["real_index"]).lookup(
        sorted({entry["flight_id"] for c in candidates for entry in c["passes"]}))}
    for candidate in candidates[::len(candidates) // 40]:
        row = score_candidate(candidate, point, tracks, events, measurements, mode="robust_ridge", score_floor=0.0)
        assessment = row["scoring_assessment"]
        if assessment.get("acoustic_bound_rejected_trials", 0):
            break
    else:
        pytest.fail("No acoustic rejection bound in the real candidate sample")
    assert assessment["unknown_score_bound_method"] == "nonnegative_loss_validated_fits_and_acoustic_dual"
    assert bounded_assessment(row)
    assert verifier.bounded_finite_clock_assessment(dict(row, finite_best=False), len(events))

    for field, value in (("acoustic_bound_rejected_trials", True),
                         ("acoustic_bound_rejected_trials", 0),
                         ("acoustic_bound_rejected_trials", assessment["bounded_unknown_rejections"] + 1),
                         ("unknown_score_bound_method", "nonnegative_loss_and_validated_event_fits")):
        invalid = copy.deepcopy(row)
        invalid["scoring_assessment"][field] = value
        assert not bounded_assessment(invalid)
        assert not verifier.bounded_finite_clock_assessment(dict(invalid, finite_best=False), len(events))

    singleton_candidates = [c for c in candidates if len(c["event_indices"]) == 1][:40]
    track_ids = sorted({entry["flight_id"] for c in singleton_candidates for entry in c["passes"]})
    singleton_tracks = {track.id: track for track in FlightIndex(fixture["real_index"]).lookup(track_ids)}
    for candidate in singleton_candidates:
        if any(entry["flight_id"] not in singleton_tracks for entry in candidate["passes"]):
            continue
        row = score_candidate(candidate, point, singleton_tracks, events, measurements,
                              mode="robust_ridge", score_floor=.99)
        assessment = row["scoring_assessment"]
        if assessment.get("acoustic_floor_pruned_trials", 0):
            break
    else:
        pytest.fail("No retention-floor acoustic bound in the real candidate sample")
    assert assessment["unknown_score_bound_method"] == "nonnegative_loss_validated_fits_and_acoustic_floor_dual"
    assert bounded_assessment(row)
    assert verifier.bounded_finite_clock_assessment(dict(row, finite_best=False), len(events))
    for value in (True, 0, assessment["bounded_unknown_trials"]-assessment["bounded_unknown_rejections"]+1):
        invalid = copy.deepcopy(row)
        invalid["scoring_assessment"]["acoustic_floor_pruned_trials"] = value
        assert not bounded_assessment(invalid)
        assert not verifier.bounded_finite_clock_assessment(dict(invalid, finite_best=False), len(events))
