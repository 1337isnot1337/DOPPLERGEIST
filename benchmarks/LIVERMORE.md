# How close the first place is on the Livermore recordings

`livermore_e2e.py` runs the whole program on public recordings of real aircraft. For each recording it reports how far the first
listed place is from the place where the phone was.

Praveen Pathak published 40 smartphone recordings from Livermore, California, in the May 2026 dataset
([Zenodo, version 2](https://doi.org/10.5281/zenodo.24075029), CC BY 4.0).

To time two builds on the same WAVs and check the saved results, see
[Tiled search performance and output checks](SEARCH_PERFORMANCE.md).

## Run it

Install FFmpeg and activate a Python environment as in the [packaging guide](../docs/PYPI.md). From the repository root, run

```bash
python -m pip install -e .
python benchmarks/livermore_e2e.py results/livermore
```

The first run downloads everything it needs into `data/livermore` and checks the recordings against the checksums of the Zenodo record.
`--data` names another folder. If a run is interrupted, the same command continues it. `table.md` in the output folder holds the table
and the counts. Use a separate output folder for each code revision and flight dataset. For a short run, add
`--cases N86LP_R01`. The command rejects cases outside the selected dataset. It counts only completed analyses,
including those the program labels inconclusive.

On the short run with the archived traffic at `1043024`, the first suggestion for `N86LP_R01` was 921 m from
the reported phone position. Suggestion 12 was 50 m away. The program had too few independent events to
confirm a location. That distinction is why the tables report the first suggestion and the closest one separately.

| | Real traffic | Published tracks |
|---|---|---|
| Option | none, this is the default | `--flights published` |
| Recordings | 17 from May 17, 2026 | 36 |
| Aircraft in the search | eligible propeller aircraft in the ADSB.lol archive for that day | eligible aircraft in the published dataset |
| Disk space | about 6 GB | about 0.6 GB |
| Time | about 35 minutes for the downloads and the flight index, once, then 16 minutes | about 30 minutes |

The times are from a laptop with 12 cores that also did other work.

The day’s traffic archive poses the harder identification problem. Between 45 and 80 other aircraft were close enough to be confused with the right one. With the
published tracks there are 0 to 6. They cover the other days without another 3 GB download for each day.

## What the program gets

- the audio, unchanged
- the published start time, plus or minus 5 seconds (`--start-error` changes this)
- one box of about 35 by 33 km, the same for every recording: 122.00 to 121.60 W, 37.55 to 37.85 N
- the flight tracks

It does not get the place, the aircraft, or the time or frequency of the flyover. The script reads those afterwards to label the result.

## Results

All three versions are from December 2026. The first is the state before the search kept going when one group of curves could not be used.
The numbers were measured with an earlier form of this script and a flight index cut to the region. For the newest version, this script gave
the same first place in all 17 recordings with real traffic. The 36 published-track cases also reproduced the newest
column’s counts at [1043024](https://github.com/1337isnot1337/DOPPLERGEIST/commit/1043024f487ff1e7a866eb8e62da0177be95acb9).
OpenAI Codex recalculated the distances from the saved candidate coordinates and checked the aircraft identifiers
against the recording metadata. Claude developed the benchmark for Cinna Davis.

The 17 recordings from May 17, 2026 used the day’s archived traffic.

| | First version (2938778) | Middle version (71b886e) | Newest (e61260e) |
|---|---|---|---|
| Recordings | 17 | 17 | 17 |
| With a listed place | 2 | 16 | 16 |
| Right aircraft first | 1 | 11 | 14 |
| First place within 100 m | 0 | 2 | 3 |
| First place within 500 m | 1 | 7 | 9 |
| First place within 1000 m | 1 | 7 | 12 |
| Any listed place within 100 m | 1 | 9 | 14 |
| Any listed place within 500 m | 1 | 9 | 15 |
| Any listed place within 1000 m | 1 | 9 | 16 |
| Accepted by the program | 0 | 0 | 0 |

The second comparison uses only the publisher’s tracks for 36 eligible recordings. It includes the same 17 cases.

| | First version (2938778) | Middle version (71b886e) | Newest (e61260e) |
|---|---|---|---|
| Recordings | 36 | 36 | 36 |
| With a listed place | 5 | 34 | 35 |
| Right aircraft first | 5 | 33 | 35 |
| First place within 100 m | 1 | 3 | 5 |
| First place within 500 m | 1 | 19 | 26 |
| First place within 1000 m | 4 | 24 | 32 |
| Any listed place within 100 m | 4 | 30 | 35 |
| Any listed place within 500 m | 5 | 30 | 35 |
| Any listed place within 1000 m | 5 | 30 | 35 |
| Accepted by the program | 0 | 0 | 0 |

Distance of the first place, with real traffic:

| Recording | 2938778 | 71b886e | e61260e |
|---|---|---|---|
| N86LP_R01 | none | 1112 m | 921 m |
| N9393T_R02 | none | 457 m | 58 m |
| N788BM_R03 | none | 19716 m (other) | 1868 m |
| N60RS_R11 | none | 86 m | 134 m |
| N4040_R12 | 17097 m (other) | 17087 m (other) | 176 m |
| N795MM_R13 | none | 413 m | 573 m |
| N248LF_R14 | none | 6565 m | 149 m |
| N913TC_R15 | none | 404 m | 285 m |
| N413AK_R16 | none | 78 m | 246 m |
| N500MG_R17 | 438 m | 451 m | 512 m |
| N621KS_R18 | none | 4960 m (other) | 6138 m (other) |
| N172EL_R35 | none | 18327 m (other) | 1188 m |
| N748SP_R36 | none | 12923 m (other) | 13113 m (other) |
| N61NG_R37 | none | 104 m | 53 m |
| N456CS_R38 | none | 5337 m | 147 m |
| N231DT_R57 | none | none | none |
| N67WL_R59 | none | 5108 m | 95 m |

"none" means that the program listed no place. "(other)" means that the first place belongs to another aircraft.

## How exact the start time has to be

The 17 recordings with real traffic ran three times at
[a15e545](https://github.com/1337isnot1337/DOPPLERGEIST/commit/a15e5458000033d3a44e62bb878703d91cf22c16). Only the start time range changed.
The [plan](https://github.com/1337isnot1337/DOPPLERGEIST/issues/63#issuecomment-7965989663) was written down before the runs. The start times come from the
names of the published files, not from a fit, and every range contains the published time.

```bash
python benchmarks/livermore_e2e.py results/livermore-300 --start-error 300
```

| Start time known to | 5 seconds | 1 minute | 5 minutes |
|---|---|---|---|
| Recordings | 17 | 17 | 17 |
| With a listed place | 16 | 16 | 16 |
| Right aircraft first | 14 | 11 | 8 |
| Right aircraft anywhere in the list | 16 | 16 | 16 |
| First place within 100 m | 3 | 2 | 2 |
| First place within 500 m | 9 | 4 | 3 |
| First place within 1000 m | 12 | 5 | 4 |
| Any listed place within 100 m | 14 | 8 | 7 |
| Any listed place within 500 m | 15 | 10 | 9 |
| Any listed place within 1000 m | 16 | 11 | 9 |
| Accepted by the program | 0 | 0 | 0 |
| Time for all 17 on a busy server | 30 minutes | 2.5 hours | 8.8 hours |

Distance of the first place:

| Recording | 5 seconds | 1 minute | 5 minutes |
|---|---|---|---|
| N86LP_R01 | 920 m | 1086 m | 1085 m |
| N9393T_R02 | 58 m | 19753 m (other) | 19754 m (other) |
| N788BM_R03 | 1868 m | 22095 m (other) | 12107 m (other) |
| N60RS_R11 | 133 m | 134 m | 134 m |
| N4040_R12 | 176 m | 12229 m (other) | 17977 m (other) |
| N795MM_R13 | 572 m | 3393 m | 12469 m (other) |
| N248LF_R14 | 149 m | 7361 m | 17510 m |
| N913TC_R15 | 286 m | 4912 m | 16041 m |
| N413AK_R16 | 246 m | 5182 m | 21009 m |
| N500MG_R17 | 513 m | 506 m | 511 m |
| N621KS_R18 | 6137 m (other) | 1639 m | 13010 m (other) |
| N172EL_R35 | 1187 m | 12953 m (other) | 19034 m (other) |
| N748SP_R36 | 13113 m (other) | 7257 m (other) | 9405 m (other) |
| N61NG_R37 | 53 m | 53 m | 53 m |
| N456CS_R38 | 148 m | 150 m | 11256 m (other) |
| N231DT_R57 | none | none | none |
| N67WL_R59 | 95 m | 95 m | 95 m |

- A narrower range helped 9 recordings. Going from 5 minutes to 5 seconds put the right aircraft first in 6 more (R02, R03, R12, R13, R35 and R38).
  In 3 others (R14, R15 and R16) the right aircraft was already first, and the first place moved from 16 to 21 km away to within 300 m.
- It made little or no difference for 5 (R01, R11, R17, R37 and R59). Their first place moved by less than 200 m.
- It did not help the other 3. R18 was right only with 1 minute, R36 never, and R57 has no curves that can be searched.

With one flyover, a range of a minute is already long enough for another aircraft, or another part of the same flight, to fit as well.
So give the start time to the second if you can.

## What compression costs

The same 17 recordings, with the start time known to 5 seconds, ran again from compressed copies at
[8c26fb5](https://github.com/1337isnot1337/DOPPLERGEIST/commit/8c26fb5917b5ffea1b908540d98e53edf30040f2). The WAV column is the
5-second run above. The search code is the same in both versions. The
[plan](https://github.com/1337isnot1337/DOPPLERGEIST/issues/54#issuecomment-8010197420) was written down before the runs.

```bash
python benchmarks/livermore_e2e.py results/livermore-mp3 --encode mp3-64k
python benchmarks/livermore_e2e.py results/livermore-opus --encode opus-24k
```

| Audio | Published WAV | MP3, 64 kb/s | Opus, 24 kb/s |
|---|---|---|---|
| Recordings | 17 | 17 | 17 |
| With a listed place | 16 | 17 | 16 |
| Right aircraft first | 14 | 13 | 10 |
| First place within 100 m | 3 | 3 | 1 |
| First place within 500 m | 9 | 9 | 3 |
| First place within 1000 m | 12 | 10 | 6 |
| Any listed place within 100 m | 14 | 13 | 12 |
| Any listed place within 500 m | 15 | 15 | 13 |
| Any listed place within 1000 m | 16 | 16 | 14 |
| Accepted by the program | 0 | 0 | 0 |

Distance of the first place:

| Recording | Published WAV | MP3, 64 kb/s | Opus, 24 kb/s |
|---|---|---|---|
| N86LP_R01 | 920 m | 980 m | 980 m |
| N9393T_R02 | 58 m | 92 m | none |
| N788BM_R03 | 1868 m | 321 m | 20115 m (other) |
| N60RS_R11 | 133 m | 91 m | 4915 m |
| N4040_R12 | 176 m | 188 m | 14787 m (other) |
| N795MM_R13 | 572 m | 13385 m (other) | 772 m |
| N248LF_R14 | 149 m | 258 m | 219 m |
| N913TC_R15 | 286 m | 284 m | 136 m |
| N413AK_R16 | 246 m | 312 m | 1555 m |
| N500MG_R17 | 513 m | 1203 m | 873 m |
| N621KS_R18 | 6137 m (other) | 6139 m (other) | 6118 m (other) |
| N172EL_R35 | 1187 m | 1154 m | 14232 m (other) |
| N748SP_R36 | 13113 m (other) | 13116 m (other) | 13101 m (other) |
| N61NG_R37 | 53 m | 49 m | 24 m |
| N456CS_R38 | 148 m | 155 m | 3234 m |
| N231DT_R57 | none | 4091 m (other) | 13544 m (other) |
| N67WL_R59 | 95 m | 4772 m | 5980 m |

- MP3 at 64 kb/s changed the counts little. R13, R17 and R59 moved out of the first 1 km, and R03 moved in.
- Opus at 24 kb/s is about the quality of a voice message. It cost 4 of the 14 right aircraft and 6 of the 12 first places within 1 km.
  In R02, R03 and R12 the program measured the falling tones over a shorter time, or in more pieces, than in the WAV file.

So use the original file from the phone, not a copy that a chat app has compressed. This tests the codec only. A phone's own noise
reduction and gain control come before it and are not measured here.

## Limits

These numbers show whether a change helps. They do not show how accurate the program is on a new recording.

- The recordings come from two places only, 6.6 km apart: 37 from one and 3 from the other.
- They were used during development. The changes between these versions were chosen with these recordings in view.
- The distance is to the phone position that the publisher states. Nobody surveyed it.
- The start time is known to 5 seconds and the area is small. Most recordings from elsewhere come with less, and the results get worse [quickly](#how-exact-the-start-time-has-to-be).
- The program accepted none of these places. It lists them as possible places and calls each result inconclusive.
- Four recordings are of jets (N394FX_R20, N563FX_R21, N958JX_R50 and N7PG_R60). The program never searches jets, so they are left out.

`livermore-aircraft.csv` gives the ICAO address, type and class of each aircraft. They come from the
[tar1090 aircraft database](https://github.com/wiedehopf/tar1090-db). The flight data are from the public
[ADSB.lol archive on GitHub](https://github.com/adsblol/globe_history_2026) (ODbL). The flight archive comes from that source.
