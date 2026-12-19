#!/usr/bin/env bash
# Wire the exe2msi web app into Caddy for a domain, configure app-level login,
# and (re)start its systemd service.
#
# Usage: sudo ./setup-domain.sh <domain>
# Optional env: EXE2MSI_WEB_USER (default exe2msi), EXE2MSI_WEB_PASSWORD (otherwise generated)
set -euo pipefail

DOMAIN="${1:-}"
if [[ -z "$DOMAIN" ]]; then
  echo "usage: sudo $0 <domain>" >&2
  exit 1
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT_SRC="$PROJECT_DIR/deploy/exe2msi-web.service"
UNIT_DST="/etc/systemd/system/exe2msi-web.service"
CADDYFILE="/etc/caddy/Caddyfile"
CREDS_FILE="/etc/exe2msi-web-credentials"
AUTH_ENV="/etc/exe2msi-web.env"

WEB_USER="${EXE2MSI_WEB_USER:-exe2msi}"
if [[ -n "${EXE2MSI_WEB_PASSWORD:-}" ]]; then
  WEB_PASS="$EXE2MSI_WEB_PASSWORD"
else
  WEB_PASS="$(python3 -c "import secrets; alphabet='ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'; print(''.join(secrets.choice(alphabet) for _ in range(20)))")"
fi

if [[ ! -f "$AUTH_ENV" ]]; then
  PASSWORD_HASH="$(printf '%s' "$WEB_PASS" | python3 "$PROJECT_DIR/webserver.py" --hash-password)"
  umask 077
  cat > "$AUTH_ENV" <<EOF
EXE2MSI_AUTH_USER=$WEB_USER
EXE2MSI_AUTH_PASSWORD_HASH=$PASSWORD_HASH
EOF
  chmod 600 "$AUTH_ENV"
  echo "Wrote application login configuration to $AUTH_ENV (root-only)."
fi

install -m 0644 "$UNIT_SRC" "$UNIT_DST"
systemctl daemon-reload
systemctl enable --now exe2msi-web
systemctl restart exe2msi-web

if grep -qE "^[[:space:]]*${DOMAIN//./\\.}[[:space:]]*\{" "$CADDYFILE"; then
  echo "Caddy already has a site block for $DOMAIN; leaving it untouched."
else
  cp "$CADDYFILE" "$CADDYFILE.bak-$(date +%Y%m%d%H%M%S)"
  cat >> "$CADDYFILE" <<EOF

# exe2msi web — EXE to silent MSI converter (app-level sign-in)
$DOMAIN {
    header {
        Strict-Transport-Security "max-age=31536000"
        X-Content-Type-Options "nosniff"
        X-Frame-Options "DENY"
        Referrer-Policy "strict-origin-when-cross-origin"
        -Server
    }
    reverse_proxy 127.0.0.1:8093
    encode gzip
    request_body {
        max_size 520MB
    }
}
EOF
  caddy validate --config "$CADDYFILE"
  systemctl reload caddy
  echo "Added Caddy site block for $DOMAIN."
fi

umask 077
{
  echo "URL=https://$DOMAIN/"
  echo "USERNAME=$WEB_USER"
  echo "PASSWORD=$WEB_PASS"
} > "$CREDS_FILE"
chmod 600 "$CREDS_FILE"
echo "Credentials saved to $CREDS_FILE (root-only)."

echo "Service status:"
systemctl --no-pager --lines=0 status exe2msi-web || true
echo "Login: https://$DOMAIN/  user: $WEB_USER"
echo "Password is stored in $CREDS_FILE"
