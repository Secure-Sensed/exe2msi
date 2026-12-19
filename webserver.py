#!/usr/bin/env python3
"""Web front end for exe2msi.

Stdlib-only HTTP server:
  GET  /                         web UI
  GET  /static/<file>            UI assets
  POST /api/jobs?filename=...    raw request body is the .exe; returns 202 + job
  GET  /api/jobs/<id>            job status JSON
  GET  /api/jobs/<id>/download   resulting .msi
  GET  /api/health               liveness

Environment:
  EXE2MSI_PORT             listen port (default 8093)
  EXE2MSI_HOST             bind address (default 127.0.0.1)
  EXE2MSI_DATA             job/work directory (default ./data/jobs)
  EXE2MSI_MAX_UPLOAD_MB    upload size limit in MiB (default 500)
  EXE2MSI_JOB_TTL_MIN      minutes to keep finished jobs (default 60)
"""

import json
import os
import re
import shutil
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import exe2msi  # noqa: E402

PORT = int(os.environ.get("EXE2MSI_PORT", "8093"))
HOST = os.environ.get("EXE2MSI_HOST", "127.0.0.1")
DATA_DIR = Path(os.environ.get("EXE2MSI_DATA", str(HERE / "data" / "jobs")))
MAX_UPLOAD = int(os.environ.get("EXE2MSI_MAX_UPLOAD_MB", "500")) * 1024 * 1024
JOB_TTL_SECONDS = int(os.environ.get("EXE2MSI_JOB_TTL_MIN", "60")) * 60
STATIC_DIR = HERE / "static"
JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")
FINAL_STATUSES = ("done", "error")

JOBS = {}
JOBS_LOCK = threading.Lock()


def _job_dir(job_id: str) -> Path:
    return DATA_DIR / job_id


