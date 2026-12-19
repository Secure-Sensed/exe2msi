#!/usr/bin/env python3
"""End-to-end HTTP test for the exe2msi web app.

Starts webserver.py on a free local port with a temporary data directory,
then exercises sign-in, upload, build, download, delete, and sign-out.

Run: python3 -m unittest -v test_web_e2e
"""

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
HAVE_WIXL = shutil.which("wixl") is not None
HAVE_MSIINFO = shutil.which("msiinfo") is not None
HAVE_OSSlsigncode = shutil.which("osslsigncode") is not None
HAVE_OPENSSL = shutil.which("openssl") is not None
HAVE_SIGNING = HAVE_WIXL and HAVE_OSSlsigncode and HAVE_OPENSSL
AUTH_USER = "ci-user"
AUTH_PASSWORD = "correct horse battery staple"


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _make_exe():
    return b"MZ\x90\x00" + b"Inno Setup Setup Data (6.2.0)" + b"\x00" * 4096


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = dict(headers or {})
        if self.cookie:
            hdrs["Cookie"] = self.cookie
        if body is not None and "Content-Type" not in hdrs:
            hdrs["Content-Type"] = "application/octet-stream"
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            status = resp.status
            out_headers = {k.lower(): v for k, v in resp.getheaders()}
        finally:
            conn.close()
        set_cookie = out_headers.get("set-cookie")
        if set_cookie:
            pair = set_cookie.split(";", 1)[0]
            if pair.startswith("exe2msi_session="):
                token = pair.split("=", 1)[1]
                self.cookie = pair if token else ""
        return status, out_headers, data

    def login(self, username=AUTH_USER, password=AUTH_PASSWORD):
        return self.request(
            "POST",
            "/api/login",
            json.dumps({"username": username, "password": password}).encode(),
            {"Content-Type": "application/json"},
        )


