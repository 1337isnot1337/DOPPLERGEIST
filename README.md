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

When a plane flies past, its sound drops in pitch. How fast it drops depends on where you are standing. **DOPPLERGEIST** measures that drop in a recording, compares it with public flight tracks and ranks the places where the microphone could have been.

<p align="center">
  <a href="https://itsdavis.com/DOPPLERGEIST/#livermore">Listen to a flyover</a> &middot;
  <a href="#quickstart">Install</a> &middot;
  <a href="#how-it-works">How it works</a> &middot;
  <a href="#results">Results</a> &middot;
  <a href="docs/PRODUCT.md">User guide</a>
</p>

## Two planes, one pier

[This hour of audio](https://www.youtube.com/watch?v=4CxVxuMVkMc) was posted as "Unknown location - raw audio". Two propeller planes pass during it, about 15 minutes apart. DOPPLERGEIST compared both passes with a full day of flights around Long Island: 952 aircraft, after known jets were removed. It was not told what time the recording was made.

Only one pair of planes fit: a Pilatus PC-12 and a Beechcraft King Air 350. The best point was at the end of a pier in Oyster Bay, New York, **44 m from the listed position of an [osprey-nest camera](https://app.osprey-watch.org/nest/3916)**. The match also gave the time: the recording started at 20:17:29 UTC on September 8, 2026.

![Two spectrograms with the recorded pitch curves and the curves predicted from the flight tracks of a Pilatus PC-12 and a King Air 350, beside an aerial map of Oyster Bay with both flight paths and the best point 44 m from the listed camera position](docs/assets/two-flyovers-oyster-bay.webp)

This was a guided search. We marked the two passes by hand, took rough speed and distance limits from [Colsto's video about the same recording](https://www.youtube.com/watch?v=UytYrhYLOKI), and searched a 10 by 10 km box around the bay. The camera position is rounded and nobody has surveyed it. The figure shows the November 2026 run. The current version picks the same two planes and a start time within a second of that one, and puts the point 64 m from the camera. [Settings and both runs](docs/verification/CLEAN_REPLAY.md).

## Quickstart

On [Linux, macOS or Windows with WSL](docs/SETUP.md), you'll need Python 3.11+ (3.11–3.13 on Intel Macs), Git, `pipx` and FFmpeg (`ffmpeg` and `ffprobe`).

```bash
pipx install git+https://github.com/1337isnot1337/DOPPLERGEIST.git
dopplergeist serve --online --port 0 --max-runtime 14400
```

Open the URL printed in your terminal. Choose a recording and a country, then enter the earliest and latest possible start times in UTC. Draw a box on the map to narrow the search. Your recording stays on your computer.

Flight archives start in March 2023 and take several GB per day, so the first search can take hours. Leave both times blank to look at the pitch curves without downloading flight data.

<details>
<summary>Use the command line</summary>

Scan the audio offline and open `scan/discovery/discovery.png` to see the pitch curves. A usable recording has long lines that fall smoothly from left to right.

```bash
dopplergeist discover recording.mp3 --output scan --plot-summary
```

To search for a location, replace the example start times and Berlin bounds (west, south, east, north) with your own.

```bash
dopplergeist analyze recording.mp3 --jobs cli-jobs --online --max-runtime 14400 \
  --start-utc 2026-05-17T18:00:00Z --end-utc 2026-05-17T18:10:00Z \
  --country DE --bounds 13.0 52.0 14.0 53.0
```

If you leave out the time, the curves are saved. Search them later with `dopplergeist search JOB_ID`, without repeating the audio analysis.

[Country profiles](docs/COUNTRIES.md) · [Saved jobs and search options](docs/PRODUCT.md)

</details>

## How it works

1. **Find the curves.** The detector scans the whole recording for tones that slide down in pitch. A propeller makes several harmonics that bend together, so it groups them and counts each flyover once.
2. **Load the sky.** It takes the day's aircraft positions from the public [ADSB.lol](https://github.com/adsblol) archive and keeps the propeller planes.
3. **Predict the sound.** For each plane and each possible microphone position, it works out the pitch curve you would have heard: `f = f₀ · c / (c + vᵣ)`, where `vᵣ` is how fast the plane is moving away. It uses the plane's position at the moment the sound left it. The PC-12 above was 6.2 km away at its closest, so its sound arrived 18 seconds late.
4. **Make every pass agree.** All flyovers in a recording must fit one microphone position and one clock. Each extra plane rules out more places, and two can be enough to recover the time.

The [interactive demo](https://itsdavis.com/DOPPLERGEIST/how-it-works.html) lets you move the microphone and watch the curve change. The full model is in [Methodology](docs/METHODOLOGY.md).

## What you can do with it

- Drop in an MP3, a WAV or a phone video and get every pitch curve with its own spectrogram and audio clip. Mark false curves or draw a line by hand, then search again.
- See the ranked places on a map, along with the other aircraft that could explain the sound.
- Search [any country or territory](docs/COUNTRIES.md) except Antarctica, or any box inside one.
- Run it on your laptop, in [Docker](docs/DOCKER.md) or on a [password-protected server](docs/HOSTING.md).
- Work on long recordings. The slowest parts run in C. In December 2026, a small search went from [699 to 211 CPU seconds](https://github.com/1337isnot1337/DOPPLERGEIST/pull/493) and the audio analysis of a 10-minute MP3 went from [101 to 22](https://github.com/1337isnot1337/DOPPLERGEIST/pull/488).

## Results

| Test on real recordings | What happened |
| --- | --- |
| [Two flyovers, Oyster Bay](docs/verification/CLEAN_REPLAY.md) | Best point 44 m from the listed camera position (64 m with the current version). Guided search, no recording time given. |
| [The same hour as a plain MP3](docs/REAL_METAMORPHIC.md#distance-from-the-listed-camera) | No passes marked. Nine versions with different bitrates, volume and settings: the first place was 101 to 239 m from the camera in eight, and 2 km away in one. It searched a 3.4 by 3.3 km box and a 20-second start window, both chosen from the result above. |
| [17 phone recordings, Livermore](benchmarks/LIVERMORE.md) | Right aircraft first in 14, with 45 to 80 others close enough to confuse. First place within 1 km of the phone in 12, and 53 m at best. The box was 35 by 33 km and the start time was known to 5 seconds. You can rerun it with one command. |
| [5 ten-minute field recordings](docs/PUBLIC_RECORDING_EXPERIMENT_2026-11-03.md) | All missed. Three gave places more than 12 km from the reported site, and two gave none. |

We used all of these recordings during development, so expect worse on a new one. The program also has its own [test for a confirmed location](docs/CONFIDENCE.md), and no real recording has passed it yet. Until one does, every answer is a ranked list marked "inconclusive".

It works best with two or more propeller planes, a start time you know to within seconds and a search area the size of a city. On the 17 Livermore recordings, 12 first places were within 1 km when the start time was known to 5 seconds, and [5 when it was known to 1 minute](benchmarks/LIVERMORE.md#how-exact-the-start-time-has-to-be). Jets and aircraft of unknown type are left out.

## Questions

**Is this Colsto's code?** No, that code was never released. DOPPLERGEIST is an independent implementation inspired by [the video](https://www.youtube.com/watch?v=UytYrhYLOKI).

**Do I need to know when the recording was made?** For a normal search, yes: an earliest and a latest start time in UTC. The date stored in a file is often wrong.

**Is it open source?** The source is public under [PolyForm Noncommercial 1.0.0](LICENSE), which is not an OSI open-source license. For commercial use, see [commercial licensing](docs/COMMERCIAL-LICENSING.md).

## More

[Field notes](https://itsdavis.com/DOPPLERGEIST/examples.html) · [Audio detection](docs/AUDIO_DISCOVERY.md) · [Flight data and search](docs/DATA_AND_SCALE.md) · [Performance](docs/PERFORMANCE.md) · [Data sources](docs/DATA_SOURCES.md) · [Contributing](.github/CONTRIBUTING.md) · [Discussion](https://github.com/1337isnot1337/DOPPLERGEIST/discussions/39)

Recordings you are allowed to share, with a known time and place, are the most useful thing you can contribute.

<details>
<summary>Credits and citation</summary>

OpenAI Codex and Claude helped Cinna Davis write DOPPLERGEIST, inspired by [Colsto's demonstration](https://www.youtube.com/watch?v=UytYrhYLOKI). Thanks to @henriklied, @EirikAskheim, @kleindotc and the other contributors.

If you use DOPPLERGEIST, please credit OpenAI Codex, Cinna Davis and Claude and cite [itsdavis.com](https://itsdavis.com/) and [the project](https://itsdavis.com/DOPPLERGEIST/). For a specific result, link the [experiment](https://itsdavis.com/DOPPLERGEIST/examples.html) and version you used. [Citation file](CITATION.cff) · Cinna Davis on [GitHub](https://github.com/1337isnot1337) and [X](https://x.com/1337isnot1337)

</details>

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

### Backers

<p align="center">
  <a href="https://github.com/ZachSchlosser" title="@ZachSchlosser"><img src="https://avatars.githubusercontent.com/u/12852571?u=8cfb10ccd52842bba705462f873668c4acdaebd3&amp;v=4&amp;s=72" width="36" height="36" alt="@ZachSchlosser" /></a>
</p>
<!-- SPONSORS:END -->

<p align="center">
  <a href="https://github.com/sponsors/1337isnot1337">
    <img src="https://img.shields.io/badge/Sponsor_on_GitHub-compute_%26_research-805e74?style=flat-square&logo=githubsponsors&logoColor=white&labelColor=514150" alt="Sponsor @1337isnot1337 on GitHub" />
  </a>
</p>

<details>
<summary>Star history</summary>

<p align="center">
  <a href="https://www.star-history.com/#1337isnot1337/DOPPLERGEIST&Date">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=1337isnot1337/DOPPLERGEIST&type=Date&theme=dark" />
      <img alt="DOPPLERGEIST star history" src="https://api.star-history.com/svg?repos=1337isnot1337/DOPPLERGEIST&type=Date" width="650" />
    </picture>
  </a>
</p>

</details>
