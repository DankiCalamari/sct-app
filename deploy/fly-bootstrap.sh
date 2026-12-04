#!/usr/bin/env bash
# Idempotent Fly.io bootstrap for Sunset Country Tech.
# Run AFTER `fly auth login` has succeeded. Secrets are read from the
# environment and are never printed or written to disk by this script.
set -euo pipefail
cd "$(dirname "$0")/.."

REGION="${FLY_REGION:-syd}"
MYSQL_APP="${FLY_MYSQL_APP:-sct-mysql}"
WEB_APP="${FLY_WEB_APP:-sct-web}"

fly auth whoami >/dev/null || { echo "Run 'fly auth login' first." >&2; exit 1; }

required=(SCT_SECRET_KEY SCT_DB_PASSWORD MYSQL_ROOT_PASSWORD MYSQL_PASSWORD \
          SCT_BOOTSTRAP_ADMIN_EMAIL SCT_BOOTSTRAP_ADMIN_PASSWORD)
for v in "${required[@]}"; do
  if [ -z "${!v:-}" ]; then echo "Missing env var: $v" >&2; exit 1; fi
done

create_app() {
  fly apps show "$1" >/dev/null 2>&1 || fly apps create "$1"
}
create_volume() {
  local app="$1" name="$2" size="$3"
  fly volumes list -a "$app" 2>/dev/null | grep -q "$name" || \
    fly volumes create "$name" --region "$REGION" --size "$size" -a "$app"
}

echo "==> Ensuring apps and volumes exist"
create_app "$MYSQL_APP"
create_app "$WEB_APP"
create_volume "$MYSQL_APP" sct_mysql_data 2
create_volume "$WEB_APP" sct_uploads 1
create_volume "$WEB_APP" sct_data 1

echo "==> Setting MySQL secrets"
fly secrets set -a "$MYSQL_APP" --stage \
  MYSQL_ROOT_PASSWORD="$MYSQL_ROOT_PASSWORD" \
  MYSQL_PASSWORD="$MYSQL_PASSWORD"

echo "==> Deploying MySQL"
fly deploy -c fly.mysql.toml --wait-timeout 300

echo "==> Setting web secrets"
fly secrets set -a "$WEB_APP" --stage \
  SCT_SECRET_KEY="$SCT_SECRET_KEY" \
  SCT_DB_PASSWORD="$SCT_DB_PASSWORD" \
  SCT_BOOTSTRAP_ADMIN_EMAIL="$SCT_BOOTSTRAP_ADMIN_EMAIL" \
  SCT_BOOTSTRAP_ADMIN_PASSWORD="$SCT_BOOTSTRAP_ADMIN_PASSWORD"

echo "==> Deploying web app"
fly deploy -c fly.toml --wait-timeout 300

echo "==> Allocating IPv4 (if needed)"
fly ips list -a "$WEB_APP" | grep -q v4 || fly ips allocate v4 -a "$WEB_APP"

echo "==> Done. IPv4 addresses:"
fly ips list -a "$WEB_APP"
echo "Next: add DNS A records and run 'fly certs add sunsetcountry.tech www.sunsetcountry.tech app.sunsetcountry.tech -a $WEB_APP'"
