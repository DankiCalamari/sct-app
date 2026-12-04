"""Mail delivery and inbox polling for SCT.

Sending is SMTP; inbound replies are read over IMAP. Local mode is retained
only for development/testing so no real mail is sent without configuration.
"""
import hashlib
import imaplib
import os
import re
import smtplib
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import make_msgid, parseaddr
from datetime import datetime, timezone

import config

EMAIL_DIR = os.path.join(config.PROJECT_ROOT, "data", "emails")

# Keys that can be edited in the internal dashboard, with their env fallbacks.
_MAIL_KEYS = {
    "email_method": config.EMAIL_METHOD,
    "email_from": config.EMAIL_FROM,
    "email_reply_to": config.EMAIL_REPLY_TO or config.EMAIL_FROM,
    "smtp_host": config.SMTP_HOST,
    "smtp_port": str(config.SMTP_PORT),
    "smtp_user": config.SMTP_USER,
    "smtp_password": config.SMTP_PASSWORD,
    "smtp_use_tls": "1" if config.SMTP_USE_TLS else "0",
    "smtp_security": config.SMTP_SECURITY,
    "imap_enabled": "1" if config.IMAP_ENABLED else "0",
    "imap_host": config.IMAP_HOST,
    "imap_port": str(config.IMAP_PORT),
    "imap_user": config.IMAP_USER,
    "imap_password": config.IMAP_PASSWORD,
    "imap_use_ssl": "1" if config.IMAP_USE_SSL else "0",
    "imap_mailbox": config.IMAP_MAILBOX,
    "imap_poll_seconds": str(config.IMAP_POLL_SECONDS),
}


def mail_config():
    """Dashboard settings override environment defaults."""
    values = dict(_MAIL_KEYS)
    try:
        import db
        import site_data
        conn = db.get_connection()
        try:
            stored = site_data.mail_settings_map(conn)
        finally:
            conn.close()
        for key in values:
            if stored.get(key):
                values[key] = stored[key]
    except Exception:
        pass
    return values


def _smtp_connection(cfg):
    host = cfg["smtp_host"]
    port = int(cfg["smtp_port"] or 587)
    security = cfg.get("smtp_security") or ("starttls" if cfg.get("smtp_use_tls") == "1" else "none")
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=20)
    else:
        server = smtplib.SMTP(host, port, timeout=20)
        if security == "starttls":
            server.starttls()
    if cfg.get("smtp_user"):
        server.login(cfg["smtp_user"], cfg["smtp_password"])
    return server


def _ensure_email_dir():
    os.makedirs(EMAIL_DIR, exist_ok=True)


def _record_outbound(message_id, to, subject, body, error=None):
    """Best-effort copy of an outgoing message into the mail log."""
    try:
        import db
        import site_data
        conn = db.get_connection()
        try:
            site_data.save_email_message(conn, {
                "message_id": message_id,
                "direction": "outbound",
                "from_email": config.EMAIL_FROM,
                "to_email": to,
                "subject": subject,
                "body": body,
                "status": "failed" if error else "sent",
                "error": error,
            })
        finally:
            conn.close()
    except Exception:
        pass


def send_email(to, subject, body, reply_to=None):
    """Send via SMTP. Returns a record describing what was done."""
    cfg = mail_config()
    sender = cfg["email_from"]
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Reply-To"] = reply_to or cfg["email_reply_to"] or sender
    message_id = make_msgid(domain=(sender.split("@")[-1] or "localhost"))
    msg["Message-ID"] = message_id
    msg.set_content(body)

    if cfg["email_method"] == "smtp" and cfg["smtp_host"]:
        try:
            server = _smtp_connection(cfg)
            server.send_message(msg)
            server.quit()
        except Exception as exc:
            result = {"mode": "failed", "error": str(exc), "to": to, "subject": subject}
            _record_outbound(message_id, to, subject, body, result["error"])
            return result
        _record_outbound(message_id, to, subject, body)
        return {"mode": "sent", "to": to, "subject": subject, "message_id": message_id}

    _ensure_email_dir()
    import uuid
    filename = os.path.join(
        EMAIL_DIR,
        f"mail_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8]}.txt",
    )
    with open(filename, "w", encoding="utf-8") as fh:
        fh.write(f"To: {to}\nSubject: {subject}\n\n{body}")
    return {"mode": "logged", "to": to, "subject": subject, "filename": filename}


def _body_of(message):
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                return part.get_payload(decode=True).decode("utf-8", "replace")
        return ""
    return message.get_payload(decode=True).decode("utf-8", "replace")


