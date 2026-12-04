# Sunset Country Tech — Railway deployment record

Deployed **2026-11-18** from `/opt/data/sct-app` using the Railway CLI.

## Resources

| Resource | Name / ID | Purpose |
|---|---|---|
| Project | `sct` — `0f952354-6886-44d6-bc5a-19fc3eb8ebb4` | All services |
| MySQL | `MySQL` — `879bc057-09b4-4d39-93e9-05dbfd12a572` | Database, 500 MB volume, private host `mysql.railway.internal` |
| Public service | `sct-web` — `e014b015-5434-4178-a66f-7358f058f9b1` | Public website + customer portal |
| Internal service | `sct-app` — `2a85b367-64a9-46ca-a304-2c3bb294eedc` | Staff management application |

Direct test URLs:

- Public: `https://sct-web-production-15c51da3.up.railway.app/health`
- Internal: `https://sct-app-production-97c0c6c1.up.railway.app/login`

## DNS records to add at your registrar / Cloudflare

| Type | Name | Target |
|---|---|---|
| CNAME (flatten at apex if your DNS host supports it) | `sunsetcountry.tech` | `ynokztrr.up.railway.app` |
| CNAME | `app` (`app.sunsetcountry.tech`) | `ekv4oj5j.up.railway.app` |

The `app` record currently points at `4fb1f68aa3280342.vercel-dns-017.com` — it must be replaced.

Ownership verification for the apex domain:

| Type | Name | Value |
|---|---|---|
| TXT | `_railway-verify.sunsetcountry.tech` | `railway-verify=d286d857dafc09b2a496532b6341415ed43f9d265fd7ae3b89ce47ca297e7189` |

`app.sunsetcountry.tech` is already verified. Keep verification CNAMEs unproxied if the DNS host is Cloudflare. `www.sunsetcountry.tech` is **not** configured — the Trial plan allows only one custom domain per service. Point `www` at the apex with a redirect, or upgrade to Hobby and add it.

## Host routing

Both services run the same code. `SCT_PUBLIC_HOSTS` decides the interface:

- `sct-web`: `sunsetcountry.tech,sct-web-production-15c51da3.up.railway.app` → public website and customer portal.
- `sct-app`: empty → every host gets the internal management app.

## Verification performed

- `railway deployment list`: all three services `SUCCESS`.
- Public `/health`, `/`, `/services`: `200`.
- Internal `/health`: `200`; `/` redirects to `/login`; anonymous `/customers` redirects to login.
- Bootstrap admin login from `deploy/.secrets.env`: `302` to `/`.
- Known demo account `admin@sct.local`: rejected, redirected to `/login`.
- MySQL deployment `SUCCESS`; public pages query it successfully.

## Secrets

Secret values live only in `deploy/.secrets.env` (mode `600`, gitignored) and as Railway service variables. They were set with `railway variable set KEY --stdin --service <svc> --skip-deploys`. DB credentials are references (`${{MySQL.MYSQLHOST}}` etc.), so no raw DB password is stored on the web services' config files.

To rotate the session key:

```bash
source /opt/data/home/.railway/env
python3 -c 'import secrets;print(secrets.token_urlsafe(48))' | \
  railway variable set SCT_SECRET_KEY --stdin --service sct-web
python3 -c 'import secrets;print(secrets.token_urlsafe(48))' | \
  railway variable set SCT_SECRET_KEY --stdin --service sct-app
```

## Email (SMTP + IMAP)

Mail can now be configured entirely from **Communications → Mail settings** in
the internal app (`/admin/mail/settings`). Both services send through SMTP;
only `sct-web` polls IMAP, and the poll interval/enabled flag are read from the
shared database so changes take effect without a redeploy.

Passwords are stored in the database, never shown again, and can be cleared
with the checkbox on the form. Use the **Test SMTP** and **Test IMAP** buttons
to verify the connection before saving real messages.

If you prefer to set the values from your own shell, the optional script below
writes them as Railway variables (dashboard settings still take precedence):

```bash
export SCT_EMAIL_FROM='support@sunsetcountry.tech'
export SCT_EMAIL_REPLY_TO='support@sunsetcountry.tech'
export SCT_SMTP_HOST='smtp.your-host' SCT_SMTP_PORT='587' \
       SCT_SMTP_USER='...' SCT_SMTP_PASSWORD='...' SCT_SMTP_USE_TLS='1'
export SCT_IMAP_HOST='imap.your-host' SCT_IMAP_PORT='993' \
       SCT_IMAP_USER='...' SCT_IMAP_PASSWORD='...' SCT_IMAP_USE_SSL='1'
chmod +x deploy/set-mail-secrets.sh && ./deploy/set-mail-secrets.sh
```

Outgoing mail is logged in `email_messages`. Unseen IMAP messages are imported
every 2 minutes, de-duplicated by `Message-ID`, and linked to a ticket when the
subject contains a `TKT-` reference. Review and reply from **Communications**
(`/admin/mail`) in the internal app.

## Redeploy

Code is uploaded from this workspace (no GitHub connection):

```bash
source /opt/data/home/.railway/env
cd /opt/data/sct-app
railway up --service sct-web --detach
railway up --service sct-app --detach
railway deployment list --service sct-web
railway logs --service sct-web --lines 100
```

## Cost caveat

The account is on a 30-day Trial with $5 credit and three services. After the trial, the Free plan has no custom domains and services sleep when idle. For a production business site you will need the Hobby plan ($5/month plus usage) before the trial ends.
