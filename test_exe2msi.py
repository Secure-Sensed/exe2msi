#!/usr/bin/env python3
"""Tests for exe2msi. Run: python3 -m unittest -v test_exe2msi"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exe2msi  # noqa: E402

HAVE_WIXL = shutil.which("wixl") is not None
HAVE_MSIINFO = shutil.which("msiinfo") is not None
HAVE_OSSLSIGNCODE = shutil.which("osslsigncode") is not None
HAVE_OPENSSL = shutil.which("openssl") is not None
HAVE_SIGNING = HAVE_WIXL and HAVE_OSSLSIGNCODE and HAVE_OPENSSL


def make_exe(directory: Path, name: str, extra: bytes = b"") -> Path:
    path = directory / name
    path.write_bytes(b"MZ\x90\x00" + extra)
    return path


def msi_export(msi: Path, table: str) -> str:
    proc = subprocess.run(
        ["msiinfo", "export", str(msi), table], capture_output=True, text=True, check=True
    )
    return proc.stdout


class DetectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="exe2msi-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_detects_supported_frameworks(self):
        cases = {
            "Inno Setup Setup Data": ("inno", "/VERYSILENT"),
            "Nullsoft Install System v3": ("nsis", "/S"),
            "InstallShield setup": ("installshield", '/s /v"/qn'),
            "WixBundle burn": ("burn", "/quiet /norestart"),
            "Advanced Installer": ("advanced-installer", "/exenoui /qn"),
            "InstallAware setup": ("installaware", "/s"),
            "InstallAnywhere launcher": ("installanywhere", "-i silent"),
            "BitRock InstallBuilder": ("bitrock", "--mode unattended"),
            "Wise Installation System": ("wise", "/s"),
            "SquirrelAwareVersion": ("squirrel", "--silent"),
        }
        for marker, (key, args_prefix) in cases.items():
            exe = make_exe(self.tmp, f"{key}.exe", marker.encode())
            detected_key, _label, args = exe2msi.detect_installer(exe)
            self.assertEqual(detected_key, key)
            self.assertTrue(args.startswith(args_prefix), args)

    def test_detects_utf16_signatures(self):
        exe = make_exe(self.tmp, "unicode.exe", "Inno Setup".encode("utf-16le"))
        self.assertEqual(exe2msi.detect_installer(exe)[0], "inno")
        exe = make_exe(self.tmp, "unicode-nsis.exe", "Nullsoft Install System".encode("utf-16le"))
        self.assertEqual(exe2msi.detect_installer(exe)[0], "nsis")

    def test_unknown_framework(self):
        exe = make_exe(self.tmp, "plain.exe", b"nothing recognizable")
        self.assertEqual(exe2msi.detect_installer(exe)[0], "unknown")

    def test_normalize_version(self):
        self.assertEqual(exe2msi.normalize_version("1"), "1.0.0.0")
        self.assertEqual(exe2msi.normalize_version("v2.3"), "2.3.0.0")
        self.assertEqual(exe2msi.normalize_version("1.2.3.4"), "1.2.3.4")
        with self.assertRaises(exe2msi.BuildError):
            exe2msi.normalize_version("1.2.x")

    @unittest.skipUnless(HAVE_WIXL, "wixl not installed")
    def test_build_nsis_with_special_chars_in_name(self):
        exe = make_exe(self.tmp, "setup.exe", b"Nullsoft Install System")
        out = self.tmp / "out" / "app.msi"
        result = exe2msi.build_msi(
            exe, out, name='A & B "Tools"', manufacturer="O'Reilly", version="2.0"
        )
        self.assertTrue(out.is_file())
        self.assertEqual(result["silent_args"], "/S")
        if HAVE_MSIINFO:
            self.assertIn("/S", msi_export(out, "CustomAction"))
            self.assertIn("RunWrappedInstaller", msi_export(out, "InstallExecuteSequence"))
            props = msi_export(out, "Property")
            self.assertIn("A & B \"Tools\"", props)
            self.assertIn("REBOOT", props)
            self.assertIn("ReallySuppress", props)

    @unittest.skipUnless(HAVE_WIXL, "wixl not installed")
    def test_silent_args_override_for_unknown_installer(self):
        exe = make_exe(self.tmp, "mystery.exe", b"opaque")
        out = self.tmp / "mystery.msi"
        result = exe2msi.build_msi(exe, out, silent_args="/quiet")
        self.assertEqual(result["type"], "unknown")
        if HAVE_MSIINFO:
            self.assertIn("/quiet", msi_export(out, "CustomAction"))

    @unittest.skipUnless(HAVE_WIXL, "wixl not installed")
    def test_unknown_installer_uses_generic_fallback(self):
        exe = make_exe(self.tmp, "mystery.exe", b"opaque")
        out = self.tmp / "mystery.msi"
        result = exe2msi.build_msi(exe, out)
        self.assertEqual(result["type"], "generic")
        self.assertEqual(result["silent_args"], exe2msi.GENERIC_SILENT_ARGS)
        if HAVE_MSIINFO:
            self.assertIn("/S", msi_export(out, "CustomAction"))
            self.assertIn("ReallySuppress", msi_export(out, "Property"))

    def test_detect_publisher_prefers_organization(self):
        output = (
            "Signature Index: 0  (Primary Signature)\n"
            "Signer #0:\n"
            "\tSubject: CN=Fleetdeck Inc.,O=Fleetdeck Inc.,L=Hermosa Beach,ST=California,C=US\n"
        )
        fake = subprocess.CompletedProcess([], 0, stdout=output, stderr="")
        exe = make_exe(self.tmp, "agent.exe", b"Nullsoft Install System")
        with mock.patch.object(exe2msi.shutil, "which", return_value="/usr/bin/osslsigncode"), \
                mock.patch.object(exe2msi.subprocess, "run", return_value=fake):
            self.assertEqual(exe2msi.detect_publisher(exe), "Fleetdeck Inc.")

    def test_detect_publisher_handles_escaped_and_unsigned(self):
        self.assertEqual(
            exe2msi._subject_attribute("CN=Signer,O=DigiCert\\, Inc.,C=US", "O"),
            "DigiCert, Inc.",
        )
        unsigned = subprocess.CompletedProcess([], 1, stdout="", stderr="Failed")
        exe = make_exe(self.tmp, "plain.exe", b"opaque")
        with mock.patch.object(exe2msi.shutil, "which", return_value="/usr/bin/osslsigncode"), \
                mock.patch.object(exe2msi.subprocess, "run", return_value=unsigned):
            self.assertIsNone(exe2msi.detect_publisher(exe))

    @unittest.skipUnless(HAVE_WIXL, "wixl not installed")
    def test_build_uses_detected_publisher_as_manufacturer(self):
        exe = make_exe(self.tmp, "agent.exe", b"Nullsoft Install System")
        out = self.tmp / "auto.msi"
        with mock.patch.object(exe2msi, "detect_publisher", return_value="Fleetdeck Inc."):
            result = exe2msi.build_msi(exe, out)
        self.assertEqual(result["manufacturer"], "Fleetdeck Inc.")
        if HAVE_MSIINFO:
            self.assertIn("Fleetdeck Inc.", msi_export(out, "Property"))

    def test_rejects_msi_and_non_pe_inputs(self):
        msi_like = self.tmp / "already.msi"
        msi_like.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 32)
        with self.assertRaises(exe2msi.BuildError):
            exe2msi.build_msi(msi_like, self.tmp / "out.msi")
        text = self.tmp / "notpe.exe"
        text.write_text("hello")
        with self.assertRaises(exe2msi.BuildError):
            exe2msi.build_msi(text, self.tmp / "out.msi")

    @unittest.skipUnless(HAVE_WIXL, "wixl not installed")
    def test_refuses_to_overwrite_existing_output(self):
        exe = make_exe(self.tmp, "setup.exe", b"Nullsoft Install System")
        out = self.tmp / "exists.msi"
        out.write_bytes(b"old")
        with self.assertRaises(exe2msi.BuildError):
            exe2msi.build_msi(exe, out)

    def test_cli_detect_only(self):
        exe = make_exe(self.tmp, "setup.exe", b"Inno Setup")
        proc = subprocess.run(
            [sys.executable, str(Path(exe2msi.__file__)), "--detect-only", str(exe)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Inno Setup", proc.stdout)
        self.assertIn("/VERYSILENT", proc.stdout)

    @unittest.skipUnless(HAVE_SIGNING, "wixl, osslsigncode and openssl are required")
    def test_sign_msi_with_pfx(self):
        cert = self.tmp / "signer.pem"
        key = self.tmp / "signer.key"
        pfx = self.tmp / "signer.pfx"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(key), "-out", str(cert), "-days", "30", "-nodes",
                "-subj", "/CN=Test Publisher/O=Test Org",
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
        exe = make_exe(self.tmp, "setup.exe", b"Inno Setup Setup Data")
        out = self.tmp / "signed.msi"
        exe2msi.build_msi(exe, out)
        signature = exe2msi.sign_msi(
            out, pfx=pfx, pfx_password="testpass", timestamp_url=None
        )
        self.assertTrue(signature["signed"])
        self.assertTrue(signature["integrity_ok"])
        self.assertEqual(signature["signer"], "Test Publisher")
        self.assertFalse(signature["trusted"])  # self-signed test certificate
        verified = exe2msi.verify_signature(out)
        self.assertTrue(verified["signed"])
        if HAVE_MSIINFO:
            # The signed MSI must still be a valid package with its custom action.
            self.assertIn("RunWrappedInstaller", msi_export(out, "CustomAction"))

    @unittest.skipUnless(HAVE_SIGNING, "wixl, osslsigncode and openssl are required")
    def test_sign_msi_with_pem_pair_and_cli(self):
        cert = self.tmp / "signer.pem"
        key = self.tmp / "signer.key"
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048",
                "-keyout", str(key), "-out", str(cert), "-days", "30", "-nodes",
                "-subj", "/CN=PEM Publisher",
                "-addext", "extendedKeyUsage=codeSigning",
            ],
            check=True, capture_output=True, text=True,
        )
        exe = make_exe(self.tmp, "setup.exe", b"Nullsoft Install System")
        out = self.tmp / "cli-signed.msi"
        proc = subprocess.run(
            [
                sys.executable, str(Path(exe2msi.__file__)),
                str(exe), "-o", str(out),
                "--sign-cert", str(cert), "--sign-key", str(key),
                "--no-timestamp",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Signed:   PEM Publisher", proc.stdout)
        verified = exe2msi.verify_signature(out)
        self.assertTrue(verified["signed"])
        self.assertEqual(verified["signer"], "PEM Publisher")

    def test_sign_msi_requires_certificate_inputs(self):
        with self.assertRaises(exe2msi.BuildError):
            exe2msi.sign_msi(self.tmp / "missing.msi")
        fake = self.tmp / "fake.msi"
        fake.write_bytes(b"not an msi")
        with self.assertRaises(exe2msi.BuildError):
            exe2msi.sign_msi(fake, pfx=self.tmp / "missing.pfx")


if __name__ == "__main__":
    unittest.main()
