"""Persistent local jobs; each analysis has its own cancellable process group."""
import argparse
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import portalocker
import re
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid

from . import event_reviews, group_merges, group_reviews, manual_lines
from ._file_io import read_json, read_snapshot, replace_conflict, write_json
from .contracts import MAX_RUNTIME_S, utc_timestamp, validate_recording, validate_request, validate_result
from .event_reviews import false_positive_ids
from .group_merges import expand_group_id, read_group_merges, write_group_merges
from .group_reviews import read_group_reviews, write_group_reviews
from .job_summary import clean_filename, duration_text, input_info
from .manual_lines import read_manual_lines, write_manual_lines
from .places import aircraft_label, distinct_places

TERMINAL = {"needs_input", "succeeded", "inconclusive", "failed", "cancelled"}
PROGRESS_STALE_AFTER_S = 60.0
# A live worker rewrites its last status at this interval, so only a dead or
# stopped worker lets result.json age past PROGRESS_STALE_AFTER_S.
HEARTBEAT_INTERVAL_S = 20.0
_KEEP = object()
_SERVICE_STOPPED = {"service_stopped": True}  # Content of a "cancel" file
_REVIEW_FILES = (event_reviews.REVIEW_FILE, group_reviews.REVIEW_FILE,
                 group_merges.MERGE_FILE, manual_lines.MANUAL_LINE_FILE)


def _is_job_id(value):
    try:
        return uuid.UUID(value).hex == value
    except (AttributeError, TypeError, ValueError):
        return False


def _saved_status(path):
    """Return the status near the start of a saved result without parsing all of it."""
    with Path(path).open(encoding="utf-8", errors="replace") as source:
        match = re.search(r'^  "status": "([a-z_]+)"', source.read(500), re.MULTILINE)
    return match and match[1]


def _share_audio_analysis(source, target):
    """Give a new job the source job's decoded audio, measured curves and reviews.

    Samples and images are never rewritten in place, so they are hard-linked when
    the file system allows it. An hour of audio takes about 400 MB otherwise.
    """
    paths = [path for name in ("intake", "discovery") for path in (source / name).rglob("*")]
    paths += [source / name for name in _REVIEW_FILES]
    for path in paths:
        if not path.is_file() or path.is_symlink() or path.name.startswith("."):
            continue
        copy = target / path.relative_to(source)
        copy.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix != ".json":
            try:
                os.link(path, copy)
                continue
            except OSError:
                pass
        shutil.copyfile(path, copy)


# Added to job answers for people. They are not part of the saved result.
DISPLAY_FIELDS = frozenset({"progress_stale", "progress_age_seconds", "elapsed_seconds",
                            "filename", "submitted_at", "note", "events_version", "places", "aircraft"})


def status_for_display(job_dir, value=None, *, stale_after_s=PROGRESS_STALE_AFTER_S):
    """Hide active-job progress percentages when the persisted status is stale."""
    path = Path(job_dir) / "result.json"
    shown = dict(read_json(path) if value is None else value)
    shown["progress_stale"] = False
    shown.update(input_info(job_dir))
    if shown.get("candidates"):
        shown["places"] = distinct_places(shown["candidates"], 12, shown.get("events", ()))
        shown["aircraft"] = {flight: aircraft_label(flight) for item in shown["candidates"] for flight in item["flight_ids"]}
    if shown.get("status") in {"queued", "running"}:
        now = time.time()
        age = max(0.0, now - read_snapshot(path.stat).st_mtime)
        shown["progress_age_seconds"] = age
        try:
            # request.json is written on submission and rewritten when analysis (re)starts.
            shown["elapsed_seconds"] = max(0.0, now - (Path(job_dir) / "request.json").stat().st_mtime)
        except OSError:
            pass
        shown["progress_stale"] = age > stale_after_s
        if shown["progress_stale"]:
            shown["progress"] = None
            shown["message"] = f"No progress was reported for {duration_text(age)}. The job may still be working."
    return shown


def result(job_dir, status, **fields):
    value = validate_result(dict(schema_version=1, job_id=Path(job_dir).name, status=status, **fields))
    path = Path(job_dir) / "result.json"
    try:
        write_json(path, value)
    except OSError as error:
        # Keep the last readable snapshot during a long download. The next
        # progress update or heartbeat publishes the latest running value.
        if status != "running" or not replace_conflict(error) or not path.is_file():
            raise
        print(f"Could not replace busy {path}. Will retry on the next update.", file=sys.stderr, flush=True)
    return value


