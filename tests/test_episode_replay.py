"""Input selection and partial replay with recorded AeroSonicDB audio."""
import csv
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from scripts.benchmark_episode_linking import check_registration, registered_manifest
from scripts.replay_acoustic_repairs import compatible

ROOT = Path(__file__).resolve().parents[1]
BENCHMARKS = ROOT / "benchmarks"


def registration():
    manifest = json.loads((BENCHMARKS / "acoustic-episodes-349/manifest.json").read_text())
    outcomes = BENCHMARKS / "acoustic-episode-repair-20261104/linking-native-performance-20261114.csv"
    with outcomes.open(newline="") as stream:
        names = [row["case_id"] for row in csv.DictReader(stream)]
    catalog = {case["id"]: case for case in manifest["cases"]}
    return {"cases": [catalog[name] for name in names],
            "policy_exclusions": sorted(catalog.keys() - set(names))}


def test_registered_inputs_match_published_order(tmp_path):
    manifest = registration()
    assert len(manifest["cases"]) == 28
    assert manifest["cases"] == registered_manifest()["cases"]
    for case in manifest["cases"]:
        case["path"] = str(tmp_path / Path(case["path"]).name)
    check_registration(manifest)


@pytest.mark.parametrize("change", ["case", "digest", "order", "exclusion"])
def test_registration_rejects_same_size_substitutions(tmp_path, change):
    manifest = registration()
    cases = manifest["cases"]
    if change == "case":
        cases[0] = cases[1]
    elif change == "digest":
        cases[0]["sha256"] = cases[1]["sha256"]
    elif change == "order":
        cases.reverse()
    else:
        manifest["policy_exclusions"][0] = cases[0]["id"]
    path = tmp_path / "selection.json"
    path.write_text(json.dumps(manifest))
    output = tmp_path / "out"
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/benchmark_episode_linking.py"), "--manifest", str(path),
         "--baseline-root", str(tmp_path), "--optimized-root", str(tmp_path), "--output", str(output)],
        capture_output=True, text=True, timeout=10,
    )
    assert result.returncode == 2 and "registered" in result.stderr
    assert not output.exists()


@pytest.mark.parametrize("case_id", ["demand-tcar", "case-0018"])
def test_reuse_rejects_incomplete_recorded_observations(case_id):
    case = next(c for c in registration()["cases"] if c["id"] == case_id)
    archive = BENCHMARKS / "acoustic-episode-repair-20261104/observations.jsonl.gz"
    with gzip.open(archive, "rt") as stream:
        row = next(row for row in map(json.loads, stream) if row["case_id"] == case_id)
    report = row["repaired"]
    expected = {"code": report["code"], "settings": report["settings"]}
    events = report["events"]
    groups = sorted({e["harmonic_group_id"] for e in events})
    index = {
        "child_tracks": len(events),
        "proposals": len(groups),
        "counts": report["counts"],
        "rejections": report["rejections"],
        "intervals": [
            {"group": g, "intervals_s": [[e["start_s"], e["end_s"]] for e in events if e["harmonic_group_id"] == g]}
            for g in groups
        ],
    }
    assert compatible(report, case, expected, index=index)
    assert not compatible(report, case, expected, index={**index, "child_tracks": bool(events)})
    for key in ("counts", "rejections"):
        incomplete = index.copy()
        del incomplete[key]
        assert not compatible(report, case, expected, index=incomplete)
        stale = {**index, key: row["before"][key]}
        assert not compatible(report, case, expected, index=stale)
    for key in ("events", "episodes", "counts"):
        incomplete = report.copy()
        del incomplete[key]
        assert not compatible(incomplete, case, expected)
    if case_id == "case-0018":
        assert report["events"] == report["episodes"] == []
        return
    group = next(g for g in index["intervals"] if len(g["intervals_s"]) > 1)
    group["intervals_s"].pop()
    assert not compatible(report, case, expected, index=index)
    for key in ("event_id", "band_hz", "ridge", "end_s"):
        first = events[0].copy()
        del first[key]
        assert not compatible({**report, "events": [first, *events[1:]]}, case, expected)
    first = {**events[0], "event_id": events[1]["event_id"]}
    assert not compatible({**report, "events": [first, *events[1:]]}, case, expected)
    for key, identity in (("events", "harmonic_group_id"), ("episodes", "proposal_id")):
        assert report[key]
        assert not compatible({**report, key: report[key][:-1]}, case, expected)
        first = report[key][0].copy()
        del first[identity]
        assert not compatible({**report, key: [first, *report[key][1:]]}, case, expected)


