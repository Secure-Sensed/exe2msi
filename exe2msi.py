#!/usr/bin/env python3
"""exe2msi - wrap a Windows .exe installer in a silent, unattended MSI package.

The original installer is embedded in the MSI, staged under Program Files, and
executed automatically with the silent switches for its installer framework.
The MSI itself contains no dialogs; run it with `msiexec /i out.msi /qn` for a
fully silent install.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from xml.sax.saxutils import quoteattr

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
UPGRADE_NAMESPACE = uuid.UUID("8f0c4b8e-3a5e-4e0a-9d63-1a3f7f0e2b11")
DEFAULT_TIMESTAMP_URL = "http://timestamp.digicert.com"

# (key, human label, magic byte strings found inside the installer, silent switches)
INSTALLER_TYPES = [
    (
        "burn",
        "WiX Burn bundle",
        [b".wixburn", b"WixBundle", b"wixburn"],
        "/quiet /norestart",
    ),
    (
        "advanced-installer",
        "Advanced Installer",
        [b"Advanced Installer", b"AdvancedInstaller"],
        "/exenoui /qn",
    ),
    (
        "inno",
        "Inno Setup",
        [b"Inno Setup", b"JR.Inno.Setup", b"InnoSetup"],
        "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-",
    ),
    (
        "installshield",
        "InstallShield",
        [b"InstallShield", b"InstallScript", b"ISSetup"],
        '/s /v"/qn REBOOT=ReallySuppress"',
    ),
    (
        "nsis",
        "NSIS",
        [
            b"Nullsoft Install System",
            b"Nullsoft.NSIS",
            b"NullsoftInst",
            b"Nullsoft Installer",
            b"NSIS Error",
        ],
        "/S",
    ),
    (
        "installaware",
        "InstallAware",
        [b"InstallAware"],
        "/s",
    ),
    (
        "installanywhere",
        "InstallAnywhere",
        [b"InstallAnywhere"],
        "-i silent",
    ),
    (
        "bitrock",
        "BitRock InstallBuilder",
        [b"BitRock", b"InstallBuilder"],
        "--mode unattended",
    ),
    (
        "wise",
        "Wise Installation System",
        [b"Wise Installation", b"Wise Installer", b"WiseSetup"],
        "/s",
    ),
    (
        "squirrel",
        "Squirrel installer",
        [b"SquirrelAwareVersion", b"Squirrel.Windows"],
        "--silent",
    ),
]

GENERIC_KEY = "generic"
GENERIC_LABEL = "Generic installer (best-effort silent)"
GENERIC_SILENT_ARGS = "/S"

TYPE_BY_KEY = {key: (label, args) for key, label, _sigs, args in INSTALLER_TYPES}
TYPE_BY_KEY[GENERIC_KEY] = (GENERIC_LABEL, GENERIC_SILENT_ARGS)


def _has_signature(data: bytes, signature: bytes) -> bool:
    """Match a framework signature in ASCII/UTF-8 or UTF-16LE resources."""
    if signature in data:
        return True
    try:
        return signature.decode("ascii").encode("utf-16le") in data
    except UnicodeDecodeError:
        return False


class BuildError(Exception):
    pass


def detect_installer(path: Path):
    """Return (key, label, silent_args) for the EXE at *path*."""
    data = path.read_bytes()
    for key, label, signatures, silent_args in INSTALLER_TYPES:
        if any(_has_signature(data, sig) for sig in signatures):
            return key, label, silent_args
    return "unknown", "unrecognized installer", None


def sanitize_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return name or "installer"


def sanitize_dirname(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", name).strip(" .")
    return name or "Installer"


def normalize_version(version: str) -> str:
    raw = version.strip().lstrip("vV")
    if not re.fullmatch(r"\d+(\.\d+){0,3}", raw):
        raise BuildError(
            f"invalid version {version!r}: use 1 to 4 dot-separated numbers, e.g. 1.2.3"
        )
    parts = raw.split(".")
    while len(parts) < 3:
        parts.append("0")
    while len(parts) < 4:
        parts.append("0")
    if any(int(p) > 65535 for p in parts):
        raise BuildError("version components must be between 0 and 65535")
    return ".".join(parts)


def _subject_attribute(subject: str, key: str):
    """Return attribute *key* from a certificate subject string (e.g. CN=...)."""
    for part in re.split(r"(?<!\\),", subject):
        name, sep, value = part.strip().partition("=")
        if sep and name.strip().upper() == key.upper():
            return value.strip().replace("\\,", ",").replace("\\\\", "\\")
    return None


def detect_publisher(exe_path):
    """Return the Authenticode publisher (organization, else CN) of *exe_path*.

    Returns None when the file is unsigned, osslsigncode is unavailable, or the
    signature cannot be read.
    """
    exe_path = Path(exe_path)
    osslsigncode = shutil.which("osslsigncode")
    if not osslsigncode or not exe_path.is_file():
        return None
    try:
        proc = subprocess.run(
            [osslsigncode, "verify", "-in", str(exe_path)],
            capture_output=True,
            text=True,
        )
    except OSError:
        return None
    output = (proc.stdout or "") + (proc.stderr or "")
    match = re.search(r"Subject:\s*(.+)", output)
    if "Signer #0:" not in output or not match:
        return None
    subject = match.group(1).strip()
    for key in ("O", "CN"):
        value = _subject_attribute(subject, key)
        if value:
            return value
    return None


def upgrade_code(name: str, manufacturer: str) -> str:
    """Stable UpgradeCode so rebuilt packages of the same app share identity."""
    return "{" + str(uuid.uuid5(UPGRADE_NAMESPACE, f"{manufacturer}\n{name}")).upper() + "}"


def render_wxs(name, manufacturer, version, upgrade, payload_name, silent_args, install_dir=None):
    install_dir = install_dir or sanitize_dirname(name)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Wix xmlns="http://schemas.microsoft.com/wix/2006/wi">
  <Product
      Id="*"
      Name={quoteattr(name)}
      Language="1033"
      Version={quoteattr(version)}
      Manufacturer={quoteattr(manufacturer)}
      UpgradeCode={quoteattr(upgrade)}>
    <Package InstallerVersion="500" Compressed="yes" InstallScope="perMachine" />
    <Media Id="1" Cabinet="payload.cab" EmbedCab="yes" />
    <!-- Suppress Windows Installer restart prompts; the wrapped installer is also told not to restart. -->
    <Property Id="REBOOT" Value="ReallySuppress" />

    <Directory Id="TARGETDIR" Name="SourceDir">
      <Directory Id="ProgramFilesFolder">
        <Directory Id="INSTALLDIR" Name={quoteattr(install_dir)}>
          <Component Id="WrappedInstaller" Guid="*">
            <File Id="PayloadFile" Source={quoteattr(payload_name)} KeyPath="yes" />
            <RemoveFolder Id="RemoveInstallDir" On="uninstall" />
          </Component>
        </Directory>
      </Directory>
    </Directory>

    <!-- Run the embedded installer from the elevated MSI service context (Impersonate=no),
         so the wrapped EXE inherits administrator rights and does not trigger a second UAC prompt. -->
    <CustomAction
        Id="RunWrappedInstaller"
        FileKey="PayloadFile"
        ExeCommand={quoteattr(silent_args)}
        Execute="deferred"
        Return="check"
        Impersonate="no" />

    <InstallExecuteSequence>
      <Custom Action="RunWrappedInstaller" After="InstallFiles">NOT Installed</Custom>
    </InstallExecuteSequence>

    <Feature Id="Main" Title={quoteattr(name)} Level="1">
      <ComponentRef Id="WrappedInstaller" />
    </Feature>
  </Product>
</Wix>
"""


