"""Read-only next steps derived from a completed job's retained evidence.

Evidence references are artifact-relative JSON pointers. No recommendation changes
the decision or claims a measured benefit. Missing diagnostics suppress advice.
"""
import json
import math
from pathlib import Path

from .confidence import INCOMPLETE_BECAUSE, POOR_FIT
from .contracts import utc_timestamp, validate_result
from .job_summary import duration_text
from .places import flyover_fit

# What can help after an incomplete search. Partial flight data have their own advice.
_AFTER_INCOMPLETE_SEARCH = {
    "area_not_finished": "Resume the job to search the rest. A smaller area needs less time.",
    "refinement_failed": "Resume the job to try this step again.",
    "aircraft_types_missing": "Use a flight index that names the aircraft types. The public flight data (--online) do.",
    "chosen_groups_unmeasured": "Look at the chosen groups in the original job. Correct or remove the ones that could not be measured.",
    "groups_left_out": "Look at the curves. Mark the groups that follow an aircraft as Good and choose \"Analyze good groups\". This measures them again.",
    "flyover_limit": "Remove max_events from the configuration, or raise it, and search again.",
    "flight_paths_not_compared": "A narrower time or a smaller area leaves fewer aircraft to compare.",
}


def guidance(result, decision=None):
    """Return unordered, conditional suggestions without modifying either input."""
    if result.get("status") not in {"needs_input", "inconclusive", "failed"}:
        return []
    reason = result.get("reason_code")
    # A saved decision from a different result (for example, before a resume)
    # must not supply the current result's observations.
    if (not isinstance(decision, dict)
            or decision.get("status") != result["status"]
            or decision.get("reason_code") != reason
            or result.get("candidates") is None
            or decision.get("candidates") != result["candidates"]):
        decision = {}
    diagnostics = decision.get("diagnostics", {})
    if not isinstance(diagnostics, dict):
        diagnostics = {}
    coverage = result.get("coverage", {})
    items = []

    def add(code, observation, suggestion, evidence):
        items.append({"code": code, "observation": observation,
                      "suggestion": suggestion, "evidence": evidence,
                      "benefit": "unmeasured"})

    if reason == "recording_time_required" and "time_window" in result.get("required_fields", []):
        add("recording_time", "The start time of the recording is not known.",
            "Add the earliest and latest UTC time at which the recording could have started, with \"Add the recording time\" or `dopplergeist search`. The curves are not measured again.",
            ["result.json#/reason_code", "result.json#/required_fields"])

    # Results from before technical_details have the same report among their limitations.
    report = next((name for name in ("technical_details", "limitations")
                   if isinstance(coverage.get(name), list)
                   and any(isinstance(value, str) and value.strip() for value in coverage[name])), None)
    if (reason == "unreconciled_discovery_group" and result.get("status") == "inconclusive"
            and isinstance(result.get("events"), list) and result["events"] and report):
        add("acoustic_preparation",
            "The measured curves could not be used for a search.",
            "Mark the groups that follow an aircraft as Good and choose \"Analyze good groups\". This measures them again and searches with them.",
            ["result.json#/reason_code", "result.json#/events", f"result.json#/coverage/{report}"])

    if reason in {"recording_time_required", "no_supported_events", "no_doppler_events"} and result.get("events") == []:
        review = result.get("review", {})
        excluded = review.get("excluded_event_ids") if isinstance(review, dict) else None
        if isinstance(review, dict) and review.get("user_assisted") is True and isinstance(excluded, list) and excluded:
            add("excluded_events", "No curves are left, because all of them were excluded in the review.",
                "Look at the excluded curves in the original job. If one of them follows an aircraft, correct its mark and analyze again.",
                ["result.json#/reason_code", "result.json#/events",
                 "result.json#/review/user_assisted", "result.json#/review/excluded_event_ids"])
        else:
            add("no_events", "The program looks for a tone that falls while an aircraft flies past. It found none.",
                "Try a longer part of the original recording, in which an aircraft can be heard before and after it passes.",
                ["result.json#/reason_code", "result.json#/events"])

    if reason == "insufficient_independent_events":
        overlap = diagnostics.get("possible_harmonic_overlap")
        count = diagnostics.get("independent_event_groups")
        if (isinstance(overlap, dict) and overlap and count is None
                and "independent_event_groups" in diagnostics):
            add("event_independence", "The matched curves overlap, so they may all come from one flyover.",
                "Try a longer recording in which a second aircraft flies past.",
                ["result.json#/reason_code", "decision.json#/diagnostics/possible_harmonic_overlap",
                 "decision.json#/diagnostics/independent_event_groups"])
        elif count is None and "independent_event_groups" in diagnostics:
            assessment = diagnostics.get("matched_group_overlap_assessment")
            if isinstance(assessment, dict):
                examined, budget = assessment.get("pairs_examined"), assessment.get("pair_budget")
                if (assessment.get("conclusive") is False and assessment.get("exhaustive") is False
                        and type(examined) is int and type(budget) is int
                        and 0 <= examined == budget):
                    base = "decision.json#/diagnostics/matched_group_overlap_assessment"
                    add("event_assessment_limit",
                        f"The program compares the matched curves in pairs, to see whether they come from separate flyovers. It stopped at its limit of {budget} pairs.",
                        "Mark the groups that follow an aircraft as Good and choose \"Analyze good groups\". Then each group is one curve, which leaves far fewer pairs.",
                        ["result.json#/reason_code", "decision.json#/diagnostics/independent_event_groups",
                         base + "/conclusive", base + "/exhaustive",
                         base + "/pairs_examined", base + "/pair_budget"])

    if result.get("candidates") == [] and coverage.get("search_complete") is not None and reason in {
            "no_matching_flights", "partial_flight_coverage", "search_incomplete"}:
        add("no_match", "None of the aircraft that were searched fits the curves.",
            "Recording times are often local times, so convert the start to UTC. If the time is right, choose a larger area. "
            "If that does not help, the aircraft may be a jet, or it may be missing from the flight data.",
            ["result.json#/reason_code", "result.json#/candidates"])
    fit = flyover_fit(result["candidates"][0], result["events"]) if result.get("candidates") and result.get("events") else None
    poor = fit is not None and fit < POOR_FIT
    if poor and reason not in {"work_limit", "invalid_evidence"}:
        add("poor_fit", f"The best fit is {fit} on a scale where 1 is perfect.",
            "Check that the time is UTC and that the area is right. Jets are not searched, so a recording of a jet has no right place in the list.",
            ["result.json#/candidates/0/score", "result.json#/candidates/0/event_ids"])

    count = diagnostics.get("independent_event_groups")
    if diagnostics.get("rests_on_one_flyover") or (
            reason == "insufficient_independent_events" and type(count) is int):
        add("more_events", f"Only {count} flyover{'' if count == 1 else 's'} could be matched with an aircraft.",
            "Try a longer recording in which a second aircraft flies past. Two flyovers together fit far fewer places than one.",
            ["result.json#/reason_code", "decision.json#/diagnostics/independent_event_groups"])

    # Explain measured fit failures only when the saved decision still matches
    # this result and identifies the offending event and policy threshold.
    if reason in {"insufficient_track_support", "inconsistent_event_match", "source_drift_unresolved"}:
        summary = diagnostics.get("candidate_evidence_summary")
        policy = diagnostics.get("policy")
        fits = summary.get("event_fits") if isinstance(summary, dict) else None
        if isinstance(fits, list) and isinstance(policy, dict):
            def measured(value):
                return type(value) in (int, float) and math.isfinite(value)

            for index, fit in enumerate(fits):
                if not isinstance(fit, dict) or not isinstance(fit.get("event_id"), str) or not fit["event_id"]:
                    continue
                event_id = fit["event_id"]
                base = f"decision.json#/diagnostics/candidate_evidence_summary/event_fits/{index}"
                refs = ["result.json#/reason_code", base + "/event_id"]

                if reason == "insufficient_track_support":
                    actual = fit.get("support_fraction")
                    limit = policy.get("min_support_fraction")
                    if (measured(actual) and measured(limit) and 0 <= actual < limit <= 1):
                        add("track_support", f"The flight data cover {actual:.0%} of one matched flyover. At least {limit:.0%} are needed.",
                            "Flight data from another source may cover all of it. A longer recording with a second aircraft can also help.",
                            refs + [base + "/support_fraction", "decision.json#/diagnostics/policy/min_support_fraction"])
                        break

                elif reason == "inconsistent_event_match":
                    rmse, outliers = fit.get("rmse_hz"), fit.get("outlier_fraction")
                    rmse_limit, outlier_limit = policy.get("max_event_rmse_hz"), policy.get("max_outlier_fraction")
                    if measured(rmse) and measured(rmse_limit) and rmse > rmse_limit >= 0:
                        add("acoustic_fit", f"One matched curve is typically {rmse:.1f} Hz away from the tone that its aircraft would cause at this place. The limit is {rmse_limit:.1f} Hz.",
                            "Check that the time is UTC and that the area is right. The right aircraft can also be missing from the flight data.",
                            refs + [base + "/rmse_hz", "decision.json#/diagnostics/policy/max_event_rmse_hz"])
                        break
                    if (measured(outliers) and measured(outlier_limit) and 0 <= outlier_limit < outliers <= 1):
                        add("acoustic_fit", f"In one matched curve, {outliers:.0%} of the points are far from the tone that its aircraft would cause at this place. The limit is {outlier_limit:.0%}.",
                            "Check that the time is UTC and that the area is right. The right aircraft can also be missing from the flight data.",
                            refs + [base + "/outlier_fraction", "decision.json#/diagnostics/policy/max_outlier_fraction"])
                        break

                elif fit.get("drift_at_bound") is True:
                    add("source_drift", "One matched curve fits only if the engine tone itself changes as much as the program allows.",
                        "Look at this curve in the spectrogram. If it jumps to another tone, mark its group as Bad and analyze the good groups.",
                        refs + [base + "/drift_at_bound"])
                    break

    # Coverage and the primary reason can describe different simultaneous limits.
    # The initial unavailable state, before acquisition, is not an archive gap.
    missing = coverage.get("missing_data", [])
    if coverage.get("data_status") == "partial" or missing:
        evidence = ["result.json#/coverage/data_status"]
        if missing:
            evidence.append("result.json#/coverage/missing_data")
        if coverage.get("data_status") == "partial":
            add("missing_data", "The flight index that was used does not cover everything around this time and area.",
                "Use an index that covers the whole day and the surroundings of the area. Or start `dopplergeist serve --online` without your own index, to use the public flight data.",
                evidence)
        else:
            add("missing_data", "The search of some parts of the area failed.",
                "Resume the job to try them again, or choose a smaller area.", evidence)
    elif reason in {"missing_flight_data", "data_unavailable"} and coverage.get("data_status") == "unavailable":
        # The automatic producer also uses data_unavailable for a missing source,
        # too many days and invalid settings. This is not proof of a gap.
        add("data_access_limit", "The search needs flight data and ground heights.",
            "Follow the message of this result, then search again. The curves are not measured again.",
            ["result.json#/reason_code", "result.json#/coverage/data_status"])

    if reason == "work_limit" and coverage.get("search_complete") is not True:
        evidence = ["result.json#/reason_code"]
        if coverage.get("search_complete") is False:
            evidence.append("result.json#/coverage/search_complete")
        add("work_limit", "The time limit ended the analysis before it was complete.",
            "Resume the job. It continues from the last finished step. To give it more time, use a larger --max-runtime. A smaller area needs less time.",
            evidence)
    elif reason == "search_incomplete" and coverage.get("search_complete") is False:
        cause = diagnostics.get("search_incomplete_cause")
        if not isinstance(cause, str):
            cause = None
        if cause != "flight_data_partial":
            because = INCOMPLETE_BECAUSE.get(cause)
            add("incomplete_assessment", "The search was not complete" + (f": {because}." if because else "."),
                _AFTER_INCOMPLETE_SEARCH.get(cause, "If the search stopped early, resume the job. A narrower time or a smaller area leaves less to compare."),
                ["result.json#/reason_code", "result.json#/coverage/search_complete"])
    elif (reason == "finite_search_incomplete" and coverage.get("search_complete") is True
          and isinstance(diagnostics.get("finite_search"), dict)):
        # Completed tile coverage is distinct from assessment of every retained
        # or discarded competitor. The decision checks these separately.
        add("incomplete_assessment", "The whole area was searched, but not every other possible place was compared.",
            _AFTER_INCOMPLETE_SEARCH["flight_paths_not_compared"],
            ["result.json#/reason_code", "result.json#/coverage/search_complete",
             "decision.json#/diagnostics/finite_search"])

    if reason in {"ambiguous_locations", "ambiguous_flight_match"}:
        competitor = diagnostics.get("competing_hypothesis", {})
        if isinstance(competitor, dict):
            separation = competitor.get("separation_m")
            if type(separation) in (int, float) and math.isfinite(separation) and separation >= 0:
                observation = f"The place that fits almost as well is about {separation:.0f} m from the first one."
                evidence = ["result.json#/reason_code", "decision.json#/diagnostics/competing_hypothesis/separation_m"]
                if competitor.get("same_flight_association") is False:
                    observation += " It uses another aircraft."
                    evidence.append("decision.json#/diagnostics/competing_hypothesis/same_flight_association")
                add("competing_hypotheses", observation,
                    "Look at both places in the list. A longer recording with a second aircraft can tell them apart.",
                    evidence)
        if reason == "ambiguous_locations" and "competing_hypothesis" not in diagnostics:
            # A finite-search envelope can reject the combined spatial extent
            # without selecting one competing pair. Its radius is not a pair
            # separation or a calibrated location error.
            envelope = diagnostics.get("finite_envelope")
            policy = diagnostics.get("policy")
            if isinstance(envelope, dict) and isinstance(policy, dict):
                radius = envelope.get("radius_m")
                target = policy.get("target_radius_m")
                indices = envelope.get("included_candidate_indices")
                if (type(radius) in (int, float) and math.isfinite(radius)
                        and type(target) in (int, float) and math.isfinite(target)
                        and radius > target > 0
                        and isinstance(indices, list) and len(indices) > 1
                        and all(type(index) is int and 0 <= index < len(result["candidates"])
                                for index in indices)
                        and len(set(indices)) == len(indices) and 0 in indices):
                    evidence = ["result.json#/reason_code",
                                "decision.json#/diagnostics/finite_envelope/radius_m",
                                "decision.json#/diagnostics/policy/target_radius_m",
                                "decision.json#/diagnostics/finite_envelope/included_candidate_indices"]
                    evidence.extend(f"result.json#/candidates/{index}" for index in indices)
                    add("competing_hypotheses",
                        f"The places that fit almost equally well reach up to {radius:.0f} m from the first one. The limit is {target:g} m.",
                        "Look at these places in the list. A longer recording with a second aircraft can tell them apart.",
                        evidence)

    window = (result.get("recording") or {}).get("time_window")
    if (result.get("candidates") and not poor and result["status"] == "inconclusive"
            and window and window["start_utc"] != window["end_utc"]):
        width = (utc_timestamp(window["end_utc"]) - utc_timestamp(window["start_utc"])).total_seconds()
        add("narrower_search", f"The search allowed a start time range of {duration_text(width)} and the whole chosen area.",
            "If you know the time or the area more exactly, search again with \"Change time or area\" or `dopplergeist search`. Fewer aircraft and places fit then.",
            ["result.json#/recording/time_window"])
    return items


def explain_job(job_dir):
    """Read an existing job; return an additive API envelope without writing it."""
    directory = Path(job_dir)
    result = validate_result(json.loads((directory / "result.json").read_text()))
    decision = None
    limitations = ["These steps can help, but their benefit has not been measured. They do not change this result."]
    try:
        decision = json.loads((directory / "decision.json").read_text())
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        limitations.append("The file decision.json could not be read, so some steps are missing here.")
    return {"schema_version": 1, "job_id": result["job_id"], "status": result["status"],
            "reason_code": result.get("reason_code"), "ranked": False,
            "items": guidance(result, decision), "limitations": limitations}
