"""The job workflow on one recorded piston aircraft.

The recording and its license are described in
tests/fixtures/real_lowrate_piston.LICENSE.txt. These checks cover software
behavior. They say nothing about detection or location accuracy.
"""
import gzip
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import threading

import pytest

from dopplergeist.discovery import DiscoverySettings, _write_event_media
from dopplergeist.event_audio import _load_high_rate, generate_event_image
from dopplergeist.jobs import JobManager
from dopplergeist.service import JobServer

RECORDING = gzip.decompress(
    (Path(__file__).parent / "fixtures/real_lowrate_piston_1000hz.wav.gz").read_bytes())


def analyze(manager, request=None):
    queued = manager.submit(request or {"schema_version": 1}, io.BytesIO(RECORDING),
                            len(RECORDING), suffix=".wav")
    return manager.wait(queued["job_id"])


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    """Serve one finished analysis that was submitted without a recording time."""
    manager = JobManager(tmp_path_factory.mktemp("jobs"))
    server = JobServer(("127.0.0.1", 0), manager)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, analyze(manager)
    finally:
        server.shutdown()
        server.server_close()
        manager.close()


def call(server, method, path, body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=60)
    try:
        payload = None if body is None else json.dumps(body)
        connection.request(method, path, payload,
                           {**({"Content-Type": "application/json"} if payload else {}), **(headers or {})})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        connection.close()


def test_analysis_without_a_time_keeps_its_measured_curves(service):
    _, job = service
    assert job["status"] == "needs_input"
    assert job["reason_code"] == "recording_time_required"
    assert job["events"]


def test_curve_images_are_drawn_when_first_viewed(service, tmp_path):
    server, job = service
    discovery = server.manager.directory(job["job_id"]) / "discovery"
    event_id = job["events"][0]["event_id"]
    image = discovery / f"{event_id}.png"
    assert not image.exists()

    path = f"/api/jobs/{job['job_id']}/events/{event_id}/image"
    status, headers, body = call(server, "GET", path)
    assert status == 200 and headers["Content-Type"] == "image/png"
    assert body.startswith(b"\x89PNG") and body == image.read_bytes()
    media = json.loads((discovery / "event-media.json").read_text())
    assert media["events"][event_id]["image"] == image.name
    assert media["events"][event_id]["plot"]["end_s"] <= job["recording"]["duration_s"]

    written = image.stat().st_mtime_ns
    assert call(server, "GET", path)[2] == body
    assert image.stat().st_mtime_ns == written
    assert call(server, "GET", path.replace(event_id, "missing"))[0] == 400


def test_viewed_image_matches_the_one_discovery_writes(service, tmp_path):
    server, job = service
    directory = server.manager.directory(job["job_id"])
    recording = _load_high_rate(directory / "discovery")
    event = job["events"][-1]
    media = _write_event_media(recording, [event], tmp_path, DiscoverySettings(),
                               plot_event_details=True, event_audio=False)
    requested = generate_event_image(directory, event["event_id"])
    assert requested.read_bytes() == (tmp_path / media["events"][event["event_id"]]["image"]).read_bytes()


def test_image_setting_must_be_a_boolean(tmp_path):
    manager = JobManager(tmp_path / "jobs", {"plot_event_details": "yes"})
    try:
        job = analyze(manager)
    finally:
        manager.close()
    assert (job["status"], job["reason_code"]) == ("failed", "invalid_configuration")
