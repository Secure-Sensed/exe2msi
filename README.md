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
| `--type TYPE` | Force installer framework: `inno`, `nsis`, `installshield`, `burn`, `advanced-installer`, `installaware`, `installanywhere`, `bitrock`, `wise`, `squirrel`, `generic` |
| `--silent-args "..."` | Override the switches appended to the embedded EXE |
| `--save-wxs` | Also keep the generated WiX source (`out.msi.wxs`) next to the MSI |
| `--force` | Overwrite an existing output file |
| `--detect-only` | Print the detected framework and silent switches, then exit |

## Auto-detected installers

| Framework | Detection signature | Silent switches |
| --- | --- | --- |
| Inno Setup | `Inno Setup`, `JR.Inno.Setup`, `InnoSetup` | `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-` |
| NSIS | `Nullsoft Install System`, `Nullsoft.NSIS`, `NSIS Error` | `/S` |
| InstallShield | `InstallShield`, `InstallScript`, `ISSetup` | `/s /v"/qn REBOOT=ReallySuppress"` |
| WiX Burn | `.wixburn`, `WixBundle` | `/quiet /norestart` |
| Advanced Installer | `Advanced Installer` | `/exenoui /qn` |
| InstallAware | `InstallAware` | `/s` |
| InstallAnywhere | `InstallAnywhere` | `-i silent` |
| BitRock InstallBuilder | `BitRock`, `InstallBuilder` | `--mode unattended` |
| Wise | `Wise Installation`, `WiseSetup` | `/s` |
| Squirrel | `SquirrelAwareVersion`, `Squirrel.Windows` | `--silent` |

Signatures are matched in both ASCII/UTF-8 and UTF-16LE resources. If the
installer cannot be recognized, the generic silent fallback (`/S`) is applied
so it still builds an unattended package; override it with `--silent-args` when
the installer documentation specifies different switches.

## How it works

1. The EXE is checked and its installer framework is identified from embedded
   signature strings (ASCII and UTF-16LE).
2. A WiX source is generated containing the EXE as a component and a deferred,
   elevated `CustomAction` (type 18, `Impersonate="no"`) that runs the EXE with
   the silent switches after files are installed.
3. `wixl` builds the MSI; the result is verified with `msiinfo` to confirm the
   payload, custom action, and schedule are embedded.
4. A stable `UpgradeCode` derived from product name and manufacturer is used,
   so rebuilding the package for the same app keeps a consistent identity.

## UAC and unattended deployment

- The package is a per-machine MSI (`InstallScope="perMachine"`), so Windows
  Installer requests elevation once when it is started from a standard user
  session. This single consent prompt is the minimum Windows allows for a
  machine-wide install.
- The wrapped EXE runs from the elevated MSI service context
  (`Impersonate="no"`), so it inherits administrator rights and does **not**
  trigger a second UAC prompt even if the original installer requires
  administrator privileges.
- Deploying with `msiexec /i app.msi /qn /norestart` suppresses all MSI and
  installer UI. Deploying from an already elevated shell, SYSTEM context, or a
  management tool (Intune, SCCM, GPO, PDQ) removes the UAC prompt entirely.
- `REBOOT=ReallySuppress` is set in the package, and the wrapped installer is
  passed its own no-restart switch, so an unattended deployment does not
  restart the machine. A reboot required by the original installer can still
  be scheduled by that installer's own rules.
- No code-signing certificate is bundled. Sign the output MSI and the embedded
  installer with your organization's Authenticode certificate if SmartScreen
  or publisher verification is required.

## Web app

The same converter is available as a website (`webserver.py`, stdlib Python
only, no extra packages). It listens on `127.0.0.1:8093` by default and is
served under systemd as `exe2msi-web`.

- UI: animated sign-in page, drag-and-drop installer upload, package identity
  form, live build progress, verified result panel with deployment command,
  and a recent-builds history with download and remove actions.
- Authentication: application-level sessions with PBKDF2-SHA256 hashes,
  HTTP-only cookies, login rate limiting, and a 12-hour idle lifetime.
- API:
  - `POST /api/login` with JSON credentials → session cookie
  - `POST /api/logout` → revoke session
  - `GET /api/session` → current sign-in state
  - `POST /api/jobs?filename=setup.exe&name=...&manufacturer=...&version=...&type=...&silent_args=...`
    with the raw EXE as the request body → `202 {"id": "..."}`
  - `GET /api/jobs` → recent jobs
  - `GET /api/jobs/<id>` → status (`queued`, `building`, `done`, `error`) and package info
  - `GET /api/jobs/<id>/download` → resulting `.msi`
  - `DELETE /api/jobs/<id>` → remove a finished job
  - `GET /api/health` → engine status, version, and framework catalogue
