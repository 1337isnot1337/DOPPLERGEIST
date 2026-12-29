"""The job workflow on one recorded piston aircraft.

The recording and its license are described in
tests/fixtures/real_lowrate_piston.LICENSE.txt. These checks cover software
behavior. They say nothing about detection or location accuracy.
"""
import argparse
from dataclasses import replace
import gzip
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time

from matplotlib.image import imread
import numpy as np
import pytest

from dopplergeist import automatic
from dopplergeist.cli import main, operator_config, requested_time_window
from dopplergeist.discovery import DiscoverySettings, _plot_event, _write_event_media
from dopplergeist.event_audio import _load_high_rate, generate_event_image
from dopplergeist.event_reviews import apply_review, read_reviews
from dopplergeist.group_reviews import apply_group_review
from dopplergeist.intake import intake_recording
from dopplergeist.job_summary import clean_filename, describe_job, list_jobs, result_lines
from dopplergeist.jobs import JobManager, show_interruption
from dopplergeist.service import JobServer, _UploadBody

RECORDING = gzip.decompress(
    (Path(__file__).parent / "fixtures/real_lowrate_piston_1000hz.wav.gz").read_bytes())
NAME = "Überflug am Morgen.wav"


def analyze(manager, request=None):
    queued = manager.submit(request or {"schema_version": 1}, io.BytesIO(RECORDING),
                            len(RECORDING), suffix=".wav", filename=NAME)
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


