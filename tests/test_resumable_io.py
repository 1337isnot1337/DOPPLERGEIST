"""Cache and progress I/O on a recorded, unmodified ADSB.lol member."""
import hashlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from dopplergeist import data_access as data
from dopplergeist import job_summary, jobs, service
from test_real_native_index_staging import CLASSES, FIXTURES

TRACE = FIXTURES[0]
CONTENT = TRACE.read_bytes()
SIZE = len(CONTENT)
DIGEST = hashlib.sha256(CONTENT).hexdigest()
URL = TRACE.as_uri()


def response(status, body=b"", **headers):
    reply = requests.Response()
    reply.status_code = status
    reply.raw = io.BytesIO(body)
    reply.headers.update(headers)
    return reply


@pytest.mark.parametrize("failure", [InterruptedError("Job cancelled"), PermissionError("result.json")])
def test_progress_errors_are_not_archive_errors(failure):
    def report(**progress):
        raise failure

    with pytest.raises(type(failure)) as error:
        list(data.archive_staging([TRACE], CLASSES, workers=1, spans=[(0, SIZE)], progress_callback=report))
    assert error.value is failure
    with pytest.raises(data.DataUnavailable, match="Invalid/truncated ADS-B archive"):
        list(data.archive_staging([TRACE], CLASSES, workers=1, spans=[(0, SIZE + 1)]))


def test_resume_and_publish_validated_bytes(tmp_path):
    target = tmp_path / TRACE.name
    part = target.with_name(target.name + ".part")
    part.write_bytes(CONTENT[:10])
    session = Mock()
    session.get.return_value = response(206, CONTENT[10:], **{"Content-Range": f"bytes 10-{SIZE - 1}/{SIZE}"})
    result = data.download(URL, target, session=session)
    assert session.get.call_args.kwargs["headers"]["Range"] == "bytes=10-"
    assert result["sha256"] == DIGEST and target.read_bytes() == CONTENT
    assert data.download(URL, target, offline=True) == result
    assert not part.exists()


@pytest.mark.parametrize("end,body", [(SIZE - 2, CONTENT[10:-1]), (SIZE - 1, CONTENT[10:-1]),
                                      (SIZE - 1, CONTENT[10:] + CONTENT[:1])],
                         ids=["partial-range", "short-body", "long-body"])
def test_incomplete_or_overlong_range_never_becomes_a_cache_hit(tmp_path, end, body):
    target = tmp_path / TRACE.name
    part = target.with_name(target.name + ".part")
    part.write_bytes(CONTENT[:10])
    session = Mock()
    session.get.return_value = response(206, body, **{"Content-Range": f"bytes 10-{end}/{SIZE}"})
    with pytest.raises(data.DataUnavailable):
        data.download(URL, target, session=session)
    assert not target.exists() and not target.with_name(target.name + ".sha256.json").exists()
    assert 10 <= part.stat().st_size < SIZE and CONTENT.startswith(part.read_bytes())


def test_finished_part_needs_provider_digest_or_fresh_bytes(tmp_path):
    target = tmp_path / TRACE.name
    part = target.with_name(target.name + ".part")
    part.write_bytes(CONTENT)
    session = Mock()
    session.get.side_effect = AssertionError("A provider digest should suffice")
    with pytest.raises(data.DataUnavailable, match="checksum"):
        data.download(URL, target, size=SIZE, digest=data.sha256(FIXTURES[1]), session=session)
    assert not target.exists() and part.read_bytes() == CONTENT
    assert data.download(URL, target, size=SIZE, digest=DIGEST, session=session)["sha256"] == DIGEST
    session.get.assert_not_called()


@pytest.mark.parametrize("match", [False, True])
def test_range_at_eof_is_not_proof_of_content(tmp_path, match):
    target = tmp_path / TRACE.name
    part = target.with_name(target.name + ".part")
    previous = CONTENT if match else CONTENT[::-1]
    part.write_bytes(previous)
    session = Mock()
    session.get.side_effect = [response(416, **{"Content-Range": f"bytes */{SIZE}"}), response(200, CONTENT)]
    if match:
        assert data.download(URL, target, session=session)["sha256"] == DIGEST
        assert target.read_bytes() == CONTENT
    else:
        with pytest.raises(data.DataUnavailable, match="checksum"):
            data.download(URL, target, session=session)
        assert not target.exists() and part.read_bytes() == previous
    assert "Range" not in session.get.call_args.kwargs["headers"]


