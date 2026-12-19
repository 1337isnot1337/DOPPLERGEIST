# Review-label evaluation protocol

## Purpose and claim boundary

`scripts/evaluate_review_labels.py` turns saved local curve reviews into a
per-event table and a compact summary. It reports **annotation coverage** and
**review agreement** for development. It does not report independent validation,
calibrated accuracy, detector precision/recall or localization error.

The saved labels are human judgments about displayed acoustic curves:

- `confirmed`: the reviewer judged the measured ridge to be a plausible
  moving-tone proposal worth retaining for further review. This does not confirm
  aircraft identity, a flight, a location or an independently observed flyover.
- `false_positive`: the reviewer rejected the proposal as a detector candidate.
  This does not prove that no physical sound existed.
- `unreviewed`: no label was saved. An unreviewed proposal is not a negative
  example and must not be counted as one.

Reviewers see only the proposals that the detector produced. These labels
therefore cannot measure missed aircraft, missed curves below the detector
threshold, or detector recall. That limitation is fundamental; no amount of
additional labeling of the same proposals removes it.

## Protocol for real recordings

### 1. Use a real, frozen corpus

- Use actual recordings only. Do not generate flyover audio, synthetic tracks,
  null recordings or artificial benchmark cases for empirical evaluation.
- Record the source, permission or licence, recording duration and any known
  capture conditions. Establish a defensible recording time separately from file
  modification or upload times.
- Freeze the development and held-out case lists before reviewing or changing the
  detector. A recording, label set or filtering rule changed after inspecting the
  held-out result is development data, not held-out data.
- Do not tune detector settings, flag thresholds, grouping rules or search
  parameters on the evaluation set. Use the development set for that work and
  evaluate the final frozen version on the held-out set.
- A recording without an independent location reference can contribute to curve
  review coverage, but it cannot contribute to localization-error counts.

### 2. Label the curves consistently

- Use the raw audio excerpt as the primary listening evidence. The band-limited
  excerpt is illustrative only and is not used by detection or scoring.
- Inspect the spectrogram crop and the compounded harmonic-group curve before
  assigning a label. Open the full-resolution image rather than judging only a
  card thumbnail.
- Prefer group-level judgments where all ridges in a harmonic group are the same
  physical proposal. The browser applies a group label to each ridge in that
  group. Report both ridge-record counts and unique harmonic-group counts, and
  make clear which denominator a rate uses.
- Write a short note for ambiguous cases: steady tone, engine or machinery noise,
  non-monotonic shape, fragment, overlapping source, clipping, weak support and
  similar reasons.
- Hide or ignore the job's search result and fitted location while assigning curve
  labels. A plausible curve is not evidence for a particular aircraft or place.
- If two reviewers are available, record their labels separately and report
  disagreement. A single-reviewer corpus is still useful development coverage,
  but it cannot support an inter-reviewer agreement claim.

### 3. Report curve-detection metrics as review agreement and coverage

For the frozen corpus, report at least:

- total detected ridge records and unique harmonic groups;
- reviewed, confirmed, false-positive and unreviewed counts;
- review coverage: `reviewed / total`, with unreviewed cases left explicit;
- per-group counts so harmonics do not inflate the proposal denominator;
- gap and non-monotonic flag counts;
- flag/label agreement: of reviewed proposals, how many carried a flag; of
  flagged proposals, how many were reviewed and how many were labeled
  false-positive.

Do not call those ratios precision, recall, sensitivity or false-positive rate.
They describe agreement between one set of human annotations and the saved review
flags. They do not estimate a population error rate because the reviewed set is
not a random or independent sample of all possible sounds.

Shape and gap flags are review aids, not automatic rejection. A maneuvering
aircraft or a changing source frequency can produce a non-monotonic tone. A gap
can be a real fragmented pass or a tracking failure.

### 4. Keep localization evaluation separate

Localization error is a different measurement from curve review. Use only cases
with a defensible recording clock and an independent location reference, and do
not derive search bounds, event windows, frequency bands or flight identities from
the reference.

For every declared case, report the outcome, including:

- accepted locations and their measured error;
- misses where no location was accepted;
- explicit `inconclusive`, `needs_input`, `failed`, cancelled and
  data-unavailable outcomes;
- incomplete search coverage, unsupported motion, missing data and work limits.

Report successful localization counts against the **100 m, 500 m and 1,000 m**
thresholds, with the full eligible-case denominator. Only an accepted result may
count as a successful location; a diagnostic best candidate from an abstention is
not a success. A curve label must not be substituted for independent location
truth, and a location match must not be used retroactively to confirm a curve.

### 5. Report every outcome

Report all benchmark cases, not only successful or interesting ones. Include the
implementation revision, corpus version, detector settings, review protocol,
number of reviewers, number of held-out cases, coverage limits and all misses and
inconclusive outcomes. Preserve previous reports with their original thresholds.
A result from a selected region, an annotation-assisted run or a development job
is not independent nationwide validation.

## Script usage

Run from the repository root with the source tree on `PYTHONPATH`:

```bash
PYTHONPATH=src python scripts/evaluate_review_labels.py \
  --jobs /path/to/jobs \
  --job JOB_ID \
  --output results/review-eval-JOB_ID
```

The output directory must be new. Use `--format json` for only the JSON report or
`--format csv` for only the per-event CSV; the default writes both. The script
does not modify the saved job.

Inputs:

| Path | Required | Use |
| --- | --- | --- |
| `JOB/result.json` | yes | Event records exported in the per-event table. |
| `JOB/event-reviews.json` | no | Human labels and notes. Absent means every event is unreviewed. |
| `JOB/discovery/discovery.json` | no | Harmonic-group proposals and a result/discovery cross-check. |
| `JOB/discovery/event-media.json` | no | Per-event image/audio/ridge paths and group-curve evidence. |