def test_curve_below_the_search_band_has_a_visible_image(service, tmp_path):
    server, job = service
    directory = server.manager.directory(job["job_id"])
    event = job["events"][0]
    points = np.array([[point["time_s"], point["frequency_hz"]] for point in event["ridge"]])
    settings = replace(DiscoverySettings(), min_frequency_hz=points[:, 1].max() + 20)
    _plot_event(_load_high_rate(directory / "discovery"), [points], event, settings, tmp_path / "low.png")
    image = imread(tmp_path / "low.png")
    height, width, _ = image.shape
    middle = image[height // 3:height // 2, width // 3:width // 2, :3]
    assert len(np.unique(middle.reshape(-1, 3), axis=0)) > 20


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

    # With a time, matching starts. This service has no flight data to search.
    assert (second["status"], second["reason_code"]) == ("inconclusive", "data_unavailable")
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
    (None, {"search": None}, 400),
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
    # Progress goes to stderr, so the piped JSON stays clean.
    assert "%  Discover" in run.stderr
    assert "is measured again" in run.stderr and "is measured again" in describe_job(directory)["note"]


def test_searched_job_keeps_reviews_and_exclusions_and_can_drop_its_time(service, tmp_path):
    server, first = service
    manager = JobManager(tmp_path / "jobs", {"search_workers": 1})
    try:
        copy = manager.root / first["job_id"]
        shutil.copytree(server.manager.directory(first["job_id"]), copy)
        rejected = first["events"][0]["event_id"]
        apply_review(copy, [rejected], "false_positive", [rejected], None)
        excluded = manager.wait(manager.reanalyze(first["job_id"])["job_id"])
        timed = manager.wait(manager.search_again(excluded["job_id"], time_window=WINDOW)["job_id"])
        assert timed["recording"]["time_window"] == saved(manager.directory(timed["job_id"]), "request.json")["time_window"]
        assert rejected not in {event["event_id"] for event in timed["events"]}
        untimed = manager.wait(manager.search_again(timed["job_id"], time_window=None)["job_id"])
        assert (untimed["status"], untimed["recording"]["time_window"]) == ("needs_input", None)
        assert untimed["events"] == timed["events"]

        # Reviews of the source are copied, and a searched job can itself be analyzed again.
        second = manager.wait(manager.search_again(first["job_id"], time_window=WINDOW)["job_id"])
        assert read_reviews(manager.directory(second["job_id"])) == read_reviews(copy)
        again = manager.wait(manager.reanalyze(second["job_id"])["job_id"])
        assert "audio_source_job_id" not in saved(manager.directory(again["job_id"]), "request.json")
    finally:
        manager.close()


def test_running_job_is_not_searched_and_cancelled_jobs_leave_the_queue(tmp_path):
    manager = JobManager(tmp_path / "jobs", max_pending=2)
    submit = lambda: manager.submit({"schema_version": 1}, io.BytesIO(RECORDING), len(RECORDING), suffix=".wav")
    manager._serial.acquire()  # Stands in for a long analysis that runs before these jobs.
    try:
        waiting = [submit()["job_id"] for _ in range(2)]
        with pytest.raises(OverflowError):
            submit()
        with pytest.raises(ValueError, match="Wait for this job"):
            manager.search_again(waiting[0], time_window=WINDOW)
        for job_id in waiting:
            assert manager.cancel(job_id)["status"] == "cancelled"
        assert [manager.wait(job_id)["status"] for job_id in waiting] == ["cancelled"] * 2
        manager.cancel(submit()["job_id"])
    finally:
        manager._serial.release()
        manager.close()


def test_stopped_service_is_named_and_leaves_no_version_note(tmp_path):
    manager = JobManager(tmp_path / "jobs")
    manager._serial.acquire()  # Stands in for a long analysis that runs before these jobs.
    waiting, cancelled = (manager.submit({"schema_version": 1}, io.BytesIO(RECORDING), len(RECORDING), suffix=".wav")["job_id"]
                          for _ in range(2))
    assert manager.cancel(cancelled)["message"].startswith("Cancelled by the user.")
    manager.close()
    assert manager.get(waiting)["message"] == ("DOPPLERGEIST was stopped before this job finished. "
                                               "Everything that was finished is kept.")
    assert manager.get(cancelled)["message"].startswith("Cancelled by the user.")

    manager = JobManager(tmp_path / "jobs")
    try:
        # Nothing was measured, so no version can be the reason for measuring now.
        again = manager.search_again(waiting, time_window=WINDOW)["job_id"]
        assert "note" not in describe_job(manager.directory(again))
        manager.cancel(again)
    finally:
        manager.close()


def test_refused_upload_gets_its_reason(service):
    server, _ = service
    request = {"schema_version": 1, "time_window": {"start_utc": "2999-01-01T00:00:00Z", "end_utc": "2999-01-01T00:00:00Z",
                                                    "source": "user"}}
    before = set(server.manager.root.iterdir())
    # As large as a normal upload, so that the service must take all of it. It is refused unread.
    body = RECORDING * 40
    connection = HTTPConnection("127.0.0.1", server.server_port, timeout=60)
    try:
        connection.request("POST", "/api/jobs", body, {"Content-Type": "application/octet-stream",
                                                       "X-Dopplergeist-Request": json.dumps(request)})
        response = connection.getresponse()
        assert response.status == 400 and "in the future" in json.loads(response.read())["error"]
    finally:
        connection.close()
    assert set(server.manager.root.iterdir()) == before


def test_refused_upload_is_read_for_a_limited_time_only():
    sender, receiver = socket.socketpair()
    with sender, receiver, receiver.makefile("rb") as source:
        sender.sendall(RECORDING[:1000])  # The rest never comes.
        receiver.settimeout(0.2)
        body = _UploadBody(source, len(RECORDING))
        body.discard()
        assert body.remaining == len(RECORDING) - 1000
        body.discard(max_seconds=0)


def test_interrupted_upload_is_recorded(tmp_path):
    class Dropped(io.BytesIO):
        def read(self, size=-1):
            if self.tell():
                raise ConnectionResetError("connection lost")
            return super().read(1000)

    manager = JobManager(tmp_path / "jobs")
    try:
        with pytest.raises(ConnectionResetError):
            manager.submit({"schema_version": 1}, Dropped(RECORDING), len(RECORDING), suffix=".wav", filename=NAME)
        (job,) = list_jobs(manager.root)
        assert (job["status"], job["reason_code"]) == ("failed", "incomplete_upload")
    finally:
        manager.close()


def test_online_search_keeps_the_saved_configuration(tmp_path):
    kept = {"cache_root": "/data/cache", "search_workers": 3, "offline": True}
    assert operator_config(None, True, kept) == {**kept, "offline": False}
    assert operator_config(None, False, kept) == kept
    replacement = tmp_path / "operator.json"
    updated = {"cache_root": str(tmp_path / "other")}
    replacement.write_text(json.dumps(updated))
    assert operator_config(replacement, False, kept) == updated


def test_unchanged_curves_are_not_sent_again(service):
    server, first = service
    path = f"/api/jobs/{first['job_id']}"
    full = json.loads(call(server, "GET", path)[2])
    assert full["events"] == first["events"]
    short = json.loads(call(server, "GET", f"{path}?known_events={full['events_version']}")[2])
    assert short == {key: value for key, value in full.items() if key != "events"}
    assert json.loads(call(server, "GET", f"{path}?known_events=other")[2]) == full


def test_link_from_another_site_opens_only_the_page(service):
    server, first = service
    link = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    assert call(server, "GET", f"/?job={first['job_id']}", headers=link)[0] == 200
    assert call(server, "GET", "/", headers={**link, "Sec-Fetch-Dest": "iframe"})[0] == 403
    assert call(server, "GET", f"/api/jobs/{first['job_id']}", headers=link)[0] == 403
    assert call(server, "POST", f"/api/jobs/{first['job_id']}/search", {}, headers=link)[0] == 403


def test_wrongly_typed_review_gets_an_answer(service):
    server, first = service
    status, _, body = call(server, "POST", f"/api/jobs/{first['job_id']}/reviews",
                           {"label": "confirmed", "event_ids": [{}]})
    assert status >= 400 and json.loads(body)["error"]


def test_job_in_a_moved_folder_keeps_its_measured_curves(service, tmp_path):
    server, first = service
    manager = JobManager(tmp_path / "moved")
    try:
        shutil.copytree(server.manager.directory(first["job_id"]), manager.root / first["job_id"])
        again = manager.wait(manager.search_again(first["job_id"], time_window=WINDOW)["job_id"])
        assert saved(manager.directory(again["job_id"]), "provenance.json")["resumed_from"] == "audio_complete"
        assert "note" not in describe_job(manager.directory(again["job_id"]))
    finally:
        manager.close()


def test_job_of_a_killed_process_is_shown_as_failed(service, tmp_path):
    server, first = service
    directory = tmp_path / first["job_id"]
    directory.mkdir()
    running = {"schema_version": 1, "job_id": first["job_id"], "status": "running", "stage": "discovery", "progress": 0.3}
    (directory / "result.json").write_text(json.dumps(running))
    assert show_interruption(server.manager.root, running) == running  # That folder has a manager.
    watched = subprocess.run([sys.executable, "-m", "dopplergeist.cli", "job", first["job_id"][:8],
                              "--jobs", str(tmp_path), "--watch"], capture_output=True, text=True, timeout=60)
    assert watched.returncode == 1 and json.loads(watched.stdout)["reason_code"] == "interrupted"
    assert saved(directory, "result.json") == running


def test_rejected_curve_does_not_return_as_its_duplicate(service, tmp_path, monkeypatch):
    server, first = service
    shown = first["events"][0]
    # Overlapping windows can measure one ridge twice. Only the better record is shown.
    hidden = dict(shown, event_id="second-record", quality={})
    monkeypatch.setattr("dopplergeist.discovery.discover_events", lambda *args, **kwargs: [shown, hidden])
    audio = server.manager.directory(first["job_id"]) / "input.wav"
    (tmp_path / "out/discovery").mkdir(parents=True)
    (tmp_path / "out/discovery/discovery.json").write_text(json.dumps({"source_sha256": first["recording"]["source_sha256"]}))
    result = automatic.analyze({"schema_version": 1, "audio_path": str(audio), "excluded_event_ids": [shown["event_id"]]},
                               tmp_path / "out")
    assert result["events"] == []


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX process groups")
def test_processes_of_a_killed_worker_are_stopped(tmp_path, monkeypatch):
    start = subprocess.Popen
    child = tmp_path / "child"
    monkeypatch.setattr("dopplergeist.jobs.subprocess.Popen", lambda command, **kwargs: start(
        ["sh", "-c", f"sleep 300 & echo $! > '{child}'; kill -KILL $$"], **kwargs))
    manager = JobManager(tmp_path / "jobs")
    try:
        assert analyze(manager)["reason_code"] == "worker_exit"
        deadline = time.monotonic() + 10
        with pytest.raises(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(int(child.read_text()), 0)
                time.sleep(0.1)
    finally:
        manager.close()


def test_job_without_a_worker_does_not_stay_running(service, tmp_path):
    server, first = service
    manager = JobManager(tmp_path)
    directory = manager.root / first["job_id"]
    try:
        shutil.copytree(server.manager.directory(first["job_id"]), directory)
        (directory / "result.json").write_text(json.dumps(
            {"schema_version": 1, "job_id": first["job_id"], "status": "running", "stage": "discovery", "progress": 0.3}))
        assert manager.get(first["job_id"])["reason_code"] == "worker_exit"
        assert saved(directory, "result.json")["status"] == "failed"
        assert manager.wait(manager.resume(first["job_id"])["job_id"])["status"] == "needs_input"
    finally:
        manager.close()


def test_reviewed_job_can_be_resumed(service, tmp_path):
    server, first = service
    manager = JobManager(tmp_path, {"search_workers": 1})
    try:
        directory = manager.root / first["job_id"]
        shutil.copytree(server.manager.directory(first["job_id"]), directory)
        group = first["events"][0].get("harmonic_group_id") or first["events"][0]["event_id"]
        apply_group_review(directory, {group}, group, "good", False)
        reviewed = manager.wait(manager.reanalyze_groups(first["job_id"])["job_id"])
        timed = manager.wait(manager.search_again(reviewed["job_id"], time_window=WINDOW)["job_id"])
        assert timed["status"] == "inconclusive"
        again = manager.wait(manager.resume(timed["job_id"])["job_id"])
        assert (again["reason_code"], again["events"]) == (timed["reason_code"], timed["events"])
        assert saved(manager.directory(timed["job_id"]), "provenance.json")["resumed_from"] == "reviewed_groups"
    finally:
        manager.close()


def test_audio_is_read_on_a_disk_without_hard_links(service, tmp_path, monkeypatch):
    server, first = service
    def refuse(*args, **kwargs):
        raise PermissionError("Operation not permitted")
    monkeypatch.setattr(os, "link", refuse)
    source = server.manager.directory(first["job_id"])
    recording = intake_recording(source / "input.wav", tmp_path / "intake")
    assert recording.samples_path.read_bytes() == (source / "intake/recording.f32").read_bytes()
    assert sorted(path.name for path in (tmp_path / "intake").iterdir()) == ["intake.json", "recording.f32", "recording.json"]


def test_stopped_job_can_be_deleted(service, tmp_path, monkeypatch, capsys):
    server, first = service
    manager = JobManager(tmp_path)
    names = ["1" * 32, "2" * 32, "3" * 32]
    try:
        for name in names:
            shutil.copytree(server.manager.directory(first["job_id"]), tmp_path / name)
            value = dict(saved(tmp_path / name, "result.json"), job_id=name)
            (tmp_path / name / "result.json").write_text(json.dumps(value))
        # The second job was made from reviewed curves of the first.
        request = saved(tmp_path / names[1], "request.json")
        (tmp_path / names[1] / "request.json").write_text(json.dumps(dict(request, review_source_job_id=names[0])))
        with pytest.raises(ValueError, match=names[1]):
            manager.delete(names[0])
        manager.delete(names[1])
        manager.delete(names[0])
        manager._threads[names[2]] = threading.current_thread()
        with pytest.raises(ValueError, match="Stop the job"):
            manager.delete(names[2])
        del manager._threads[names[2]]
    finally:
        manager.close()
    monkeypatch.setattr("sys.argv", ["dopplergeist", "delete", names[2], "--jobs", str(tmp_path)])
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    main()
    assert (tmp_path / names[2]).is_dir()
    monkeypatch.setattr("sys.argv", ["dopplergeist", "delete", names[2], "--jobs", str(tmp_path), "--yes"])
    main()
    assert not list(tmp_path.glob("*/")), capsys.readouterr()


def test_delete_request_removes_only_that_job(service):
    server, first = service
    again = server.manager.wait(server.manager.search_again(first["job_id"])["job_id"])
    status, _, body = call(server, "DELETE", f"/api/jobs/{again['job_id']}")
    assert status == 200, body
    assert call(server, "GET", f"/api/jobs/{again['job_id']}")[0] == 404
    assert call(server, "DELETE", f"/api/jobs/{again['job_id']}")[0] == 404
    assert call(server, "GET", f"/api/jobs/{first['job_id']}")[0] == 200


def test_search_without_a_time_is_refused_for_a_job_without_one(service):
    server, first = service
    run = subprocess.run([sys.executable, "-m", "dopplergeist.cli", "search", first["job_id"], "--jobs", str(server.manager.root)],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 2 and "This job has no recording time" in run.stderr


def test_operator_settings_are_checked(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "operator.json"
    path.write_text(json.dumps({"search_worker": 2}))
    with pytest.raises(ValueError, match="unknown setting: search_worker. Did you mean search_workers"):
        operator_config(path, False)
    path.write_text(json.dumps({"cache_root": "cache", "flight_indexes": ["day.sqlite"], "terrain": {"rasters": ["dem.tif"]}}))
    config = operator_config(path, False)
    assert config == {"cache_root": str(tmp_path / "cache"), "flight_indexes": [str(tmp_path / "day.sqlite")],
                      "terrain": {"rasters": [str(tmp_path / "dem.tif")]}}


@pytest.mark.parametrize(("start", "end", "message"), [
    ("2999-01-01T00:00:00Z", "2999-01-01T00:00:00Z", "in the future"),
    ("2026-05-01T00:00:00Z", "2026-05-09T00:00:00Z", "covers 9 days"),
    ("9999-12-31T23:59:59-05:00", "9999-12-31T23:59:59-05:00", "supported years")])
def test_unusable_time_is_refused_before_the_analysis(service, start, end, message):
    manager = service[0].manager
    before = set(manager.root.iterdir())
    with pytest.raises(ValueError, match=message):
        analyze(manager, {"schema_version": 1, "time_window": {"start_utc": start, "end_utc": end, "source": "user"}})
    assert set(manager.root.iterdir()) == before


def test_left_out_time_options_keep_the_saved_time():
    parser = argparse.ArgumentParser()
    given = argparse.Namespace(start_utc=None, end_utc="2026-09-08T20:05:00Z", time_source=None)
    assert requested_time_window(given, parser, dict(WINDOW, source_detail="clock")) == {
        "start_utc": WINDOW["start_utc"], "end_utc": "2026-09-08T20:05:00Z", "source": "user", "source_detail": "clock"}
    with pytest.raises(SystemExit):
        requested_time_window(given, parser)


def test_jobs_are_listed_by_their_file_name(service):
    server, first = service
    status, _, body = call(server, "GET", "/api/jobs?limit=200")
    listed = {job["job_id"]: job for job in json.loads(body)["jobs"]}
    assert status == 200
    job = listed[first["job_id"]]
    assert (job["filename"], job["status"], job["duration_s"]) == (NAME, "needs_input", first["recording"]["duration_s"])
    assert "time_window" not in job and "events" not in job
    assert json.loads(call(server, "GET", f"/api/jobs/{first['job_id']}")[2])["filename"] == NAME
    again = server.manager.wait(server.manager.search_again(first["job_id"], time_window=WINDOW)["job_id"])
    newest = json.loads(call(server, "GET", "/api/jobs?limit=1")[2])["jobs"]
    assert [(job["job_id"], job["filename"], job["source_job_id"]) for job in newest] == [
        (again["job_id"], NAME, first["job_id"])]
    assert call(server, "GET", "/api/jobs?limit=0")[0] == 400


def test_terminal_summary_names_the_next_command(service):
    _, first = service
    text = "\n".join(result_lines(first, filename=NAME, jobs="my jobs"))
    assert NAME in text and f"Curves: {len(first['events'])} in" in text
    assert f"dopplergeist search {first['job_id']} --jobs 'my jobs' --start-utc" in text
    # A job without a flight data source needs one for the search.
    assert next(line for line in text.splitlines() if line.startswith("Next: ")).endswith(" --online")


@pytest.mark.parametrize(("name", "shown"), [
    ("C:\\sound\\flyover.wav", "flyover.wav"), ("../../etc/passwd", "passwd"),
    ("a\r\nb\x1b[2J.mp3", "ab[2J.mp3"), ("Überflug 3.m4a", "Überflug 3.m4a"), ("dir/", None), (None, None),
])
def test_file_names_are_reduced_to_a_safe_label(name, shown):
    assert clean_filename(name) == shown


def test_audio_can_be_read_in_ranges(service):
    server, first = service
    path = f"/api/jobs/{first['job_id']}/artifacts/input.wav"
    status, headers, whole = call(server, "GET", path)
    assert (status, whole, headers["Accept-Ranges"]) == (200, RECORDING, "bytes")
    size = len(RECORDING)
    for requested, start, end in (("bytes=0-0", 0, 1), ("bytes=1000-", 1000, size), ("bytes=-44", size - 44, size),
                                  (f"bytes=100-{size * 2}", 100, size)):
        status, headers, body = call(server, "GET", path, headers={"Range": requested})
        assert (status, body) == (206, RECORDING[start:end])
        assert headers["Content-Range"] == f"bytes {start}-{end - 1}/{size}"
    assert call(server, "GET", path, headers={"Range": f"bytes={size}-"})[0] == 416
    assert call(server, "GET", path, headers={"Range": "bytes=5-2"})[0] == 200


def test_unknown_job_message_has_no_extra_quotes(service):
    server, _ = service
    assert json.loads(call(server, "GET", f"/api/jobs/{'0' * 32}")[2]) == {"error": "Unknown job"}


def test_one_damaged_job_does_not_hide_the_others(service, tmp_path):
    server, first = service
    jobs = tmp_path / "jobs"
    shutil.copytree(server.manager.directory(first["job_id"]), jobs / first["job_id"])
    damaged = jobs / ("1" * 32)
    damaged.mkdir()
    (damaged / "result.json").write_text('{"status": "needs_')
    manager = JobManager(jobs)
    try:
        assert manager.get(first["job_id"])["status"] == "needs_input"
        assert {job["job_id"]: job["status"] for job in list_jobs(jobs)} == {
            first["job_id"]: "needs_input", damaged.name: "unreadable"}
    finally:
        manager.close()