def test_receipt_failure_does_not_strand_an_unverifiable_file(tmp_path, monkeypatch):
    target = tmp_path / TRACE.name
    session = Mock()
    session.get.return_value = response(200, CONTENT)
    monkeypatch.setattr(data, "write_json", Mock(side_effect=PermissionError("receipt")))
    with pytest.raises(PermissionError, match="receipt"):
        data.download(URL, target, session=session)
    assert not target.exists()
    assert target.with_name(target.name + ".part").read_bytes() == CONTENT


def test_result_download_preserves_requested_range(tmp_path):
    jobs.result(tmp_path, "running", progress=0.5)
    check_download_range(tmp_path / "result.json")


def test_windows_snapshot_can_spill_outside_read_only_job(tmp_path, monkeypatch):
    jobs.result(tmp_path, "running", progress=0.5)
    monkeypatch.setattr(service, "os", SimpleNamespace(name="nt", SEEK_END=os.SEEK_END))

    def spool(**options):
        if options.get("dir") == tmp_path:
            raise PermissionError("Read-only saved job")
        # Exercise disk rollover even for a small status document.
        options["max_size"] = 1
        return tempfile.SpooledTemporaryFile(**options)

    snapshot = Mock(side_effect=spool)
    monkeypatch.setattr(service, "tempfile", SimpleNamespace(SpooledTemporaryFile=snapshot))
    check_download_range(tmp_path / "result.json")
    snapshot.assert_called_once()


def check_download_range(path):
    handler = service.Handler.__new__(service.Handler)
    handler.headers = {"Range": "bytes=2-6"}
    handler.send_response, handler.send_header, handler.end_headers = Mock(), Mock(), Mock()
    handler.wfile = io.BytesIO()
    handler._file(path, download=True)
    handler.send_response.assert_called_once_with(206)
    assert handler.wfile.getvalue() == path.read_bytes()[2:7]


@pytest.mark.skipif(os.name != "nt", reason="Windows rename race")
def test_status_readers_retry_transient_access_denied(tmp_path, monkeypatch):
    value = jobs.result(tmp_path, "running", progress=0.5)
    path = tmp_path / "result.json"
    server = service.JobServer.__new__(service.JobServer)
    server._snapshots = {}
    original = Path.read_text
    denied = set()

    def read(file, *args, **kwargs):
        if file == path and not denied:
            denied.add(file)
            raise PermissionError("Busy")
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    for load in (lambda: jobs.read_json(path), lambda: server.snapshot(tmp_path)[0],
                 lambda: job_summary.describe_job(tmp_path)):
        denied.clear()
        assert load()["progress"] == value["progress"] and denied


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing")
def test_windows_results_survive_readers_but_terminal_errors_propagate(tmp_path):
    path = tmp_path / "result.json"
    jobs.result(tmp_path, "queued")
    with path.open("rb") as reader:
        release = threading.Timer(0.1, reader.close)
        release.start()
        try:
            jobs.result(tmp_path, "running", progress=0.2)
        finally:
            release.join()
    with path.open("rb"):
        jobs.result(tmp_path, "running", progress=0.3)
        with pytest.raises(PermissionError):
            jobs.result(tmp_path, "cancelled")
    assert jobs.read_json(path)["progress"] == 0.2
    assert not list(tmp_path.glob("*.tmp"))
    jobs.result(tmp_path, "cancelled")
    assert jobs.read_json(path)["status"] == "cancelled"


@pytest.mark.skipif(os.name != "nt", reason="Windows worker lifecycle")
def test_windows_worker_limits_and_termination(monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 128)
    assert data._index_workers() == 61
    for error in (subprocess.TimeoutExpired("taskkill", 5), FileNotFoundError()):
        process = Mock()
        process.poll.return_value = None
        run = Mock(side_effect=error)
        monkeypatch.setattr(subprocess, "run", run)
        jobs.JobManager._stop(process)
        assert run.call_args.kwargs["timeout"] > 0
        process.kill.assert_called_once()
        process.wait.assert_called_once()