def test_replay_preserves_missing_input_and_reuses_the_selected_recording(tmp_path):
    clip = ROOT / "tests/fixtures/aerosonic-propeller-7c293d-22s.flac"
    recorded = {"id": clip.stem, "path": str(clip), "sha256": hashlib.sha256(clip.read_bytes()).hexdigest()}
    missing = next(c for c in registration()["cases"] if c["id"] == "demand-tcar")
    missing["path"] = str(tmp_path / "TCAR_ch01.wav")

    def replay(cases, name, *args):
        manifest = tmp_path / f"{name}.json"
        manifest.write_text(json.dumps({"cases": cases}))
        output = tmp_path / name
        subprocess.run(
            [sys.executable, str(ROOT / "scripts/replay_acoustic_repairs.py"),
             "--source-root", str(ROOT), "--manifest", str(manifest),
             "--output", str(output), "--jobs", "1", *args],
            check=True, timeout=90,
        )
        return json.loads((output / "summary.json").read_text())

    absent, result = replay([missing, recorded], "all")
    assert absent["status"] == "failed" and absent["error_type"] == "FileNotFoundError"
    assert result["status"] == "complete"
    prior = tmp_path / "all"
    index = prior / "results.jsonl"
    rows = index.read_bytes()
    index.write_bytes(rows + rows[:len(rows) // 5])
    reused, = replay([recorded], "subset", "--reuse", str(prior))
    assert reused == {**result, "reused_from": str((prior / clip.stem).resolve())}
    assert (tmp_path / "subset" / clip.stem).samefile(prior / clip.stem)
    assert not (tmp_path / "subset" / missing["id"]).exists()

    report = prior / clip.stem / "discovery/discovery.json"
    saved = report.read_bytes()
    data = json.loads(saved)
    expected = {"code": data["code"], "settings": data["settings"]}
    assert compatible(data, recorded, expected)
    for key in ("implementation_sha256", "numpy", "scipy"):
        incomplete = data["code"].copy()
        del incomplete[key]
        assert not compatible({**data, "code": incomplete}, recorded, expected)

    report.rename(report.with_suffix(".bak"))
    rescanned, = replay([recorded], "rescanned", "--reuse", str(prior))
    assert rescanned["status"] == "complete" and "reused_from" not in rescanned
    assert not (tmp_path / "rescanned" / clip.stem).is_symlink()
    assert not report.exists()

    # A partial report cannot turn an unavailable recording into a successful scan.
    report.write_bytes(saved[:len(saved) // 2])
    offline = {**recorded, "path": str(tmp_path / clip.name)}
    failed, = replay([offline], "offline", "--reuse", str(prior))
    assert failed["status"] == "failed" and failed["error_type"] == "FileNotFoundError"

    # Valid JSON can still be missing the list that distinguishes zero proposals from lost data.
    incomplete = data.copy()
    del incomplete["episodes"]
    report.write_text(json.dumps(incomplete))
    failed, = replay([offline], "no-episodes", "--reuse", str(prior))
    assert failed["status"] == "failed" and failed["error_type"] == "FileNotFoundError"

    report.write_bytes(saved)
    for key in ("child_tracks", "proposals", "intervals", "native_prominence_sha256",
                "duration_s", "runtime_s", "peak_rss_kib", "output_bytes"):
        incomplete = result.copy()
        del incomplete[key]
        index.write_text(json.dumps(incomplete) + "\n")
        failed, = replay([offline], f"no-{key}", "--reuse", str(prior))
        assert failed["status"] == "failed" and failed["error_type"] == "FileNotFoundError"


def test_replay_key_distinguishes_native_prominence_from_numpy(monkeypatch):
    from dopplergeist import episode_discovery as episode

    if episode._native_prominence is None:
        pytest.skip("Native prominence extension is unavailable")
    native = episode._code_identity()
    monkeypatch.setattr(episode, "_native_prominence", None)
    assert episode._code_identity()["implementation_sha256"] != native["implementation_sha256"]
