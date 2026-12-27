# Automatic audio-event discovery

`dopplergeist discover input.mp3 --output results/new-audio-scan` scans the complete recording for acoustic moving-tone proposals. Automatic analysis uses the same discovery path. No event windows, frequency bands, aircraft identities or location hints are required.

Intake decodes the original audio at 4 kHz and 24 kHz. Discovery combines ridge tracking and time-frequency sequence analysis, verifies measured tracks, and groups related tracks into proposals. The lower-rate ridge finder remains an internal component of this detector. The two decodes are checked against the same source hash.

Upsampling adds no measured bandwidth. Both discovery paths and independent
track verification respect the input file's Nyquist frequency. The saved
`sequence_settings.source_nyquist_hz` and per-profile diagnostic bands show the
effective limit. A file whose bandwidth falls below the configured analysis band
can yield no supported events without a processing error. This limit describes
the file's sampling capacity; microphone response and earlier processing remain
separate provenance questions.

Independent track verification reads the same nonoverlapping half-second spectra
on demand. It caches at most four blocks of 128 windows, avoiding a full-recording
spectrogram allocation. Every requested window keeps its original sample alignment
and frequency bins; this changes memory use without changing the verification rules.

`discovery/discovery.json` contains the input hash, detector settings, canonical proposal intervals and measured child tracks. Tracks belonging to a proposal share a `harmonic_group_id`; downstream association should count the group once while retaining its measured tracks. Times are relative to the first decoded sample. `--plot-summary` renders a track overview and `--plot-event-details` renders individual track plots. Use a new output directory for each run.

The tracks of a proposal are combined before export. Every harmonic of one pass
follows the same curve in log frequency, shifted by a constant, so discovery fits
that free curve to the group's measured tracks. It exports one ridge per harmonic
with its measured `quality.episode_frequency_scale` and drops samples that leave the
curve, such as jumps to a neighbouring harmonic. If less than half of the group's
samples fit one curve, the original tracks are exported unchanged. The combined
harmonics are then followed past both ends of the curve, for at most 60 s each way.
A half-second frame is added only when at least two harmonics have a measured peak
at the same frequency shift, and following stops after 5 s without such a frame. A
proposal's `shared_curve` lists which tracks each ridge combines, the unused tracks,
the number of kept samples and the number of followed frames. The proposal's
`raw_event_ids` still names the original tracks. Agreement between harmonics does not show
that the source is an aircraft.

If legacy harmonic preparation rejects a previously unscaled group, export can
carry scales from the existing shared-shape model after it accepts every original
member. A proposal's `frequency_scale_model` records the full fit, its application
status and the original preparation failure. Successful fits supply the existing
numeric `quality.episode_frequency_scale` field; raw ridge measurements stay
unchanged and the canonical group still counts once. Failed or incomplete fits
remain unsupported, existing producer scales are preserved, and supported legacy
groups keep their previous preparation. This uses the production joint model;
the experimental episode detector remains separate. Shared acoustic shape does
not establish aircraft identity, physical motion, recording UTC or a location.
Audio checkpoint compatibility includes the matching preparation implementation,
so a changed preparation contract cannot reuse earlier exported scale decisions.

The artifact also retains `sequence_diagnostics` for each analyzed chunk, window
and band: accepted-track and rejection counts, the last sequence score, the
32-evaluation limit and `budget_reached`. A limit hit means the last allowed
evaluation still found a candidate meeting the score floor. Falling below it on the
last evaluation is normal termination and leaves `budget_reached` false. These
diagnostics describe the bounded proposal search, not aircraft completeness.

Automatic analyses also write ridge CSVs, per-ridge spectrogram crops (drawn on first view unless `--plot-event-details` is set), bounded raw audio excerpts, illustrative band-limited excerpts, one compounded curve drawing per harmonic group, and `discovery/event-media.json`. The group drawing overlays every measured ridge in the group on a shared time/frequency axis, using a log frequency axis for wide-band groups, covering the full observed duration and breaking each ridge at its measured gaps. Raw and band-limited audio excerpts are generated on demand from `discovery/intake_high` through the local service; the automatic upload path may also write bounded excerpts. The raw excerpt is the primary listening evidence; the band-limited excerpt is not used for detection or scoring. Media failures are recorded in the index and do not stop the analysis. `discover` can render per-event plots with `--plot-event-details`.