def poll_inbox():
    """Poll IMAP once and import unseen replies into the mail log.

    Messages are de-duplicated by Message-ID. A ticket reference in the
    subject (TKT-... or ENQ-...) links the reply to that ticket.
    """
    cfg = mail_config()
    if cfg["imap_enabled"] != "1" or not cfg["imap_host"] or not cfg["imap_user"]:
        return {"processed": 0, "error": "IMAP not configured"}
    import db
    import site_data

    processed = 0
    conn = None
    mailbox = None
    try:
        cls = imaplib.IMAP4_SSL if cfg["imap_use_ssl"] == "1" else imaplib.IMAP4
        mailbox = cls(cfg["imap_host"], int(cfg["imap_port"] or 993), timeout=30)
        mailbox.login(cfg["imap_user"], cfg["imap_password"])
        mailbox.select(cfg["imap_mailbox"] or "INBOX")
        _, numbers = mailbox.search(None, "UNSEEN")
        conn = db.get_connection()
        for raw_number in (numbers[0] or b"").split():
            number = raw_number.decode() if isinstance(raw_number, bytes) else str(raw_number)
            try:
                _, data = mailbox.fetch(number, "(RFC822)")
                raw = data[0][1] if data and isinstance(data[0], tuple) and len(data[0]) > 1 else None
                if not raw:
                    continue
                message = BytesParser(policy=policy.default).parsebytes(raw)
                message_id = message.get("Message-ID")
                if not message_id:
                    digest = hashlib.sha256(
                        ((message.get("Subject") or "") + (message.get("From") or "")).encode()
                    ).hexdigest()
                    message_id = f"<{digest}@generated>"
                if site_data.email_message_by_id(conn, message_id):
                    mailbox.store(number, "+FLAGS", "\\Seen")
                    continue
                sender = parseaddr(message.get("From") or "")[1]
                subject = message.get("Subject") or "(no subject)"
                ticket_id = None
                match = re.search(r"(TKT|ENQ)-[A-Z0-9]+", subject, re.I)
                if match:
                    ticket = conn.execute(
                        "SELECT id FROM tickets WHERE ticket_ref = %s", (match.group(0),)
                    ).fetchone()
                    ticket_id = ticket["id"] if ticket else None
                customer = conn.execute(
                    "SELECT id FROM customers WHERE lower(email) = lower(%s)", (sender,)
                ).fetchone() if sender else None
                site_data.save_email_message(conn, {
                    "message_id": message_id,
                    "direction": "inbound",
                    "from_email": sender,
                    "to_email": cfg["imap_user"],
                    "subject": subject,
                    "body": _body_of(message)[:20000],
                    "ticket_id": ticket_id,
                    "customer_id": customer["id"] if customer else None,
                    "status": "pending",
                })
                mailbox.store(number, "+FLAGS", "\\Seen")
                processed += 1
            except Exception as exc:  # keep polling other messages
                if conn:
                    site_data.add_notification(
                        conn, config.IMAP_USER, "imap_message_error", "IMAP import failed",
                        str(exc), audience="staff", status="failed", error=str(exc),
                    )
        return {"processed": processed}
    except Exception as exc:
        return {"processed": processed, "error": str(exc)}
    finally:
        if conn:
            conn.close()
        if mailbox:
            try:
                mailbox.close()
                mailbox.logout()
            except Exception:
                pass


def test_smtp(to, cfg=None):
    """Send a short test message using the current settings."""
    cfg = cfg or mail_config()
    if not cfg["smtp_host"]:
        return {"ok": False, "error": "SMTP host is empty."}
    msg = EmailMessage()
    msg["From"] = cfg["email_from"]
    msg["To"] = to
    msg["Subject"] = "Sunset Country Tech — SMTP test"
    msg["Message-ID"] = make_msgid(domain=(cfg["email_from"].split("@")[-1] or "localhost"))
    msg.set_content("This is a test message from the SCT internal app.")
    try:
        server = _smtp_connection(cfg)
        server.send_message(msg)
        server.quit()
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def test_imap(cfg=None):
    """Open, authenticate and select the configured IMAP mailbox."""
    cfg = cfg or mail_config()
    if not cfg["imap_host"]:
        return {"ok": False, "error": "IMAP host is empty."}
    mailbox = None
    try:
        cls = imaplib.IMAP4_SSL if cfg["imap_use_ssl"] == "1" else imaplib.IMAP4
        mailbox = cls(cfg["imap_host"], int(cfg["imap_port"] or 993), timeout=20)
        mailbox.login(cfg["imap_user"], cfg["imap_password"])
        mailbox.select(cfg["imap_mailbox"] or "INBOX")
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        if mailbox:
            try:
                mailbox.close()
                mailbox.logout()
            except Exception:
                pass