def _cleanup_loop():
    while True:
        time.sleep(60)
        cutoff = time.time() - JOB_TTL_SECONDS
        with JOBS_LOCK:
            expired = [
                (job_id, job)
                for job_id, job in JOBS.items()
                if job["status"] in FINAL_STATUSES and job.get("finished_at", job["created_at"]) < cutoff
            ]
            for job_id, _job in expired:
                JOBS.pop(job_id, None)
        for job_id, _job in expired:
            shutil.rmtree(_job_dir(job_id), ignore_errors=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "exe2msi-web/1.0"
    protocol_version = "HTTP/1.1"

    # ---------- helpers ----------

    def _send(self, status, body=b"", content_type="application/octet-stream", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        if headers:
            for key, value in headers.items():
                self.send_header(key, value)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, payload):
        self._send(
            status,
            json.dumps(payload).encode("utf-8"),
            "application/json; charset=utf-8",
            {"Cache-Control": "no-store"},
        )

    def _error(self, status, message):
        self._json(status, {"error": message})

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    # ---------- GET ----------

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._json(200, {"ok": True, "wixl": bool(shutil.which("wixl"))})
            return

        if path.startswith("/api/jobs/"):
            rest = path[len("/api/jobs/"):]
            parts = [p for p in rest.split("/") if p]
            if not parts or not JOB_ID_RE.match(parts[0]):
                self._error(404, "not found")
                return
            job_id = parts[0]
            with JOBS_LOCK:
                job = dict(JOBS.get(job_id) or {})
            if not job:
                self._error(404, "job not found or expired")
                return
            if len(parts) == 2 and parts[1] == "download":
                self._send_download(job_id, job)
                return
            if len(parts) == 1:
                public = {k: job.get(k) for k in (
                    "id", "status", "phase", "error", "filename",
                    "detected", "detected_label", "silent_args",
                    "output_name", "download_name", "size_bytes", "created_at",
                )}
                self._json(200, public)
                return
            self._error(404, "not found")
            return

        if path == "/":
            self._serve_static("index.html")
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return
        self._error(404, "not found")

    def do_HEAD(self):
        self.do_GET()

    def _serve_static(self, name):
        if "/" in name or "\\" in name or name in ("", ".", ".."):
            self._error(404, "not found")
            return
        target = (STATIC_DIR / name).resolve()
        if target.parent != STATIC_DIR.resolve() or not target.is_file():
            self._error(404, "not found")
            return
        ext = target.suffix.lower()
        content_type = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
        }.get(ext, "application/octet-stream")
        headers = {
            "Cache-Control": "no-cache",
            "Content-Security-Policy": (
                "default-src 'self'; img-src 'self' data:; "
                "style-src 'self'; script-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            ),
            "X-Frame-Options": "DENY",
        }
        self._send(200, target.read_bytes(), content_type, headers)

    def _send_download(self, job_id, job):
        if job.get("status") != "done":
            self._error(409, "job is not finished")
            return
        output = _job_dir(job_id) / job.get("output_name", "out.msi")
        if not output.is_file():
            self._error(404, "result file is gone")
            return
        size = output.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{job.get("download_name", "installer.msi")}"')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            with output.open("rb") as fh:
                shutil.copyfileobj(fh, self.wfile, 1024 * 1024)

    # ---------- POST ----------

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path != "/api/jobs":
            self._error(404, "not found")
            return

        params = parse_qs(parsed.query)
        filename = (params.get("filename") or [""])[0]
        filename = Path(filename.replace("\\", "/")).name

        if not filename or not filename.lower().endswith(".exe"):
            self._error(400, "upload an .exe file")
            return

        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._error(411, "Content-Length required")
            return
        if length <= 0:
            self._error(400, "empty upload")
            return
        if length > MAX_UPLOAD:
            self._error(
                413,
                f"file is too large (limit {MAX_UPLOAD // (1024 * 1024)} MiB)",
            )
            return

        options = {
            "name": (params.get("name") or [""])[0].strip() or None,
            "manufacturer": (params.get("manufacturer") or [""])[0].strip() or "Unknown",
            "version": (params.get("version") or [""])[0].strip() or "1.0.0.0",
            "installer_type": (params.get("type") or ["auto"])[0] or "auto",
        }
        silent_args = (params.get("silent_args") or [""])[0]
        if silent_args != "":
            options["silent_args"] = silent_args
        else:
            options["silent_args"] = None

        if options["installer_type"] not in ("auto", *exe2msi.TYPE_BY_KEY):
            self._error(400, "unknown installer type")
            return
        try:
            exe2msi.normalize_version(options["version"])
        except exe2msi.BuildError as exc:
            self._error(400, str(exc))
            return

        job_id = uuid.uuid4().hex
        job_dir = _job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=False)
        upload_path = job_dir / exe2msi.sanitize_filename(filename)
        output_path = job_dir / "result.msi"

        try:
            remaining = length
            with upload_path.open("wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
            if remaining != 0:
                raise IOError("upload was interrupted")
        except Exception as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            self._error(400, f"upload failed: {exc}")
            return

        download_name = exe2msi.sanitize_filename(Path(filename).stem) + ".msi"
        job = {
            "id": job_id,
            "status": "queued",
            "phase": "Queued",
            "filename": filename,
            "download_name": download_name,
            "created_at": time.time(),
        }
        with JOBS_LOCK:
            JOBS[job_id] = job

        job["status"] = "building"
        job["phase"] = "Building MSI"
        thread = threading.Thread(
            target=self._build_and_finish,
            args=(job_id, options, upload_path, output_path),
            daemon=True,
        )
        thread.start()
        self._json(HTTPStatus.ACCEPTED, {"id": job_id, "status": "queued"})

    def _build_and_finish(self, job_id, options, upload_path, output_path):
        try:
            result = exe2msi.build_msi(upload_path, output_path, **options)
        except exe2msi.BuildError as exc:
            self._finish(job_id, status="error", phase="Failed", error=str(exc))
            return
        except Exception as exc:  # unexpected: report instead of killing the thread quietly
            self._finish(job_id, status="error", phase="Failed", error=f"internal error: {exc}")
            return
        self._finish(
            job_id,
            status="done",
            phase="Done",
            detected=result["type"],
            detected_label=result["label"],
            silent_args=result["silent_args"],
            output_name=output_path.name,
            size_bytes=output_path.stat().st_size,
        )

    def _finish(self, job_id, **fields):
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job is not None:
                job.update(finished_at=time.time(), **fields)


def main():
    if not shutil.which("wixl"):
        print("warning: wixl not found; builds will fail until msitools/wixl is installed", file=sys.stderr)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # Clear leftover job folders from earlier runs (jobs are kept in memory only).
    for child in DATA_DIR.iterdir():
        if child.is_dir() and JOB_ID_RE.match(child.name):
            shutil.rmtree(child, ignore_errors=True)
    threading.Thread(target=_cleanup_loop, daemon=True).start()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    httpd.daemon_threads = True
    print(f"exe2msi web listening on http://{HOST}:{PORT}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
