"""Checkpoint encoding parity on completed real search evidence."""
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import errno
import json
import multiprocessing
import os
from pathlib import Path

import pytest

from dopplergeist import fast_checkpoint
from dopplergeist.data_access import DataUnavailable, content_hash, write_json
from dopplergeist.tiled_search import _record_support


@pytest.fixture(scope="module")
def recorded_tile():
    source = os.environ.get("DOPPLERGEIST_REAL_TILE_CHECKPOINT")
    if not source:
        pytest.skip("set DOPPLERGEIST_REAL_TILE_CHECKPOINT to a completed real tile JSON")
    path = Path(source)
    assert path.name.startswith("tile-"), "Supply the original completed tile filename"
    value = json.loads(path.read_text())
    assert value["payload"]["counts"]["candidates"] > 0
    assert content_hash(value["payload"]) == value["payload_hash"]
    return path, value


def test_compact_real_checkpoint_preserves_payload_and_resume_identifiers(recorded_tile, tmp_path):
    source, expected = recorded_tile
    destination = tmp_path / source.name
    write_json(destination, expected)
    readable = destination.read_text()
    assert readable.count("\n") > 1
    assert json.loads(readable) == expected

    # Replace the same checkpoint atomically; filenames and reader inputs stay
    # unchanged. The payload hash also detects signed-zero or number-type changes.
    write_json(destination, expected, compact=True)
    compact = destination.read_text()
    actual = json.loads(compact)
    assert actual == expected
    assert actual["run_hash"] == expected["run_hash"]
    assert content_hash(actual["payload"]) == actual["payload_hash"] == expected["payload_hash"]
    assert actual["payload"]["retention_checksum"] == expected["payload"]["retention_checksum"]
    assert compact.count("\n") == 1
    assert len(compact) < len(readable)
    assert not destination.with_name(destination.name + ".tmp").exists()


def test_compact_real_support_file_matches_existing_accounting(recorded_tile, tmp_path):
    source, tile = recorded_tile
    stage = "coarse:" + source.stem.removeprefix("tile-")
    relative = Path("support") / (stage.replace(":", "-") + ".json")
    previous = source.parent / relative
    if not previous.is_file():
        pytest.skip("The selected recorded tile has no saved support-accounting sidecar")
    expected = json.loads(previous.read_text())
    summary = dict.fromkeys(("unsupported_cpa_track_evaluations", "unclassified_score_candidates",
                             "bounded_score_candidates", "unbounded_score_candidates", "evaluated_trials",
                             "rejected_trials", "unknown_trials", "unreported_trial_envelopes"), 0)
    _record_support(tmp_path, stage, tile["payload"]["counts"], summary)
    compact = (tmp_path / relative).read_text()
    actual = json.loads(compact)
    assert actual == expected
    assert content_hash(actual) == content_hash(expected)
    assert compact.count("\n") == 1


def test_recorded_large_diagnostics_survive_worker_transfer_and_resume(tmp_path, monkeypatch):
    """Exercise the coarse transport with a full recorded diagnostic array.

    A saved fine payload can also supply these observations. Its checkpoint
    parameters are verified first, then only the shared payload is replayed.
    """
    source = os.environ.get("DOPPLERGEIST_REAL_LARGE_CHECKPOINT") or os.environ.get(
        "DOPPLERGEIST_REAL_TILE_CHECKPOINT")
    if not source:
        pytest.skip("set DOPPLERGEIST_REAL_LARGE_CHECKPOINT to a completed scored tile")
    path = Path(source)
    saved = json.loads(path.read_bytes())
    run, payload = saved["run_hash"], saved["payload"]
    if "parameters" in saved:
        assert content_hash([saved["parameters"], payload]) == saved["payload_hash"]
        stage = saved["parameters"]["stage"]
    else:
        assert content_hash(payload) == saved["payload_hash"]
        stage = "coarse:" + path.stem.removeprefix("tile-")
    key = "unclassified_candidate_assessments"
    if len(payload["counts"].get(key, ())) < 96:
        pytest.skip("supply a real tile with at least 96 saved candidate diagnostics")

    reference = tmp_path / "reference"
    reference.mkdir()
    workers = tmp_path / ".tile-workers"
    workers.mkdir()
    target = tmp_path / path.name
    worker = str(workers / "retention-reference.sqlite")
    expected = {"run_hash": run, "payload_hash": content_hash(payload), "payload": payload}
    write_json(reference / path.name, expected, compact=True)
    summary = Counter()
    _record_support(reference, stage, payload["counts"], summary)
    support = Path("support") / (stage.replace(":", "-") + ".json")

    with ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
        packet, _ = pool.submit(fast_checkpoint.prepare, payload, worker, run, stage, workers).result()
    assert "counts" not in packet
    staged = packet["_staged_checkpoint"].path
    assert staged.is_file() and not target.exists()
    ready = fast_checkpoint.publish(target, packet, run, stage)
    assert target.read_bytes() == (reference / path.name).read_bytes()
    assert not staged.exists()
    encoded, record = fast_checkpoint.read_checkpoint(target)
    assert record == expected
    resumed = fast_checkpoint.reuse(target, encoded, record, stage)
    assert resumed == ready
    for item in (ready, resumed):
        result = fast_checkpoint.load(item)
        actual = Counter()
        _record_support(tmp_path, stage, result["counts"], actual)
        assert actual == summary
        assert (tmp_path / support).read_bytes() == (reference / support).read_bytes()
        assert result["ranked"] == payload["ranked"]
        assert result["retention_checksum"] == payload["retention_checksum"]

    with target.open("ab") as stream:
        stream.write(b"\n")
    with pytest.raises(DataUnavailable, match="Published worker checkpoint changed"):
        fast_checkpoint.load(resumed)
    write_json(target, expected)
    encoded, record = fast_checkpoint.read_checkpoint(target)
    assert fast_checkpoint.reuse(target, encoded, record, stage) == target
    assert fast_checkpoint.load(target) == payload

    packet, _ = fast_checkpoint.prepare(payload, worker, run, stage, workers)
    with staged.open("ab") as stream:
        stream.write(b"\n")
    with pytest.raises(DataUnavailable, match="Staged worker checkpoint changed"):
        fast_checkpoint.publish(target, packet, run, stage)
    fast_checkpoint.discard(packet, worker)
    assert json.loads(target.read_bytes()) == expected and not staged.exists()

    replace = Path.replace

    def separate_filesystems(src, dst):
        if src == staged:
            raise OSError(errno.EXDEV, "Different filesystems")
        return replace(src, dst)

    monkeypatch.setattr(Path, "replace", separate_filesystems)
    packet, _ = fast_checkpoint.prepare(payload, worker, run, stage, workers)
    ready = fast_checkpoint.publish(target, packet, run, stage)
    fast_checkpoint.discard(packet, worker)
    assert target.read_bytes() == (reference / path.name).read_bytes()
    assert fast_checkpoint.load(ready)["ranked"] == payload["ranked"]
    assert not list(workers.iterdir())