class WebAppE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="exe2msi-web-test-"))
        cls.port = _free_port()
        hashed = subprocess.run(
            [sys.executable, str(ROOT / "webserver.py"), "--hash-password"],
            input=AUTH_PASSWORD + "\n",
            text=True,
            capture_output=True,
            check=True,
        ).stdout.strip()
        env = os.environ.copy()
        env.update(
            {
                "EXE2MSI_HOST": "127.0.0.1",
                "EXE2MSI_PORT": str(cls.port),
                "EXE2MSI_DATA": str(cls.tmp / "jobs"),
                "EXE2MSI_MAX_UPLOAD_MB": "64",
                "EXE2MSI_JOB_TTL_MIN": "5",
                "EXE2MSI_AUTH_USER": AUTH_USER,
                "EXE2MSI_AUTH_PASSWORD_HASH": hashed,
            }
        )
        if HAVE_SIGNING:
            cert = cls.tmp / "signer.pem"
            key = cls.tmp / "signer.key"
            pfx = cls.tmp / "signer.pfx"
            subprocess.run(
                [
                    "openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-keyout", str(key), "-out", str(cert), "-days", "30", "-nodes",
                    "-subj", "/CN=CI Test Publisher",
                    "-addext", "extendedKeyUsage=codeSigning",
                ],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                [
                    "openssl", "pkcs12", "-export", "-out", str(pfx),
                    "-inkey", str(key), "-in", str(cert), "-passout", "pass:testpass",
                ],
                check=True, capture_output=True, text=True,
            )
            env.update(
                {
                    "EXE2MSI_SIGN_PFX": str(pfx),
                    "EXE2MSI_SIGN_PASSWORD": "testpass",
                    "EXE2MSI_TIMESTAMP_URL": "http://timestamp.digicert.com",
                }
            )
        cls.log_path = cls.tmp / "server.log"
        cls.log_fh = cls.log_path.open("wb")
        cls.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "webserver.py")],
            cwd=str(ROOT),
            env=env,
            stdout=cls.log_fh,
            stderr=subprocess.STDOUT,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                cls.log_fh.close()
                raise RuntimeError(
                    "server exited early:\n" + cls.log_path.read_text(errors="replace")
                )
            try:
                with socket.create_connection(("127.0.0.1", cls.port), timeout=0.3):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            cls.tearDownClass()
            raise RuntimeError(
                "server did not start:\n" + cls.log_path.read_text(errors="replace")
            )

    @classmethod
    def tearDownClass(cls):
        proc = getattr(cls, "proc", None)
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        log_fh = getattr(cls, "log_fh", None)
        if log_fh is not None and not log_fh.closed:
            log_fh.close()
        if getattr(cls, "tmp", None) is not None:
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_public_endpoints_and_auth_guards(self):
        client = Client(self.port)
        status, _, body = client.request("GET", "/api/health")
        self.assertEqual(status, 200)
        health = json.loads(body)
        self.assertTrue(health["ok"])
        self.assertEqual(health["signing"], HAVE_SIGNING)
        self.assertIn("inno", [item["key"] for item in health["frameworks"]])

        status, headers, _ = client.request("GET", "/")
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("location"), "/login")

        status, _, _ = client.request("GET", "/login")
        self.assertEqual(status, 200)

        status, _, body = client.request("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"authenticated": False, "username": None})

        status, _, _ = client.request("GET", "/api/jobs")
        self.assertEqual(status, 401)

    def test_login_rejects_bad_credentials_and_sets_secure_cookie(self):
        client = Client(self.port)
        status, _, _ = client.login(password="not-the-password")
        self.assertEqual(status, 401)
        self.assertEqual(client.cookie, "")

        status, headers, _ = client.login()
        self.assertEqual(status, 200)
        self.assertIn("exe2msi_session=", headers.get("set-cookie", ""))
        self.assertIn("HttpOnly", headers.get("set-cookie", ""))
        status, _, body = client.request("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["username"], AUTH_USER)

    def test_logout_revokes_session(self):
        client = Client(self.port)
        self.assertEqual(client.login()[0], 200)
        status, _, _ = client.request("POST", "/api/logout")
        self.assertEqual(status, 200)
        status, _, _ = client.request("GET", "/api/jobs")
        self.assertEqual(status, 401)

    @unittest.skipUnless(HAVE_WIXL, "wixl not installed")
    def test_upload_build_download_and_delete(self):
        client = Client(self.port)
        self.assertEqual(client.login()[0], 200)

        exe = _make_exe()
        status, _, body = client.request(
            "POST",
            "/api/jobs?filename=ci-setup.exe&name=CI%20Package&version=2.4.1&type=auto",
            exe,
        )
        self.assertEqual(status, 202, body)
        job_id = json.loads(body)["id"]

        job = {}
        deadline = time.time() + 60
        while time.time() < deadline:
            status, _, body = client.request("GET", f"/api/jobs/{job_id}")
            self.assertEqual(status, 200)
            job = json.loads(body)
            if job["status"] in ("done", "error"):
                break
            time.sleep(0.25)
        self.assertEqual(job.get("status"), "done", job)
        self.assertEqual(job.get("detected"), "inno")
        self.assertTrue(job.get("silent_args", "").startswith("/VERYSILENT"))
        if HAVE_SIGNING:
            self.assertTrue(job.get("signed"), job)
            self.assertEqual(job.get("signer"), "CI Test Publisher")
            self.assertFalse(job.get("signature_trusted"))
        else:
            self.assertFalse(job.get("signed"), job)

        status, _, msi = client.request("GET", f"/api/jobs/{job_id}/download")
        self.assertEqual(status, 200)
        self.assertTrue(msi.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"), "not an MSI")
        self.assertGreater(len(msi), 1024)

        if HAVE_SIGNING:
            signed_path = self.tmp / "downloaded-signed.msi"
            signed_path.write_bytes(msi)
            verify = subprocess.run(
                ["osslsigncode", "verify", "-in", str(signed_path)],
                capture_output=True, text=True,
            )
            self.assertIn("CI Test Publisher", verify.stdout + verify.stderr)

        if HAVE_MSIINFO:
            msi_path = self.tmp / "downloaded.msi"
            msi_path.write_bytes(msi)

            def export(table):
                return subprocess.run(
                    ["msiinfo", "export", str(msi_path), table],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout

            custom_actions = export("CustomAction")
            self.assertIn("RunWrappedInstaller", custom_actions)
            self.assertIn("/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-", custom_actions)
            properties = export("Property")
            self.assertIn("ALLUSERS\t1", properties)
            self.assertIn("REBOOT\tReallySuppress", properties)
            self.assertIn("ProductVersion\t2.4.1.0", properties)
            sequence = export("InstallExecuteSequence")
            self.assertIn("RunWrappedInstaller\tNOT Installed\t4001", sequence)

        status, _, body = client.request("GET", "/api/jobs")
        self.assertEqual(status, 200)
        self.assertIn(job_id, [item["id"] for item in json.loads(body)["jobs"]])

        status, _, _ = client.request("DELETE", f"/api/jobs/{job_id}")
        self.assertEqual(status, 200)
        status, _, _ = client.request("GET", f"/api/jobs/{job_id}/download")
        self.assertEqual(status, 404)

    def test_upload_validation(self):
        client = Client(self.port)
        self.assertEqual(client.login()[0], 200)
        status, _, _ = client.request(
            "POST", "/api/jobs?filename=not-an-exe.txt", b"MZ\x90\x00" + b"\x00" * 100
        )
        self.assertEqual(status, 400)
        status, _, _ = client.request(
            "POST", "/api/jobs?filename=setup.exe&type=bogus", _make_exe()
        )
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