Per-event plots use the event's recorded detector `window_s` and `hop_s` when present. Otherwise they use the low-band display settings. The plot is oversampled to at most 400 time columns with a 0.05 s minimum display hop, so a short crop is not reduced to a few wide blocks. This adds display detail, not detector information: the analysis window still determines the real time/frequency resolution. Individual spectrogram crops are limited to 80 seconds; longer events are labelled as centered excerpts. A dashed polynomial fit through at least six measured points is shown as an approximate display curve; it is not a measured sample and does not enter matching or scoring. The saved crop bounds, truncation flag, display window, hop, gap threshold, column count and fit metadata are recorded in `event-media.json`.

A full-recording display overview is written as `discovery/overview.png` with axis metadata in `discovery/overview.json`, generated from the preserved 24 kHz intake in fixed slices. It uses a 40–8000 Hz log frequency display, a 0.5 s display hop and no axes or margins; the web client overlays the measured group curves as SVG. The overview is display evidence only. It does not change detection, measurement, grouping, matching or scoring, and its contrast is not a probability.

Exact duplicate ridge records within one harmonic group are removed before search. The kept record is the higher-quality one; dropped IDs are recorded in `provenance.duplicate_event_ids`.

Measured ridge lines are broken at gaps above `max(0.5 s, min(1.5 s, 2 × detector hop))`; the browser also flags these gaps and non-monotonic direction. A break means the points after it are a separate measured fragment, not a continuation of the same curve. The legacy gap/reversal flags are review aids: non-monotonic tones can come from maneuvering aircraft or changing source frequencies. Separately, a straight constant-speed pass has a monotonic received-frequency curve, so `doppler_shape.py` marks sustained U-turns and clearly increasing ridges as invalid shapes. Automatic search keeps marked ridges; only direct experiments with `matching.prepare_events(..., filter_shapes=True)` exclude them. Manual lines must be monotonic subsonic straight passes.

Every exported event carries report-only quality fields: `max_gap_s`, `fragment_count`, `max_frequency_jump_hz`, `direction_reversals`, `plateau_fraction`, `continuity_score` and `shape_score`. These scores are bounded [0, 1] heuristics, not probabilities, and do not alter detection, grouping, search or ranking. The explicit gate fields are `doppler_shape_valid`, `doppler_shape_code`, `doppler_reversals`, `doppler_excursion_hz` and `doppler_monotonic_fraction`; `doppler_shape_code` is 0 for usable/unjudged, 1 for a U with decreasing net trend, 2 for another turn and 3 for a clearly increasing line. `event-media.json` version 7 also records `groups[group_id].quality` with `ridge_count`, measured `shared_observation_fraction`, rational-ratio `harmonic_support`, `time_overlap_fraction`, `frequency_span_ratio`, review-priority `flagged_ridges` and `plausibility_score`, plus group-level `doppler_shape_valid`, `doppler_shape_reason`, `doppler_shape_invalid_ridges` and `doppler_shape_invalid_sample_fraction`. A group is shape-invalid when at least 25% of its measured samples lie on strongly invalid ridges; this keeps a monotonic group with one misfit fragment usable while rejecting a group whose principal trajectory is a turn. Partial exclusions are reported in search coverage rather than silently dropped. These describe measured ridges only; they do not establish aircraft identity or physical source multiplicity.

Discovery uses fixed settings. A track is acoustic evidence, not proof that the source is an aircraft or that the pitch change was caused by physical motion. Missed, fragmented, merged and spurious proposals remain possible. Runtime, memory and disk use depend on recording length and content. Historical results from earlier discovery versions do not establish this detector's general performance or location accuracy.

[Earlier discovery documentation and historical results](archive/AUDIO_DISCOVERY_LEGACY.md) are preserved separately.

The separate `episode_discovery` research module has an ongoing bounded linking
and reconciliation repair. Its [engineering report](ACOUSTIC_EPISODES_REPAIR.md)
retains measured results and limitations; [draft PR365](https://github.com/1337isnot1337/DOPPLERGEIST/pull/365)
remains under the owner's draft/unmerged hold. Current CLI routing is unchanged.