def build_msi(exe_path, output_path, *, name=None, manufacturer=None,
              version="1.0.0.0", silent_args=None, installer_type="auto",
              save_wxs=False):
    exe_path = Path(exe_path)
    output_path = Path(output_path)

    if not exe_path.is_file():
        raise BuildError(f"input file not found: {exe_path}")
    if exe_path.stat().st_size == 0:
        raise BuildError(f"input file is empty: {exe_path}")

    with exe_path.open("rb") as fh:
        head = fh.read(8)
        if head.startswith(OLE_MAGIC):
            raise BuildError(
                f"{exe_path.name} is already an MSI (OLE compound file), not an EXE"
            )
        if not head.startswith(b"MZ"):
            raise BuildError(f"{exe_path.name} is not a Windows executable (no MZ header)")

    if output_path.exists():
        raise BuildError(f"output file already exists: {output_path} (use --force to overwrite)")
    if output_path.suffix.lower() != ".msi":
        raise BuildError("output file must end with .msi")

    wixl = shutil.which("wixl")
    if not wixl:
        raise BuildError(
            "wixl was not found. Install it with: sudo apt-get install -y wixl"
        )

    # Resolve the installer type and silent switches.
    detected_key, detected_label, detected_args = detect_installer(exe_path)
    if installer_type != "auto":
        if installer_type not in TYPE_BY_KEY:
            known = ", ".join(["auto", *TYPE_BY_KEY])
            raise BuildError(f"unknown installer type {installer_type!r} (choose from: {known})")
        if installer_type != detected_key:
            detected_key = installer_type
            detected_label, detected_args = TYPE_BY_KEY[installer_type]

    if silent_args is None:
        if detected_args is None:
            # Best-effort fallback: most unrecognized Windows installers either
            # honor /S or ignore it safely. Users can override with --silent-args.
            detected_key = GENERIC_KEY
            detected_label, detected_args = TYPE_BY_KEY[GENERIC_KEY]
        silent_args = detected_args

    name = (name or exe_path.stem).strip() or "Wrapped Installer"
    manufacturer = (manufacturer or "").strip() or detect_publisher(exe_path) or "Unknown"
    version = normalize_version(version)

    payload_name = sanitize_filename(exe_path.name)

    with tempfile.TemporaryDirectory(prefix="exe2msi-") as tmp:
        tmp_path = Path(tmp)
        shutil.copyfile(exe_path, tmp_path / payload_name)
        wxs = render_wxs(
            name=name,
            manufacturer=manufacturer,
            version=version,
            upgrade=upgrade_code(name, manufacturer),
            payload_name=payload_name,
            silent_args=silent_args,
        )
        wxs_path = tmp_path / "package.wxs"
        wxs_path.write_text(wxs, encoding="utf-8")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if save_wxs:
            Path(str(output_path) + ".wxs").write_text(wxs, encoding="utf-8")

        tmp_msi = tmp_path / "out.msi"
        proc = subprocess.run(
            [wixl, "-o", str(tmp_msi), str(wxs_path)],
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0 or not tmp_msi.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()
            raise BuildError(f"wixl failed to build the MSI:\n{detail}")

        shutil.move(str(tmp_msi), str(output_path))

    verify_msi(output_path, silent_args)

    return {
        "output": output_path,
        "type": detected_key,
        "label": detected_label,
        "silent_args": silent_args,
        "name": name,
        "manufacturer": manufacturer,
        "version": version,
    }


def verify_msi(msi_path: Path, silent_args: str):
    """Check that the built MSI embeds the payload and schedules the silent run."""
    msiinfo = shutil.which("msiinfo")
    if not msiinfo:
        return
    ca = subprocess.run(
        [msiinfo, "export", str(msi_path), "CustomAction"],
        capture_output=True, text=True,
    )
    if ca.returncode != 0 or "RunWrappedInstaller" not in ca.stdout:
        raise BuildError("built MSI is missing the RunWrappedInstaller custom action")
    if silent_args and silent_args not in ca.stdout:
        raise BuildError("built MSI does not carry the expected silent switches")
    seq = subprocess.run(
        [msiinfo, "export", str(msi_path), "InstallExecuteSequence"],
        capture_output=True, text=True,
    )
    if seq.returncode != 0 or "RunWrappedInstaller" not in seq.stdout:
        raise BuildError("built MSI does not schedule RunWrappedInstaller")


def verify_signature(msi_path):
    """Read the Authenticode signature of *msi_path* using osslsigncode.

    Returns a dict with `signed`, `integrity_ok`, `trusted`, `timestamped`,
    `signer` (certificate CN when present) and `subject`.
    """
    msi_path = Path(msi_path)
    result = {
        "signed": False,
        "integrity_ok": False,
        "trusted": False,
        "timestamped": False,
        "signer": None,
        "subject": None,
    }
    osslsigncode = shutil.which("osslsigncode")
    if not osslsigncode or not msi_path.is_file():
        return result
    proc = subprocess.run(
        [osslsigncode, "verify", "-in", str(msi_path)],
        capture_output=True,
        text=True,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    subject_match = re.search(r"Subject:\s*(.+)", output)
    if "Signer #0:" not in output or not subject_match:
        return result
    subject = subject_match.group(1).strip()
    cn_match = re.search(r"(?:^|,)\s*CN=([^,]+)", subject)
    result.update(
        signed=True,
        integrity_ok="Number of verified signatures: 1" in output,
        trusted=proc.returncode == 0,
        timestamped="Timestamp time" in output,
        signer=(cn_match.group(1).strip() if cn_match else subject),
        subject=subject,
    )
    return result


def sign_msi(msi_path, *, pfx=None, pfx_password=None, cert=None, key=None,
             key_password=None, timestamp_url=DEFAULT_TIMESTAMP_URL):
    """Authenticode-sign *msi_path* in place with osslsigncode.

    Pass either a PKCS#12 bundle (`pfx`) or a PEM certificate and private key
    (`cert` + `key`). An RFC 3161 timestamp is embedded unless `timestamp_url`
    is falsy. Returns the signature details from `verify_signature`.
    """
    msi_path = Path(msi_path)
    if not msi_path.is_file():
        raise BuildError(f"MSI file not found: {msi_path}")
    if pfx and (cert or key):
        raise BuildError("choose either --sign-pfx or --sign-cert/--sign-key, not both")
    if not pfx and not (cert and key):
        raise BuildError(
            "signing requires a PKCS#12 certificate (--sign-pfx) or both --sign-cert and --sign-key"
        )
    osslsigncode = shutil.which("osslsigncode")
    if not osslsigncode:
        raise BuildError(
            "osslsigncode was not found. Install it with: sudo apt-get install -y osslsigncode"
        )

    if pfx:
        pfx_path = Path(pfx)
        if not pfx_path.is_file():
            raise BuildError(f"certificate bundle not found: {pfx_path}")
        password = pfx_password or ""
    else:
        cert_path = Path(cert)
        key_path = Path(key)
        if not cert_path.is_file():
            raise BuildError(f"certificate not found: {cert_path}")
        if not key_path.is_file():
            raise BuildError(f"private key not found: {key_path}")
        password = key_password or ""

    with tempfile.TemporaryDirectory(prefix="exe2msi-sign-") as tmp:
        tmp_path = Path(tmp)
        signed_path = tmp_path / "signed.msi"
        cmd = [
            osslsigncode, "sign",
            "-in", str(msi_path),
            "-out", str(signed_path),
            "-h", "sha256",
            "-add-msi-dse",
        ]
        if pfx:
            cmd += ["-pkcs12", str(Path(pfx))]
        else:
            cmd += ["-certs", str(Path(cert)), "-key", str(Path(key))]
        if password:
            pass_file = tmp_path / "pass.txt"
            pass_file.write_text(password, encoding="utf-8")
            os.chmod(pass_file, 0o600)
            cmd += ["-readpass", str(pass_file)]
        elif pfx:
            cmd += ["-pass", ""]
        if timestamp_url:
            cmd += ["-ts", timestamp_url]

        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not signed_path.is_file():
            detail = (proc.stderr or proc.stdout or "").strip()
            raise BuildError(f"osslsigncode failed to sign the MSI:\n{detail}")

        staged = msi_path.parent / (msi_path.name + ".signing")
        try:
            shutil.copyfile(signed_path, staged)
            os.replace(staged, msi_path)
        finally:
            if staged.exists():
                staged.unlink()

    signature = verify_signature(msi_path)
    if not signature["signed"] or not signature["integrity_ok"]:
        raise BuildError("MSI signing completed but the signature could not be verified")
    return signature


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="exe2msi",
        description=(
            "Wrap a Windows .exe installer in an MSI that installs it automatically "
            "with its silent switches (no installer wizard)."
        ),
        epilog=(
            "Silent install of the resulting package: "
            "msiexec /i app.msi /qn /norestart"
        ),
    )
    parser.add_argument("input", help="path to the .exe installer")
    parser.add_argument("-o", "--output", help="output .msi path (default: alongside input)")
    parser.add_argument("--name", help="product name shown in Programs and Features (default: exe name)")
    parser.add_argument(
        "--manufacturer",
        default=None,
        help="publisher name (default: detected from the signed EXE, else Unknown)",
    )
    parser.add_argument("--version", default="1.0.0.0", help="product version, e.g. 1.2.3 (default: 1.0.0.0)")
    parser.add_argument(
        "--type",
        default="auto",
        choices=["auto", *TYPE_BY_KEY],
        help="installer framework (default: auto-detect; 'generic' uses /S)",
    )
    parser.add_argument(
        "--silent-args",
        help="override the switches passed to the embedded installer",
    )
    parser.add_argument("--save-wxs", action="store_true", help="also save the generated WiX source next to the MSI")
    parser.add_argument("--force", action="store_true", help="overwrite an existing output file")
    parser.add_argument("--detect-only", action="store_true", help="only report the detected installer type and exit")
    signing = parser.add_argument_group("MSI code signing")
    signing.add_argument(
        "--sign-pfx",
        metavar="PATH",
        default=os.environ.get("EXE2MSI_SIGN_PFX") or None,
        help="PKCS#12/PFX bundle with the code-signing certificate and key (env: EXE2MSI_SIGN_PFX)",
    )
    signing.add_argument(
        "--sign-cert",
        metavar="PATH",
        default=os.environ.get("EXE2MSI_SIGN_CERT") or None,
        help="PEM certificate chain for signing, used with --sign-key",
    )
    signing.add_argument(
        "--sign-key",
        metavar="PATH",
        default=os.environ.get("EXE2MSI_SIGN_KEY") or None,
        help="PEM private key for signing, used with --sign-cert",
    )
    signing.add_argument(
        "--sign-password",
        default=os.environ.get("EXE2MSI_SIGN_PASSWORD") or None,
        help="password for the PFX or private key (env: EXE2MSI_SIGN_PASSWORD)",
    )
    signing.add_argument(
        "--timestamp-url",
        default=os.environ.get("EXE2MSI_TIMESTAMP_URL", DEFAULT_TIMESTAMP_URL),
        help=f"RFC 3161 timestamp server (default: {DEFAULT_TIMESTAMP_URL})",
    )
    signing.add_argument(
        "--no-timestamp",
        action="store_true",
        help="sign without a timestamp (not recommended for distribution)",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    exe_path = Path(args.input)

    try:
        if args.detect_only:
            if not exe_path.is_file():
                raise BuildError(f"input file not found: {exe_path}")
            key, label, silent = detect_installer(exe_path)
            print(f"Installer framework: {label} ({key})")
            if silent:
                print(f"Silent switches:     {silent}")
            else:
                print(f"Silent switches:     {GENERIC_SILENT_ARGS} (generic fallback - override with --silent-args if needed)")
            return 0

        output_path = Path(args.output) if args.output else exe_path.with_suffix(".msi")
        if output_path.exists() and args.force:
            output_path.unlink()

        print(f"Input:    {exe_path}")
        print(f"Output:   {output_path}")
        result = build_msi(
            exe_path,
            output_path,
            name=args.name,
            manufacturer=args.manufacturer,
            version=args.version,
            silent_args=args.silent_args,
            installer_type=args.type,
            save_wxs=args.save_wxs,
        )
        signature = None
        if args.sign_pfx or args.sign_cert or args.sign_key:
            signature = sign_msi(
                output_path,
                pfx=args.sign_pfx,
                pfx_password=args.sign_password,
                cert=args.sign_cert,
                key=args.sign_key,
                key_password=args.sign_password,
                timestamp_url=None if args.no_timestamp else args.timestamp_url,
            )
        size = output_path.stat().st_size
        print(f"Detected: {result['label']} ({result['type']})")
        print(f"Publisher: {result['manufacturer']}")
        print(f"Switches: {result['silent_args']}")
        print(f"Built:    {output_path} ({size / 1024:.0f} KiB)")
        if signature:
            trust = "trusted chain" if signature["trusted"] else "untrusted chain"
            stamp = "timestamped" if signature["timestamped"] else "no timestamp"
            print(f"Signed:   {signature['signer']} ({trust}, {stamp})")
        print()
        print("Install silently with:")
        print(f'  msiexec /i "{output_path}" /qn /norestart')
        return 0
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
