"""Local upload/job API, sharing the automatic CLI's persistent job manager."""
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from .event_reviews import apply_review, read_reviews
from .geography import public_profiles
from .jobs import JobManager, TERMINAL

_EXCLUDED_ARTIFACTS = {"operator.json", "cancel", ".control.lock"}
_SENSITIVE_LOCATION_OUTPUTS = {"search", "refined-candidates.json", "decision.json", "spectral-comparison.json"}
_RESTRICTED_RESULT_CODES = {"restricted_location", "region_policy_unavailable"}
_INLINE_SUFFIXES = {".png", ".svg", ".wav", ".mp3", ".flac", ".m4a", ".ogg"}
_JSON_BODY_LIMIT = 64 * 1024


class JobServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, manager):
        if address[0] not in {"127.0.0.1", "localhost", "0.0.0.0"}:
            raise ValueError("Bind host must be 127.0.0.1, localhost or 0.0.0.0")
        self.manager = manager
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _reply(self, value, code=200):
        body = json.dumps(value, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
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
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if self.headers.get("Host") not in allowed:
            raise PermissionError("Invalid local Host header")
        origin = self.headers.get("Origin")
        if origin and origin not in {"http://" + host for host in allowed}:
            raise PermissionError("Requests must originate from this local interface")

    def _json_body(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Send review data as application/json")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ValueError("Invalid Content-Length") from None
        if length <= 0 or length > _JSON_BODY_LIMIT:
            raise ValueError(f"Review body must contain 1..{_JSON_BODY_LIMIT} bytes")
        try:
            value = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid review JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError("Review body must be a JSON object")
        return value

    def _route(self):
        self._check_origin()
        parts = [unquote(p) for p in urlsplit(self.path).path.strip("/").split("/")]
        manager = self.server.manager
        if self.command == "GET" and parts == ["api", "capabilities"]:
            return self._reply({"schema_version": 1, "coverage": "conus", "max_upload_bytes": manager.max_upload_bytes,
                                "default_country": "US", "countries": public_profiles(),
                                "max_runtime_s": manager.max_runtime_s, "max_pending": manager.max_pending,
                                "provider_configured": bool(manager.config.get("cache_root") or manager.config.get("flight_indexes")),
                                "online_enabled": not bool(manager.config.get("offline", True)),
                                "research": {"enabled": manager.research_root is not None,
                                             "defaults": manager.config.get("research_defaults", {})}})
        if self.command == "POST" and parts == ["api", "jobs"]:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Use a Content-Length upload")
            if self.headers.get_content_type() != "application/octet-stream":
                raise ValueError("Upload raw audio as application/octet-stream")
            metadata = json.loads(self.headers.get("X-Dopplergeist-Request", "{}"))
            if not isinstance(metadata, dict) or "audio_path" in metadata:
                raise ValueError("Upload metadata must be a request object without audio_path")
            size = int(self.headers.get("Content-Length", "0"))
            suffix = Path(self.headers.get("X-Filename", "input.mp3")).suffix
            self.connection.settimeout(30)
            return self._reply(manager.submit(metadata, self.rfile, size, suffix=suffix), 202)
        if self.command == "POST" and parts == ["api", "research", "jobs"]:
            if self.headers.get("Transfer-Encoding"):
                raise ValueError("Use a Content-Length upload")
            if self.headers.get_content_type() != "application/octet-stream":
                raise ValueError("Upload raw audio as application/octet-stream")
            metadata = json.loads(self.headers.get("X-Dopplergeist-Research", "{}"))
            if not isinstance(metadata, dict) or "audio_path" in metadata:
                raise ValueError("Research metadata must be a request object without audio_path")
            size = int(self.headers.get("Content-Length", "0"))
            suffix = Path(self.headers.get("X-Filename", "input.m4a")).suffix
            self.connection.settimeout(30)
            return self._reply(manager.submit_research(metadata, self.rfile, size, suffix=suffix), 202)
        if len(parts) >= 3 and parts[:2] == ["api", "jobs"]:
            job_id = parts[2]
            if self.command == "GET" and len(parts) == 3:
                from .jobs import status_for_display
                directory = manager.directory(job_id)
                return self._reply(status_for_display(directory, manager.get(job_id)))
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
                if current.get("kind") == "research_replay":
                    raise ValueError("Review labels apply to automatic jobs; research replay events are fixed.")
                known = [event["event_id"] for event in current.get("events", [])]
                if not known:
                    raise ValueError("This job has no discovered events to review")
                body = self._json_body()
                if body.keys() - {"label", "event_ids", "note"}:
                    raise ValueError("Review body accepts only label, event_ids and note")
                return self._reply(apply_review(manager.directory(job_id), known,
                                                body.get("label"), body.get("event_ids"),
                                                body.get("note")))
            if self.command == "POST" and parts[3:] == ["reanalyze"]:
                current = manager.get(job_id)
                if current.get("kind") == "research_replay":
                    raise ValueError("Research replay jobs are not re-analyzed with review exclusions.")
                return self._reply(manager.reanalyze(job_id), 202)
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
                entry = generate_event_audio(manager.directory(job_id), parts[4],
                                             overwrite=overwrite)
                return self._reply({"audio": entry})
            if self.command == "GET" and parts[3:] == ["guidance"]:
                from .guidance import explain_job
                return self._reply(explain_job(manager.directory(job_id)))
            if self.command == "POST" and parts[3:] == ["cancel"]:
                return self._reply(manager.cancel(job_id))
            if self.command == "POST" and parts[3:] == ["resume"]:
                current = manager.get(job_id)
                if current.get("kind") == "research_replay":
                    raise ValueError("Research replay jobs do not have an audio checkpoint to resume.")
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

    def _file(self, path, download=False):
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name.replace(chr(34), "")}"')
        self.end_headers()
        with path.open("rb") as source:
            while block := source.read(1024*1024):
                self.wfile.write(block)

    def _handle(self):
        try:
            self._route()
        except PermissionError as exc:
            self._reply({"error": str(exc)}, 403)
        except KeyError as exc:
            self._reply({"error": str(exc)}, 404)
        except OverflowError as exc:
            self._reply({"error": str(exc)}, 429)
        except (ValueError, TimeoutError) as exc:
            self._reply({"error": str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            self._reply({"error": str(exc)}, 500)

    do_GET = _handle
    do_POST = _handle


def serve(root, config=None, *, host="127.0.0.1", port=8765, max_runtime_s=3600, max_upload_bytes=100*1024*1024):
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
