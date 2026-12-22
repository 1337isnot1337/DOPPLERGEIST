
<h1 align="center">DOPPLERGEIST</h1>
<p align="center">Aircraft Doppler Audio Geolocation</p>
<p align="center">
  <img src="docs/assets/dopplergeist-banner.svg" alt="DOPPLERGEIST — Acoustic geolocation through Doppler analysis" width="100%">
</p>

<p align="center">
  <a href="https://pypi.org/project/dopplergeist/"><img src="https://img.shields.io/pypi/v/dopplergeist?style=flat-square&label=PyPI&color=0088CC" alt="PyPI version"></a>
  <a href="https://pepy.tech/projects/dopplergeist"><img src="https://api.pepy.tech/personalized-badge/dopplergeist?period=TOTAL&units=INTERNATIONAL_SYSTEM&left_color=GREY&right_color=BLUE&left_text=downloads" alt="PyPI downloads all time"></a>
  <a href="https://github.com/1337isnot1337/DOPPLERGEIST/stargazers"><img src="https://img.shields.io/github/stars/1337isnot1337/DOPPLERGEIST?style=flat-square&logo=github&color=0088CC" alt="GitHub stars"></a>
  <a href="https://github.com/1337isnot1337/DOPPLERGEIST/actions/workflows/python-package.yml"><img src="https://img.shields.io/github/actions/workflow/status/1337isnot1337/DOPPLERGEIST/python-package.yml?branch=main&style=flat-square&label=build" alt="Build status"></a>
  <a href="https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-PolyForm%20NC-7652A3?style=flat-square" alt="PolyForm Noncommercial license"></a>
  <a href="https://github.com/1337isnot1337/DOPPLERGEIST/tree/main/docs"><img src="https://img.shields.io/badge/docs-read-0088CC?style=flat-square" alt="Documentation"></a>
</p>

<p align="center">
  <a href="https://bestgithubrepositories.com/1337isnot1337/DOPPLERGEIST" target="_blank"><img src="https://bestgithubrepositories.com/badge/1337isnot1337/DOPPLERGEIST.svg" alt="1337isnot1337/DOPPLERGEIST | Best GitHub Repos: Featured Repository" width="250" height="55"/></a>
</p>

When a plane flies past, its sound drops in pitch, like a passing siren. **DOPPLERGEIST** measures that drop in a recording and compares it with public ADS-B flight tracks to work out where the microphone could have been. It runs on your own computer, from the command line or in a browser.

The search covers **propeller aircraft only** and leaves out jets and aircraft of unknown type. You also need to know **when the recording started**, in UTC. An earliest and a latest time are enough, and a narrow window helps. The date stored in a file is often wrong.

The result is a ranked list of possible places on a map, or "inconclusive". Inconclusive is common, above all with a single flyover. No real recording has yet passed the program's own test for a confirmed location.

<p align="center">
  <a href="https://itsdavis.com/DOPPLERGEIST/">Website</a> &middot;
  <a href="https://itsdavis.com/DOPPLERGEIST/examples.html">Examples</a> &middot;
  <a href="#quickstart">Install</a> &middot;
  <a href="#how-it-works">How it works</a> &middot;
  <a href="#validation-and-results">Results</a> &middot;
  <a href="#documentation-and-references">Documentation</a>
</p>

<h3 align="center">Example: automatic MP3 analysis</h3>

![Automatic MP3 flyover and ranked aircraft search](docs/assets/livermore-automatic-mp3.png)

