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
import shutil
import subprocess
import sys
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


WINDOW = {"start_utc": "2023-04-22T10:14:00Z", "end_utc": "2023-04-22T10:15:00Z", "source": "user"}
AREA = {"country": "US", "coverage": "conus", "bounds_wsen": [-100.0, 40.0, -99.0, 41.0]}


def saved(directory, name):
    return json.loads((directory / name).read_text())


def test_saved_analysis_is_searched_again_without_measuring_twice(service):
    server, first = service
    source = server.manager.directory(first["job_id"])
    original = (source / "result.json").read_bytes()
    status, _, body = call(server, "POST", f"/api/jobs/{first['job_id']}/search",
                           {"time_window": WINDOW, "search": AREA})
    assert status == 202, body
    second = server.manager.wait(json.loads(body)["job_id"])
    directory = server.manager.directory(second["job_id"])

    # With a time, matching starts. This recording's curves do not form one flyover.
    assert (second["status"], second["reason_code"]) == ("inconclusive", "unreconciled_discovery_group")
    assert second["events"] == first["events"]
    assert second["recording"]["time_window"]["start_utc"] == WINDOW["start_utc"]
    provenance = saved(directory, "provenance.json")
    assert provenance["resumed_from"] == "audio_complete"
    assert provenance["request"]["audio_source_job_id"] == first["job_id"]
    assert provenance["request"]["search"] == AREA
    assert (source / "result.json").read_bytes() == original
    assert first["recording"]["time_window"] is None

    # A third search keeps the time and area it is not given.
    third = server.manager.wait(server.manager.search_again(second["job_id"])["job_id"])
    assert third["recording"]["time_window"] == second["recording"]["time_window"]
    assert third["events"] == first["events"]


def test_reviewed_groups_can_be_searched_again(service):
    server, first = service
    group_id = first["events"][0]["harmonic_group_id"]
    status, _, body = call(server, "POST", f"/api/jobs/{first['job_id']}/group-reviews",
                           {"group_id": group_id, "real_curve": "good"})
    assert status == 200, body
    reviewed = server.manager.wait(server.manager.reanalyze_groups(first["job_id"])["job_id"])
    again = server.manager.wait(server.manager.search_again(reviewed["job_id"], time_window=WINDOW)["job_id"])
    request = saved(server.manager.directory(again["job_id"]), "request.json")
    assert [group["group_id"] for group in request["reviewed_groups"]] == [group_id]
    assert request["time_window"]["end_utc"] == WINDOW["end_utc"]
    assert again.get("events") == reviewed.get("events")


@pytest.mark.parametrize(("job_id", "body", "status"), [
    ("0" * 32, {"time_window": WINDOW}, 404),
    (None, {"time_window": {"start_utc": "yesterday", "end_utc": "today", "source": "user"}}, 400),
    (None, {"search": {"country": "US", "bounds_wsen": [0, 0, 1, 1]}}, 400),
    (None, {"audio_path": "/etc/hostname"}, 400),
])
def test_invalid_search_requests_create_no_job(service, job_id, body, status):
    server, first = service
    before = sorted(path.name for path in server.manager.root.iterdir())
    assert call(server, "POST", f"/api/jobs/{job_id or first['job_id']}/search", body)[0] == status
    assert sorted(path.name for path in server.manager.root.iterdir()) == before


def test_upload_cannot_claim_another_jobs_audio(service):
    server, first = service
    with pytest.raises(ValueError, match="audio_source_job_id"):
        server.manager.submit({"schema_version": 1, "audio_source_job_id": first["job_id"]},
                              io.BytesIO(RECORDING), len(RECORDING))


def test_cli_measures_again_when_the_saved_audio_cannot_be_verified(service, tmp_path):
    server, first = service
    jobs = tmp_path / "jobs"
    shutil.copytree(server.manager.directory(first["job_id"]), jobs / first["job_id"])
    checkpoint = jobs / first["job_id"] / "resume.json"
    checkpoint.write_text(checkpoint.read_text().replace('"audio_complete"', '"unknown"'))
    run = subprocess.run([sys.executable, "-m", "dopplergeist.cli", "search", first["job_id"], "--jobs", str(jobs),
                          "--start-utc", WINDOW["start_utc"], "--bounds", "-100", "40", "-99", "41"],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    directory = jobs / result["job_id"]
    assert "resumed_from" not in saved(directory, "provenance.json")
    assert saved(directory, "request.json")["search"] == {"coverage": "conus", "bounds_wsen": [-100.0, 40.0, -99.0, 41.0]}
    assert [event["ridge"] for event in result["events"]] == [event["ridge"] for event in first["events"]]
