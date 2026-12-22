# Evidence-based next steps

The local interface displays next steps below the coverage report for supported
terminal results. Each observation links to fields in that job's saved artifacts.
The job's status, reason, candidates, scores and uncertainty remain unchanged.

## Read an existing job

From an installed checkout, run:

```bash
PYTHONPATH=src python scripts/explain_job.py /path/to/job-directory
```

With the local service running, the same producer is available through:

```bash
curl http://127.0.0.1:8765/api/jobs/JOB_ID/guidance
```

Both operations only read `result.json` and optional `decision.json`. They do not
modify job files, resume checkpoints, search settings or decision thresholds.
The existing job-result contract and `/api/jobs/JOB_ID` response are unchanged.
Old saved jobs do not need migration. Recommendations are derived by the currently
installed guidance code, so their wording can change after a software update.

## Additive representation

The guidance response contains `schema_version: 1`, `job_id`, the saved `status`
and `reason_code` (or null), `ranked: false`, `items`, and `limitations`.
Each item contains `code`, `observation`, `suggestion`, `evidence`, and
`benefit: "unmeasured"`. Evidence references use an artifact name and a JSON
pointer, for example `result.json#/required_fields`. The browser downloads the
artifact; the pointer identifies the relevant field within it.

List order is presentation order, not estimated usefulness. No probability,
expected error reduction or guaranteed successful rerun is supplied. Empty items
mean that no supported suggestion was derived, not that a location is established.
An unreadable optional decision suppresses suggestions that need its diagnostics.
Decision-based guidance requires its status, reason and candidate list to match
the saved result. This prevents an older decision from supplying advice after a
different result was saved.

## Current scope

The reader runs the program on their own computer. Each suggestion is something that
they can do, in ordinary words.

| Saved evidence | Guidance |
| --- | --- |
| Missing recording time and required `time_window` | Add a defensible UTC window for the original recording start. The saved curves are used again. |
| No discovered events for a missing-time/no-events result | Try a longer part of the original recording. |
| No aircraft fits the curves | Check that the time is UTC, then try a larger area. |
| First candidate with a `fit` below 0.5 | Check the time and the area, and say that jets are not searched. |
| No remaining events after user review exclusions | Inspect the original job's excluded curves and correct any mistaken review labels. This is distinct from discovery finding no events. |
| Only one matched flyover, or too few | Explain the matched count and recommend a longer recording with a second aircraft. |
| Measured track support below the saved decision threshold | Identify the affected acoustic event, its support fraction and the recorded policy threshold. |
| Measured acoustic RMSE or outlier fraction above the saved decision threshold | Identify the affected event, offending measurement and threshold. This is a failed association, not a location estimate. |
| Recorded source-frequency drift at its bound | Identify the affected event and report the bounded fit as unresolved. |
| Possible harmonic or reused-ridge overlap | Explain that group independence is unestablished; do not assert aircraft identity. |
| Event-overlap check stopped at its pair budget | Report the pair limit and recommend analyzing the groups marked as Good, which leaves one curve for each group. Do not infer too few flyovers. |
| Saved acoustic observations and an explicit group-preparation failure | Mark the groups that follow an aircraft as Good and analyze the good groups. A clock, data or budget change has no measured benefit for this outcome. |
| Partial required data or explicit missing identifiers | Use flight data that cover the whole day and the surroundings of the area. |
| Unavailable data with a recorded acquisition/configuration limit | Inspect that limit before retrying; unavailability alone does not prove an archive gap. |
| Actual wall-time limit and incomplete search | Resume the job, with a larger `--max-runtime` if needed. |
| Incomplete search/model assessment | Name the main cause (`search_incomplete_cause` in the saved decision) and what can help with it. |
| Inconclusive result with candidates and a start time range | Search again with a narrower time or area, if one is known. |
| Reported competing-hypothesis separation | Preserve both alternatives and report separation and any recorded association difference. |

Coverage advice can coexist with another reason. The initial `unavailable` data
state before acquisition does not by itself trigger a missing-archive claim.
A failed data-access job can receive advice without changing `failed` to an
inconclusive scientific outcome. Other execution failures do not receive generic
retry advice.

This increment does not determine which narrower time window or extra event would
separate competing modes. It does not infer that weak or unmatched acoustic
proposals are confirmed aircraft. It does not perform counterfactuals, rank
suggestions, or recommend ground-truth coordinates or known flight IDs as inputs.

## Verification and remaining work

The focused software regression is:

```bash
PYTHONPATH=src python -m pytest -q tests/test_real_guidance_limits.py
```

It checks the bounded overlap diagnostic using saved measured ridges, with a zero
pair budget, and exercises review exclusions using the actual saved missing-clock
job's event IDs. It also checks evidence pointers, stale-decision suppression,
invalid counters and unchanged saved bytes. These are software controls; no audio,
tracks, location fits or positive/negative localization controls are generated.

Use actual completed real-recording jobs when checking recommendations. Replay the
command above, inspect every cited JSON pointer, and compare the saved result
before and after the API/UI read. Check the browser at desktop and mobile widths.
Do not manufacture job outcomes to stand in for missing real evidence.

One local real reference MP3 job verifies the missing-clock case:
3,600.1845 decoded seconds, 18 ridge records, `needs_input` with
`recording_time_required`. Its unknown-clock result must have one `recording_time`
item and no missing-data item. A second completed real job has partial data and
an incomplete search. It produces both `missing_data` and
`incomplete_assessment`; the primary search reason does not hide the data limits.

Both cases passed API serialization, evidence-pointer resolution and actual
Chromium readback at desktop and mobile widths. Saved result bytes and artifact
downloads stayed unchanged. Delayed guidance responses did not overwrite a later
render of the same job. These checks did not publish the source jobs or modify
their original directories.

A fresh offline job on the publisher-confirmed piston recording
`7C293D_2023-04-22_10-14-18_0_1.wav` retained 27 ridge records and ended with
`unreconciled_discovery_group` before acquisition/search. Its explanation now
contains one `acoustic_preparation` item citing the actual reason, observations
and preparation limitation. The full publisher UTC calendar day is a declared
software-control input; sample-zero error and drift are unverified. The saved
completed result is retained as a licensed compressed fixture. Fourteen focused
checks pass, including absence of advice when its observed/error evidence is
missing. Actual API and Chromium readback at 1440 and 390 pixels show all three
evidence links, no horizontal overflow or page errors, and unchanged result bytes.
This verifies product explanation, not the benefit of changing recording inputs.

The browser verifier now checks guidance on every actual upload or saved-job
readback. `--expect-guidance-code` can require a specific observation. Additional
completed real jobs verified `no_events`, `data_access_limit` and `work_limit`
at desktop and mobile widths, including a reload. The latter two came from fresh
whole-reference uploads with an empty offline cache or a 30-second worker limit.
Every cited field resolved, the visible advice matched the API, and saved evidence
bytes stayed unchanged. Both new uploads also passed HTTP service restart checks.
The runtime control ended an incomplete regional development search; it supplies
no national completion, location accuracy or measured-benefit evidence.

Issue [#63](https://github.com/1337isnot1337/DOPPLERGEIST/issues/63) remains open.
Its acceptance still requires completed real jobs for the remaining reasons and both
positive and negative controls for narrower clocks or additional independent
events. Those controls must preserve settings, the competitor population, work
limits, unsupported alternatives and before/after outcomes. No localization
accuracy or measured benefit follows from this software increment.
