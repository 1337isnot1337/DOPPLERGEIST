# Local upload workflow

The current location goal accepts up to **1,000 m error**, with **100–500 m or better preferred**. True benchmark error and uncalibrated model sensitivity remain separate. Historical reports below retain their original 100 m thresholds.

The [real-world data policy](../AGENTS.md#real-world-data-only) stops new synthetic
data generation, tests, benchmarks, and replays. New validation uses real
recordings and measured trajectories. Historical results retain their original
scope and limitations.

The automatic product path is separate from the historical research `run` and
`measure` commands. Uploads supply audio, an optional defensible UTC window for
**sample zero**, and a declared country profile (US/CONUS by default, Germany,
Spain, metropolitan France including Corsica, Italy, or any other country in
[COUNTRIES.md](COUNTRIES.md)).
An optional rectangle narrows that profile. Event windows, frequency
bands, flight IDs and ground-truth coordinates are not upload inputs.

Launch the local interface after installing the project:

```bash
dopplergeist serve --jobs jobs --online --max-runtime 14400 --port 8765
```

Open `http://127.0.0.1:8765`. The same persistent directory must be supplied after
restarting. Each upload gets a new job ID and its own original file, normalized
request, provenance, intermediate diagnostics, result and worker log. Completed
jobs are read back without rerunning. Stopping the
service cancels its running and waiting jobs, and their message says that the
service was stopped. After a crash, the next start marks unfinished jobs as failed.
No job is silently replayed. Stopping preserves partial artifacts. After
whole-recording discovery finishes, the job writes an atomic `resume.json`.
Use **Resume job** to continue a stopped job with that checkpoint. Completed
audio discovery is reused, as are valid completed search tiles; a partially
processed stage or tile is repeated. Input, detector and checkpoint integrity
are checked before reuse; incompatible search checkpoints fail explicitly.
Stopping before discovery completes cannot resume from that stage.

To try another recording time or area, use **Add the recording time** or
**Change time or area** on a finished job, or `dopplergeist search JOB_ID`. This
creates a new job that reuses the saved upload, curves and reviews, so nothing is
uploaded or measured again. The original job does not change. Options that you
leave out keep their saved values. If the saved audio analysis cannot be verified,
for example because an upgrade changed the detector, the new job says so and
measures the saved upload again. Review marks then stay with the original job.

**Delete job** and `dopplergeist delete JOB_ID` remove a stopped job with its recording,
results and reviews. This cannot be undone. A job whose curves you reviewed and analyzed
again supplies the audio of the later job, so delete the later one first.

Completed scored fine-grid pieces are also saved and reused when their scoring and
retention evidence match. Fine-stage checkpoint reuse currently requires the
same effective search worker count; use a new output directory if that count
must change after fine checkpoints have been written.

To back up or move a complete job, stop it, wait for its terminal status and
worker exit, then copy its entire job directory. If a service owns the store and
you cannot confirm the worker has exited, stop the service cleanly after its other
jobs finish before copying. Do not copy a live retention SQLite file with `cp`
or `rsync`: the database and its journal can change during the copy. SQLite's
online backup can produce a consistent database snapshot, but it does not also
freeze the job's independently changing JSON and tile files, so it is not by
itself a consistent full-job backup.

Saved searches from the November 3 `225bf6b` scorer have a compatible upgrade
path to the faster staged scorer. Resume retains their completed scores and
tile files, archives the previous search and identities, and processes only
unfinished work. Input, event, runtime and model checks still reject unsupported
transitions; the upgrade does not make an inconclusive result conclusive.

The server binds to loopback by default. For Docker bridge networking, use
`--host 0.0.0.0` and publish the same port on the host's loopback address; see
[Docker setup](DOCKER.md). The local Host/Origin checks remain enabled.
It runs one analysis process at a time, accepts up
to four pending jobs, limits uploads to 100 MiB by default, and limits analysis
to four hours by default. Set `--max-upload-mb` and `--max-runtime` to change these
operator limits. Cancellation terminates the analysis process group, including
decoders. No API credentials or paid service are required by the local service.
`--online` enables public flight and terrain downloads into `~/.cache/dopplergeist`
when a job has a defensible recording time. Each day of flights takes about 5 GB, and its first search can take an hour; no automatic
disk-space limit is currently enforced. Adjust `--max-runtime`
for your system. Omit `--online` and supply `--config operator.json` to use
preconfigured offline data. An unconfigured backend reports missing data.

For a short search in one region, you can try an overview index. Put
`{"flight_index_scope": "overview"}` in the JSON file passed to `--config`.
This reduces work on the first search by decoding fewer traces. It saves no
download time. A flight can pass between samples, so an overview alone gives
partial data and an inconclusive result. Set the option to `"daily"` or omit
it for a full pass over the same archive. An existing daily index takes
priority in both modes. An explicit `flight_indexes` list still takes
precedence over archive acquisition.

CLI equivalents. A running `serve` keeps its jobs folder to itself, so `analyze`,
`search` and `resume` use another one here:

```bash
dopplergeist analyze recording.mp3 --jobs cli-jobs --online --max-runtime 14400 \
  --start-utc "$RECORDING_START_UTC_MIN" --end-utc "$RECORDING_START_UTC_MAX" \
  --time-source 'Your evidence for this recording time'
dopplergeist search JOB_ID --jobs cli-jobs --start-utc "$RECORDING_START_UTC_MIN" \
  --end-utc "$RECORDING_START_UTC_MAX" --time-source 'Your evidence for this recording time'
dopplergeist jobs --jobs cli-jobs
dopplergeist job JOB_ID --jobs cli-jobs
dopplergeist job JOB_ID --jobs cli-jobs --watch --interval 10
dopplergeist cancel JOB_ID --jobs cli-jobs
dopplergeist resume JOB_ID --jobs cli-jobs
# For a job of the running service:
dopplergeist cancel JOB_ID
dopplergeist resume JOB_ID --server-url http://127.0.0.1:8765
dopplergeist job JOB_ID --jobs jobs --watch
```

Use `analyze --country DE` or the upload form's country selector for Germany.
The API equivalent is `"search":{"country":"DE"}`; normalized requests record
`"coverage":"germany"`. The same country, CRS and receiver mask apply to coarse
search, parallel workers, fine grids and continuous refinement. See
[country profiles](COUNTRIES.md) for boundary acquisition, offline use and limits.

For metropolitan France including Corsica, use `analyze --country FR`, the France
browser option, or `"search":{"country":"FR"}` in the API. Requests normalize to
`"coverage":"france"` and use `EPSG:2154` (Lambert-93). The profile is a bounding
envelope without a country polygon; use independently justified `--bounds` for
a regional search. Overseas territories are outside this profile.

For Italy, use `analyze --country IT`, the Italy browser option, or
`"search":{"country":"IT"}`. Requests normalize to `"coverage":"italy"` and use
`EPSG:7794` (RDN2008 / Italy zone, E-N). The envelope covers the mainland,
Sicily, Sardinia and Lampedusa without a country polygon, so it also contains
sea and border areas of neighboring countries; use independently justified
`--bounds` for a regional search.

`analyze` prints the job ID and a monitor command to standard error as soon as
the upload is queued, then shows its progress there. Search progress is based on completed grid work and is
persisted after a 2.5 percentage-point increase or at least every 15 seconds
when another tile completes. A single long-running tile cannot report partial
work it has not completed. The CLI and upload UI hide the percentage when an
active job's status has not refreshed for 60 seconds; the job may still be
processing.
`job --watch` shows the same progress line as `analyze`. With `--counters` it reports
the status-file progress field, the count/rate of matching coarse and fine search filenames, the newest matching
file modification age, and the job status-file age on standard error. These are
unverified filesystem indicators: the watcher does not validate payload hashes
or retention evidence, and the file-count rate is not a completed-work rate or
ETA. Coarse split-marker counts and rates show recorded subdivisions, not the number of
pending leaves or evidence that the search is converging. Remotely staged work
appears after it is imported. Pressing Ctrl-C stops the watcher without
cancelling the analysis.

Direct `analyze`, `search` and `resume --jobs` print a short summary in a terminal
and the complete result as JSON when the output goes to a pipe or a file. Use
`--json` to get JSON in a terminal too. `job` and `jobs` use the same output rules.
Commands that run a local analysis and `job --watch` exit with status 1 for a
failed job or 130 for cancellation. A plain `job` lookup can read a failed job
successfully. The analysis commands exit 0 for
`succeeded`, `needs_input`, or `inconclusive`: a zero exit status means the
command completed, not that a location was established. Automation must inspect
the JSON `status`. A server-side resume only requests that the job be queued;
check the job result separately.

Direct `analyze` accepts up to 100 MiB by default. Set `--max-upload-mb 250`,
for example, to allow a larger local recording. The `serve` command has its own
`--max-upload-mb` setting for uploads through the local web interface.

`cancel` sends the cancellation request to the local service at
`http://127.0.0.1:8765`. If `serve` uses a different port, pass its base URL with
`--server-url`. The service must be running and managing the job directory.
For a job started by direct `analyze` or `resume --jobs`, use
`cancel JOB_ID --jobs PATH`. It writes the cooperative cancellation marker
without opening a second manager; the active worker stops at its next
cancellation check, so it may finish its current tile first. This path requires
an active manager to own the job directory. The service API path instead stops
the worker process group promptly and returns the terminal job result.
When `serve` owns the job-store lock, use the same `--server-url` option with
`resume`; it prints the queued result after the service accepts the request.
Monitor it with `job --watch` and the service's `--jobs` directory. Without
`--server-url`, `resume --jobs` runs directly against a job store and requires
that no service currently owns its lock.

The UTC window bounds the recording start, not the event occurrence or upload.
Keep it as short as you can defend: with one flyover, a minute already lets [wrong places fit](../benchmarks/LIVERMORE.md#how-exact-the-start-time-has-to-be).
Missing time is a required-input result. Scores are ranking statistics, not
probabilities. Sensitivity radii must not be described as calibrated confidence.
An inconclusive result may retain candidate hypotheses for inspection. The first
ranks often hold neighbouring points of one flyover, so the browser and the
terminal also list the best place of other aircraft, and places of the same
aircraft that are more than 1 km apart. US aircraft are named by registration,
worked out from the transponder address. In the browser an aircraft links to its
track of that day on adsb.lol, which is contacted only when the link is opened.

The form shows the time window in your local time zone under the UTC fields.
Changing the time zone on your computer changes this preview only.

The numbers on the map match the list of places. Colours compare each score
with the highest score. For jobs that report support per matched group, the
page also gives an average score per flyover. It counts curves from the same
harmonic group once. A displayed average below 0.50 for the first place turns
every point red. This warning affects only the display. It changes neither
the ranking nor the decision.

## Curve evidence and local review

Automatic jobs write one media record per discovered ridge in `discovery/`:

- `{event_id}.png`: a spectrogram crop with the measured ridge overlaid, drawn
  the first time it is viewed;
- `{event_id}.csv`: the measured ridge points;
- `event-media.json`: an index of the generated media and any per-event render
  errors, including one compounded group-curve image per harmonic group;
- `overview.png` and `overview.json`: the full-recording display spectrogram and
  its time/frequency axes; curves are overlaid by the browser as SVG;
- `{event_id}-audio.wav` and `{event_id}-band.wav`: bounded listening excerpts,
  generated **on demand** from the preserved high-rate recording.

Drawing one crop per ridge used to take longer than detection. The browser now
requests `GET /api/jobs/{id}/events/{event_id}/image`, which draws the crop from
`discovery/intake_high`, saves it and returns the same file afterwards. To save
every crop during the analysis instead, pass `analyze --plot-event-details` or set
`"plot_event_details": true` in the operator configuration.

New analyses no longer write every per-event WAV during discovery. The browser
shows **Generate audio excerpts** on each event that has none; the clip is
created from `discovery/intake_high` and added to the media index. Existing jobs
with clips keep them. The raw excerpt is the primary listening evidence; the
band-limited excerpt is not used for detection, scoring or acceptance. A
media-rendering failure is recorded in `event-media.json` and does not fail the
analysis. Jobs analyzed before this feature show the measured ridge chart and
data, with a note that media generation requires a new analysis.

The spectrogram crop uses the event's own detector window when the discovery
producer recorded it, so high-band proposals are not replotted with
the low-band 2 s window. The display is oversampled to at most 400 time columns
with a 0.05 s minimum hop; this adds visual detail, not detector information.
A dashed polynomial curve through the measured points is drawn as an
**approximate display fit** where at least six points are available. It bridges
gaps visually, is never used for matching/scoring and is not a measured sample.
Exact duplicate ridges emitted by overlapping discovery windows are removed
before search; the dropped IDs are recorded in `provenance.duplicate_event_ids`.
The saved plot geometry, window, hop, gap threshold and column count are stored
in `event-media.json`, and the card caption reports them. Click a crop to open
the full-resolution image in the browser rather than judging the card thumbnail.
Large recordings start with their harmonic groups collapsed; each group has a
chevron and the section has **Collapse all groups** / **Expand all groups**.
Group review remains available while a group is collapsed, so a whole cluster
can be marked false positive without expanding every ridge.

Each expanded harmonic group starts with a compounded curve drawing of every
measured ridge in that group over its full observed duration, before the individual
event cards. The drawing
uses a log frequency axis when the group spans more than about 8× in frequency,
and it breaks each ridge at its measured gaps. Individual cards follow with
their own spectrogram crops.

The group header exposes the recorded group evidence when present: shared
observation fraction, rational harmonic support, time overlap, frequency span,
flagged-ridge count, plausibility score, grouping basis and source-multiplicity
state. These are report-only heuristics, not probabilities or acceptance gates.
Groups can be sorted by time, most flagged, plausibility or ridge count; the
choice is stored in the browser. A warning appears for very wide or weakly
shared groups, but it never hides the group automatically.

Cards also flag measured-ridge discontinuities (gaps greater than the detector
hop, capped to 0.5–1.5 s) and non-monotonic direction. The line is broken at
those gaps, and a **Hide flagged shapes** filter is available. Gap and direction
flags remain review aids; a changing source frequency can produce a
non-monotonic tone. A single straight, constant-speed pass, however, has a
monotonic received-frequency curve, so a sustained U-turn or a clearly increasing
ridge is marked as an invalid shape. The search still uses marked ridges. Mark
them **False positive** and analyze again to leave them out.

The browser's primary review unit is the harmonic group. Each group has two
independent labels: `real_curve` (`good`, `bad`, or unreviewed) and `target`
(boolean, valid only for a good curve). Labels are stored in
`group-reviews.json` in the job directory. They are annotations and never change
the source job's scores, candidates, status, coverage or displayed location.
When a job has no group-review file, the UI seeds the group state from the older
per-ridge `event-reviews.json` labels: all ridges confirmed → good, all false
positive → bad, mixed/unreviewed → unreviewed. The old per-ridge labels remain
readable and exportable.

The full-recording spectrogram is the review background.
`discovery/overview.png` is a display-only full-recording spectrogram generated
from the preserved 24 kHz intake, with a 40–8000 Hz log frequency axis and a
0.5 s display hop. `discovery/overview.json` records the image dimensions,
time/frequency axes and scale. The browser draws every measured group curve over
the image as a high-contrast SVG polyline: group colors are stable, bad groups
are dimmed, the selected group is white, and target groups carry a star. The
viewer scrolls horizontally and keeps the frequency axis visible. The overview
is display evidence, not a measurement surface; the per-event crops remain the
detailed spectrograms.

**Analyze good groups** creates a new job from the preserved original upload.
The new request records `reviewed_groups` (the good group IDs, source event IDs,
measurement window/band and target flags) and `review_source_job_id`. For each
good group the program measures the group's dominant high-quality fundamental
cluster. A raw group gets the documented 30 s time and 10% band measurement
margins; an already-reviewed event keeps its existing window and band so
chained reanalyses do not compound them. Bad groups are excluded. The re-measured events are searched together, so real
non-target groups also constrain the shared recording clock and receiver
location, while `target` groups identify the moments the reviewer cares about.
The search still excludes jets and unknown aircraft; a good group whose best
track is a jet remains a coverage limit. The new job reports `group_review` with
the measured event IDs and target IDs. The source job and its result remain
unchanged. This is a user-assisted analysis, not an automatic result and not
independent validation.

The group list shows the group label, time, band, ridge count, quality warnings
and the two controls. Group-level review is the primary path; individual cards
retain the measured ridge, quality, gap and shape evidence but no longer carry
the primary review controls. Clicking a group row opens a zoomed focus dialog
with the frequency and time labels kept, high-contrast measured curves, a target
star, previous/next navigation and the group controls. The service renders a
local high-resolution crop from the preserved decoded samples on first use
(linear frequency axis over the group band, 1200×600, cached under
`review-crops/`). A reanalysis job resolves the samples through its
`review_source_job_id`, so it does not duplicate the recording. If decoded
samples are unavailable, the dialog falls back to a crop of
`discovery/overview.png`. The main full-width overview remains unchanged.

The table supports selecting two or more groups and **Merge selected**. A merged
group is one persistent review/search unit with a deterministic
`merged-<hash>` ID; its row shows member count, union time/band and ridge count,
one color and one review/target state. Member rows are hidden while merged and
**Unmerge** restores them. Merges live in `group-merges.json`. Reanalysis expands
a good merged group to all member events and still measures the dominant
fundamental cluster, while reporting the union time and band as
`merged_band_hz`. A merged group whose members are unrelated therefore remains
measurable without hiding the combined extent.

The focus dialog also carries a **Manual Doppler line** panel with sliders for
`f0_hz`, `speed_mps`, `slant_range_m` and `cpa_receive_s`, bounded to the group
time and band. It draws the monotonic `geometry.straight_doppler` curve over the
zoom and reports its median residual against measured ridge samples. **Auto from
measurement** fits the straight-pass model to the longest ridge in the group's
lowest-frequency cluster (bounded, multiple-start Levenberg-Marquardt) and shows
the fit RMSE; a poor fit warns that the group may contain a turn or unrelated
ridges. **Use this line** persists the parameters in `manual-lines.json` and
marks the group good; reanalysis uses the line instead of `audio.measure` and
labels the event `manual_line: true`. This is explicitly user-assisted; the fit
is a review starting point, not a new measurement or independent evidence.

The **Download review summary** link exports JSON
or CSV with event/group metadata, quality fields, shape flags, both label sets,
merged group IDs, manual-line parameters and media paths.

When a job is a user-assisted re-analysis, the UI shows an **Excluded by review**
panel built from the source job for the older per-ridge flow: excluded event IDs,
times, bands, group IDs, labels and notes, plus a link back to the source job.
The newer group flow shows a **Reviewed curve groups** notice with the source
job, good-group count and target count. The panels are unavailable if the source
job cannot be read, and the current job’s result is unchanged.

The older per-ridge **Re-analyze without N false positives** endpoint remains
available for saved jobs and API clients: it starts a new job with
`excluded_event_ids` and `review_source_job_id`. The browser's primary flow uses
`POST /api/jobs/{id}/reanalyze-groups` instead.

## HTTP surface

- `GET /api/capabilities`: declared coverage, upload/work limits, and whether a flight provider and online acquisition are configured.
- `GET /api/jobs?limit=20`: the newest saved jobs (1 to 200) as
  `{"jobs": [...]}`, each with its file name, submission time, status, duration,
  recording time and area. Events and candidates are left out.
- `POST /api/jobs`: raw audio bytes with `Content-Type: application/octet-stream`,
  `Content-Length`, optional `X-Filename` (percent-encoded; saved as the job's display name), and `X-Dopplergeist-Request` containing
  the shared request JSON **without** `audio_path`. The server saves the upload
  and sets that path. Returns HTTP 202 and a shared queued `JobResult`.
- `GET /api/jobs/{id}`: the current shared `JobResult`, with the saved `filename`,
  `submitted_at`, `places`, `aircraft` and `events_version` added for display. Send that version back as
  `?known_events=VERSION` to leave out `events` while they are unchanged.
- `POST /api/jobs/{id}/cancel`: cancel a queued/running job; terminal jobs remain.
- `DELETE /api/jobs/{id}`: delete a stopped job with its recording, results and reviews.
- `POST /api/jobs/{id}/search`: search a stopped job's recording again in a new job.
  JSON body with optional `time_window` and `search`, in the same form as the
  upload request; omitted fields keep the saved values, and `"time_window": null`
  removes the saved time. Returns HTTP 202 and the
  new queued job. The source job does not change.
- `POST /api/jobs/{id}/resume`: explicitly continue a stopped job with a valid completed audio checkpoint.
- `GET /api/jobs/{id}/artifacts`: relative file paths, byte counts and
  `mtime_ns` values used for cache-busted media URLs.
- `GET /api/jobs/{id}/artifacts/{path}`: download one artifact. Private operator
  configuration is excluded. Paths cannot escape the job directory. PNG, SVG,
  WAV, MP3, FLAC, M4A and OGG artifacts are served inline; other files download.
  Single byte ranges are supported, so audio players can seek.
- `POST /api/jobs/{id}/events/{event_id}/audio`: generate that event’s raw and
  band-limited WAVs from `discovery/intake_high`. Optional JSON body
  `{"overwrite": false}`. Returns `{"audio": {...}}`; updates the media index.
  Returns an explicit error if the preserved high-rate recording is unavailable.
- `GET /api/jobs/{id}/reviews`: saved `confirmed` / `false_positive` labels and
  optional notes for this job.
- `POST /api/jobs/{id}/reviews`: JSON body
  `{"label":"confirmed|false_positive|unreviewed","event_ids":["..."],"note":"optional"}`.
  The label applies to every listed event. Unknown event IDs or labels are
  rejected. This changes annotations only, never the result file.
- `GET /api/jobs/{id}/review-export?format=json|csv`: read-only review summary
  with event/group metadata, labels, quality, flags and media paths.
  An image path is empty until that curve's image has been drawn.
- `POST /api/jobs/{id}/reanalyze`: start a new user-assisted job that excludes
  every curve currently marked `false_positive`. Returns the new queued job.
  Requires at least one false-positive label.
- `GET /api/jobs/{id}/group-reviews`: group-level `real_curve` and `target`
  labels, seeded from per-event labels when no group-review file exists.
- `POST /api/jobs/{id}/group-reviews`: JSON body
  `{"group_id":"...","real_curve":"good|bad|unreviewed","target":true|false,"note":"optional"}`.
  Merged group IDs are accepted.
- `GET /api/jobs/{id}/group-merges`: merged group records, if any.
- `POST /api/jobs/{id}/group-merges`: JSON body `{"member_ids":["...","..."]}`;
  returns the updated `schema_version: 1` document with deterministic merged IDs.
- `POST /api/jobs/{id}/group-merges/unmerge`: JSON body `{"merged_id":"..."}`;
  removes the merge and restores the member groups without changing their labels.
- `GET /api/jobs/{id}/manual-lines`: persisted user-assisted straight-pass lines.
- `POST /api/jobs/{id}/manual-lines`: JSON body
  `{"group_id":"...","line":{"f0_hz":...,"speed_mps":...,"slant_range_m":...,"cpa_receive_s":...}}`
  to save, or `{"group_id":"...","line":null}` to clear. The line is validated
  against the group time/band and must be a monotonic subsonic straight pass.
- `GET /api/jobs/{id}/group-spectrogram?group_id=...`: render (or reuse) a
  high-resolution linear-frequency crop for a raw or merged review group.
  Returns the image path under `review-crops/`, dimensions, exact start/end,
  frequency range, scale, window/hop and source (`intake_high` or `intake`).
  Uses the source job's decoded samples for a user-assisted reanalysis. The
  browser falls back to the overview crop if this endpoint is unavailable.
- `POST /api/jobs/{id}/reanalyze-groups`: create a new job that re-measures the
  good groups and searches them. Requires at least one good group; merged groups
  produce one reviewed entry and manual lines replace audio measurement.

Upload example (header metadata uses actual JSON, not a string-encoded file):

```bash
curl -H 'Content-Type: application/octet-stream' \
  -H 'X-Dopplergeist-Request: {"schema_version":1,"search":{"coverage":"conus"}}' \
  --data-binary @recording.mp3 http://127.0.0.1:8765/api/jobs
```

The historical checks in `tests/test_service.py` cover HTTP transport, original
preservation, state readback, cancellation, interrupted jobs, path restrictions,
and input validation. They do not establish scientific localization accuracy.
Automatic CI checks installation, source compilation, CLI help, and packaged
assets without generated data.

### Verify the complete HTTP pipeline

`scripts/verify_upload_http.py` submits a real recording to a local service and
checks the saved inputs, stage outputs, terminal decision and persisted result.
Use `--require-full-pipeline` to require acquisition, search, refinement and
decision evidence as well as intake/discovery, with at least one returned
candidate. A correctly handled missing clock or empty search cannot pass this
stronger operational check.

For a regional run, pass `--bounds WEST SOUTH EAST NORTH` using independently
justified WGS84 longitude/latitude bounds. The verifier records these bounds in
the actual upload request; omitting the option searches the full CONUS area.

```bash
python scripts/verify_upload_http.py \
  --audio path/to/real-recording.mp3 \
  --operator-config operator.json \
  --start-utc "$RECORDING_START_UTC_MIN" \
  --end-utc "$RECORDING_START_UTC_MAX" \
  --time-source 'Evidence establishing the recording-start interval' \
  --expect-status inconclusive --require-full-pipeline \
  --output results/new-real-http-run
```

Declare the expected outcome before running. An expected `inconclusive` result
can verify that every stage ran; it does not establish a supported location.
It can pass with incomplete search coverage; the result retains those limitations.
Use `--expect-status succeeded` when testing that acceptance requirement, then
evaluate location error against an independent reference after the run. The
verifier reports operational verification and `supported_decision` separately.
It counts independent harmonic groups separately from their ridge records.

### Verify runtime limits, cancellation and restart

`--timeout-s` bounds the entire verification. `--job-max-runtime-s` separately
bounds the actual worker. It defaults to `--timeout-s` for existing callers.
Allow time for service startup, upload, terminal readback and shutdown when testing
a worker limit. A verifier timeout does not count as an observed `work_limit`.

```bash
python scripts/verify_upload_http.py \
  --audio path/to/real-recording.mp3 --operator-config operator.json \
  --start-utc "$RECORDING_START_UTC_MIN" --end-utc "$RECORDING_START_UTC_MAX" \
  --expect-status inconclusive --expect-reason work_limit \
  --job-max-runtime-s 30 --timeout-s 180 --verify-restart \
  --output results/new-real-runtime-control
```

Use a recording and budget that actually reach the intended limit. A different
terminal outcome fails the declared expectation and remains in the output.
For an API cancellation control, use `--cancel-at-stage discovery` with
`--expect-status cancelled`. The verifier waits for that actual running stage
before it sends the cancellation request. It fails if the job finishes first.
The cancellation response and terminal result must both confirm `cancelled`,
even when a Python caller uses `expect_status=None`.

`--verify-restart` stops the verifier's service, starts a new service over its
completed job, and reads the result and original audio through HTTP again.
It checks unchanged saved result bytes and original audio. A cancellation control
also repeats cancellation after restart and requires the terminal result to stay
unchanged. These operations affect only the new verification directory.

To exercise unavailable data, supply a new empty cache with `offline: true` and
a recording-start window. Preserve the actual `data_unavailable` outcome;
do not replace it with a successful result. These terminal controls do not satisfy
`--require-full-pipeline` or establish a supported location.

Python callers can pass `expect_status=None` to observe any terminal outcome.
All input, artifact and stage checks still apply, including
`require_full_pipeline=True` when requested. The CLI requires `--expect-status`.
The optional Python arguments are `job_max_runtime_s=None`,
`cancel_at_stage=None` and `verify_restart=False`.

### Verify guidance in the browser

The browser verifier checks actual guidance at desktop and mobile widths. It
compares each observation, suggestion and evidence link with the API response.
Every evidence pointer must resolve in the saved result or decision artifact.
Downloaded evidence must match the saved bytes, which must remain unchanged.

```bash
python scripts/verify_real_upload_browser.py \
  --saved-job path/to/completed-real-job --source src \
  --expect-status inconclusive --expect-reason no_supported_events \
  --expect-guidance-code no_events \
  --output results/new-real-guidance-readback
```

Repeat `--expect-guidance-code` to require several observations. Use `work_limit`
for a completed runtime-limit case and `data_access_limit` for an unavailable-data
case with a recorded acquisition limit. The saved job is copied before readback.
No job is resumed and no result is manufactured. The check preserves the saved
status, candidates and scores. Issue #63 still requires real positive and negative
counterfactual controls before it can claim measured guidance benefit.

## Provider and search configuration

`--online` requires no JSON configuration: it uses the per-user cache and public
providers automatically. For a different cache location, existing indexes, or
custom budgets, provide an operator config with `--config`; `--online` enables
network acquisition while retaining the configured cache path. An unknown setting is
an error. Relative paths start at the folder in which you run the command. Users upload
audio without choosing trajectory files. The acquisition path delegates to
`data_access.acquire_inputs`:

```json
{
  "cache_root": "/absolute/path/to/dopplergeist-cache",
  "offline": false,
  "terrain": {},
  "search_workers": 12,
  "search_budget": {
    "spacing_m": 1000,
    "tile_cells": 32,
    "top_k": 100,
    "refine_spacing_m": 100
  }
}
```

This acquires public ADSB.lol all-type daily archives and Copernicus terrain/geoid
inputs, then reuses their indexed cache. It can require substantial disk space and
time. `offline` defaults to true; online retrieval is an explicit operator choice.
`search_workers` is an optional positive integer for coarse-search processes;
omit it to use one fewer than the available logical CPUs. More workers increase
memory use. Custom terrain providers currently search serially.
No hidden account credentials or paid fallback are used. The default acquisition
budget is three UTC archive dates, including propagation guards and the full recording (`max_acquisition_days`); wider recording windows need
a narrower defensible input or an explicit operator budget change. Do not put
credentials in this configuration.

For existing offline data, supply `flight_indexes` (paths to Worker 2 FlightIndex
SQLite files). Terrain may use the cached provider options (`geoid_path`,
`adopt_existing`) or a declared local override: `{"rasters":["/dem.tif"],
"geoid_raster":"/geoid.tif"}`. The historical `{"constant_m":0}` terrain override
does not establish real terrain or altitude-datum accuracy. Its result retains
that limitation for real recordings.
Local overrides require prebuilt indexes and retain their actual coverage.

Without `search_budget.spacing_m`, the first search grid has a point every
1 km in areas up to 250,000 km² and every 2 km in larger ones, which would
otherwise take up to four times as long. A 2 km grid can miss a place where the
flyover fits only over a small area.

`search_budget.top_k` limits the list of candidates. Up to half of its places
hold the best place found for each aircraft, so one aircraft that fits over a
wide area cannot push all others out.

`search_budget.max_tiles` limits the initial root-tile prefix. Recursive
subdivision can create more work than that root limit, so use
`search_budget.max_tile_evaluations` to cap newly scored coarse tiles in one
search invocation. Verified tile checkpoints do not consume that per-invocation
allowance, allowing a later resume to continue with the same configuration.
Exhausting the work cap leaves the result partial. Reaching a tile, memory, data
or wall-time limit leaves incomplete coverage and cannot produce a supported
national location. Full search completion does not prove the archive captured
every real aircraft. Grid finalists undergo jointly constrained position/clock
refinement; `refine_finalists` (default 5) limits physical sensitivity
refinement. Unassessed retained approaches prevent an affirmative confidence
decision.

Both refinement steps choose their starting rows from different places and
aircraft. A row is left out if a better row of the same aircraft is within one
coarse grid step (fine grid) or `refine_radius_m` (final refinement). Half of the
choices go to aircraft that have none yet, so a wrong aircraft that fits a wide
area cannot take all of them.

Discovery uses fixed detector settings. The settings and measured proposals are
saved in `discovery/discovery.json`; custom discovery settings are rejected.

An operator can add `"spectral_comparison": {}` to save a separate
`spectral-comparison.json` artifact after refinement. This optional stage reads
the actual decoded recording and named native flight segments. It compares
constant source frequencies with one shared clock, using the reference band of
each prepared flyover group. The existing ridge decision and its uncertainty
remain unchanged. Spectral scores only compare supplied modes with identical
event sets; mixed sets have separate `rankings_by_event_set` lists and an empty
top-level `ranked` list. Each event-set ranking also contains `sample_sum_ranked`,
a separate ranking summing contrast over the sampled time bins and optimizing the
same shared clock. Unlike the event-mean statistic, it weights longer spectral
windows more heavily. It depends on the window, hop and contrast normalization;
the source video does not specify its exact brightness scaling. The comparator
chooses a clock that maximizes the combined score; the video describes choosing
the first event's alignment before locking later events to it. Neither ranking
establishes a national optimum or location acceptance, and ridge retention
bounds do not apply to these scores.

The spectral configuration accepts work limits and grid settings, including
`max_modes`, `max_spectrogram_bins`, `max_event_clock_trials`,
`max_curve_samples`, `time_sweep_s`, `time_step_s`, and `frequency_step_hz`.
Track loading uses `search_budget.max_tracks_per_tile` and
`search_budget.max_track_samples_per_tile` as total limits for this comparison.
Missing trajectories, ambiguous segment IDs and exhausted budgets remain
explicit in the artifact. These controls are private operator settings.

Search reports distinguish raw model support from finite assessment. If any
trajectory or scoring envelope lacks support, `model_support_complete` stays false.
`model_support` retains the raw work counts, unknown trials, and reasons. Missing
or malformed counters cannot become zero work. These counts describe work
evaluations, not distinct aircraft.
Unreported trial envelopes are explicit: zero reported unknown trials cannot
establish completion when any trial accounting is absent, including the legacy
fully supported path.

If every unknown finite scoring envelope has a validated ceiling or rejection,
`model_assessment_complete` can be true. An unavailable event fit contributes at
most one unit to the normalized support score. A fully validated event that
exceeds its residual limit rejects that association at that clock. The producer
retains the greatest ceiling across all scheduled clock trials in the retention
ledger. This accounting does not create a measured fit or restore missing support.

The product requires agreement between raw counters, persisted bounds, completion
flags, and finite discard accounting. The confidence decision compares the combined
discard bound with the leading score under the existing margin. Unsupported CPA
trajectories, unreported trials, and unbounded alternatives keep assessment
incomplete. Missing tiles, data gaps, event caps, and incomplete sensitivity
evidence still prevent a supported location.

Source availability remains a separate `data_status`. An available archive can
still have unassessed trajectory models. Per-stage artifacts retain affected IDs,
reasons, and conservative coverage envelopes. See
[model-support coverage](MODEL_SUPPORT_COVERAGE.md) for the complete contract.

The automatic path always uses one shared clock inside the supplied start window
and robust ridge loss. Its default association path considers every proposed
independent group; harmonics count once and unsupported acoustic proposals remain
explicitly unmatched. A smaller operator event cap is incomplete work and is shown
in the coverage report, rather than silently keeping an initial subset. Every discovered event remains in the diagnostics. A
location requires the confidence producer's evidence checks, including independent
events, alternative hypotheses, complete coverage, residuals and measurement/model
sensitivity. A small altitude-only profile is insufficient. The final decision
and full candidate/refinement diagnostics are saved as downloadable JSON.

## Current limits

The application is available on `main` and remains experimental. Automatic
synthetic runs have produced accurate hypotheses and inconclusive decisions;
those are different outcomes. See the [README](../README.md#validation-and-results)
for the reported results.

Curve review labels are local human annotations, not calibrated probabilities or
aircraft identities. A user-assisted re-analysis is explicitly marked and is not
automatic validation. Media excerpts are illustrative diagnostics; listening to
the band-limited excerpt does not establish that a proposal is an aircraft.

Independent real recordings with established recording time and location,
reliable global hypothesis discrimination, and calibrated false-localization
rates remain open. The acceptance goal is within 1,000 m, preferably 100–500 m;
landing the application does not establish that goal.

## Accounted finite-search evidence

The current integration consumes the optional artifact-only producer/decision
contract in [FINITE_SEARCH_DECISION.md](FINITE_SEARCH_DECISION.md). The search
producer assigns stable seed `mode_id` values including position, clock, event
indices and flight/pass association, and records every lossy retention bound.
The product relays `finite_search_evidence` unchanged, preserves seed IDs through
refinement, and supplies `candidate_mode_ids` parallel to the wire candidates.

For the explicitly declared evaluated-finite-grid scope, `assessed_mode_ids`
requires the producer's explicit `core_assessed_mode_ids` mapping plus an actually
completed finite core score with full measured-trajectory support at the original
seed/model and a valid trusted clock. A returned fit alone does not establish
classification of every bounded clock/optimizer trial; missing/malformed mappings
or producer-omitted IDs remain unassessed. It does not require
jointly optimizing every retained point. Failed, missing or unsupported core
records are unassessed. Raw and refined representations retain their original
mode ID and original-or-improved score; no association-only deduplication is used.
The accepted leading estimate still needs successful full sensitivity, datum,
optimizer, clock, actual-radius and competing-mode checks.

Unperformed refinements and continuous locations are outside that conditional
finite claim. They are listed in `coverage.technical_details` and saved in the
artifacts. The old `alternatives_evaluated` flag keeps its older meaning and is
not flipped to force success. An absent finite object preserves old outcomes;
missing mappings, incomplete work or an unaccounted near-tied discard remain
inconclusive. Validated bounds account for unknown discarded trials without adding
them to `assessed_mode_ids`. The adapter and decision code consume this finite
contract. An accepted real-recording location through this path remains unverified.
