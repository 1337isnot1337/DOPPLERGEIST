#!/usr/bin/env python3
"""Run DOPPLERGEIST on the public Livermore recordings and count how close the first place is.

  PYTHONPATH=src python benchmarks/livermore_e2e.py results/livermore

The program gets each recording, its start time to 5 s (or --start-error) and one box for all of them. The published
position and aircraft are read afterwards, to label the result. LIVERMORE.md says what the numbers mean and what they do not.
"""
import argparse
import csv
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pandas as pd
from pyproj import Geod
import rasterio

from dopplergeist.data_access import CachedTerrain, FlightCache, FlightIndex, download
from dopplergeist.tracks import read_kml

HERE = Path(__file__).parent
RECORD = "https://zenodo.org/api/records/24075029/files"  # version 2, Praveen Pathak, CC BY 4.0
FILES = {"final_results_40_cases.csv": (25838, "33e249ce500f678d533150a65ec67118"),
         "raw_flight_data.zip": (132352360, "3f41bfd6ebaaddb86bdc50ae306c4093")}
DAY = "2026-05-17"
BOX = ("-122.00", "37.55", "-121.60", "37.85")  # contains both published places and is centred on neither
RADII = (100, 500, 1000)
ENCODINGS = {"mp3-64k": (".mp3", ("-c:a", "libmp3lame", "-b:a", "64k")),
             "opus-24k": (".ogg", ("-c:a", "libopus", "-b:a", "24k"))}


def recordings(data):
    """Download the dataset if it is missing, and return its table with the aircraft added."""
    for name, (size, md5) in FILES.items():
        download(f"{RECORD}/{name}/content", data / name, size=size)
        if hashlib.md5((data / name).read_bytes()).hexdigest() != md5:
            raise SystemExit(f"{data / name} does not match the checksum of the Zenodo record")
    if not (data / "raw_flight_data").exists():
        with zipfile.ZipFile(data / "raw_flight_data.zip") as archive:
            archive.extractall(data)
    aircraft = {row["registration"]: row for row in csv.DictReader((HERE / "livermore-aircraft.csv").open())}
    rows = list(csv.DictReader((data / "final_results_40_cases.csv").open()))
    return [dict(row, **aircraft[row["case"].split("_")[0]],
                 folder=data / "raw_flight_data" / row["category"] / row["case"]) for row in rows]


def published_index(rows, geoid_path, path):
    """Index only the tracks that the publisher recorded, for the days without a downloaded archive."""
    frames = []
    with rasterio.open(geoid_path) as geoid:
        for row in rows:
            frame = read_kml(row["folder"] / row["track_file"])
            # The files give heights above mean sea level. The index needs heights above the ellipsoid.
            frame["alt_m"] += [value[0] for value in geoid.sample(zip(frame.lon, frame.lat))]
            frames.append(frame.assign(flight_id=row["icao"], typecode=row["typecode"], altitude_basis="ellipsoidal"))
    tracks = pd.concat(frames).drop_duplicates(["flight_id", "time_s"]).sort_values(["flight_id", "time_s"])
    FlightIndex.build(path, [tracks], sources=[{"path": "raw_flight_data.zip"}],
                      coverage={"bounds": [-125, 35, -119, 40], "all_aircraft": False,
                                "time_range_s": [float(tracks.time_s.min()), float(tracks.time_s.max())]},
                      class_map={row["typecode"]: row["class"] for row in rows})


def encoded(row, out, encoding):
    """Return the published recording, or a compressed copy of it."""
    source = row["folder"] / row["audio_file"]
    if encoding is None:
        return source
    suffix, options = ENCODINGS[encoding]
    copy = out / "audio" / f"{row['case']}{suffix}"
    if not copy.exists():
        copy.parent.mkdir(exist_ok=True)
        draft = copy.with_name("draft" + suffix)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(source), *options, str(draft)], check=True)
        draft.replace(copy)
    return copy


def analyze(row, out, config, start_error=5, encoding=None):
    """Run the program on one recording, or read the saved result of an earlier run."""
    saved, audio = out / f"{row['case']}.json", encoded(row, out, encoding)
    start = datetime.fromisoformat(row["audio_start_utc"])
    window = [start - timedelta(seconds=start_error), start + timedelta(seconds=start_error)]
    if not saved.exists():
        done = subprocess.run(
            [sys.executable, "-m", "dopplergeist.cli", "analyze", str(audio), "--json",
             "--jobs", str(out / "jobs"), "--config", str(config), "--bounds", *BOX, "--max-runtime", "7200",
             "--start-utc", window[0].isoformat(), "--end-utc", window[1].isoformat()], stdout=subprocess.PIPE, text=True)
        try:
            result = json.loads(done.stdout)
        except ValueError:
            raise SystemExit(f"{row['case']}: the program stopped without a result (exit code {done.returncode})") from None
        if done.returncode or result.get("status") not in {"succeeded", "inconclusive"}:
            raise SystemExit(f"{row['case']}: unfinished analysis ({result.get('status')}). Run again to retry.")
        # A partial write must not count as a completed recording on resume.
        draft = saved.with_suffix(".tmp")
        draft.write_text(done.stdout)
        draft.replace(saved)
    result = json.loads(saved.read_text())
    if result.get("status") not in {"succeeded", "inconclusive"}:
        raise SystemExit(f"Unfinished analysis in {saved}. Choose a new output folder.")
    used = result["recording"]["time_window"]
    if [datetime.fromisoformat(used[name]) for name in ("start_utc", "end_utc")] != window:
        raise SystemExit(f"{saved} used another start time. Choose a new output folder.")
    if result["recording"]["source_sha256"] != hashlib.sha256(audio.read_bytes()).hexdigest():
        raise SystemExit(f"{saved} used other audio. Choose a new output folder.")
    return result