def _evidence(value):
    return {key: value[key] for key in ("recording", "events", "candidates", "coverage", "review", "artifacts")
            if key in value}


def _cancelled(directory, value):
    """Record that a job was stopped, by the user or because the service was stopped."""
    try:
        by_service = read_json(directory / "cancel") == _SERVICE_STOPPED
    except (OSError, ValueError):  # Without content, the user stopped it.
        by_service = False
    who = "DOPPLERGEIST was stopped before this job finished" if by_service else "Cancelled by the user"
    return result(directory, "cancelled", message=f"{who}. Everything that was finished is kept.", **_evidence(value))


@contextmanager
def _control_lock(directory):
    """Serialize a local cancel request with the manager's final result."""
    with (directory / ".control.lock").open("a") as lockfile:
        portalocker.lock(lockfile, portalocker.LOCK_EX)
        try:
            yield
        finally:
            portalocker.unlock(lockfile)


def manager_active(root):
    """Return whether a running process manages the jobs in this folder."""
    try:
        with (Path(root) / ".manager.lock").open("a+") as lockfile:
            try:
                portalocker.lock(lockfile, portalocker.LOCK_EX | portalocker.LOCK_NB)
            except portalocker.exceptions.LockException:
                return True
            portalocker.unlock(lockfile)
    except FileNotFoundError:
        pass
    return False


def show_interruption(root, value):
    """Describe a saved unfinished job as failed when no process works on it.

    Nothing is written. The next manager of the folder records the failure.
    """
    if value.get("status") not in {"queued", "running"} or manager_active(root):
        return value
    try:
        # The job can finish between the first read and the check.
        if read_json(Path(root) / value["job_id"] / "result.json")["status"] in TERMINAL:
            return value
    except (OSError, ValueError, KeyError):
        pass
    return dict(value, status="failed", reason_code="interrupted",
                message="The process that ran this job stopped before the job finished.")


def _request_with_saved_audio(directory, request):
    """Read the recording from this job's folder, which may have been moved or renamed."""
    audio = Path(directory) / Path(str(request.get("audio_path", ""))).name
    return dict(request, audio_path=str(audio)) if audio.is_file() else request


