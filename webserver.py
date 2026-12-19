#!/usr/bin/env python3
"""Web front end and API for exe2msi.

Endpoints:
  GET  /                         dashboard (login required)
  GET  /login                    animated sign-in page
  GET  /static/<file>            UI assets
  GET  /api/health               liveness (public)
  GET  /api/session              current sign-in state
  POST /api/login                sign in with JSON credentials
  POST /api/logout               sign out
  GET  /api/jobs                 recent build jobs (login required)
  POST /api/jobs?filename=...    raw request body is the .exe; returns 202 + job
  GET  /api/jobs/<id>            job status JSON
  GET  /api/jobs/<id>/download   resulting .msi
  DELETE /api/jobs/<id>          remove a finished job

Environment:
  EXE2MSI_PORT                 listen port (default 8093)
  EXE2MSI_HOST                 bind address (default 127.0.0.1)
  EXE2MSI_DATA                 job/work directory (default ./data/jobs)
  EXE2MSI_MAX_UPLOAD_MB        upload size limit in MiB (default 500)
  EXE2MSI_JOB_TTL_MIN          minutes to keep finished jobs (default 60)
  EXE2MSI_MAX_CONCURRENT_BUILDS concurrent wixl builds (default 2)
  EXE2MSI_AUTH_USER            dashboard username (default exe2msi)
  EXE2MSI_AUTH_PASSWORD_HASH   PBKDF2 hash from: webserver.py --hash-password
  EXE2MSI_SESSION_TTL_MIN      sign-in lifetime in minutes (default 720)
  EXE2MSI_SIGN_PFX             PKCS#12 bundle used to Authenticode-sign output MSIs
  EXE2MSI_SIGN_CERT / _KEY     PEM certificate + key alternative to _SIGN_PFX
  EXE2MSI_SIGN_PASSWORD        password for the signing certificate bundle/key
  EXE2MSI_TIMESTAMP_URL        RFC 3161 timestamp URL (default: DigiCert)
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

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

AUTH_USER = os.environ.get("EXE2MSI_AUTH_USER", "exe2msi").strip() or "exe2msi"
AUTH_HASH = os.environ.get("EXE2MSI_AUTH_PASSWORD_HASH", "").strip()
SESSION_TTL_SECONDS = int(os.environ.get("EXE2MSI_SESSION_TTL_MIN", "720")) * 60
COOKIE_NAME = "exe2msi_session"
MAX_CONCURRENT_BUILDS = max(1, int(os.environ.get("EXE2MSI_MAX_CONCURRENT_BUILDS", "2")))
BUILD_SLOTS = threading.Semaphore(MAX_CONCURRENT_BUILDS)

SIGN_PFX = os.environ.get("EXE2MSI_SIGN_PFX", "").strip()
SIGN_CERT = os.environ.get("EXE2MSI_SIGN_CERT", "").strip()
SIGN_KEY = os.environ.get("EXE2MSI_SIGN_KEY", "").strip()
SIGN_PASSWORD = os.environ.get("EXE2MSI_SIGN_PASSWORD", "")
SIGN_TIMESTAMP_URL = (
    os.environ.get("EXE2MSI_TIMESTAMP_URL", "").strip() or exe2msi.DEFAULT_TIMESTAMP_URL
)
SIGNING_ENABLED = bool(SIGN_PFX or (SIGN_CERT and SIGN_KEY))

PBKDF2_ITERATIONS = 310_000
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_FAILURES = 8

JOBS = {}
JOBS_LOCK = threading.Lock()
SESSIONS = {}
SESSIONS_LOCK = threading.Lock()
LOGIN_FAILURES = {}
LOGIN_LOCK = threading.Lock()


# ---------- auth helpers ----------

def hash_password(password: str, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iterations, salt_hex, digest_hex = encoded.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


def _prune_sessions():
    now = time.time()
    with SESSIONS_LOCK:
        for token, (_user, expires) in list(SESSIONS.items()):
            if expires <= now:
                SESSIONS.pop(token, None)


def create_session(username: str) -> str:
    token = secrets.token_urlsafe(32)
    expires = time.time() + SESSION_TTL_SECONDS
    _prune_sessions()
    with SESSIONS_LOCK:
        SESSIONS[token] = (username, expires)
    return token


def session_user(token: str):
    if not token:
        return None
    with SESSIONS_LOCK:
        record = SESSIONS.get(token)
        if not record:
            return None
        username, expires = record
        if expires <= time.time():
            SESSIONS.pop(token, None)
            return None
        return username


def revoke_session(token: str):
    if token:
        with SESSIONS_LOCK:
            SESSIONS.pop(token, None)


def login_blocked(ip: str) -> int:
    now = time.time()
    with LOGIN_LOCK:
        recent = [t for t in LOGIN_FAILURES.get(ip, []) if now - t < LOGIN_WINDOW_SECONDS]
        if recent:
            LOGIN_FAILURES[ip] = recent
        else:
            LOGIN_FAILURES.pop(ip, None)
        if len(recent) >= LOGIN_MAX_FAILURES:
            return max(1, int(LOGIN_WINDOW_SECONDS - (now - recent[0])))
        return 0


def record_login_failure(ip: str):
    with LOGIN_LOCK:
        recent = [t for t in LOGIN_FAILURES.get(ip, []) if time.time() - t < LOGIN_WINDOW_SECONDS]
        recent.append(time.time())
        LOGIN_FAILURES[ip] = recent


def clear_login_failures(ip: str):
    with LOGIN_LOCK:
        LOGIN_FAILURES.pop(ip, None)


# ---------- job helpers ----------

def _job_dir(job_id: str) -> Path:
    return DATA_DIR / job_id


def _public_job(job: dict) -> dict:
    return {k: job.get(k) for k in (
        "id", "status", "phase", "error", "filename",
        "detected", "detected_label", "silent_args",
        "signed", "signer", "signature_trusted",
        "output_name", "download_name", "size_bytes", "created_at",
    )}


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
        _prune_sessions()


class Handler(BaseHTTPRequestHandler):
    server_version = "exe2msi-web/2.0"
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

    def _json(self, status, payload, headers=None):
        merged = {"Cache-Control": "no-store"}
        if headers:
            merged.update(headers)
        self._send(
            status,
            json.dumps(payload).encode("utf-8"),
            "application/json; charset=utf-8",
            merged,
        )

    def _error(self, status, message, headers=None):
        self._json(status, {"error": message}, headers=headers)

    def _redirect(self, location, headers=None):
        merged = {"Location": location, "Cache-Control": "no-store"}
        if headers:
            merged.update(headers)
        self._send(HTTPStatus.FOUND, b"", "text/plain; charset=utf-8", merged)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - [%s] %s\n" % (self.address_string(), self.log_date_time_string(), fmt % args))

    def _session_token(self):
        raw = self.headers.get("Cookie", "")
        if not raw:
            return ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return ""
        morsel = cookie.get(COOKIE_NAME)
        return morsel.value if morsel else ""

    def _current_user(self):
        return session_user(self._session_token())

    def _require_api_user(self):
        user = self._current_user()
        if not user:
            self._error(HTTPStatus.UNAUTHORIZED, "authentication required")
        return user

    def _is_https(self):
        proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        if proto == "https":
            return True
        forwarded = self.headers.get("Forwarded", "").lower()
        return "proto=https" in forwarded

    def _session_cookie(self, token, max_age):
        parts = [
            f"{COOKIE_NAME}={token}",
            "Path=/",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={max_age}",
        ]
        if self._is_https():
            parts.append("Secure")
        return "; ".join(parts)

    def _read_json_body(self, limit=65536):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > limit:
            return None
        try:
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    # ---------- GET ----------

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            self._json(200, {
                "ok": True,
                "wixl": bool(shutil.which("wixl")),
                "signing": SIGNING_ENABLED,
                "version": self.server_version,
                "frameworks": [
                    {"key": key, "label": label, "silent_args": args}
                    for key, (label, args) in exe2msi.TYPE_BY_KEY.items()
                ],
            })
            return

        if path == "/api/session":
            user = self._current_user()
            self._json(200, {"authenticated": bool(user), "username": user})
            return

        if path == "/login":
            if self._current_user():
                self._redirect("/")
                return
            self._serve_static("login.html")
            return

        if path == "/api/jobs":
            if not self._require_api_user():
                return
            with JOBS_LOCK:
                jobs = sorted(JOBS.values(), key=lambda j: j.get("created_at", 0), reverse=True)[:25]
                payload = [_public_job(j) for j in jobs]
            self._json(200, {"jobs": payload})
            return

        if path.startswith("/api/jobs/"):
            user = self._require_api_user()
            if not user:
                return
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
                self._json(200, _public_job(job))
                return
            self._error(404, "not found")
            return

        if path == "/":
            if not self._current_user():
                self._redirect("/login")
                return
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
                "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            ),
            "X-Frame-Options": "DENY",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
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
        path = parsed.path

        if path == "/api/login":
            self._handle_login()
            return
        if path == "/api/logout":
            revoke_session(self._session_token())
            self._json(200, {"ok": True}, headers={"Set-Cookie": self._session_cookie("", 0)})
            return

        if path == "/api/jobs":
            if not self._require_api_user():
                return
            self._handle_job_upload(parsed)
            return

        self._error(404, "not found")

    def _handle_login(self):
        if not AUTH_HASH:
            self._error(503, "authentication is not configured on the server")
            return
        ip = self.client_address[0]
        wait = login_blocked(ip)
        if wait:
            self._error(
                429,
                "too many sign-in attempts. Please wait a few minutes and try again.",
                headers={"Retry-After": str(wait)},
            )
            return
        payload = self._read_json_body()
        if not isinstance(payload, dict):
            self._error(400, "invalid request")
            return
        username = str(payload.get("username", "")).strip()
        password = str(payload.get("password", ""))
        user_ok = hmac.compare_digest(username, AUTH_USER)
        pass_ok = verify_password(password, AUTH_HASH)
        if not (user_ok and pass_ok):
            record_login_failure(ip)
            self._error(401, "invalid username or password")
            return
        clear_login_failures(ip)
        token = create_session(AUTH_USER)
        self._json(
            200,
            {"ok": True, "username": AUTH_USER},
            headers={"Set-Cookie": self._session_cookie(token, SESSION_TTL_SECONDS)},
        )

    def _handle_job_upload(self, parsed):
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

        thread = threading.Thread(
            target=self._build_and_finish,
            args=(job_id, options, upload_path, output_path),
            daemon=True,
        )
        thread.start()
        self._json(HTTPStatus.ACCEPTED, {"id": job_id, "status": "queued"})

    def _build_and_finish(self, job_id, options, upload_path, output_path):
        acquired = False
        try:
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                if job is not None:
                    job["phase"] = "Waiting for build slot"
            BUILD_SLOTS.acquire()
            acquired = True
            with JOBS_LOCK:
                job = JOBS.get(job_id)
                if job is not None:
                    job["status"] = "building"
                    job["phase"] = "Building MSI"
            result = exe2msi.build_msi(upload_path, output_path, **options)
            signature = None
            if SIGNING_ENABLED:
                with JOBS_LOCK:
                    job = JOBS.get(job_id)
                    if job is not None:
                        job["phase"] = "Signing MSI"
                signature = exe2msi.sign_msi(
                    output_path,
                    pfx=SIGN_PFX or None,
                    pfx_password=SIGN_PASSWORD or None,
                    cert=SIGN_CERT or None,
                    key=SIGN_KEY or None,
                    key_password=SIGN_PASSWORD or None,
                    timestamp_url=SIGN_TIMESTAMP_URL,
                )
        except exe2msi.BuildError as exc:
            self._finish(job_id, status="error", phase="Failed", error=str(exc))
            return
        except Exception as exc:  # unexpected: report instead of killing the thread quietly
            self._finish(job_id, status="error", phase="Failed", error=f"internal error: {exc}")
            return
        finally:
            if acquired:
                BUILD_SLOTS.release()
        self._finish(
            job_id,
            status="done",
            phase="Done",
            detected=result["type"],
            detected_label=result["label"],
            silent_args=result["silent_args"],
            signed=bool(signature),
            signer=signature["signer"] if signature else None,
            signature_trusted=signature["trusted"] if signature else None,
            output_name=output_path.name,
            size_bytes=output_path.stat().st_size,
        )

    # ---------- DELETE ----------

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not path.startswith("/api/jobs/"):
            self._error(404, "not found")
            return
        if not self._require_api_user():
            return
        rest = path[len("/api/jobs/"):]
        parts = [p for p in rest.split("/") if p]
        if len(parts) != 1 or not JOB_ID_RE.match(parts[0]):
            self._error(404, "not found")
            return
        job_id = parts[0]
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if not job:
                self._error(404, "job not found or expired")
                return
            if job.get("status") not in FINAL_STATUSES:
                self._error(409, "job is still running")
                return
            JOBS.pop(job_id, None)
        shutil.rmtree(_job_dir(job_id), ignore_errors=True)
        self._json(200, {"ok": True})

    def _finish(self, job_id, **fields):
        with JOBS_LOCK:
            job = JOBS.get(job_id)
            if job is not None:
                job.update(finished_at=time.time(), **fields)


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--hash-password":
        if not sys.stdin.isatty():
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            import getpass
            password = getpass.getpass("Password: ")
        if not password:
            print("error: password is empty", file=sys.stderr)
            return 1
        print(hash_password(password))
        return 0

    if not shutil.which("wixl"):
        print("warning: wixl not found; builds will fail until msitools/wixl is installed", file=sys.stderr)
    if not AUTH_HASH:
        print("warning: EXE2MSI_AUTH_PASSWORD_HASH is not set; sign-in is disabled", file=sys.stderr)
    if SIGNING_ENABLED and not shutil.which("osslsigncode"):
        print("warning: MSI signing is configured but osslsigncode is not installed", file=sys.stderr)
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
