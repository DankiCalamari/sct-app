# Deploying Sunset Country Tech to Fly.io

This deploys two private-network services:

| App | Purpose | Storage |
|---|---|---|
| `sct-web` | Public website + customer portal + internal app | `sct_uploads`, `sct_data` volumes |
| `sct-mysql` | MySQL 8, reachable only at `sct-mysql.internal:3306` | `sct_mysql_data` volume |

Region defaults to `syd` (Sydney), closest to Mildura.

## 1. You create the Fly account (I cannot do this part)

1. Go to <https://fly.io/signup> and sign up with your own email.
2. Verify your email and add a payment method in Fly's dashboard. **Do not send card details to me.**
3. When done, tell me and authenticate using one of:
   - `fly auth login` (opens a browser device flow), or
   - create a scoped access token in Fly dashboard → **Access Tokens**, write it to a file under `/opt/data` with `chmod 600`, and set `FLY_API_TOKEN` from that file.

I will not ask you to paste a password, card number or 2FA code into chat.

## 2. Install and authenticate the CLI (I do this)

The CLI is installed under `/opt/data/home/.fly/bin` so it survives app updates:

```bash
export FLYCTL_INSTALL=/opt/data/home/.fly
export PATH="$FLYCTL_INSTALL/bin:$PATH"
flyctl version
flyctl auth whoami   # must show your account
```

## 3. Generate secrets (you run these locally and keep them private)

```bash
python3 -c 'import secrets;print(secrets.token_urlsafe(48))'   # SCT_SECRET_KEY
python3 -c 'import secrets;print(secrets.token_urlsafe(24))'   # MYSQL_PASSWORD
python3 -c 'import secrets;print(secrets.token_urlsafe(24))'   # MYSQL_ROOT_PASSWORD
python3 -c 'import secrets;print(secrets.token_urlsafe(18))'   # bootstrap admin password
```

Export them as env vars in the shell that runs the deploy script:

```bash
export SCT_SECRET_KEY='...'
export SCT_DB_PASSWORD='...'          # same value as MYSQL_PASSWORD
export MYSQL_PASSWORD='...'
export MYSQL_ROOT_PASSWORD='...'
export SCT_BOOTSTRAP_ADMIN_EMAIL='admin@sunsetcountry.tech'
export SCT_BOOTSTRAP_ADMIN_PASSWORD='...'
```

In production, the seeded `admin@sct.local` / `tech@sct.local` / `viewer@sct.local`
demo accounts are **disabled**. The bootstrap admin above is created on first
boot only. Remove those two bootstrap env secrets after first login if you wish.

## 4. Deploy

```bash
chmod +x deploy/fly-bootstrap.sh
./deploy/fly-bootstrap.sh
```

The script creates apps/volumes, sets secrets, deploys MySQL then the web app,
and allocates an IPv4 address. It never prints secret values.

## 5. DNS and TLS (you control these domains)

Point all three names at the IPv4 address printed by the script:

| Type | Name | Value |
|---|---|---|
| A | `sunsetcountry.tech` | `<Fly IPv4>` |
| A | `www.sunsetcountry.tech` | `<Fly IPv4>` |
| A | `app.sunsetcountry.tech` | `<Fly IPv4>` |

Then:

```bash
fly certs add sunsetcountry.tech www.sunsetcountry.tech app.sunsetcountry.tech -a sct-web
fly certs show sunsetcountry.tech -a sct-web   # wait until status is "ready"
```

Host routing is used, not path routing:

- `sunsetcountry.tech` / `www` → public website + customer portal
- `app.sunsetcountry.tech` (and every other host) → internal management app

After DNS and certificates are live, remove the temporary Fly preview host:

```bash
fly secrets set -a sct-web SCT_PUBLIC_HOSTS='sunsetcountry.tech,www.sunsetcountry.tech'
fly deploy -c fly.toml
```

## 6. Email

Real email is off by default (`SCT_EMAIL_METHOD=local` logs to the `sct_data`
volume). To enable it, set your SMTP details yourself so they never enter chat:

```bash
fly secrets set -a sct-web \
  SCT_EMAIL_METHOD=smtp \
  SCT_EMAIL_FROM='support@sunsetcountry.tech' \
  SCT_SMTP_HOST='<your-smtp-host>' \
  SCT_SMTP_PORT='587' \
  SCT_SMTP_USER='<your-smtp-user>' \
  SCT_SMTP_PASSWORD='<your-smtp-password>' \
  SCT_SMTP_USE_TLS='1'
```

## 7. Verify

```bash
curl -s https://sct-web.fly.dev/health
curl -s -o /dev/null -w '%{http_code}\n' https://sunsetcountry.tech/
curl -s -o /dev/null -w '%{http_code}\n' https://app.sunsetcountry.tech/login
```

Expected: `{"status":"ok","service":"sct"}` and `200` for both pages.

## Cost and limitations

Fly bills for always-on Machines and volumes. `min_machines_running = 1` keeps
the app responsive but incurs ongoing cost. Hnry remains a manual/sync-log
workflow until real credentials are configured; nothing is marked paid
automatically. Back up the MySQL volume with `mysqldump` before any migration.
