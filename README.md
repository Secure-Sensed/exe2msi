# exe2msi

Wraps a Windows `.exe` installer in an `.msi` package that installs the
application automatically, with the installer's wizard suppressed.

An arbitrary EXE installer cannot be turned into a truly native MSI (its
payload and logic are opaque), so `exe2msi` builds a standard **wrapper MSI**:
the original EXE is embedded in the MSI, copied to `Program Files\<Name>\`,
and executed automatically with the silent switches for its installer
framework. The MSI has no UI of its own either.

## Requirements

- Python 3.9+
- [msitools](https://wiki.gnome.org/Projects/msitools) (`wixl`):

  ```bash
  sudo apt-get install -y wixl
  ```

## Usage

```bash
./exe2msi.py setup.exe
./exe2msi.py setup.exe -o MyApp.msi --name "My App" --manufacturer "My Company" --version 2.1.0
```

The resulting MSI installs fully silently when run with:

```bat
msiexec /i MyApp.msi /qn /norestart
```

Installing it with `/qn` means no installer window and no prompts from either
the MSI or the wrapped EXE.

### Options

| Option | Description |
| --- | --- |
| `-o, --output PATH` | Output `.msi` path (default: input path with `.msi`) |
| `--name NAME` | Product name in Programs and Features (default: EXE file name) |
| `--manufacturer NAME` | Publisher name (default: `Unknown`) |
| `--version X.Y.Z` | Product version (default: `1.0.0.0`) |
| `--type TYPE` | Force installer framework: `inno`, `nsis`, `installshield`, `burn`, `advanced-installer` |
| `--silent-args "..."` | Override the switches appended to the embedded EXE |
| `--save-wxs` | Also keep the generated WiX source (`out.msi.wxs`) next to the MSI |
| `--force` | Overwrite an existing output file |
| `--detect-only` | Print the detected framework and silent switches, then exit |

## Auto-detected installers

| Framework | Detection signature | Silent switches |
| --- | --- | --- |
| Inno Setup | `Inno Setup`, `JR.Inno.Setup` | `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-` |
| NSIS | `Nullsoft Install System` | `/S` |
| InstallShield | `InstallShield` | `/s /v"/qn REBOOT=ReallySuppress"` |
| WiX Burn | `.wixburn`, `WixBundle` | `/quiet /norestart` |
| Advanced Installer | `Advanced Installer` | `/exenoui /qn` |

If the installer cannot be recognized, pass `--silent-args` with the switches
from its documentation (or `--silent-args ""` to run it with no arguments).

## How it works

1. The EXE is checked and its installer framework is identified from embedded
   signature strings.
2. A WiX source is generated containing the EXE as a component and a deferred,
   elevated `CustomAction` (type 18) that runs the EXE with the silent
   switches after files are installed.
3. `wixl` builds the MSI; the result is verified with `msiinfo` to confirm the
   payload and custom action are embedded.
4. A stable `UpgradeCode` derived from product name and manufacturer is used,
   so rebuilding the package for the same app keeps a consistent identity.

## Web app

The same converter is available as a website (`webserver.py`, stdlib Python
only, no extra packages). It listens on `127.0.0.1:8093` by default and is
served under systemd as `exe2msi-web`.

- UI: drag in an `.exe`, fill in product name / publisher / version, click
  **Build MSI**, then download the result.
- API:
  - `POST /api/jobs?filename=setup.exe&name=...&manufacturer=...&version=...&type=...&silent_args=...`
    with the raw EXE as the request body → `202 {"id": "..."}`
  - `GET /api/jobs/<id>` → status (`building`, `done`, `error`) and package info
  - `GET /api/jobs/<id>/download` → resulting `.msi`
  - `GET /api/health` → `{"ok": true, "wixl": true}`
- Environment variables: `EXE2MSI_PORT` (8093), `EXE2MSI_HOST` (127.0.0.1),
  `EXE2MSI_DATA` (`./data/jobs`), `EXE2MSI_MAX_UPLOAD_MB` (500),
  `EXE2MSI_JOB_TTL_MIN` (60).
- Uploads are stored under `data/jobs/<job-id>/` and deleted after the TTL;
  finished jobs are kept in memory only, so a restart clears the download list.
- Run locally: `python3 webserver.py`

### Exposing a domain

The site runs behind HTTP basic auth (TLS is automatic via Caddy). Run the
helper to install the systemd unit, append the secured Caddy site block,
validate, and reload Caddy:

```bash
sudo ./deploy/setup-domain.sh your.domain.example
```

It generates a random password unless `EXE2MSI_WEB_PASSWORD` is set (username
`exe2msi` by default via `EXE2MSI_WEB_USER`) and saves the login to
`/etc/exe2msi-web-credentials` (root-only, mode 600).

Or add `deploy/Caddyfile.snippet` to `/etc/caddy/Caddyfile` manually (replace
`YOUR.DOMAIN` and the bcrypt hash) and reload Caddy. DNS for the domain must
point at this server so Caddy can obtain a certificate.

Live deployment: <https://crypter.support-teams.co/> (basic auth required).

## Limitations

- This is a wrapper, not a decompilation: the installed files, registry keys
  and services are created by the original installer, not represented as MSI
  components. Repair and per-component patching do not apply.
- Uninstalling the MSI removes the wrapper's copy of the EXE; the application
  installed by the EXE keeps its own uninstall entry in Programs and Features.
- The MSI is a 32-bit package (works on both 32-bit and 64-bit Windows). The
  wrapped installer itself can still be 64-bit and runs in 64-bit mode.
- A non-zero exit code from the embedded installer fails the MSI installation
  and rolls it back.
- The build host must have `wixl` (Linux/macOS via msitools). Building on
  Windows requires msitools in WSL or a similar environment.
- The web app has no authentication; anyone with the domain can upload and
  build packages. Add basic auth in Caddy if it should stay private.
