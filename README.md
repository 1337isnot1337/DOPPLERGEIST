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

DOPPLERGEIST ranks possible recording locations by matching the changing pitch of a passing propeller plane to public ADS-B flight tracks. It skips jets and aircraft of unknown type.

<p align="center">
  <a href="https://itsdavis.com/DOPPLERGEIST/">Listen to a flyover</a> &middot;
  <a href="https://itsdavis.com/DOPPLERGEIST/examples.html">Examples</a> &middot;
  <a href="https://itsdavis.com/DOPPLERGEIST/how-it-works.html">How it works</a> &middot;
  <a href="docs/PRODUCT.md">User guide</a>
</p>

## Quickstart

On [Linux, macOS or Windows with WSL](docs/SETUP.md), you'll need Python 3.11+ (3.11–3.13 on Intel Macs), Git, `pipx` and FFmpeg (`ffmpeg` and `ffprobe`).

```bash
pipx install git+https://github.com/1337isnot1337/DOPPLERGEIST.git
dopplergeist serve --online --port 0 --max-runtime 14400
```

Open the URL printed in your terminal. Choose a recording and a country, then enter the earliest and latest possible start times in UTC. Draw a box on the map to narrow the search.

Your recording stays on your computer. Flight archives start in March 2023 and take several GB per day. The first search can take hours. Leave both times blank to inspect the audio without downloading flight data.

<details>
<summary>Use the command line</summary>

Scan the audio offline and open `scan/discovery/discovery.png` to see the pitch curves.

```bash
dopplergeist discover recording.mp3 --output scan --plot-summary
```

To search for a location, replace the example start times and Berlin bounds (west, south, east, north) with your own.

```bash
dopplergeist analyze recording.mp3 --jobs cli-jobs --online --max-runtime 14400 \
  --start-utc 2026-05-17T18:00:00Z --end-utc 2026-05-17T18:10:00Z \
  --country DE --bounds 13.0 52.0 14.0 53.0
```

[Country profiles](docs/COUNTRIES.md) · [Saved jobs and search options](docs/PRODUCT.md)

</details>

## Validation and results

In the [Livermore development test](benchmarks/LIVERMORE.md), the top suggestion was within 1 km of the phone for 12 of 17 recordings. The search covered 35 × 33 km and allowed ±5 seconds around each reported start time. All 17 results were [inconclusive](docs/CONFIDENCE.md). No real recording has yet yielded a confirmed location.

[PolyForm Noncommercial 1.0.0](LICENSE) · [Commercial licensing](docs/COMMERCIAL-LICENSING.md) · [Contributing](.github/CONTRIBUTING.md)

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