- Environment variables: `EXE2MSI_PORT` (8093), `EXE2MSI_HOST` (127.0.0.1),
  `EXE2MSI_DATA` (`./data/jobs`), `EXE2MSI_MAX_UPLOAD_MB` (500),
  `EXE2MSI_JOB_TTL_MIN` (60), `EXE2MSI_MAX_CONCURRENT_BUILDS` (2),
  `EXE2MSI_AUTH_USER` (`exe2msi`), `EXE2MSI_AUTH_PASSWORD_HASH`,
  `EXE2MSI_SESSION_TTL_MIN` (720).
- Uploads are stored under `data/jobs/<job-id>/` and deleted after the TTL;
  finished jobs are kept in memory only, so a restart clears the download list.
- Run locally: `python3 webserver.py`

### Exposing a domain

The site uses TLS via Caddy and its own sign-in page with server-side sessions.
Run the helper to install the systemd unit, write the login configuration,
append the secured Caddy site block, validate, and reload Caddy:

```bash
sudo ./deploy/setup-domain.sh your.domain.example
```

It generates a random password unless `EXE2MSI_WEB_PASSWORD` is set (username
`exe2msi` by default via `EXE2MSI_WEB_USER`), stores only the PBKDF2 hash in
`/etc/exe2msi-web.env` (root-only), and saves the login record to
`/etc/exe2msi-web-credentials` (root-only, mode 600).

Or add `deploy/Caddyfile.snippet` to `/etc/caddy/Caddyfile` manually (replace
`YOUR.DOMAIN`) and reload Caddy. DNS for the domain must point at this server so
Caddy can obtain a certificate.

Live deployment: <https://crypter.support-teams.co/> (application sign-in required).

## Testing and CI/CD

Run the full suite locally (requires `wixl` and `msiinfo`):

```bash
python3 -m unittest -v test_exe2msi test_web_e2e
```

- `test_exe2msi.py` covers framework detection (ASCII and UTF-16LE), version
  handling, MSI property/schedule generation, and input validation.
- `test_web_e2e.py` starts the web server on an ephemeral port and exercises
  health, auth guards, sign-in, logouts, upload validation, a full
  upload → build → download → delete cycle, and verifies the downloaded MSI
  tables with `msiinfo`.

GitHub Actions workflows:

- `.github/workflows/ci.yml` runs both suites on Python 3.9, 3.12, and 3.13
  for every push and pull request, validates the shell scripts, and then
  deploys `main` to production over SSH after all test jobs pass.
- `.github/workflows/release.yml` runs on `v*` tags (or manual dispatch) and
  publishes a versioned source tarball with a SHA-256 checksum to GitHub
  Releases.
- `deploy/deploy.sh` is the server-side deployment entry point. It pulls
  `main` with fast-forward only, runs the test suite, installs the systemd
  unit, restarts `exe2msi-web`, polls `/api/health`, and rolls the checkout
  back to the previous revision if a step fails.

Deployment secrets configured on the repository: `DEPLOY_HOST`,
`DEPLOY_USER`, `DEPLOY_PORT`, `DEPLOY_PATH`, `DEPLOY_SSH_KEY`, and pinned
`DEPLOY_KNOWN_HOSTS`. The deploy key is dedicated to CI and can be removed
from `~/.ssh/authorized_keys` on the server at any time.

## Source EXE signatures and Flutter/Flet desktop apps

- The original installer is stored and executed byte-for-byte, so its embedded
  Authenticode signature is not stripped or modified. SmartScreen evaluates the
  outermost file that is downloaded or launched: the MSI. Sign the generated MSI
  with your own certificate (for example with `osslsigncode` or `signtool`) to
  present a trusted publisher.
- Flutter Desktop and Flet desktop builds are usually **application folders**
  (the `.exe` plus DLLs and a `data/` directory), not single-file installers.
  Wrapping only the `.exe` would break those apps because their dependencies are
  missing. Use the framework's installer output (for example an Inno Setup or
  NSIS installer built by `flutter_distributor`, MSIX, or your packaging tool)
  as the input, or package the full application folder with a native MSI authoring
  tool. A plain portable folder is not a supported exe2msi input.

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
- Silent behavior depends on the original installer honoring its documented
  switches. The generic `/S` fallback is best-effort for unrecognized EXEs;
  use `--silent-args` for custom installers.
- True zero-prompt installation requires an elevated deployment context; a
  standard-user double-click of a per-machine MSI always shows one UAC prompt.
- The build host must have `wixl` (Linux/macOS via msitools). Building on
  Windows requires msitools in WSL or a similar environment.
- The MSI wrapper preserves the embedded EXE byte-for-byte, so an existing
  Authenticode signature on the original installer remains valid. The wrapper
  MSI itself is unsigned and needs its own code-signing certificate.