def label(row, result):
    """Compare the listed places with the published position and aircraft."""
    candidates = result.get("candidates") or []
    geod = Geod(ellps="WGS84")
    distances = [geod.inv(float(row["observer_lon"]), float(row["observer_lat"]), c["lon"], c["lat"])[2] for c in candidates]
    return {"case": row["case"], "status": result["status"], "reason": result.get("reason_code") or "", "distances": distances,
            "right_aircraft": bool(candidates) and any(
                flight.split("@", 1)[0].split(":", 1)[0] == row["icao"] for flight in candidates[0]["flight_ids"])}


def report(rows):
    lines = ["| Recording | First place | Right aircraft first | Best place in the list | Result |", "|---|---|---|---|---|"]
    for row in rows:
        distances = row["distances"]
        cells = (f"{distances[0]:.0f} m", "yes" if row["right_aircraft"] else "no",
                 f"{min(distances):.0f} m, number {distances.index(min(distances)) + 1}") if distances else ("none", "", "")
        lines.append(f"| {row['case']} | {' | '.join(cells)} | {row['status']} {row['reason']} |")
    listed = [row for row in rows if row["distances"]]
    counts = [("Recordings", len(rows)), ("With a listed place", len(listed)),
              ("Right aircraft first", sum(row["right_aircraft"] for row in rows))]
    counts += [(f"First place within {radius} m", sum(row["distances"][0] <= radius for row in listed)) for radius in RADII]
    counts += [(f"Any listed place within {radius} m", sum(min(row["distances"]) <= radius for row in listed)) for radius in RADII]
    counts += [("Accepted by the program", sum(row["status"] == "succeeded" for row in rows))]
    return "\n".join(lines + ["", "| Count | |", "|---|---|"] + [f"| {name} | {value} |" for name, value in counts]) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("output", type=Path, help="folder for the results; the same command continues an interrupted run")
    parser.add_argument("--data", type=Path, default=Path("data/livermore"), help="folder for all downloads, about 6 GB")
    parser.add_argument("--flights", choices=("archive", "published"), default="archive",
                        help=f"archive: all traffic of {DAY}, 17 recordings. published: only the tracks in the dataset, 36 recordings")
    parser.add_argument("--start-error", type=float, default=5, metavar="SECONDS",
                        help="the program gets the published start time plus or minus this many seconds (default: 5)")
    parser.add_argument("--encode", choices=ENCODINGS, help="give the program a compressed copy of each recording")
    parser.add_argument("--cases", help="only these recordings, for example N784MB_R04,N788BM_R03")
    args = parser.parse_args()
    if not 0 < args.start_error <= 3600:
        parser.error("--start-error must be more than 0 and at most 3600 seconds")
    data, out = args.data.resolve(), args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    config = {"cache_root": str(data / "cache"), "offline": False}
    index = out / "published.sqlite"
    if args.flights == "published":
        config["flight_indexes"] = [str(index)]
    settings = out / "config.json"
    if settings.exists() and json.loads(settings.read_text()) != config:
        parser.error("The output folder uses different flight data. Choose a new output folder.")
    if not settings.exists() and any(out.glob("N*.json")):
        parser.error("Saved recordings have no configuration. Choose a new output folder.")

    eligible = [row for row in recordings(data) if row["class"] in {"piston", "turbine"}]
    rows = [row for row in eligible if args.flights == "published" or row["audio_start_utc"].startswith(DAY)]
    if args.cases is not None:
        requested = {name.strip() for name in args.cases.split(",")}
        missing = requested.difference(row["case"] for row in rows)
        if missing:
            parser.error("Cases unavailable in this flight set: " + ", ".join(sorted(missing)))
        rows = [row for row in rows if row["case"] in requested]
    if args.flights == "archive":
        FlightCache(data / "cache/flights").acquire_day(DAY)  # here, because an analysis has a time limit
    elif not index.exists():
        # A subset of recordings still uses all eligible traffic in the published tracks.
        published_index(eligible, CachedTerrain(data / "cache/terrain").geoid_path, index)
    if not settings.exists():
        settings.write_text(json.dumps(config))
    labels = []
    for number, row in enumerate(rows, 1):
        print(f"{number} of {len(rows)}: {row['case']}", file=sys.stderr, flush=True)
        labels.append(label(row, analyze(row, out, out / "config.json", args.start_error, args.encode)))
    (out / "table.md").write_text(report(labels))
    print(report(labels), end="")


if __name__ == "__main__":
    main()
