"""Local upload/job API, sharing the automatic CLI's persistent job manager."""
import base64
import hashlib
import hmac
import json
import math
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import time
import traceback
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from ._file_io import read_json, read_snapshot
from .contracts import MAX_RUNTIME_S
from .event_reviews import apply_review, read_reviews
from .geography import public_profiles
from .group_merges import (
    create_group_merge, expand_group_id, logical_group_ids,
    read_group_merges, remove_group_merge,
)
from .group_reviews import apply_group_review, read_group_reviews
from .job_summary import list_jobs
from .jobs import JobManager, TERMINAL
from .manual_lines import (
    read_manual_lines, remove_manual_line, set_manual_line,
    validate_bounds, validate_parameters,
)

_EXCLUDED_ARTIFACTS = {"operator.json", "cancel", ".control.lock"}
_SENSITIVE_LOCATION_OUTPUTS = {"search", "refined-candidates.json", "decision.json", "spectral-comparison.json"}
_RESTRICTED_RESULT_CODES = {"restricted_location", "region_policy_unavailable"}
_INLINE_SUFFIXES = {".png", ".svg", ".wav", ".mp3", ".flac", ".m4a", ".ogg"}
_JSON_BODY_LIMIT = 64 * 1024
_CROP_LOCK = threading.Lock()
# The Windows registry can map these suffixes to types that browsers refuse to run.
_CONTENT_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".png": "image/png",
                  ".svg": "image/svg+xml", ".json": "application/json"}


def _raw_groups(events):
    groups = {}
    for event in events:
        group_id = event.get("harmonic_group_id") or event["event_id"]
        groups.setdefault(group_id, []).append(event)
    return groups


def _group_bounds(events, merges, group_id):
    """Return the union time and frequency bounds of a logical group."""
    groups = _raw_groups(events)
    members = [group_id] if group_id in groups else expand_group_id(group_id, merges)
    selected = [event for member in members for event in groups.get(member, [])]
    if not selected:
        raise KeyError("Unknown group")
    return {
        "start_s": min(float(event["start_s"]) for event in selected),
        "end_s": max(float(event["end_s"]) for event in selected),
        "band_hz": [min(float(event["band_hz"][0]) for event in selected),
                    max(float(event["band_hz"][1]) for event in selected)],
    }


def _duration_s(current, directory):
    value = (current.get("recording") or {}).get("duration_s")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    try:
        return float(json.loads((Path(directory) / "intake" / "recording.json").read_text())["duration_s"])
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _review_source_job(directory):
    """Return the source job ID of a user-assisted reanalysis, if any."""
    for name in ("request.json", "provenance.json", "result.json"):
        try:
            value = json.loads((Path(directory) / name).read_text())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        source = value.get("review_source_job_id") if isinstance(value, dict) else None
        if isinstance(source, str) and source:
            return source
    return None


