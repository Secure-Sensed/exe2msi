#!/usr/bin/env python3
"""Tests for exe2msi. Run: python3 -m unittest -v test_exe2msi"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import exe2msi  # noqa: E402

HAVE_WIXL = shutil.which("wixl") is not None
HAVE_MSIINFO = shutil.which("msiinfo") is not None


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


if __name__ == "__main__":
    unittest.main()
