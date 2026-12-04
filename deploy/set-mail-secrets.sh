#!/usr/bin/env bash
# Configure SCT's SMTP/IMAP mail on Railway from environment variables.
# Run it in a shell where you have exported your mail credentials, so secrets
# never appear in chat, code or this repository.
set -euo pipefail
source /opt/data/home/.railway/env

required=(SCT_SMTP_HOST SCT_SMTP_USER SCT_SMTP_PASSWORD SCT_IMAP_HOST SCT_IMAP_USER SCT_IMAP_PASSWORD)
for v in "${required[@]}"; do
  [ -n "${!v:-}" ] || { echo "Missing env var: $v" >&2; exit 1; }
done

for svc in sct-web sct-app; do
  if [ "$svc" = "sct-web" ]; then enabled=1; else enabled=0; fi
  echo "==> Setting mail secrets on $svc (IMAP polling: $enabled)"
  railway variable set --service "$svc" --skip-deploys \
    SCT_EMAIL_METHOD=smtp \
    SCT_EMAIL_FROM="${SCT_EMAIL_FROM:-support@sunsetcountry.tech}" \
    SCT_EMAIL_REPLY_TO="${SCT_EMAIL_REPLY_TO:-support@sunsetcountry.tech}" \
    SCT_SMTP_HOST="$SCT_SMTP_HOST" \
    SCT_SMTP_PORT="${SCT_SMTP_PORT:-587}" \
    SCT_SMTP_USE_TLS="${SCT_SMTP_USE_TLS:-1}" \
    SCT_IMAP_ENABLED="$enabled" \
    SCT_IMAP_HOST="$SCT_IMAP_HOST" \
    SCT_IMAP_PORT="${SCT_IMAP_PORT:-993}" \
    SCT_IMAP_USE_SSL="${SCT_IMAP_USE_SSL:-1}" \
    SCT_IMAP_MAILBOX="${SCT_IMAP_MAILBOX:-INBOX}" \
    SCT_IMAP_POLL_SECONDS="${SCT_IMAP_POLL_SECONDS:-120}" >/dev/null

  for key in SCT_SMTP_USER SCT_SMTP_PASSWORD SCT_IMAP_USER SCT_IMAP_PASSWORD; do
    printf '%s' "${!key}" | railway variable set --service "$svc" --stdin --skip-deploys "$key" >/dev/null
  done
done

echo "==> Deploying"
railway up --service sct-web --detach
railway up --service sct-app --detach
echo "Done. Check /admin/mail in the internal app for inbound replies."
