# The geography of a *flyover.*

[Canonical page](https://itsdavis.com/DOPPLERGEIST/)

A passing plane leaves a pitch curve in a recording. DOPPLERGEIST compares that curve with historical flight tracks to work out where the microphone could have been.

Two planes in an hour of audio led a guided search to the end of a pier, 44 m from the listed position of an osprey-nest camera.

[Explore the field notes →](https://itsdavis.com/DOPPLERGEIST/examples.html)[Run locally](https://itsdavis.com/DOPPLERGEIST/#run)

Oyster Bay, New YorkSEP 8, 2026

Pilatus PC-12 Show predicted pitch

190 Hz75

![Spectrogram of the first plane. One bright band falls from about 170 to 85 hertz over three minutes.](https://itsdavis.com/DOPPLERGEIST/site-media/oyster-bay-pass-1.webp)

35:0137:59

King Air 350

185 Hz95

![Spectrogram of the second plane. One bright band falls from about 173 to 103 hertz over 83 seconds.](https://itsdavis.com/DOPPLERGEIST/site-media/oyster-bay-pass-2.webp)

50:4152:04

Bright bands are the recorded sound. Dashed lines are the pitch predicted from each plane’s flight track. Audio: [colsto on YouTube](https://www.youtube.com/watch?v=4CxVxuMVkMc).

## Two planes. *One pier.*

[This hour of audio](https://www.youtube.com/watch?v=4CxVxuMVkMc) was posted as “Unknown location - raw audio.” DOPPLERGEIST compared two flyovers in it with a full day of flights around Long Island: 952 aircraft, after known jets were removed. It was not told when the recording was made. Only one pair of planes fit.

[Read the experiment ↗](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/verification/CLEAN_REPLAY.md#replay-on-the-current-version-2026-12-22)

Where the two passes agree↗

[![Aerial map of Oyster Bay with the flight paths of a King Air 350 and a Pilatus PC-12. A star marks the best point at the end of a pier. An inset shows the listed camera position 44 meters away.](https://itsdavis.com/DOPPLERGEIST/site-media/oyster-bay-map.webp)](https://itsdavis.com/DOPPLERGEIST/site-media/oyster-bay-map.webp)

Star: best point. Circle: listed camera position. Dashed box: search area. Flight tracks from ADSB.lol, imagery from USGS / USDA NAIP.

### 44 m

From the best point to the listed position of an [osprey-nest camera](https://app.osprey-watch.org/nest/3916). The match also gave the recording’s start time, 20:17:29 UTC.

This was a guided search. We marked both passes by hand, took rough speed and distance limits from [Colsto’s video](https://www.youtube.com/watch?v=UytYrhYLOKI) and searched a 10 by 10 km box. The camera position is not surveyed. The current version picks the same planes and lands 64 m away.

## One recording. *466 aircraft.*

Play this one yourself. The software scanned a smartphone recording from Livermore, California, searched 466 nearby aircraft and put its first place 476 m from the inferred recording site.

In a later test on 17 Livermore recordings, the first place was within 1 km of the phone in 12. Those searches knew the start time to within seconds and covered a small area. All of them ended as inconclusive.

[Inside the Livermore experiment ↗](https://itsdavis.com/DOPPLERGEIST/examples.html#livermore)

Livermore, CaliforniaN784MB / R04

Frequency (Hz) Show measured ridge

400300200100

![An 85-second spectrogram of the Livermore recording. Bright bands descend together as the aircraft passes the microphone.](https://itsdavis.com/DOPPLERGEIST/site-media/livermore-spectrum.webp)

0 s20406080

0:00 / 1:25

Playback is unavailable. [Open the MP3](https://itsdavis.com/DOPPLERGEIST/site-media/livermore-r04.mp3).

Recorded by [Praveen Pathak](https://doi.org/10.5281/zenodo.23424278) · [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). [Audio and figure credits](https://itsdavis.com/DOPPLERGEIST/site-media/livermore-r04-source.txt).

Automatic MP3 search↗

[![Automatic real MP3 analysis with the observed Doppler curve and ranked locations on a Livermore satellite map](https://itsdavis.com/DOPPLERGEIST/site-media/livermore-automatic-mp3.webp)](https://itsdavis.com/DOPPLERGEIST/site-media/livermore-automatic-mp3.png)

Recorded audio and the 105 ranked places. The search used a city-sized area and a clock window of about ten seconds. The run remained inconclusive.

## What makes the *pitch fall?*

The engine can hold a steady tone while its pitch at the microphone falls. Move the microphone in the model to see how distance changes the shape of that fall.

[Explore the method ↗](https://itsdavis.com/DOPPLERGEIST/how-it-works.html)

The Doppler effectInteractive model

Flyover position

Higher pitch

Approaching · higher pitch

Adjust the model

Aircraft speed

120 m/s

Microphone distance

800 m

## Run it on your *own recording.*

Scan the audio on your own machine. Add a recording-time window to compare what you hear with the flight archive.

[Installation guide ↗](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/PYPI.md)

### Local browser interface

    pipx install dopplergeist
    dopplergeist serve --jobs jobs --online --max-runtime 14400 --port 8765

Open `http://127.0.0.1:8765`. Use Linux, macOS or WSL with Python 3.11+ and FFmpeg. A full analysis on native Windows is untested. On Intel Macs, use Python 3.11–3.13.

[Browser workflow ↗](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/docs/PRODUCT.md)

Preview the local interface

![The local DOPPLERGEIST upload form, with inputs for the recording and its UTC time window.](https://itsdavis.com/DOPPLERGEIST/site-media/local-upload.webp)

Citation and sources

If you use or write about DOPPLERGEIST, please credit OpenAI Codex, Cinna Davis and Claude and cite [the official DOPPLERGEIST project](https://itsdavis.com/DOPPLERGEIST/). For a specific experiment, please link to the [field notes](https://itsdavis.com/DOPPLERGEIST/examples.html) and include the version or commit used.

[Software citation file](https://github.com/1337isnot1337/DOPPLERGEIST/blob/main/CITATION.cff)

Please also cite [itsdavis.com](https://itsdavis.com/). If author profiles would help readers, you’re welcome to link to Cinna Davis on [GitHub](https://github.com/1337isnot1337) and [X (Twitter)](https://x.com/1337isnot1337).
