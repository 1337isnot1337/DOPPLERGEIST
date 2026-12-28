# Tiled search performance and output checks

## Same answers on 36 public recordings

The CPU comparison used unmodified [ab3fc6d](https://github.com/1337isnot1337/DOPPLERGEIST/commit/ab3fc6df45ff8fae5d336482e1a2e19de30d42ae) on Linux and every eligible WAV from [Praveen Pathak’s Livermore v2](https://doi.org/10.5281/zenodo.24075029) (CC BY 4.0). Each search used the published start ±5 seconds, a common 35 × 33 km region and all eligible published tracks. Four jets were excluded. The search received anonymous audio without target aircraft, event hints or phone coordinates.

**36/36 answers matched byte for byte**, including 3,663 ranked candidates. Both builds searched 35 recordings. One stopped at `unreconciled_discovery_group`. All 36 decisions were inconclusive.

| First candidate vs reported phone position | ≤100 m | ≤500 m | ≤1,000 m | Median among 35 listed |
| --- | ---: | ---: | ---: | ---: |
| Reference | 5/36 | 26/36 | 32/36 | 241.2 m |
| Optimized CPU | 5/36 | 26/36 | 32/36 | 241.2 m |

The driver scores WGS84 distances after the comparisons. The two reported sites lack independent survey, and the supplied tracks omit competing traffic. This is a [regional development benchmark](LIVERMORE.md). No result met the acceptance criteria.

[The comparator](compare_livermore.py) checked 2,201 paired files. It compares answers and binary outputs byte for byte, JSON values without tolerances, and SQLite schemas and ordered rows. The ledgers covered 1,266 stages, 168,927 records and 17,834 bounds. It accounts for validated implementation and run identities, requested backends, temporary decoder names, elapsed time and peak memory. Separate controls on disposable copies detected a changed answer, a removed record and a swapped tile. The restored copies passed.

## Elapsed time for a wider clock window

Four alternating pairs per row, one analysis at a time, on an Intel Core i5-13600K with 128 GB RAM and an RTX 4070 Ti SUPER. Each process starts fresh, imports the package, decodes `N86LP_R01`, discovers events, searches with two workers and writes the answer. Downloads and comparison are outside the timer. The 36-case check above ran in four groups and is excluded from the medians.

| Comparison | Median before | Median after | Change in wall time |
| --- | ---: | ---: | ---: |
| Linux, upstream → optimized CPU | 20.799 s | 13.043 s | −37.3% |
| Windows, reference → optimized CPU | 37.066 s | 24.336 s | −34.3% |
| Windows, optimized CPU → same build with CUDA audio and search | 24.370 s | 24.826 s | +1.9% |

Every pair matched on the same platform. At ±60 seconds each run searched 1,174 coarse positions and returned 105 candidates. The first candidate missed by about 1.66 km, outside all three radii. All decisions stayed inconclusive. The GPU run includes startup and transfer costs. Each CUDA run used the audio filter and served 4,234 propagation requests. CPU was faster on this workload.

On Windows, upstream failed on the unchanged public index because `stat` and `fstat` disagreed on `st_ctime_ns`. The reference includes only the [file-identity fix](https://github.com/ipechman/DOPPLERGEIST/commit/83ee9daa7750d02110118e42e8765504c96ef49e). It keeps the open-handle mutation checks and reopens the name to detect replacement.

Ubuntu 24.04 under WSL2 used Python 3.13.18, GCC 13.3 and FFmpeg 6.1.1. Windows 11 used Python 3.13.9, MSVC, CUDA 13.3 and FFmpeg 9.1. Both used NumPy 2.5.5, SciPy 1.18.1, pandas 3.1.2 and Numba 0.68.1. Timings depend on the hardware and workload.

## Reproduce

Use FFmpeg and one fresh virtual environment for both checkouts. From this branch on Linux, run

```sh
git worktree add --detach ../dg-base ab3fc6d
python -m pip install 'setuptools>=77.0.3' wheel -e .
(cd ../dg-base && python setup.py build_ext --inplace)
python setup.py build_ext --inplace
python benchmarks/livermore_e2e.py results/setup --flights published --cases N86LP_R01
python benchmarks/compare_livermore.py results/all --before ../dg-base/src --after src \
    --data data/livermore --index results/setup/published.sqlite --cases all --rounds 1 --accuracy
python benchmarks/compare_livermore.py results/timed --before ../dg-base/src --after src \
    --data data/livermore --index results/setup/published.sqlite --start-error 60 --rounds 4 --accuracy
```

Choose a fresh output folder per command. For Windows, use the reference with the file-identity fix above. Both builds should have all seven native extensions. You can also pass two installed Python executables to `--before` and `--after`.

## Optional CUDA

CPU remains the default. Run `python scripts/build_cuda.py` with `nvcc` before installing from a clean checkout. The 64-bit Windows or Linux NVIDIA driver loads the resulting PTX on compute capability 7.5 or newer.

- `DOPPLERGEIST_MEDIAN_BACKEND=ptx` selects the 31-bin audio filter. The existing `cpu` and CuPy `cuda` choices still work.
- `DOPPLERGEIST_GPU_SEARCH=1` enables GPU propagation for eligible parallel robust-ridge searches with a start window at least 60 seconds wide. It needs the native acoustic module. The workers check startup batches against CPU results and fall back to CPU when necessary.
- For the GPU comparison use the last command with `--before src --after src --gpu-after` and a new output folder. Check stderr for device use and the request count.

## Earlier Windows application results

These separate measurements preceded the portable changes. The incomplete private workload cannot be reproduced from the public repository. Times are median seconds over four rotated runs per engine on the same host.

| Workload | Workers | Reference | Optimized CPU | Optional GPU search |
| --- | ---: | ---: | ---: | ---: |
| 16 coarse roots | 4 | 52.99 | 16.52 | 17.47 |
| 16 roots plus refinement | 4 | 175.99 | 47.70 | 54.64 |
| 76 held-out tiles | 19 | 112.49 | 35.60 | 41.42 |

An offline CPU replay matched 5,024 tile payloads and 1,410 split decisions after accounting for verified run identities and relocated terrain. Separate numerical checks matched 6,041,267 propagation outputs and 6,634,404 grid pairs, including unsupported values. The maximum travel-time residual across 5,652,988 finite checks was 0.163 µs.

On a separate 1,200-trace [ADSB.lol](https://github.com/adsblol/globe_history_2026) sample (ODbL), CPU time fell from 45.42 to 30.86 seconds but wall time rose from 108.76 to 132.42 seconds. Cold archive preparation can still be slower. The earlier Windows suite had 595 passes, 114 skips and 10 shared failures in both builds. Those historical checks included platform-dependent file handling and numerical or fixture assumptions.
