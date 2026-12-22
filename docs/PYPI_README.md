# DOPPLERGEIST

![DOPPLERGEIST — aircraft Doppler audio geolocation](https://raw.githubusercontent.com/1337isnot1337/DOPPLERGEIST/main/docs/assets/dopplergeist-banner.svg)

When a plane flies past, its sound drops in pitch, like a passing siren. **DOPPLERGEIST** measures that drop in a recording and compares it with public ADS-B flight tracks to rank the places where the microphone could have been. It has a command line and a local browser page.

It searches propeller aircraft only and leaves out jets. You need to know when the recording started, at least as an earliest and a latest time in UTC. Many recordings end as "inconclusive", above all those with a single flyover.

![Automatic MP3 flyover analysis and ranked aircraft search](https://raw.githubusercontent.com/1337isnot1337/DOPPLERGEIST/main/docs/assets/livermore-automatic-mp3.png)

In a development test near Livermore, California, the first suggestion was within 1 km of the phone in 12 of 17 cases. Every result remained inconclusive. The search used a start time known to within 5 seconds and a 35 by 33 km area. [Benchmark and limits](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/benchmarks/LIVERMORE.md). The picture shows an older experiment, described [here](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/LIVERMORE_DEMO.md).

## Install

Requires **Python 3.11+**. Intel Macs require Python 3.11–3.13; Python 3.14 on Intel macOS is not supported. Install **FFmpeg** separately so that both `ffmpeg` and `ffprobe` are on your `PATH`.

DOPPLERGEIST is developed on Linux and also supports macOS. On Windows the program,
its browser page and job control are checked in CI. A full analysis there is untested,
so use WSL, which works like Linux.

For the CLI:

```sh
pipx install dopplergeist
dopplergeist --help
```

For a Python environment:

```sh
python -m pip install dopplergeist
```

The installed environment takes about 1 GB.

## Use

Check a recording first. This needs no flight data:

```sh
dopplergeist discover recording.mp3 --output scan --plot-summary
```

Open `scan/discovery/discovery.png`. The search needs long lines that fall smoothly from left to right.

Launch the locally hosted upload interface:

```sh
dopplergeist serve --jobs jobs --online --max-runtime 14400 --port 8765
```

Open `http://127.0.0.1:8765`, upload the recording, and enter the earliest and latest UTC time at which it could have started. The first search of a day downloads about 2.4 to 3.7 GB of flight data and needs about 2 GB more for its index. Flight data start in March 2023.

The same from the command line, with Berlin as the search area:

```sh
dopplergeist analyze recording.mp3 --jobs cli-jobs \
  --start-utc "2026-05-17T18:00:00Z" \
  --end-utc "2026-05-17T18:10:00Z" \
  --time-source "how you know the time" \
  --country DE --bounds 13.0 52.0 14.0 53.0 \
  --online --max-runtime 14400
```

## Documentation

- [Source code and full README](https://github.com/1337isnot1337/DOPPLERGEIST)
- [Installation and reproducibility](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/SETUP.md)
- [How the geolocation pipeline works](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/METHODOLOGY.md)
- [Validation and limitations](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/CONFIDENCE.md)
- [Issues and feature requests](https://github.com/1337isnot1337/DOPPLERGEIST/issues)

## Citation and sources

If you use or write about DOPPLERGEIST, please credit OpenAI Codex, Cinna Davis and Claude and cite the [source repository](https://github.com/1337isnot1337/DOPPLERGEIST) and [itsdavis.com](https://itsdavis.com/). Include the [package version you used](https://pypi.org/project/dopplergeist/#history). For a specific experiment, please link to the [field notes](https://itsdavis.com/DOPPLERGEIST/examples.html).

If author profiles would help readers, you’re welcome to link to Cinna Davis on [GitHub](https://github.com/1337isnot1337) and [X (Twitter)](https://x.com/1337isnot1337).

## License

**PolyForm Noncommercial License 1.0.0.** Noncommercial uses are permitted under the terms of that license; commercial uses that are not otherwise authorized need a separate agreement with the applicable copyright holders. Earlier MIT-licensed releases retain the permissions originally granted for those versions. [Commercial licensing details](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/COMMERCIAL-LICENSING.md).