Missing optional artifacts produce warnings, not fabricated evidence. A missing
required `result.json`, unreadable JSON, invalid review labels or an existing
output directory stops with a clear error and exit status 2. Discovery events
that are absent from `result.json` are reported in `artifact_consistency` and are
not added to the exported table.

Outputs:

- `review-evaluation.json`: scope note, summary counts, coverage, consistency,
  warnings, per-event records and per-group counts.
- `review-events.csv`: a flat per-event table with the same event set, quality
  fields, flags, labels, media paths and group evidence.

The JSON is compact by design: it retains quality values, media metadata and
group evidence, but not the measured ridge samples themselves. It also echoes the
job status, reason code and the job result's own search/data coverage separately
from this tool's annotation coverage.

## Interpreting the output

### Summary

`summary.total_events` is the number of ridge records in `result.json`. The
review counts are:

- `reviewed`, `confirmed`, `false_positive`, `unreviewed`;
- `flagged`, the number of events with a gap or non-monotonic review flag;
- `review_agreement`, the explicit flag/label cross-tabulation;
- `groups`, aggregate group-level counts.

`review_agreement` fields name their denominator:

- `reviewed_flagged`: reviewed events carrying any flag;
- `reviewed_flagged_fraction`: `reviewed_flagged / reviewed`;
- `flagged_reviewed`: flagged events with any label;
- `flagged_reviewed_fraction`: `flagged_reviewed / flagged`;
- `flagged_false_positive`: flagged events labeled false-positive;
- `flagged_false_positive_fraction`: `flagged_false_positive / flagged`;
- `flagged_false_positive_fraction_of_reviewed_flagged`:
  `flagged_false_positive / flagged_reviewed`;
- `unflagged_false_positive` and `unflagged_false_positive_fraction`: the
  corresponding cells for reviewed events without a flag.

These are descriptive fractions. The script does not attach confidence intervals
or treat them as probabilities. A fraction with a zero denominator is `null`.

### Per-event fields

Each JSON event contains:

- `event_id`, `harmonic_group_id`, `start_s`, `end_s`, `duration_s`,
  `band_hz` and `ridge_points`;
- `quality`, containing the quality fields saved for that event;
- `flags`, containing `gap`, `gap_count`, `max_gap_s`, `gap_threshold_s`,
  `non_monotonic`, `reversal_count`, `flagged` and `reason`;
- `review`, containing `label`, `note` and `updated_utc`;
- `media`, containing `record_present`, image/audio/band-audio/ridge paths and
  whether each indexed file exists on disk;
- `group_evidence`, containing the discovery proposal and group-curve media when
  available.

The gap threshold mirrors the browser: `max(0.5 s, min(1.5 s, 2 × hop_s))`,
falling back to 1.0 s when the event has no usable hop. The non-monotonic flag
requires at least eight ridge points and uses the same median-smoothed direction
changes as the UI. `reason` is `gap` when both flags apply because the browser
shows the gap warning first. Neither flag is a false-positive label.

### Coverage

`coverage.files` records which optional inputs existed. `coverage.events` and
`coverage.groups` report review, media and group-evidence coverage.
`coverage.media_files` counts unique indexed files and whether they are present on
disk. A high reviewed fraction with missing media still means the evidence for
those labels may be incomplete; report that limitation.

### Per-group counts

Use `per_group` for a harmonic-proposal denominator. Each row reports
`total_events`, `reviewed`, `confirmed`, `false_positive`, `unreviewed`,
`flagged`, `gap_flagged`, `non_monotonic_flagged`, review and flag fractions,
media coverage and whether group proposal/media evidence exists. Do not add group
rates to ridge rates or present one as the other.

### Consistency and warnings

`artifact_consistency` compares the result and discovery event IDs, reports
conflicting records and lists review labels that refer to events absent from
`result.json`. `warnings` repeats material coverage gaps in plain language.
Warnings do not change the counts. Review labels for unknown event IDs are
excluded from the table and counted as orphan labels.

## Reporting template

Keep curve review and localization in separate tables:

| Curve review | Value |
| --- | --- |
| Real corpus / frozen cases | |
| Ridge records / harmonic groups | |
| Reviewed ridges / groups | |
| Confirmed ridges / groups | |
| False-positive ridges / groups | |
| Unreviewed ridges / groups | |
| Reviewed events with a flag | |
| Flagged events reviewed / false-positive | |
| Reviewers | |
| Missing media or artifact mismatches | |

| Localization | Value |
| --- | --- |
| Eligible real cases | |
| Accepted locations at <= 100 m | |
| Accepted locations at <= 500 m | |
| Accepted locations at <= 1,000 m | |
| Misses | |
| Inconclusive / needs-input | |
| Failed / cancelled / data unavailable | |
| Incomplete coverage or unsupported motion | |

## Remaining limits

- Labels are conditional on the detector's proposals and cannot establish missed
  detections, coverage of all aircraft or detector recall.
- Labels are human annotations, not independent ground truth, aircraft identities,
  calibrated probabilities or localization measurements.
- Single-reviewer labels have unknown repeatability. Multiple reviewers can still
  disagree about weak, fragmented or non-monotonic tones.
- Reviewers may be influenced by the displayed proposal and UI grouping. Record
  whether labels were assigned without seeing search results.
- Gap and shape flags are review aids. Treating a flag as a rejection would be a
  detector change that requires separate development and held-out evaluation.
- The metadata-only test fixture in `tests/test_review_evaluation.py` checks
  software behavior, not detector quality or real-world accuracy.
- No result in this protocol establishes independent nationwide real-audio
  validation or an accepted real-recording location.