def _upload_digest(directory):
    try:
        digest = json.loads((directory / "input.json").read_text())["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
        return digest
    return None


def _sample_jobs(directory, manager):
    """Walk only links between jobs with the same verified upload identity."""
    current = Path(directory)
    expected = _upload_digest(current)
    seen = set()
    while current not in seen:
        seen.add(current)
        yield current
        source = _review_source_job(current)
        if not source or not expected:
            break
        try:
            current = Path(manager.directory(source))
        except (KeyError, ValueError, OSError):
            break
        if _upload_digest(current) != expected:
            break


def _high_rate_job(directory, manager):
    """Return the nearest job with preserved high-rate decoded samples."""
    for current in _sample_jobs(directory, manager):
        high = current / "discovery" / "intake_high"
        if (high / "recording.json").is_file() and (high / "recording.f32").is_file():
            return current
    return None


def _crop_sample_source(directory, manager):
    """Find the best decoded samples for a local crop.

    A reanalysis job copies the overview but not the 24 kHz sample stream; its
    source job still has the samples, so resolve through ``review_source_job_id``
    instead of duplicating hundreds of megabytes per job. Prefer the high-rate
    discovery intake and fall back to the normal intake.
    """
    bases = list(_sample_jobs(directory, manager))
    for sub, label in (("discovery/intake_high", "intake_high"), ("intake", "intake")):
        for base in bases:
            metadata_path = base / sub / "recording.json"
            samples_path = base / sub / "recording.f32"
            if not metadata_path.is_file() or not samples_path.is_file():
                continue
            try:
                metadata = json.loads(metadata_path.read_text())
                rate = float(metadata["sample_rate_hz"])
                duration = float(metadata["duration_s"])
            except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if (math.isfinite(rate) and rate > 0
                    and math.isfinite(duration) and duration > 0):
                return samples_path, rate, duration, label
    return None


def _crop_bounds(events, merges, group_id, duration):
    """Apply the same time/band padding as the browser's fallback crop."""
    bounds = _group_bounds(events, merges, group_id)
    start, end = bounds["start_s"], bounds["end_s"]
    time_pad = max(2.0, (end - start) * 0.12)
    t0 = max(0.0, start - time_pad)
    t1 = min(float(duration), end + time_pad)
    if t1 <= t0:
        raise ValueError("The selected group has no usable time span")
    low, high = bounds["band_hz"]
    f0 = max(40.0, low * 0.85)
    f1 = high * 1.18
    minimum_ratio = 1.04
    if f1 / f0 < minimum_ratio:
        centre = math.sqrt(f0 * f1)
        f0 = centre / math.sqrt(minimum_ratio)
        f1 = centre * math.sqrt(minimum_ratio)
    return t0, t1, f0, f1


def hosted_settings():
    """Require a complete hosted configuration before opening the listener."""
    origin = os.environ.get("DOPPLERGEIST_PUBLIC_ORIGIN")
    username = os.environ.get("DOPPLERGEIST_AUTH_USER")
    password = os.environ.get("DOPPLERGEIST_AUTH_PASSWORD")
    if origin is None and username is None and password is None:
        return None, None
    if not origin or not password or not password.strip():
        raise ValueError("Hosted mode requires DOPPLERGEIST_PUBLIC_ORIGIN and DOPPLERGEIST_AUTH_PASSWORD")
    parsed = urlsplit(origin)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or origin != "https://" + parsed.netloc
            or any(c.isspace() or ord(c) < 32 or c == "\\" for c in origin)):
        raise ValueError("DOPPLERGEIST_PUBLIC_ORIGIN must be an HTTPS origin without a path or credentials")
    # Accessing port validates malformed/non-numeric/out-of-range ports too.
    if parsed.port == 0:
        raise ValueError("DOPPLERGEIST_PUBLIC_ORIGIN has an invalid port")
    username = "dopplergeist" if username is None else username
    if not username.strip() or ":" in username or any(ord(c) < 32 for c in username + password):
        raise ValueError("Hosted credentials require a nonempty username without a colon or control characters")
    credentials = base64.b64encode(f"{username}:{password}".encode("utf-8"))
    return origin, credentials


class JobServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, manager):
        if address[0] not in {"127.0.0.1", "localhost", "0.0.0.0"}:
            raise ValueError("Bind host must be 127.0.0.1, localhost or 0.0.0.0")
        self.public_origin, self.credentials = hosted_settings()
        self.manager = manager
        self._snapshots = {}
        super().__init__(address, Handler)

    def snapshot(self, directory):
        """Return a job's saved result and a version of its events.

        The page asks once a second, but a running job is saved much less often,
        and an hour of audio can have megabytes of events.
        """
        path = directory / "result.json"
        info = read_snapshot(path.stat)
        key = info.st_mtime_ns, info.st_size, info.st_ino
        saved = self._snapshots.get(directory.name)
        if saved is None or saved[0] != key:
            value = read_json(path)
            if not isinstance(value, dict):
                raise ValueError("The saved result of this job is damaged")
            events = json.dumps(value.get("events")).encode()
            saved = key, value, hashlib.sha256(events).hexdigest()[:16]
            while len(self._snapshots) >= 4:
                self._snapshots.pop(next(iter(self._snapshots)), None)
            self._snapshots[directory.name] = saved
        return saved[1:]