def _check_time_window(request, config):
    """Refuse a recording time that cannot be searched before the audio is measured."""
    window = request.get("time_window")
    if not window:
        return
    start, end = (utc_timestamp(window[key]).timestamp() for key in ("start_utc", "end_utc"))
    if start > time.time() + 3600:
        raise ValueError(f"The recording start is in the future: {window['start_utc']}")
    days = int(end // 86400) - int(start // 86400) + 1
    limit = config.get("max_acquisition_days", 3)
    if not config.get("flight_indexes") and days > limit:
        raise ValueError(f"The recording start window covers {days} days, but at most {limit} can be searched. "
                         "Give a narrower window.")


def request_local_cancel(root, job_id):
    """Request cancellation through an active manager's cooperative marker."""
    root = Path(root).resolve()
    if not _is_job_id(job_id):
        raise KeyError("Unknown job")
    directory = root / job_id
    result_path = directory / "result.json"
    if not result_path.is_file():
        raise KeyError("Unknown job")
    with _control_lock(directory):
        current = read_json(result_path)
        if current["status"] in TERMINAL:
            return current
        if not manager_active(root):
            raise ValueError("No active job manager owns this job directory")
        (directory / "cancel").touch(mode=0o600, exist_ok=True)
        return {"job_id": job_id, "status": current["status"], "stage": current.get("stage"),
                "cancellation_requested": True,
                "message": "The job will stop within a few seconds."}


class JobManager:
    def __init__(self, root, config=None, *, max_pending=4, max_runtime_s=MAX_RUNTIME_S, max_upload_bytes=100*1024*1024):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.config = config or {}
        if not isinstance(self.config, dict):
            raise ValueError("Operator configuration must be a JSON object")
        self.max_pending = max_pending
        self.max_runtime_s = max_runtime_s
        self.max_upload_bytes = max_upload_bytes
        if any(not math.isfinite(value) or value <= 0 for value in (max_pending, max_runtime_s, max_upload_bytes)):
            raise ValueError("Job limits must be positive")
        self._lockfile = (self.root / ".manager.lock").open("a")
        try:
            portalocker.lock(self._lockfile, portalocker.LOCK_EX | portalocker.LOCK_NB)
        except portalocker.exceptions.LockException:
            self._lockfile.close()
            raise ValueError("Another job manager is using this directory. Wait until its job finishes, "
                             "or choose another jobs folder") from None
        self._mutex = threading.RLock()
        self._uploads_changed = threading.Condition(self._mutex)
        self._uploads = 0
        self._serial = threading.Semaphore(1)
        self._queue = []
        self._threads = {}
        self._processes = {}
        self._closed = False
        # Preserve terminal outputs. An interrupted process is never silently replayed.
        for path in self.root.glob("*/result.json"):
            try:
                if (not _is_job_id(path.parent.name) or _saved_status(path) in TERMINAL
                        or read_json(path)["status"] in TERMINAL):
                    continue
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # One damaged job must not hide the others. The job list shows it as unreadable.
                print(f"Skipped a job with an unreadable result: {path}: {exc}", file=sys.stderr)
                continue
            try:
                with _control_lock(path.parent):
                    old = read_json(path)
                    if old["status"] not in TERMINAL:
                        if (path.parent / "cancel").exists():
                            _cancelled(path.parent, old)
                        else:
                            result(path.parent, "failed", reason_code="interrupted", message="DOPPLERGEIST stopped before this job finished. Resume the job, or search its recording again.", **_evidence(old))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # A full disk or a read-only job must not stop the service either.
                print(f"Could not update an interrupted job: {path}: {exc}", file=sys.stderr)

    def directory(self, job_id):
        if not _is_job_id(job_id):
            raise KeyError("Unknown job")
        path = self.root / job_id
        if not (path / "result.json").is_file():
            raise KeyError("Unknown job")
        return path

    def get(self, job_id):
        value = read_json(self.directory(job_id) / "result.json")
        return value if value["status"] in TERMINAL else self.recover(job_id) or value

    def recover(self, job_id):
        """Return the result of a job that ended without saving it, or None while it is active.

        The last status cannot be written while the disk is full, for example.
        """
        with self._mutex:
            if self._closed or job_id in self._threads or job_id in self._processes:
                return None
            directory = self.directory(job_id)
            current = read_json(directory / "result.json")
            if current["status"] in TERMINAL:
                return current
            fields = dict(reason_code="worker_exit", message="The analysis stopped and could not save its last status. "
                          "Check the free disk space and the permissions of the jobs folder.", **_evidence(current))
            try:
                return result(directory, "failed", **fields)
            except OSError:
                return dict(schema_version=1, job_id=job_id, status="failed", **fields)

    def submit(self, metadata, source, size, *, suffix=".mp3", filename=None):
        """Copy exactly size bytes from a binary stream before launching analysis."""
        if "audio_source_job_id" in metadata:
            raise ValueError("audio_source_job_id is set only when a saved job is searched again")
        request = validate_request(dict(metadata, audio_path="pending"))
        request.pop("audio_path", None)
        return self._enqueue(request, source, size, suffix=suffix, filename=filename)

    def _enqueue(self, request, source, size, *, suffix=".mp3", filename=None, prepare=None, resume=False,
                 note=None):
        """Persist one validated request, optionally preparing copied evidence first."""
        if size <= 0 or size > self.max_upload_bytes:
            raise ValueError(f"Audio size must be 1..{self.max_upload_bytes} bytes")
        _check_time_window(request, self.config)
        with self._mutex:
            if self._closed:
                raise ValueError("Service is shutting down")
            if self._uploads + sum(thread.is_alive() for thread in self._threads.values()) >= self.max_pending:
                raise OverflowError("Job queue is full; try again after a job finishes")
            job_id = uuid.uuid4().hex
            directory = self.root / job_id
            directory.mkdir(mode=0o700)
            self._uploads += 1
        reserved = True
        try:
            suffix = suffix.lower() if suffix.lower() in {".mp3", ".wav", ".flac", ".m4a", ".ogg"} else ".mp3"
            audio = directory / ("input" + suffix)
            digest = hashlib.sha256()
            with audio.open("xb") as target:
                remaining = size
                while remaining:
                    try:
                        block = source.read(min(1024*1024, remaining))
                    except OSError as exc:
                        result(directory, "failed", reason_code="incomplete_upload",
                               message=f"The upload was interrupted: {exc}")
                        raise
                    if not block:
                        result(directory, "failed", reason_code="incomplete_upload", message="Upload ended before its declared length.")
                        raise ValueError("Incomplete upload")
                    target.write(block)
                    digest.update(block)
                    remaining -= len(block)
            with self._mutex:
                if self._closed:
                    result(directory, "failed", reason_code="interrupted", message="Service stopped during upload.")
                    raise ValueError("Service is shutting down")
                request["audio_path"] = str(audio)
                write_json(directory / "request.json", request)
                write_json(directory / "operator.json", self.config)
                info = {"sha256": digest.hexdigest(), "bytes": size, "path": audio.name,
                        "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
                if clean_filename(filename):
                    info["filename"] = clean_filename(filename)
                if note:
                    info["note"] = note
                write_json(directory / "input.json", info)
            if prepare is not None:
                # This can copy hundreds of megabytes, so other requests must not wait for it.
                try:
                    prepare(directory)
                except Exception as exc:
                    result(directory, "failed", reason_code="invalid_configuration",
                           message=f"Could not prepare the saved evidence: {exc}")
                    raise
            with self._mutex:
                if self._closed:
                    result(directory, "failed", reason_code="interrupted", message="Service stopped before analysis.")
                    raise ValueError("Service is shutting down")
                queued = result(directory, "queued", stage="queued", progress=0)
                thread = threading.Thread(target=self._run, args=(directory, resume), daemon=True)
                self._threads[job_id] = thread
                thread.start()
                self._uploads -= 1
                reserved = False
                self._uploads_changed.notify_all()
                return queued
        finally:
            if reserved:
                with self._uploads_changed:
                    self._uploads -= 1
                    self._uploads_changed.notify_all()

    def _wait_for_turn(self, directory):
        """Wait for earlier jobs. Return False if this job is cancelled first.

        A cancelled job must not keep its place, because the job before it can run for hours.
        """
        self._queue.append(directory.name)
        try:
            while True:
                first = self._queue[0] == directory.name
                if first and self._serial.acquire(timeout=0.5):
                    return True
                if (directory / "cancel").exists():
                    return False
                if not first:
                    time.sleep(0.1)
        finally:
            self._queue.remove(directory.name)

    def _run(self, directory, resume=False):
        try:
            if not self._wait_for_turn(directory):
                with self._mutex, _control_lock(directory):
                    current = read_json(directory / "result.json")
                    if current["status"] not in TERMINAL:
                        _cancelled(directory, current)
                return
            try:
                with self._mutex:
                    if read_json(directory / "result.json")["status"] in TERMINAL:
                        return
                    env = dict(os.environ)
                    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1]) + os.pathsep + env.get("PYTHONPATH", "")
                    with (directory / "worker.log").open("ab") as log:
                        command = [sys.executable, "-m", "dopplergeist.jobs", "--execute", str(directory),
                                   "--parent-pid", str(os.getpid())]
                        if resume:
                            command.append("--resume")
                        process = subprocess.Popen(command,
                                                   stdout=log, stderr=subprocess.STDOUT, env=env,
                                                   start_new_session=(os.name != "nt"),
                                                   creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
                    self._processes[directory.name] = process
                deadline = time.monotonic() + self.max_runtime_s
                while True:
                    try:
                        process.wait(timeout=max(0, min(0.5, deadline - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        if (directory / "cancel").exists():
                            with self._mutex:
                                self._stop(process)
                                current = read_json(directory / "result.json")
                                if current["status"] not in TERMINAL:
                                    _cancelled(directory, current)
                            break
                        if time.monotonic() >= deadline:
                            self._stop(process)
                            with self._mutex, _control_lock(directory):
                                current = read_json(directory / "result.json")
                                if current["status"] not in TERMINAL:
                                    if (directory / "cancel").exists():
                                        _cancelled(directory, current)
                                    else:
                                        result(directory, "inconclusive", reason_code="work_limit", message="The time limit was reached before the analysis was complete. Resume the job to continue from the last finished step.", **_evidence(current))
                            break
                if os.name != "nt":
                    # A killed worker cannot stop its own search processes.
                    with suppress(ProcessLookupError, PermissionError):
                        os.killpg(process.pid, signal.SIGKILL)
                with self._mutex, _control_lock(directory):
                    current = read_json(directory / "result.json")
                    if current["status"] not in TERMINAL:
                        if (directory / "cancel").exists():
                            _cancelled(directory, current)
                        else:
                            result(directory, "failed", reason_code="worker_exit", message=f"Analysis process exited ({process.returncode}); inspect worker.log.", **_evidence(current))
            finally:
                self._serial.release()
        except Exception as exc:
            with self._mutex, _control_lock(directory):
                current = read_json(directory / "result.json")
                if current["status"] not in TERMINAL:
                    if (directory / "cancel").exists():
                        _cancelled(directory, current)
                    else:
                        result(directory, "failed", reason_code="worker_launch", message=f"Could not run analysis: {exc}", **_evidence(current))
        finally:
            with self._mutex:
                self._processes.pop(directory.name, None)
                self._threads.pop(directory.name, None)

    @staticmethod
    def _stop(process):
        if process.poll() is None:
            if os.name == "nt":
                # Do not hold the manager mutex indefinitely if taskkill stalls.
                try:
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=5, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    pass
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                return
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()

    def cancel(self, job_id, *, service_stopped=False):
        with self._mutex:
            directory = self.directory(job_id)
            current = self.get(job_id)
            if current["status"] in TERMINAL:
                return current
            if service_stopped and not (directory / "cancel").exists():
                write_json(directory / "cancel", _SERVICE_STOPPED)
            else:
                (directory / "cancel").touch()
            process = self._processes.get(job_id)
            if process:
                self._stop(process)
            current = self.get(job_id)
            if current["status"] in TERMINAL:
                return current
            return _cancelled(directory, current)

    def delete(self, job_id):
        """Delete a stopped job with its recording, results and reviews."""
        with self._mutex:
            directory = self.directory(job_id)
            if self.get(job_id)["status"] not in TERMINAL or job_id in self._threads:
                raise ValueError("Stop the job before you delete it")
            # Jobs from reviewed curves read their images and audio from the job that was reviewed.
            users = []
            for path in self.root.glob("*/request.json"):
                with suppress(OSError, ValueError, AttributeError):
                    if read_json(path).get("review_source_job_id") == job_id and path.parent != directory:
                        users.append(path.parent.name)
            if users:
                raise ValueError(f"Job {users[0]} still uses the audio of this job. Delete that job first")
            # Rename first, so that an interrupted deletion never leaves half a job in the list.
            removed = self.root / f".deleted-{job_id}"
            directory.rename(removed)
            shutil.rmtree(removed)

    def resume(self, job_id):
        """Explicitly continue a stopped job after its complete audio checkpoint."""
        with self._mutex:
            directory = self.directory(job_id)
            current = self.get(job_id)
            if self._closed:
                raise ValueError("Service is shutting down")
            if current["status"] not in {"cancelled", "failed", "inconclusive"}:
                raise ValueError("Only stopped, failed, or inconclusive jobs can be resumed")
            if job_id in self._threads:
                raise ValueError("The previous worker is still stopping; try again")
            if sum(thread.is_alive() for thread in self._threads.values()) >= self.max_pending:
                raise OverflowError("Job queue is full; try again after a job finishes")
            request = _request_with_saved_audio(directory, read_json(directory / "request.json"))
            # Reviewed groups are measured again in seconds, so they need no audio checkpoint.
            if not request.get("reviewed_groups"):
                from .checkpoint_resume import upgrade_legacy_job
                upgrade_legacy_job(directory)
                from .automatic import _load_audio_checkpoint
                _load_audio_checkpoint(directory, request, read_json(directory / "operator.json"))
            write_json(directory / f"result-before-resume-{uuid.uuid4().hex}.json", current)
            (directory / "cancel").unlink(missing_ok=True)
            saved_audio = {key: current[key] for key in ("recording", "events") if key in current}
            queued = result(directory, "queued", stage="queued", progress=0, **saved_audio)
            thread = threading.Thread(target=self._run, args=(directory, True), daemon=True)
            self._threads[job_id] = thread
            thread.start()
            return queued

    def search_again(self, job_id, *, time_window=_KEEP, search=_KEEP):
        """Search a stopped job's recording in a new job with another time or area.

        Omitted arguments keep the saved values; ``time_window=None`` removes a
        saved time that turned out to be unreliable. Measured curves do not depend on
        either one, so the new job continues from the saved audio analysis. When
        that cannot be verified, for example after an upgrade changed the
        detector, the new job analyzes the preserved upload from the beginning.
        """
        from .automatic import _load_audio_checkpoint, _save_audio_checkpoint
        directory = self.directory(job_id)
        if self.get(job_id)["status"] not in TERMINAL:
            raise ValueError("Wait for this job to finish, or stop it, before searching again")
        try:
            saved = _request_with_saved_audio(directory, read_json(directory / "request.json"))
            input_data = read_json(directory / "input.json")
            input_path = directory / Path(str(input_data.get("path", ""))).name
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Saved job input is unreadable: {exc}") from exc
        if not input_path.is_file():
            raise ValueError("The preserved original upload is unavailable")
        request = dict(saved, audio_path="pending", audio_source_job_id=job_id)
        if time_window is None:
            request.pop("time_window", None)
        elif time_window is not _KEEP:
            request["time_window"] = time_window
        if search is not _KEEP:
            request["search"] = search
        request = validate_request(request)
        request.pop("audio_path")
        reviewed = bool(request.get("reviewed_groups"))
        reusable = reviewed and (directory / "intake" / "recording.json").is_file()
        if not reviewed:
            try:
                _load_audio_checkpoint(directory, saved, self.config)
                reusable = True
            except ValueError:
                pass

        def prepare(new_directory):
            _share_audio_analysis(directory, new_directory)
            metadata_path = new_directory / "intake" / "recording.json"
            write_json(metadata_path, validate_recording(
                dict(read_json(metadata_path), time_window=request.get("time_window"))))
            if not reviewed:
                _save_audio_checkpoint(new_directory, request, self.config)

        # A job that was stopped before its curves were measured has nothing to reuse.
        measured = reviewed or (directory / "resume.json").is_file()
        note = None if reusable or not measured else (
            "The saved audio analysis cannot be used by this version, so the recording is measured again. "
            "Review marks stay with the original job.")
        with input_path.open("rb") as source:
            return self._enqueue(request, source, input_path.stat().st_size, suffix=input_path.suffix,
                                 filename=input_data.get("filename"), note=note,
                                 prepare=prepare if reusable else None, resume=reusable and not reviewed)

    def reanalyze(self, job_id):
        """Start a new user-assisted job excluding this job's false-positive events."""
        directory = self.directory(job_id)
        current = self.get(job_id)
        excluded = false_positive_ids(directory)
        if not excluded:
            raise ValueError("Mark at least one discovered curve as a false positive first")
        known = {event["event_id"] for event in current.get("events", [])}
        unknown = sorted(set(excluded) - known)
        if unknown:
            raise ValueError(f"Saved review labels reference unknown events: {', '.join(unknown)}")
        try:
            request = read_json(directory / "request.json")
            input_data = read_json(directory / "input.json")
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Saved job input is unreadable: {exc}") from exc
        request.pop("audio_path", None)
        request.pop("audio_source_job_id", None)
        request["excluded_event_ids"] = sorted(set(excluded) | set(request.get("excluded_event_ids", [])))
        request["review_source_job_id"] = job_id
        input_path = directory / Path(str(input_data.get("path", ""))).name
        if not input_path.is_file():
            raise ValueError("The preserved original upload is unavailable")
        with input_path.open("rb") as source:
            return self.submit(request, source, input_path.stat().st_size, suffix=input_path.suffix,
                               filename=input_data.get("filename"))

    def reanalyze_groups(self, job_id):
        """Re-measure reviewed good groups and search them in a new job.

        Merged groups expand to all their member events and produce exactly one
        reviewed group. A persisted manual line replaces audio measurement for
        that group. The source job is only read.
        """
        directory = self.directory(job_id)
        current = self.get(job_id)
        events = current.get("events", [])
        if not events:
            raise ValueError("This job has no curve groups to analyze")
        reviews = read_group_reviews(directory, events)
        merges = read_group_merges(directory)["merges"]
        manual_lines = read_manual_lines(directory)["lines"]
        groups = {}
        for event in events:
            group_id = event.get("harmonic_group_id") or event["event_id"]
            groups.setdefault(group_id, []).append(event)
        member_to_merged = {member: entry["merged_id"]
                            for entry in merges for member in entry["member_ids"]}
        logical = {group_id: group for group_id, group in groups.items()
                   if group_id not in member_to_merged}
        merged_ids = set()
        for entry in merges:
            merged_id = entry["merged_id"]
            if merged_id not in groups:
                if not all(member in groups for member in entry["member_ids"]):
                    continue
                logical[merged_id] = [event for member in entry["member_ids"] for event in groups[member]]
            merged_ids.add(merged_id)
        good = sorted(group_id for group_id in logical
                      if reviews["groups"].get(group_id, {}).get("real_curve") == "good")
        if not good:
            raise ValueError("Mark at least one curve group good first")
        duration = (current.get("recording") or {}).get("duration_s")
        if (not isinstance(duration, (int, float)) or isinstance(duration, bool)
                or not math.isfinite(duration) or duration <= 0):
            try:
                duration = json.loads((directory / "intake" / "recording.json").read_text())["duration_s"]
            except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(f"Saved recording duration is unreadable: {exc}") from exc
        try:
            saved_request = json.loads((directory / "request.json").read_text())
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Saved job input is unreadable: {exc}") from exc
        # A reviewed event already carries the source group's measurement
        # margin. Adding another 30 s on a reanalysis of a reanalysis compounds
        # the window, includes unrelated flyovers and changes the ridge chosen
        # by audio.measure. Add the margin only when starting from raw groups.
        review_source = bool(saved_request.get("review_source_job_id"))
        time_margin = 0.0 if review_source else 30.0
        band_margin = 0.0 if review_source else 0.10
        reviewed = []
        for group_id in good:
            members = logical.get(group_id, [])
            if not members:
                continue
            member_group_ids = expand_group_id(group_id, merges)
            merged = group_id in merged_ids
            start = max(0.0, min(event["start_s"] for event in members) - time_margin)
            end = min(float(duration), max(event["end_s"] for event in members) + time_margin)
            if end <= start:
                continue
            def quality_score(event):
                value = event.get("quality", {}).get("sequence_score", 0.0)
                return float(value) if isinstance(value, (int, float)) else 0.0
            def duration_s(event):
                return float(event["end_s"]) - float(event["start_s"])
            anchor = max(members, key=lambda event: (quality_score(event), duration_s(event)))
            anchor_score = max(1.0, quality_score(anchor))
            anchor_low, anchor_high = (float(value) for value in anchor["band_hz"])
            anchor_span = max(1.0, anchor_high - anchor_low)
            cluster = []
            for event in members:
                low, high = (float(value) for value in event["band_hz"])
                midpoint = 0.5 * (low + high)
                if (quality_score(event) >= 0.30 * anchor_score
                        and low <= anchor_high * 1.25
                        and high >= anchor_low * 0.80
                        and (high - low) <= anchor_span * 2.5
                        and anchor_low * 0.70 <= midpoint <= anchor_high * 1.30):
                    cluster.append((low, high))
            if not cluster:
                cluster = [(anchor_low, anchor_high)]
            band_low = min(low for low, _ in cluster)
            band_high = max(high for _, high in cluster)
            logical_band = [
                max(20.0, min(float(event["band_hz"][0]) for event in members)),
                min(8000.0, max(float(event["band_hz"][1]) for event in members)),
            ]
            entry = {
                "group_id": group_id,
                "start_s": start,
                "end_s": end,
                # A raw group gets one 10% measurement margin. A reviewed event
                # already carries it; padding again changed the ridge selected
                # by audio.measure and degraded the real joint fit.
                "band_hz": [max(20.0, band_low * (1.0 - band_margin)),
                            min(8000.0, band_high * (1.0 + band_margin))],
                "target": bool(reviews["groups"][group_id].get("target")),
                "source_event_ids": [event["event_id"] for event in members],
                "max_slope_hz_s": 15.0,
                "max_up_slope_hz_s": 0.5,
            }
            if merged:
                # The measurement band follows the dominant fundamental cluster;
                # the union band is reported separately so unrelated members are
                # not silently hidden.
                entry["merged"] = True
                entry["member_group_ids"] = member_group_ids
                entry["merged_band_hz"] = logical_band
            manual = manual_lines.get(group_id)
            if manual:
                # The manual line was validated against the logical group's band,
                # which can be wider than the dominant cluster. Use that band for
                # the synthetic ridge as well, so a valid user line is not
                # filtered away by a narrower automatic measurement band.
                entry["band_hz"] = list(logical_band)
                entry["manual_line"] = {name: manual[name] for name in
                                        ("f0_hz", "speed_mps", "slant_range_m", "cpa_receive_s")}
            reviewed.append(entry)
        if not reviewed:
            raise ValueError("None of the good groups has usable event measurements")
        try:
            request = dict(saved_request)
            input_data = read_json(directory / "input.json")
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Saved job input is unreadable: {exc}") from exc
        request.pop("audio_path", None)
        request.pop("audio_source_job_id", None)
        request.pop("excluded_event_ids", None)
        request["reviewed_groups"] = reviewed
        request["review_source_job_id"] = job_id
        request = validate_request(dict(request, audio_path="pending"))
        request.pop("audio_path", None)
        input_path = directory / Path(str(input_data.get("path", ""))).name
        if not input_path.is_file():
            raise ValueError("The preserved original upload is unavailable")

        def prepare(new_directory):
            new_directory = Path(new_directory)
            for name in ("recording.json", "intake.json"):
                source = directory / "intake" / name
                if source.is_file():
                    target = new_directory / "intake" / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
            for name in ("overview.png", "overview.json"):
                source = directory / "discovery" / name
                if source.is_file():
                    target = new_directory / "discovery" / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
            retained = {group["group_id"] for group in reviewed}
            write_group_merges(new_directory, [m for m in merges if m["merged_id"] in retained])
            write_manual_lines(new_directory, {k: v for k, v in manual_lines.items() if k in retained})
            write_group_reviews(new_directory, {k: v for k, v in reviews["groups"].items() if k in retained})

        with input_path.open("rb") as source:
            return self._enqueue(request, source, input_path.stat().st_size,
                                 suffix=input_path.suffix, filename=input_data.get("filename"), prepare=prepare)

    def wait(self, job_id, on_status=None):
        """Wait for a job to stop, reporting each saved status on the way."""
        thread = self._threads.get(job_id)
        while thread and thread.is_alive():
            thread.join(0.5 if on_status else None)
            if on_status:
                on_status(self.get(job_id))
        return self.get(job_id)

    def close(self):
        with self._mutex:
            self._closed = True
            self._uploads_changed.notify_all()
            for job_id, thread in list(self._threads.items()):
                if thread.is_alive():
                    self.cancel(job_id, service_stopped=True)
            while self._uploads:
                self._uploads_changed.wait()
        for thread in list(self._threads.values()):
            thread.join()
        self._lockfile.close()


class _Heartbeat:
    """Rewrite the latest running status while this worker process is alive.

    Long steps without their own updates (audio decoding, ridge tracking,
    index building) must not look like a dead job. The heartbeat rewrites
    the exact last status, so it never invents progress; it stops before any
    terminal result is written and dies with the worker process.
    """

    def __init__(self, directory, lock, latest, interval_s, parent_pid=None):
        self.parent_pid = parent_pid
        self.directory, self.lock, self.latest, self.interval_s = Path(directory), lock, latest, interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="progress-heartbeat", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join()

    def beat(self):
        """Rewrite the latest status if no update arrived within the interval."""
        with self.lock:
            if self._stop.is_set() or "value" not in self.latest or (self.directory / "cancel").exists():
                return False
            if time.monotonic() - self.latest["time"] < self.interval_s:
                return False
            try:
                write_json(self.directory / "result.json", self.latest["value"])
            except (OSError, TypeError, ValueError, RuntimeError):
                return False
            self.latest["time"] = time.monotonic()
            return True

    def _run(self):
        while not self._stop.wait(min(5.0, self.interval_s)):
            if self.parent_pid is not None and os.name != "nt" and os.getppid() != self.parent_pid:
                # Only Linux ends a worker with its service. Elsewhere it must notice this itself.
                os.killpg(os.getpgrp(), signal.SIGTERM)
            self.beat()


def execute(directory, parent_pid=None, resume=False):
    # On Linux, an abruptly killed server must not leave an orphan analysis or
    # decoder consuming resources and later overwriting an interrupted result.
    if parent_pid is not None and sys.platform == "linux":
        import ctypes
        def terminate_group(signum, frame):
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            os.killpg(os.getpgrp(), signal.SIGTERM)
        signal.signal(signal.SIGTERM, terminate_group)
        ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)
        if os.getppid() != parent_pid:
            terminate_group(signal.SIGTERM, None)
    from .automatic import analyze
    directory = Path(directory)
    request = _request_with_saved_audio(directory, read_json(directory / "request.json"))
    config = read_json(directory / "operator.json")
    os.utime(directory / "request.json", None)

    lock = threading.Lock()
    latest = {}

    def progress(stage, fraction, **fields):
        if (directory / "cancel").exists():
            raise InterruptedError("Job cancelled")
        with lock:
            value = result(directory, "running", stage=stage, progress=fraction, **fields)
            latest.update(value=value, time=time.monotonic())
            return value

    heartbeat = _Heartbeat(directory, lock, latest, HEARTBEAT_INTERVAL_S, parent_pid)
    try:
        try:
            progress("intake", 0.02, message="Starting analysis.")
            heartbeat.start()
            final = analyze(request, directory, config, progress, resume=resume)
        finally:
            heartbeat.stop()
        if (directory / "cancel").exists():
            _cancelled(directory, read_json(directory / "result.json"))
        else:
            result(directory, **final)
    except InterruptedError:
        _cancelled(directory, read_json(directory / "result.json"))
    except Exception as exc:
        import traceback
        traceback.print_exc()
        result(directory, "failed", reason_code="processing_error", message=f"{type(exc).__name__}: {exc}", **_evidence(read_json(directory / "result.json")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", required=True)
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    execute(args.execute, args.parent_pid, resume=args.resume)