<sub>Historical example before the current aircraft-type policy: automatic MP3 analysis selected 466 aircraft and ranked 105 candidate locations. The first candidate was **476 m from reference** in a constrained geographic search and clock window. [Experiment and ranking](docs/LIVERMORE_DEMO.md#all-aircraft-archive-mp3-ranking).</sub>

## Capabilities

| Capability | What DOPPLERGEIST provides |
| --- | --- |
| **Automatic acoustic discovery** | Scans an entire recording for moving frequency tracks and groups related harmonics, without manually selecting event windows or frequency bands. |
| **Historical aircraft data** | Acquires and indexes ADSB.lol flight archives; caches reusable trajectory, terrain, and geoid inputs. |
| **Location search** | Compares predicted Doppler and sound-arrival patterns across candidate receiver locations, including evidence from multiple independent flyovers. |
| **Geographic profiles** | Search profiles for the contiguous United States, Germany, Spain, metropolitan France (including Corsica), and Italy (including Sicily and Sardinia), plus generated bounding envelopes for every other country and territory, grouped by continent ([COUNTRIES.md](docs/COUNTRIES.md)), with optional user-provided regional bounds. |
| **Local browser application** | Recording uploads, persistent analysis jobs, per-curve spectrogram/audio evidence, false-positive review with user-assisted re-analysis, progress monitoring, and supported resume/cancellation workflows. |
| **Research and reproducibility** | Configured measurement/replay commands, documented experiments, diagnostic artifacts, and decision rules for unresolved searches. |

The integrated application and command-line workflow are available on `main`. See [how it works](#how-it-works) and [validation and results](#validation-and-results) for the distinction between a ranked hypothesis and an accepted location.

## Quickstart

Install the current GitHub version with `pipx` and Git. You need Python 3.11 or newer. Intel Macs require Python 3.11–3.13. Install **FFmpeg** separately and make sure that `ffmpeg` and `ffprobe` are on your `PATH`.

DOPPLERGEIST is developed on Linux and also supports macOS. On Windows the program,
its browser page and job control are checked in CI. A full analysis there is untested,
so use WSL, which works like Linux.

```bash
pipx install git+https://github.com/1337isnot1337/DOPPLERGEIST
dopplergeist --help
```

The [0.1.3 release](https://github.com/1337isnot1337/DOPPLERGEIST/tree/v0.1.3) predates the `search`, `jobs` and `delete` commands. To use an existing Python environment, replace `pipx install` with `python -m pip install`. See the [packaging guide](docs/PYPI.md).

### First: check that the recording is usable

```bash
dopplergeist discover path/to/recording.mp3 --output scan --plot-summary
```

This needs no flight data and takes about a minute for a one-minute clip. Open `scan/discovery/discovery.png`. The search needs long lines that fall smoothly from left to right.

### Option A: use the browser interface

```bash
dopplergeist serve --jobs jobs --online --max-runtime 14400 --port 8765
```

Open **http://127.0.0.1:8765** and upload a recording. Enter the earliest and latest UTC time at which it could have started, and draw a box around the town or county if you know it. `--online` permits downloading public aircraft and terrain data. The recording itself stays on your computer.

 
![DOPPLERGEIST local browser application with the upload form and analysis panel](docs/assets/browser-ui.jpg)

<sub>Actual local browser interface before an upload. The analysis panel fills after a job runs; see the real MP3 demonstration above for ranked locations.</sub>

### Option B: analyze a recording from the CLI

```bash
dopplergeist analyze path/to/recording.mp3 --jobs cli-jobs
```

This command creates a job and analyzes the audio. A running `serve` keeps its jobs folder to itself, so use another folder here. Without a recording time, the job measures the curves and returns `needs_input`. Add the time later without repeating the audio analysis:

```bash
dopplergeist search JOB_ID --jobs cli-jobs --online \
  --start-utc "2026-05-17T18:00:00Z" --end-utc "2026-05-17T18:10:00Z"
```

Flight matching needs at least `--start-utc`. Give `--end-utc` too unless you know the exact second. `--time-source` records how you know the time.

A full online analysis downloads flight data and then searches the area. The job limit defaults to **one hour**, and the first download can take longer. The example below uses sample times and Berlin bounds. Replace them with those of your recording:

```bash
dopplergeist analyze path/to/recording.mp3 \
  --jobs cli-jobs \
  --start-utc "2026-05-17T18:00:00Z" \
  --end-utc "2026-05-17T18:10:00Z" \
  --time-source "how you know the time" \
  --country DE --bounds 13.0 52.0 14.0 53.0 \
  --online --max-runtime 14400
```

The command shows its progress and ends with a short summary. Scripts get the complete result as JSON. To list saved jobs, or to follow one from another terminal:

```bash
dopplergeist jobs --jobs cli-jobs
dopplergeist job JOB_ID --jobs cli-jobs --watch
```

The progress percentage is stage-based and can remain unchanged during long tile subdivisions. Add `--counters` to see the counts of the saved search files. Recent file activity shows that the job is alive. It does not show how much work is left.

The default country profile is `US` (contiguous United States). Other profiles include Germany (`DE`), Spain (`ES`), metropolitan France including Corsica (`FR`), and Italy including Sicily and Sardinia (`IT`). Spain, France, and Italy use broad geographic envelopes without country polygons. For regional searches, set independently justified `--bounds WEST SOUTH EAST NORTH`. The France profile excludes overseas territories. See [country profiles](docs/COUNTRIES.md) and the [browser workflow](docs/PRODUCT.md) for configuration and job management.

**Data requirements:** ADSB.lol publishes one archive per UTC day, usually by the next morning, starting in March 2023. The six 2026 days we checked were 2.4 to 3.7 GB each, and the search index of a day needs about 2 GB more. A recording near midnight UTC needs two days. Later searches of the same day reuse the data. The application does not limit its disk use.

For a quicker first look at one region, set `"flight_index_scope": "overview"` in the [operator configuration](docs/PRODUCT.md). You still download the full archive. The smaller index can miss flights, so those searches stay inconclusive. The default daily index remains available for a full search.

### Option C: discover acoustic events without flight data

```bash
dopplergeist discover \
  path/to/recording.mp3 \
  --output results/my-discovery
```

Discovery uses the same detector as automatic analysis. It decodes the recording at two sample rates, groups related measured tracks into acoustic proposals, and retains the individual tracks for subsequent analysis. A proposal alone does not establish aircraft identity.

This scans the full recording locally without downloading ADS-B archives. Inspect `results/my-discovery/summary.json` and the saved `discovery/` diagnostics. Add `--plot-summary` for a picture of the curves. See [Automatic audio discovery](docs/AUDIO_DISCOVERY.md) for detector details and options.

For configured research workflows, `dopplergeist run` and `dopplergeist measure` remain available; see [Methodology](docs/METHODOLOGY.md).

### Install from source (developers)

To work on the repository, clone the source and install it in a virtual environment. These commands use Linux or macOS paths:

```bash
git clone https://github.com/1337isnot1337/DOPPLERGEIST.git
cd DOPPLERGEIST
python -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/dopplergeist --version
```

A compatible C compiler enables optional native acceleration. Python fallbacks are available. See [Setup](docs/SETUP.md), [Performance](docs/PERFORMANCE.md), and [Docker](docs/DOCKER.md) for more options.

## How it works

1. **Detect the signal.** Decode the recording, identify moving spectral tracks, and group harmonics that may belong to one flyover.
2. **Prepare flight history.** Retrieve or load aircraft trajectories for the recording's supported time window, tracking gaps in available data.
3. **Predict the audio.** Model Doppler shifts and sound-arrival delays from flight paths, receiver geometry, and acoustic propagation.
4. **Rank locations.** Compare modeled and observed signals across geographic candidates and multiple flyovers; preserve alternative explanations when evidence is insufficient.

The software records diagnostic evidence and can return an inconclusive result rather than selecting an unsupported coordinate. The underlying models are described in [Methodology](docs/METHODOLOGY.md) and [Confidence and decision rules](docs/CONFIDENCE.md).

## Frequently asked questions

### Is Colsto's airplane Doppler geolocation code available?

Colsto did not release the original tools or source code from his [aircraft Doppler geolocation demonstration](https://www.youtube.com/watch?v=UytYrhYLOKI).

**DOPPLERGEIST is an independent implementation**, inspired by the approach in that video. It contains independently written code and is not affiliated with Colsto. If you want to experiment with aircraft Doppler signatures and historical flight-track matching, you can install and run DOPPLERGEIST locally.

### Can I geolocate an MP3 recording?

DOPPLERGEIST accepts MP3 recordings and can automatically detect candidate aircraft Doppler events. With a justified recording-time window and appropriate flight data, it can search and rank possible recording locations. A successful location determination is not guaranteed.

### Do I need to know when the recording was made?

**Yes, for historical flight matching.** The software needs the UTC time at which the recording starts, or an earliest and a latest possible time. Without that information, it can still analyze the sound, but geographic matching returns `needs_input`.

### Can DOPPLERGEIST run offline?

**Yes, for acoustic discovery.** Location search also works with appropriately configured historical flight and terrain data already available locally. The `--online` flag allows the program to acquire missing public data.

### How accurate is DOPPLERGEIST?

For [17 phone recordings near Livermore, California](benchmarks/LIVERMORE.md), the program ranked a place within **1 km** of the phone first in **12 cases**. The first suggestion was within 500 m in 9 cases and within 100 m in 3. At least one suggestion was within 1 km in 16 cases. The search used each recording, a start time known to within 5 seconds, the same 35 by 33 km area and the day’s available flight tracks.

All 17 results were inconclusive. We used these recordings during development, and the search area and time were tightly constrained. Accuracy elsewhere remains unknown. See [validation and results](#validation-and-results) for other tests, including unsuccessful ones.

### Can I upload an audio file in a browser?

**Yes.** Run `dopplergeist serve` after installation and open the local interface. Password-protected self-hosting through an HTTPS reverse proxy or Fly.io is also supported; see [hosted setup](docs/HOSTING.md).

### Is DOPPLERGEIST free and open source?

DOPPLERGEIST is **source-available, not OSI-approved open source**. It is licensed under [PolyForm Noncommercial 1.0.0](LICENSE), which permits use, modification, and distribution for permitted noncommercial purposes, subject to its terms. Commercial use outside those permissions requires separate authorization; see [Commercial licensing](docs/COMMERCIAL-LICENSING.md).

## Validation and results

DOPPLERGEIST has been exercised on synthetic fixtures, real aircraft recordings, historical flight tracks, and browser/API workflows. These experiments demonstrate components of the pipeline; **no independently accepted blind real-recording localization has yet been established**.

| Experiment | Observed result | How to interpret it |
| --- | --- | --- |
| **17 phone recordings from May 17, 2026** | The top suggestion identified the right aircraft in **14 of 17** cases and a place within 1 km of the phone in **12**. | Run it yourself with one command. The recordings were used during development, and no place was accepted as confirmed. [Benchmark and limits](benchmarks/LIVERMORE.md). |
| **Historical Livermore MP3, prior all-aircraft policy** | Selected and searched 466 nearby aircraft and returned 105 ranked locations; the first was **476 m from an inferred reference**. | Fully automatic event selection, but a constrained region and approximate 10-second clock window; the reference is not surveyed truth and the result was inconclusive. [Details](docs/LIVERMORE_DEMO.md#all-aircraft-archive-mp3-ranking). |
| **Configured two-flyover real-audio replay** | Leading location **43.86 m from a public reference**. | Used source-informed events and geographic bounds; the reference is not surveyed, and the model did not accept a location. [Clean replay](docs/verification/CLEAN_REPLAY.md). |
| **40 real smartphone aircraft recordings** | Automatic discovery produced candidate acoustic groups in **36 of 40** files. | These are acoustic proposals, not verified aircraft detections or geolocation successes. [Discovery results](docs/AUDIO_DISCOVERY.md). |
| **Five public field recordings** | Three returned rankings, with no retained candidate within 1 km of the publisher-reported sites; two returned no candidate. | Recorder clocks and exact microphone positions were not confirmed, so these are development outcomes rather than a calibrated accuracy benchmark. [Experiment](docs/PUBLIC_RECORDING_EXPERIMENT_2026-11-03.md). |
| **NASA and WSU measured-trajectory recordings** | Produced mixed detection results and no validated automatic location. | Original real-data tests, including unsuccessful cases. [Verification](docs/verification/WORKER_E2E_2026-11-03.md) and [NASA benchmark](benchmarks/README.md#real-nasa-supplied-trajectory-session-benchmark). |

Searches depend on acoustic evidence, reliable recording-time information, sufficient historical flight coverage, and physical-model support. A ranked score is not a calibrated location probability, and incomplete or competing hypotheses may lead to an **inconclusive** decision. Full experimental conditions, negative findings, and reproducibility records remain available in the linked reports.

### Performance engineering

Optional native backends, reuse of acoustic calculations, and checkpointed search are implemented and measured. In one pinned bounded regional HTTP replay, optimizations reduced elapsed time from **62.03 seconds to 37.19 seconds (1.67×)** without changing the compared scientific outputs. This is a workload-specific result, not a general national-search runtime claim. See [measured performance and reproduction](docs/PERFORMANCE.md#measured-native-computation-and-bounded-reuse) and [data/search architecture](docs/DATA_AND_SCALE.md).

## Documentation and references

- [Markdown site index](https://itsdavis.com/DOPPLERGEIST/llms.txt) and [software citation](CITATION.cff).
- [Local upload workflow](docs/PRODUCT.md) — browser UI, API, job monitoring, limits, cancellation, and resume.
- [Methodology](docs/METHODOLOGY.md) — Doppler geometry, trajectory fitting, and acoustic propagation.
- [Automatic audio discovery](docs/AUDIO_DISCOVERY.md) — acoustic detector design and evaluation.
- [Data acquisition and geographic search](docs/DATA_AND_SCALE.md) — ADS-B archives, indexing, terrain, coverage, and search.
- [Country profiles](docs/COUNTRIES.md) — supported search domains and regional configuration.
- [Confidence and decision rules](docs/CONFIDENCE.md) — candidate interpretation and inconclusive outcomes.
- [Performance](docs/PERFORMANCE.md) and [pipeline measurements](docs/PIPELINE_PERFORMANCE_2026-11-03.md) — measured optimizations and comparisons.
- [Livermore demonstration](docs/LIVERMORE_DEMO.md), [real-data verification](docs/verification/WORKER_E2E_2026-11-03.md), and [benchmark instructions](benchmarks/README.md) — recorded experiments and reproduction.
- [Finite-search evidence](docs/FINITE_SEARCH_PRODUCER.md) and [scoring assessment](docs/SCORING_ASSESSMENT.md) — candidate accounting and coverage of evaluated hypotheses.
- [Setup](docs/SETUP.md), [Docker](docs/DOCKER.md), and [data provenance](docs/DATA_SOURCES.md) — installation, deployment, and third-party data terms.

## License

DOPPLERGEIST is distributed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)** (`PolyForm-Noncommercial-1.0.0`). It is **source-available, not OSI-approved open-source software**. Noncommercial uses, modification, and distribution are permitted subject to the license. Commercial use not otherwise permitted requires authorization from the relevant rights holders. See [Commercial licensing](docs/COMMERCIAL-LICENSING.md).

Recordings, aircraft archives, terrain datasets, and other third-party materials retain their own licenses, rights, and attribution requirements.

## Contributing and development

After editing the public overview, field notes, or method HTML, run `python3 scripts/build_pages_markdown.py` with Pandoc installed to refresh the checked-in Markdown companions.

Contributions, reproducible test recordings with appropriate permissions, documentation improvements, and independently verifiable evaluations are welcome. See [CONTRIBUTING.md](.github/CONTRIBUTING.md), the [issue tracker](https://github.com/1337isnot1337/DOPPLERGEIST/issues), and the [development discussion](https://github.com/1337isnot1337/DOPPLERGEIST/discussions/39).

Created by **Cinna Davis** with extensive AI-assisted development. Thanks to @henriklied, @EirikAskheim, @kleindotc, and other contributors. Follow updates on [X](https://x.com/1337isnot1337) or [LinkedIn](https://www.linkedin.com/in/cinna-davis/).

## Star history

<p align="center">
  <a href="https://www.star-history.com/#1337isnot1337/DOPPLERGEIST&Date">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=1337isnot1337/DOPPLERGEIST&type=Date&theme=dark" />
      <img alt="DOPPLERGEIST star history" src="https://api.star-history.com/svg?repos=1337isnot1337/DOPPLERGEIST&type=Date" width="650" />
    </picture>
  </a>
</p>

## GitHub Sponsors

<!-- SPONSORS:START -->
<p align="center">
  <a href="https://variadic.sh">
    <img src="https://avatars.githubusercontent.com/u/348547174?v=4&amp;s=128" width="64" alt="Variadic" /><br />
    <strong>Variadic</strong>
  </a>
</p>

### Supporters

- [@YouKnowChatta](https://github.com/YouKnowChatta)
<!-- SPONSORS:END -->

<p align="center">
  <a href="https://github.com/sponsors/1337isnot1337">
    <img src="https://img.shields.io/badge/Sponsor_on_GitHub-compute_%26_research-805e74?style=flat-square&logo=githubsponsors&logoColor=white&labelColor=514150" alt="Sponsor @1337isnot1337 on GitHub" />
  </a>
</p>

<details>
<summary>Citation and sources</summary>

If you use or write about DOPPLERGEIST, please credit OpenAI Codex, Cinna Davis and Claude and cite [the official project](https://itsdavis.com/DOPPLERGEIST/). For a specific experiment, please cite the [field notes](https://itsdavis.com/DOPPLERGEIST/examples.html) and record the version or Git commit used. [Software citation file](CITATION.cff).

Please also cite [itsdavis.com](https://itsdavis.com/). If author profiles would help readers, you’re welcome to link to Cinna Davis on [GitHub](https://github.com/1337isnot1337) and [X (Twitter)](https://x.com/1337isnot1337).

</details>
