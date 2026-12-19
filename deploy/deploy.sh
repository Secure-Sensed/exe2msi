#!/usr/bin/env bash
# Deploy the latest exe2msi build on the application server.
#
# Pulls the requested branch (default: main), runs the local test suite,
# installs the systemd unit, restarts the web service, and verifies the
# health endpoint. If any step fails after the pull, the checkout is rolled
# back to the previous commit and the service is restarted on that revision.
#
# Usage: ./deploy/deploy.sh [--no-pull] [--branch NAME]
set -euo pipefail

BRANCH="main"
DO_PULL=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-pull) DO_PULL=0; shift ;;
    --branch) BRANCH="${2:?--branch needs a value}"; shift 2 ;;
    *) echo "usage: $0 [--no-pull] [--branch NAME]" >&2; exit 2 ;;
  esac
done

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_SRC="$PROJECT_DIR/deploy/exe2msi-web.service"
UNIT_DST="/etc/systemd/system/exe2msi-web.service"
HEALTH_URL="${EXE2MSI_HEALTH_URL:-http://127.0.0.1:8093/api/health}"
PYTHON="${PYTHON:-python3}"
PREVIOUS_REV=""

cd "$PROJECT_DIR"
echo "==> Deploying exe2msi in $PROJECT_DIR"

if [[ "$DO_PULL" -eq 1 ]]; then
  if [[ ! -d .git ]]; then
    echo "error: $PROJECT_DIR is not a git checkout (use --no-pull to skip)" >&2
    exit 1
  fi
  PREVIOUS_REV="$(git rev-parse HEAD)"
  echo "==> Fetching origin/$BRANCH (current ${PREVIOUS_REV:0:12})"
  git fetch --prune origin "$BRANCH"
  git checkout -q "$BRANCH"
  if ! git merge --ff-only "origin/$BRANCH"; then
    echo "error: local $BRANCH has diverged from origin/$BRANCH; refusing to deploy" >&2
    exit 1
  fi
  echo "==> Now at $(git rev-parse --short HEAD): $(git log -1 --pretty=%s)"
fi

rollback() {
  if [[ -n "$PREVIOUS_REV" ]]; then
    echo "==> Rolling back to ${PREVIOUS_REV:0:12}" >&2
    git reset --hard "$PREVIOUS_REV" >/dev/null
    if [[ -f "$UNIT_SRC" ]]; then
      sudo -n install -m 0644 "$UNIT_SRC" "$UNIT_DST" || true
      sudo -n systemctl daemon-reload || true
    fi
    sudo -n systemctl restart exe2msi-web || true
  fi
}

echo "==> Running test suite"
if ! "$PYTHON" -m unittest -v test_exe2msi test_web_e2e; then
  echo "error: tests failed; aborting deployment" >&2
  rollback
  exit 1
fi

if ! command -v wixl >/dev/null 2>&1; then
  echo "warning: wixl not installed on this host; MSI builds will fail" >&2
fi

echo "==> Installing systemd unit"
sudo -n install -m 0644 "$UNIT_SRC" "$UNIT_DST"
sudo -n systemctl daemon-reload
sudo -n systemctl enable exe2msi-web >/dev/null 2>&1 || true

echo "==> Restarting exe2msi-web"
if ! sudo -n systemctl restart exe2msi-web; then
  echo "error: systemctl restart failed" >&2
  rollback
  exit 1
fi

echo "==> Waiting for health check"
HEALTHY=0
for _ in $(seq 1 30); do
  if curl -fsS --max-time 3 "$HEALTH_URL" 2>/dev/null | grep -q '"ok": true'; then
    HEALTHY=1
    break
  fi
  sleep 0.5
done
if [[ "$HEALTHY" -ne 1 ]]; then
  echo "error: health check failed at $HEALTH_URL" >&2
  sudo -n systemctl --no-pager --lines=20 status exe2msi-web >&2 || true
  rollback
  exit 1
fi

echo "==> Deployed successfully: $(curl -fsS --max-time 3 "$HEALTH_URL")"
