#!/usr/bin/env python3
r"""Time fresh automatic analyses and reject output drift on public Livermore WAVs.

Prepare the public downloads, terrain and published.sqlite as in LIVERMORE.md.
Use two installed Python executables or two src directories with the same dependencies
and FFmpeg on PATH. Build the native modules in both trees when testing native code.

  python benchmarks/compare_livermore.py results/pair --before ../old/src --after src \
      --data data/livermore --index results/livermore/published.sqlite \
      --cases N86LP_R01,N9393T_R02 --start-error 60 --rounds 2

Each round alternates order. Wall time includes interpreter startup, imports and
writing the answer. Checks run outside the timer. For all eligible recordings
add --cases all --accuracy. Only the driver scores the published coordinates,
after all pairs match. See LIVERMORE.md for the limits of these reported sites.
--gpu-after requests acceleration. Check worker diagnostics for actual use.
"""
import argparse
from collections import Counter
from contextlib import closing
import csv
from datetime import datetime, timedelta
import filecmp
import hashlib
from itertools import zip_longest
import json
import os
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
import sys
import time
import zipfile

GPU_AUDIO = {"gpu_median.py", "gpu_median.ptx", "median.cu"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def digest(path, method="sha256"):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, method).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode()


def identity(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def recordings(args):
    # Praveen Pathak, Zenodo 24075029 v2, CC BY 4.0. Keep only the recording
    # clock and anonymous audio path in each request, never the location or ID.
    archive = args.data / "raw_flight_data.zip"
    sheet = args.data / "final_results_40_cases.csv"
    require(digest(archive, "md5") == "3f41bfd6ebaaddb86bdc50ae306c4093"
            and digest(sheet, "md5") == "33e249ce500f678d533150a65ec67118", "Wrong Livermore release")
    with args.aircraft.open(encoding="utf-8-sig") as stream:
        eligible = {r["registration"] for r in csv.DictReader(stream) if r["class"] in {"piston", "turbine"}}
    with sheet.open(encoding="utf-8-sig") as stream:
        rows = {r["case"]: (r["category"], r["audio_file"], r["audio_start_utc"])
                for r in csv.DictReader(stream) if r["case"].split("_")[0] in eligible}
    require(len(rows) == 36, "Unexpected set of eligible Livermore recordings")
    cases = list(rows) if args.cases == "all" else [s.strip() for s in args.cases.split(",")]
    require(len(set(cases)) == len(cases) and set(cases) <= rows.keys(), "Unknown, excluded or duplicate case")
    error = timedelta(seconds=args.start_error)
    with zipfile.ZipFile(archive) as z:
        for number, case in enumerate(cases, 1):
            category, audio, start_utc = rows[case]
            wav = args.output / f"{number}.wav"
            wav.write_bytes(z.read(f"raw_flight_data/{category}/{case}/{audio}"))
            start = datetime.fromisoformat(start_utc)
            yield case, {"schema_version": 1, "audio_path": str(wav),
                         "time_window": {"source": "user", "start_utc": (start-error).isoformat(),
                                         "end_utc": (start+error).isoformat()},
                         "search": {"coverage": "conus", "bounds_wsen": [-122., 37.55, -121.6, 37.85]}}


def accuracy(data, answers):
    from pyproj import Geod

    geod = Geod(ellps="WGS84")
    with (data / "final_results_40_cases.csv").open(encoding="utf-8-sig") as stream:
        truth = {r["case"]: r for r in csv.DictReader(stream)}
    errors, accepted = [], 0
    for case, path in answers.items():
        row, answer = truth[case], read(path)
        accepted += answer["status"] == "succeeded"
        if answer.get("candidates"):
            first = answer["candidates"][0]
            errors.append(geod.inv(float(row["observer_lon"]), float(row["observer_lat"]),
                                   first["lon"], first["lat"])[2])
    print(f"Recordings {len(answers)}, listed {len(errors)}, accepted {accepted}.")
    if errors:
        print(f"Median first-place error among listed recordings {median(errors):.1f} m")
    for radius in (100, 500, 1000):
        print(f"First place within {radius} m: {sum(d <= radius for d in errors)}/{len(answers)}")


def worker(out):
    src, request, config = json.load(sys.stdin)
    if src:
        sys.path.insert(0, src)
    from dopplergeist import automatic
    from dopplergeist.jobs import write_json

    package = Path(automatic.__file__).resolve().parent
    if src:
        require(package.samefile(Path(src) / "dopplergeist"), "Wrong package imported")
    result = automatic.analyze(request, out, config)
    require(result["status"] in {"succeeded", "inconclusive"}, result.get("message", "Analysis failed"))
    write_json(out / "answer.json", result)
    print(package)


def run(engine, out, request, config, gpu):
    src = str(engine.resolve()) if engine.is_dir() else None
    # Keep interpreter symlinks intact so separate virtual environments stay separate.
    command = [sys.executable if src else engine.absolute(), "-B", Path(__file__).resolve(), "--worker", out]
    env = dict(os.environ, MPLBACKEND="Agg", PYTHONHASHSEED="0", PYTHONUTF8="1")
    for key in ("PYTHONPATH", "DOPPLERGEIST_MEDIAN_BACKEND", "DOPPLERGEIST_GPU_SEARCH"):
        env.pop(key, None)
    if gpu:
        env.update(DOPPLERGEIST_MEDIAN_BACKEND="ptx", DOPPLERGEIST_GPU_SEARCH="1")
    for name in ("NUMBA", "OMP", "OPENBLAS", "MKL", "NUMEXPR"):
        env[name + "_NUM_THREADS"] = "1"
    payload = json.dumps([src, request, config]).encode()
    start = time.perf_counter()
    done = subprocess.run(command, input=payload, env=env, stdout=subprocess.PIPE, check=True)
    wall = time.perf_counter() - start
    package = Path(done.stdout.decode("utf-8").splitlines()[-1])
    meta, answer = read(out / "provenance.json"), read(out / "answer.json")
    audio = read(out / "resume.json")["identity"]
    require(audio.get("median_backend", "cpu") == ("ptx" if gpu else "cpu"), "Unexpected audio backend")
    if gpu:
        required = GPU_AUDIO if (package / "gpu_median.ptx").is_file() else GPU_AUDIO - {"gpu_median.ptx"}
        require(required <= audio["modules"].keys(), "Missing PTX audio identity")
    for hashes in (meta["implementation_files"], audio["modules"]):
        require(all(Path(k).name == k and digest(package / k) == v for k, v in hashes.items()),
                f"Implementation digest mismatch in {out}")
    recording = answer["recording"]
    require(meta["ground_truth_used_by_search"] is False and meta["event_selection"] == "automatic_whole_recording"
            and meta["operator_configuration_sha256"] == identity(config)
            and meta["source_sha256"] == recording["source_sha256"] == digest(Path(request["audio_path"]))
            and all(datetime.fromisoformat(recording["time_window"][k]) == datetime.fromisoformat(request["time_window"][k])
                    for k in ("start_utc", "end_utc")), f"Input or configuration changed in {out}")
    search = out / "search/search-report.json"
    detail = "no search"
    if search.exists():
        runtime = read(search.with_name("manifest.json"))["configuration"]["runtime"]
        require(runtime.get("cuda_search_requested", False) is gpu, "Unexpected CUDA request")
        report = read(search)
        detail = f"search {report['elapsed_s']:.3f}s, {report['grid_points_searched']} grid points"
    print(f"{out.name} wall {wall:.3f}s, analysis {meta['elapsed_s']:.3f}s, {detail}, "
          f"{answer['status']}, {len(answer.get('candidates') or [])} candidates", flush=True)
    return wall, meta


def normalized(root, name, meta):
    """Recognize only specific timing, temporary name and implementation fields."""
    obj = read(root / name)
    code, run_id = meta["implementation_files"], meta.get("search_run_hash")
    if name == "provenance.json":
        for key in ("implementation_files", "search_run_hash", "elapsed_s"):
            obj.pop(key, None)
    elif name == "resume.json":
        # run() already checked the selected backend and every installed file.
        audio = obj["identity"]
        audio.pop("median_backend", None)
        audio["modules"] = sorted(audio["modules"].keys() - GPU_AUDIO)
        intake = "intake/intake.json"
        require(obj["files"].pop(intake) == digest(root / intake), "Invalid intake checkpoint")
    elif name in {"intake/intake.json", "discovery/intake_high/intake.json"}:
        cmd = obj["decode"]["command"]
        if Path(cmd[-1]).parent == root / "discovery/intake_high" and Path(cmd[-1]).name.startswith(".decode-"):
            cmd[-1] = ".decode-temporary"
    elif name == "search/manifest.json":
        config = obj["configuration"]
        require(identity(config) == run_id and config.pop("code") == code, "Invalid search identity")
        runtime = config["runtime"]
        runtime.pop("cuda_search_requested", None)
        for kind in ("ridge", "screen", "acoustic", "trials"):
            key = "ridge_fit_backend" if kind == "ridge" else kind + "_backend"
            if key in runtime:
                label, binary = runtime[key].split(":")
                require(any(k.startswith(f"_native_{kind}.") and k.endswith((".pyd", ".so")) and v == binary
                            for k, v in code.items()), f"Invalid {key} identity")
                runtime[key] = label
    if name.startswith("search/") and "run_hash" in obj:
        require(obj.pop("run_hash") == run_id, f"Wrong run in {name}")
    if name == "search/search-report.json":
        obj.pop("elapsed_s")
        obj.pop("process_peak_rss_mib")
    if name in {"search/search-report.json", "refined-candidates.json"}:
        domain = obj.get("matching_diagnostics", obj)["finite_search_evidence"]["optimizer_domain"]
        require(domain.pop("run_hash") == run_id and domain.pop("score_code_sha256") == code["search.py"]
                and domain.pop("source_fit_code_sha256") == code["matching.py"], "Invalid optimizer identity")
    return canonical(obj)


def ledger(root, meta):
    path = root / "search/retention.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        require(db.execute("PRAGMA quick_check").fetchall() == [("ok",)], f"Invalid ledger at {path}")
        [(run_id, score)] = db.execute("SELECT * FROM run")
        require(run_id == meta["search_run_hash"], "Wrong retention identity")
        yield "run", score
        schema = db.execute("SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
        require({row[0] for row in schema} == {"run", "stages", "records", "bounds"}, "Unexpected ledger schema")
        yield "schema", schema
        for table in ("stages", "records", "bounds"):
            for row in db.execute(f"SELECT * FROM {table} ORDER BY 1, 2"):
                yield table, row


def compare(first, later):
    (a, am), (b, bm) = first, later

    def files(p):
        return {f.relative_to(p).as_posix() for f in p.rglob("*") if f.is_file()}

    x, y = files(a), files(b)
    require(x == y, f"File set changed in {b}: {sorted(x ^ y)[:5]}")
    counts = Counter(files=len(x), candidates=len(read(a / "answer.json").get("candidates") or []))
    for name in sorted(x):
        if name == "search/retention.sqlite":
            for i, (left, right) in enumerate(zip_longest(ledger(a, am), ledger(b, bm))):
                require(left == right, f"Retention row {i} changed in {b}")
                if left[0] in {"stages", "records", "bounds"}:
                    counts[left[0]] += 1
        elif not filecmp.cmp(a / name, b / name, shallow=False):
            require(name != "answer.json" and name.endswith(".json")
                    and normalized(a, name, am) == normalized(b, name, bm),
                    f"Output changed in {b / name}")
    return counts


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("output", type=Path)
    for key in ("before", "after", "data"):
        p.add_argument("--" + key, type=Path, required=True)
    p.add_argument("--aircraft", type=Path, default=Path(__file__).with_name("livermore-aircraft.csv"))
    p.add_argument("--cache", type=Path)
    p.add_argument("--index", type=Path)
    p.add_argument("--cases", default="N86LP_R01", help="Comma-separated case names, or all for all 36 eligible WAVs")
    p.add_argument("--accuracy", action="store_true", help="After parity, measure first-choice WGS84 error (needs pyproj)")
    p.add_argument("--gpu-after", action="store_true", help="Request PTX audio and GPU search in the after package only")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--start-error", type=float, default=5)
    p.add_argument("--rounds", type=int, default=2)
    args = p.parse_args()
    if min(args.workers, args.rounds) < 1 or not 0 < args.start_error <= 3600:
        p.error("Use positive workers and rounds, with start uncertainty up to 3600 seconds.")
    index = (args.index or args.data / "published.sqlite").resolve(strict=True)
    cache = (args.cache or args.data / "cache").resolve(strict=True)
    config = dict(cache_root=str(cache), flight_indexes=[str(index)], search_workers=args.workers, offline=True)
    args.output = args.output.resolve()
    args.output.mkdir(parents=True)
    implementations, answers, matched = {}, {}, Counter()
    for i, (case, request) in enumerate(recordings(args), 1):
        times = {"before": [], "after": []}
        reference = None
        for r in range(args.rounds):
            for label in (("before", "after") if r % 2 == 0 else ("after", "before")):
                out = args.output / f"{i}-{r+1}-{label}"
                wall, meta = run(getattr(args, label), out, request, config, label == "after" and args.gpu_after)
                code = meta["implementation_files"]
                require(implementations.setdefault(label, code) == code, f"{label} changed during the test")
                if label == "after" and not args.gpu_after:
                    require(code != implementations["before"], "Both packages report identical implementations")
                if reference is None:
                    reference = out, meta
                else:
                    counts = compare(reference, (out, meta))
                    if r == 0:
                        matched.update(counts)  # Count each recording once, even when timing repeats.
                times[label].append(wall)
        before, after = map(median, times.values())
        answers[case] = reference[0] / "answer.json"
        print(f"{case}: parity passed. Median wall {before:.3f}s to {after:.3f}s ({before / after:.2f}x).")
    print(f"Matched {len(answers)} answers, {matched['files']} files, {matched['candidates']} ranked entries, "
          f"{matched['stages']} stages, {matched['records']} records and {matched['bounds']} bounds.")
    if args.accuracy:
        accuracy(args.data, answers)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(Path(sys.argv[2]))
    else:
        main()