class _UploadBody:
    """An upload that knows how many bytes its client still sends."""

    def __init__(self, source, size):
        self.source, self.remaining = source, size

    def read(self, size):
        block = self.source.read(size)
        self.remaining -= len(block)
        return block

    def discard(self, max_seconds=120):
        """Read and drop the rest, for a limited time."""
        deadline = time.monotonic() + max_seconds
        with suppress(OSError):
            while self.remaining > 0 and time.monotonic() < deadline:
                block = self.source.read1(min(65536, self.remaining))
                if not block:
                    break
                self.remaining -= len(block)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _reply(self, value, code=200, *, headers=None):
        body = json.dumps(value, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _content(self, body, content_type, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def _check_origin(self):
        if self.server.public_origin:
            allowed = {urlsplit(self.server.public_origin).netloc}
            origins = {self.server.public_origin}
        else:
            allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
            origins = {"http://" + host for host in allowed}
        if len(self.headers.get_all("Host", [])) != 1 or self.headers.get("Host") not in allowed:
            raise PermissionError(f"Invalid Host header. Open this interface at {sorted(origins)[0]}")
        origin = self.headers.get("Origin")
        if (len(self.headers.get_all("Origin", [])) > 1 or (origin and origin not in origins)
                or (self.headers.get("Sec-Fetch-Site") == "cross-site" and not self._opens_page())):
            raise PermissionError("Requests must originate from this interface")

    def _opens_page(self):
        """Allow a followed link to open the page itself, which only reads its own address."""
        return (self.command == "GET" and urlsplit(self.path).path == "/"
                and self.headers.get("Sec-Fetch-Mode") == "navigate"
                and self.headers.get("Sec-Fetch-Dest") == "document")

    def _authenticate(self):
        if self.server.credentials is None:
            return True
        authorization = self.headers.get_all("Authorization", [])
        if len(authorization) == 1:
            scheme, _, token = authorization[0].partition(" ")
            if scheme.lower() == "basic" and hmac.compare_digest(token.encode("utf-8"), self.server.credentials):
                return True
        self.close_connection = True
        self._reply({"error": "Authentication required"}, 401,
                    headers={"WWW-Authenticate": 'Basic realm="DOPPLERGEIST", charset="UTF-8"'})
        return False

    def _json_body(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Send the request body as application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid Content-Length") from None
        if length <= 0 or length > _JSON_BODY_LIMIT:
            raise ValueError(f"The request body must contain 1..{_JSON_BODY_LIMIT} bytes")
        try:
            value = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError("The request body must be a JSON object")
        return value

    def _submit(self, body, size):
        if self.headers.get_content_type() != "application/octet-stream":
            raise ValueError("Upload raw audio as application/octet-stream")
        metadata = json.loads(self.headers.get("X-Dopplergeist-Request", "{}"))
        if not isinstance(metadata, dict) or "audio_path" in metadata:
            raise ValueError("Upload metadata must be a request object without audio_path")
        # Browsers percent-encode the name because header values are limited to Latin-1.
        filename = unquote(self.headers.get("X-Filename", ""))
        return self.server.manager.submit(metadata, body, size, filename=filename,
                                          suffix=Path(filename).suffix or ".mp3")

    def _route(self):
        if not self._authenticate():
            return
        self._check_origin()
        parts = [unquote(p) for p in urlsplit(self.path).path.strip("/").split("/")]
        manager = self.server.manager
        if self.command == "GET" and parts == ["api", "capabilities"]:
            return self._reply({"schema_version": 1, "coverage": "conus", "max_upload_bytes": manager.max_upload_bytes,
                                "default_country": "US", "countries": public_profiles(),
                                "max_runtime_s": manager.max_runtime_s, "max_pending": manager.max_pending,
                                "provider_configured": bool(manager.config.get("cache_root") or manager.config.get("flight_indexes")),
                                "online_enabled": not bool(manager.config.get("offline", True))})
        if self.command == "GET" and parts == ["api", "jobs"]:
            limit = (parse_qs(urlsplit(self.path).query).get("limit") or ["20"])[0]
            if not limit.isascii() or not limit.isdigit() or not 1 <= int(limit) <= 200:
                raise ValueError("limit must be a whole number from 1 to 200")
            return self._reply({"jobs": list_jobs(manager.root, int(limit))})
        if self.command == "POST" and parts == ["api", "jobs"]:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Use a Content-Length upload")
            size = int(self.headers.get("Content-Length", "0"))
            self.connection.settimeout(30)
            body = _UploadBody(self.rfile, size)
            try:
                return self._reply(self._submit(body, size), 202)
            except Exception:
                # A client that is still sending when the connection closes loses the answer.
                if size <= manager.max_upload_bytes:
                    body.discard()
                raise
        if len(parts) >= 3 and parts[:2] == ["api", "jobs"]:
            job_id = parts[2]
            if self.command == "GET" and len(parts) == 3:
                from .jobs import status_for_display
                directory = manager.directory(job_id)
                value, version = self.server.snapshot(directory)
                if value.get("status") in {"queued", "running"}:
                    value = manager.recover(job_id) or value
                shown = dict(status_for_display(directory, value), events_version=version)
                if (parse_qs(urlsplit(self.path).query).get("known_events") or [None])[0] == version:
                    shown.pop("events", None)
                return self._reply(shown)
            if self.command == "DELETE" and len(parts) == 3:
                manager.delete(job_id)
                return self._reply({"deleted": job_id})
            if self.command == "GET" and parts[3:] == ["reviews"]:
                return self._reply(read_reviews(manager.directory(job_id)))
            if self.command == "GET" and parts[3:] == ["review-export"]:
                from .review_export import build_review_export, review_export_csv
                fmt = (parse_qs(urlsplit(self.path).query).get("format") or ["json"])[0].lower()
                if fmt not in {"json", "csv"}:
                    raise ValueError("Review export format must be json or csv")
                directory = manager.directory(job_id)
                if fmt == "csv":
                    body = review_export_csv(directory).encode("utf-8")
                    return self._content(body, "text/csv; charset=utf-8",
                                         f"review-summary-{job_id}.csv")
                return self._reply(build_review_export(directory))
            if self.command == "POST" and parts[3:] == ["reviews"]:
                current = manager.get(job_id)
                known = [event["event_id"] for event in current.get("events", [])]
                if not known:
                    raise ValueError("This job has no discovered events to review")
                body = self._json_body()
                if body.keys() - {"label", "event_ids", "note"}:
                    raise ValueError("Review body accepts only label, event_ids and note")
                return self._reply(apply_review(manager.directory(job_id), known,
                                                body.get("label"), body.get("event_ids"),
                                                body.get("note")))
            if self.command == "GET" and parts[3:] == ["group-reviews"]:
                current = manager.get(job_id)
                return self._reply(read_group_reviews(manager.directory(job_id), current.get("events", [])))
            if self.command == "POST" and parts[3:] == ["group-reviews"]:
                current = manager.get(job_id)
                events = current.get("events", [])
                raw_known = sorted({event.get("harmonic_group_id") or event["event_id"]
                                    for event in events})
                if not raw_known:
                    raise ValueError("This job has no curve groups to review")
                merges = read_group_merges(manager.directory(job_id))["merges"]
                known = logical_group_ids(raw_known, merges)
                body = self._json_body()
                if body.keys() - {"group_id", "real_curve", "target", "note"}:
                    raise ValueError("Group review body accepts only group_id, real_curve, target and note")
                return self._reply(apply_group_review(
                    manager.directory(job_id), known, body.get("group_id"),
                    body.get("real_curve"), body.get("target", False), body.get("note"),
                    events=events))
            if self.command == "GET" and parts[3:] == ["group-merges"]:
                return self._reply(read_group_merges(manager.directory(job_id)))
            if self.command == "POST" and parts[3:] == ["group-merges"]:
                current = manager.get(job_id)
                raw_known = sorted({event.get("harmonic_group_id") or event["event_id"]
                                    for event in current.get("events", [])})
                if not raw_known:
                    raise ValueError("This job has no curve groups to merge")
                body = self._json_body()
                if set(body) != {"member_ids"}:
                    raise ValueError("Group merge body accepts only member_ids")
                return self._reply(create_group_merge(
                    manager.directory(job_id), body["member_ids"], raw_known))
            if (self.command == "POST" and len(parts) == 5
                    and parts[3] == "group-merges" and parts[4] == "unmerge"):
                body = self._json_body()
                if set(body) != {"merged_id"}:
                    raise ValueError("Unmerge body accepts only merged_id")
                return self._reply(remove_group_merge(manager.directory(job_id),
                                                      body["merged_id"]))
            if self.command == "GET" and parts[3:] == ["manual-lines"]:
                return self._reply(read_manual_lines(manager.directory(job_id)))
            if self.command == "POST" and parts[3:] == ["manual-lines"]:
                current = manager.get(job_id)
                events = current.get("events", [])
                raw_known = sorted({event.get("harmonic_group_id") or event["event_id"]
                                    for event in events})
                if not raw_known:
                    raise ValueError("This job has no curve groups for a manual line")
                directory = manager.directory(job_id)
                merges = read_group_merges(directory)["merges"]
                body = self._json_body()
                if set(body) - {"group_id", "line"} or "group_id" not in body:
                    raise ValueError("Manual line body requires group_id and accepts only line")
                group_id = body["group_id"]
                if group_id not in set(logical_group_ids(raw_known, merges)):
                    raise ValueError(f"Unknown group ID: {group_id}")
                if body.get("line") is None:
                    return self._reply(remove_manual_line(directory, group_id))
                bounds = _group_bounds(events, merges, group_id)
                line = validate_parameters(body["line"])
                validate_bounds(line, group_start=bounds["start_s"],
                                group_end=bounds["end_s"], band_hz=bounds["band_hz"],
                                duration_s=_duration_s(current, directory))
                return self._reply(set_manual_line(directory, group_id, line))
            if self.command == "GET" and parts[3:] == ["group-spectrogram"]:
                current = manager.get(job_id)
                events = current.get("events", [])
                if not events:
                    raise ValueError("This job has no curve groups to render")
                directory = manager.directory(job_id)
                query = parse_qs(urlsplit(self.path).query)
                group_id = (query.get("group_id") or [""])[0]
                if not group_id:
                    raise ValueError("group_id is required")
                merges = read_group_merges(directory)["merges"]
                duration = _duration_s(current, directory)
                source = _crop_sample_source(directory, manager)
                if source is None:
                    raise ValueError(
                        "High-resolution decoded samples are unavailable for this job; "
                        "the overview crop remains available.")
                samples_path, rate, source_duration, source_label = source
                if duration is None or not math.isfinite(duration) or duration <= 0:
                    duration = source_duration
                duration = min(float(duration), source_duration)
                t0, t1, f0, f1 = _crop_bounds(events, merges, group_id, duration)
                f1 = min(f1, 0.48 * rate, 8000.0)
                if f1 <= f0:
                    raise ValueError("The selected group is above the decoded sample range")
                width, height = 1200, 600
                try:
                    samples_mtime = samples_path.stat().st_mtime_ns
                except OSError:
                    samples_mtime = 0
                identity = json.dumps({
                    "group_id": group_id, "start_s": round(t0, 6), "end_s": round(t1, 6),
                    "f0": round(f0, 6), "f1": round(f1, 6), "width": width,
                    "height": height, "samples_mtime_ns": samples_mtime,
                }, sort_keys=True)
                digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
                slug = "".join(character if character.isalnum() or character in "-_" else "_"
                               for character in group_id)[:80] or "group"
                crop_dir = directory / "review-crops"
                crop_dir.mkdir(parents=True, exist_ok=True)
                image_path = crop_dir / f"{slug}-{digest}.png"
                metadata_path = image_path.with_suffix(".json")
                if not (image_path.is_file() and metadata_path.is_file()):
                    with _CROP_LOCK:
                        if not (image_path.is_file() and metadata_path.is_file()):
                            from .overview import write_group_crop
                            write_group_crop(
                                samples_path, rate, duration, image_path,
                                start_s=t0, end_s=t1, f_min=f0, f_max=f1,
                                width=width, height=height)
                try:
                    payload = json.loads(metadata_path.read_text())
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ValueError(f"The rendered group crop is unreadable: {exc}") from exc
                payload["image"] = f"review-crops/{image_path.name}"
                payload["source"] = source_label
                return self._reply(payload)
            if self.command == "POST" and parts[3:] == ["search"]:
                body = self._json_body()
                if body.keys() - {"time_window", "search"}:
                    raise ValueError("Search body accepts only time_window and search")
                return self._reply(manager.search_again(job_id, **body), 202)
            if self.command == "POST" and parts[3:] == ["reanalyze"]:
                return self._reply(manager.reanalyze(job_id), 202)
            if self.command == "POST" and parts[3:] == ["reanalyze-groups"]:
                return self._reply(manager.reanalyze_groups(job_id), 202)
            if (self.command == "POST" and len(parts) == 6
                    and parts[3] == "events" and parts[5] == "audio"):
                from .event_audio import generate_event_audio
                body = {}
                if int(self.headers.get("Content-Length", "0") or 0):
                    body = self._json_body()
                if body.keys() - {"overwrite"}:
                    raise ValueError("Audio body accepts only overwrite")
                overwrite = body.get("overwrite", False)
                if type(overwrite) is not bool:
                    raise ValueError("overwrite must be true or false")
                directory = manager.directory(job_id)
                samples_dir = _high_rate_job(directory, manager)
                entry = generate_event_audio(directory, parts[4],
                                             overwrite=overwrite, samples_dir=samples_dir)
                return self._reply({"audio": entry})
            if (self.command == "GET" and len(parts) == 6
                    and parts[3] == "events" and parts[5] == "image"):
                from .event_audio import generate_event_image
                if manager.get(job_id).get("reason_code") in _RESTRICTED_RESULT_CODES:
                    raise PermissionError("Location artifacts are unavailable for this result.")
                directory = manager.directory(job_id)
                return self._file(generate_event_image(
                    directory, parts[4], samples_dir=_high_rate_job(directory, manager)))
            if self.command == "GET" and parts[3:] == ["guidance"]:
                from .guidance import explain_job
                return self._reply(explain_job(manager.directory(job_id)))
            if self.command == "POST" and parts[3:] == ["cancel"]:
                return self._reply(manager.cancel(job_id))
            if self.command == "POST" and parts[3:] == ["resume"]:
                return self._reply(manager.resume(job_id), 202)
            if self.command == "GET" and parts[3:] == ["artifacts"]:
                current = manager.get(job_id)
                if current.get("reason_code") in _RESTRICTED_RESULT_CODES:
                    raise PermissionError("Location artifacts are unavailable for this result.")
                directory = manager.directory(job_id)
                artifacts = []
                for path in sorted(directory.rglob("*")):
                    relative = path.relative_to(directory)
                    if (path.is_file() and not path.is_symlink() and path.name not in _EXCLUDED_ARTIFACTS
                            and not path.name.endswith(".tmp")
                            and (current.get("status") in TERMINAL
                                 or relative.parts[0] not in _SENSITIVE_LOCATION_OUTPUTS)):
                        info = path.stat()
                        artifacts.append({"path": relative.as_posix(), "bytes": info.st_size,
                                          "mtime_ns": info.st_mtime_ns})
                return self._reply({"artifacts": artifacts})
            if self.command == "GET" and len(parts) > 4 and parts[3] == "artifacts":
                current = manager.get(job_id)
                if current.get("reason_code") in _RESTRICTED_RESULT_CODES:
                    raise PermissionError("Location artifacts are unavailable for this result.")
                directory = manager.directory(job_id)
                relative = Path(*parts[4:])
                path = (directory / relative).resolve()
                if (path == directory or directory not in path.parents or not path.is_file()
                        or any(part in _EXCLUDED_ARTIFACTS for part in relative.parts)
                        or relative.name.endswith(".tmp")):
                    raise KeyError("Unknown artifact")
                resolved_relative = path.relative_to(directory)
                if (current.get("status") not in TERMINAL
                        and resolved_relative.parts[0] in _SENSITIVE_LOCATION_OUTPUTS):
                    raise PermissionError("Location artifacts are unavailable while analysis is running.")
                return self._file(path, download=path.suffix.lower() not in _INLINE_SUFFIXES)
        if self.command == "GET":
            asset = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css",
                     "/leaflet.js": "leaflet.js", "/leaflet.css": "leaflet.css",
                     "/leaflet-license.txt": "leaflet-license.txt"}.get(urlsplit(self.path).path)
            if asset:
                return self._file(files("dopplergeist.web").joinpath(asset))
        raise KeyError("Unknown endpoint")

    def _byte_range(self, size):
        """Return the one byte range that was requested, or None for the whole file.

        Media players need ranges to seek. Other forms of the header may be ignored.
        """
        match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", self.headers.get("Range", "").strip())
        if not match or "If-Range" in self.headers or not any(match.groups()):
            return None
        first, last = match.groups()
        if not first:
            return max(0, size - int(last)), size
        if last and int(last) < int(first):
            return None
        return int(first), min(size, int(last) + 1) if last else size

    def _file(self, path, download=False):
        if os.name == "nt" and download and path.suffix.lower() == ".json":
            # Let the worker replace live JSON even if the HTTP client stalls.
            # Saved jobs may be read-only. Spill to the system temp directory.
            with tempfile.SpooledTemporaryFile(max_size=1024 * 1024, suffix=".tmp") as snapshot:
                with read_snapshot(lambda: path.open("rb")) as source:
                    shutil.copyfileobj(source, snapshot)
                snapshot.seek(0)
                return self._send_file(snapshot, path, download)
        # A running job replaces its files, so measure the file that is sent.
        with path.open("rb") as source:
            self._send_file(source, path, download)

    def _send_file(self, source, path, download):
        size = source.seek(0, os.SEEK_END)
        requested = self._byte_range(size)
        start, end = requested or (0, size)
        if requested and start >= end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            return self.end_headers()
        self.send_response(206 if requested else 200)
        if requested:
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{size}")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", _CONTENT_TYPES.get(path.suffix.lower())
                         or mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(end - start))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name.replace(chr(34), "")}"')
        self.end_headers()
        source.seek(start)
        while block := source.read(min(1024*1024, end - start)):
            self.wfile.write(block)
            start += len(block)

    def _handle(self):
        try:
            self._route()
        except PermissionError as exc:
            self._reply({"error": str(exc)}, 403)
        except KeyError as exc:
            # str() of a KeyError adds quotation marks around the message.
            self._reply({"error": str(exc.args[0] if exc.args else "Not found")}, 404)
        except OverflowError as exc:
            self._reply({"error": str(exc)}, 429)
        except (ValueError, TimeoutError) as exc:
            self._reply({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self._reply({"error": str(exc)}, 500)
        except Exception as exc:
            traceback.print_exc()
            self._reply({"error": f"The service could not handle this request ({type(exc).__name__}). "
                                  "Its log has the details."}, 500)

    do_GET = _handle
    do_POST = _handle
    do_DELETE = _handle


def serve(root, config=None, *, host="127.0.0.1", port=8765, max_runtime_s=MAX_RUNTIME_S, max_upload_bytes=100*1024*1024):
    hosted_settings()
    manager = JobManager(root, config, max_runtime_s=max_runtime_s, max_upload_bytes=max_upload_bytes)
    try:
        with JobServer((host, port), manager) as server:
            print(f"DOPPLERGEIST: http://127.0.0.1:{server.server_port} (bind: {host}; jobs: {manager.root})", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        manager.close()
