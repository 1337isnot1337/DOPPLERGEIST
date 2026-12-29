"""Input selection and partial replay with recorded AeroSonicDB audio."""
import csv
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


def test_replay_key_distinguishes_native_prominence_from_numpy(monkeypatch):
    from dopplergeist import episode_discovery as episode

    if episode._native_prominence is None:
        pytest.skip("Native prominence extension is unavailable")
    native = episode._code_identity()
    monkeypatch.setattr(episode, "_native_prominence", None)
    assert episode._code_identity()["implementation_sha256"] != native["implementation_sha256"]
