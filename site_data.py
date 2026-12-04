"""Data access for the public website, enquiry pipeline and customer portal.

All functions accept the shared MySQLConnection from ``db.get_connection()``.
They never import the HTTP layer, so they can be used from routes and tests.
"""
import hashlib
import secrets
import uuid

import db


# --- Site settings --------------------------------------------------------- #
def settings_map(conn):
    rows = conn.execute("SELECT setting_key, setting_value FROM site_settings").fetchall()
    return {r["setting_key"]: r["setting_value"] or "" for r in rows}


def setting(conn, key, default=""):
    row = conn.execute(
        "SELECT setting_value FROM site_settings WHERE setting_key = %s", (key,)
    ).fetchone()
    return (row["setting_value"] if row and row["setting_value"] is not None else default)


def set_setting(conn, key, value, label=None):
    now = db.now_iso()
    existing = conn.execute(
        "SELECT id FROM site_settings WHERE setting_key = %s", (key,)
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE site_settings SET setting_value = %s, updated_at = %s WHERE id = %s",
            (value, now, existing["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO site_settings (setting_key, setting_label, setting_value, updated_at)"
            " VALUES (%s, %s, %s, %s)",
            (key, label or key.replace("_", " ").title(), value, now),
        )
    conn.commit()


# --- Service pages --------------------------------------------------------- #
def service_pages(conn, published_only=True):
    sql = "SELECT * FROM service_pages"
    if published_only:
        sql += " WHERE is_published = 1"
    sql += " ORDER BY sort_order, title"
    return conn.execute(sql).fetchall()


def service_page(conn, slug):
    return conn.execute(
        "SELECT * FROM service_pages WHERE slug = %s AND is_published = 1", (slug,)
    ).fetchone()


def service_page_by_id(conn, page_id):
    return conn.execute("SELECT * FROM service_pages WHERE id = %s", (page_id,)).fetchone()


_SVC_FIELDS = (
    "slug", "title", "short_description", "overview", "common_problems",
    "what_includes", "what_to_expect", "faq", "meta_title", "meta_description",
    "is_published", "sort_order",
)


def save_service_page(conn, fields):
    now = db.now_iso()
    values = [fields.get(k) or "" for k in _SVC_FIELDS]
    values[0] = (values[0] or "").strip().lower().replace(" ", "-")
    page_id = fields.get("id")
    if page_id:
        sets = ", ".join("%s = %%s" % k for k in _SVC_FIELDS)
        conn.execute(
            "UPDATE service_pages SET %s, updated_at = %%s WHERE id = %%s" % sets,
            values + [now, page_id],
        )
    else:
        conn.execute(
            "INSERT INTO service_pages (%s, updated_at) VALUES (%s, %%s)"
            % (", ".join(_SVC_FIELDS), ", ".join(["%s"] * len(_SVC_FIELDS))),
            values + [now],
        )
        page_id = db._last_insert_id(conn)
    conn.commit()
    return page_id


def delete_service_page(conn, page_id):
    conn.execute("DELETE FROM service_pages WHERE id = %s", (page_id,))
    conn.commit()


# --- FAQs ------------------------------------------------------------------ #
def faqs(conn, published_only=True, category=None):
    sql = "SELECT * FROM faqs WHERE 1=1"
    params = []
    if published_only:
        sql += " AND is_published = 1"
    if category:
        sql += " AND category = %s"
        params.append(category)
    sql += " ORDER BY sort_order, id"
    return conn.execute(sql, params).fetchall()


def faq_by_id(conn, faq_id):
    return conn.execute("SELECT * FROM faqs WHERE id = %s", (faq_id,)).fetchone()


def save_faq(conn, fields):
    now = db.now_iso()
    vals = [
        fields.get("question") or "", fields.get("answer") or "",
        fields.get("category") or "General",
        int(fields.get("sort_order") or 0),
        1 if str(fields.get("is_published", "1")) in ("1", "on", "true", "yes") else 0,
    ]
    if fields.get("id"):
        conn.execute(
            "UPDATE faqs SET question=%s, answer=%s, category=%s, sort_order=%s,"
            " is_published=%s, updated_at=%s WHERE id=%s",
            vals + [now, fields["id"]],
        )
    else:
        conn.execute(
            "INSERT INTO faqs (question, answer, category, sort_order, is_published, updated_at)"
            " VALUES (%s,%s,%s,%s,%s,%s)", vals + [now],
        )
    conn.commit()


def delete_faq(conn, faq_id):
    conn.execute("DELETE FROM faqs WHERE id = %s", (faq_id,))
    conn.commit()


# --- Service areas --------------------------------------------------------- #
def service_areas(conn, active_only=True):
    sql = "SELECT * FROM service_areas"
    if active_only:
        sql += " WHERE is_active = 1"
    sql += " ORDER BY sort_order, name"
    return conn.execute(sql).fetchall()


def area_by_id(conn, area_id):
    return conn.execute("SELECT * FROM service_areas WHERE id = %s", (area_id,)).fetchone()


def save_area(conn, fields):
    vals = [
        fields.get("name") or "", fields.get("description") or "",
        1 if str(fields.get("is_primary", "0")) in ("1", "on", "true", "yes") else 0,
        1 if str(fields.get("is_active", "1")) in ("1", "on", "true", "yes") else 0,
        int(fields.get("sort_order") or 0),
    ]
    if fields.get("id"):
        conn.execute(
            "UPDATE service_areas SET name=%s, description=%s, is_primary=%s,"
            " is_active=%s, sort_order=%s WHERE id=%s", vals + [fields["id"]],
        )
    else:
        conn.execute(
            "INSERT INTO service_areas (name, description, is_primary, is_active, sort_order)"
            " VALUES (%s,%s,%s,%s,%s)", vals,
        )
    conn.commit()


def delete_area(conn, area_id):
    conn.execute("DELETE FROM service_areas WHERE id = %s", (area_id,))
    conn.commit()


# --- Editable static pages ------------------------------------------------- #
def website_page(conn, slug):
    return conn.execute(
        "SELECT * FROM website_pages WHERE slug = %s AND is_published = 1", (slug,)
    ).fetchone()


def website_pages(conn):
    return conn.execute("SELECT * FROM website_pages ORDER BY slug").fetchall()


def save_website_page(conn, fields):
    now = db.now_iso()
    vals = [
        fields.get("slug") or "", fields.get("title") or "", fields.get("body") or "",
        fields.get("meta_title") or "", fields.get("meta_description") or "",
        1 if str(fields.get("is_published", "1")) in ("1", "on", "true", "yes") else 0,
    ]
    if fields.get("id"):
        conn.execute(
            "UPDATE website_pages SET slug=%s, title=%s, body=%s, meta_title=%s,"
            " meta_description=%s, is_published=%s, updated_at=%s WHERE id=%s",
            vals + [now, fields["id"]],
        )
    else:
        conn.execute(
            "INSERT INTO website_pages (slug, title, body, meta_title, meta_description,"
            " is_published, updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s)", vals + [now],
        )
    conn.commit()


# --- Homepage content blocks ---------------------------------------------- #
def content_blocks(conn):
    return {r["block_key"]: r for r in conn.execute("SELECT * FROM content_blocks").fetchall()}


def content_block(conn, key):
    return conn.execute(
        "SELECT * FROM content_blocks WHERE block_key = %s", (key,)
    ).fetchone()


def save_content_block(conn, fields):
    now = db.now_iso()
    vals = [
        fields.get("title") or "", fields.get("body") or "",
        fields.get("cta_label") or "", fields.get("cta_url") or "",
        fields.get("image_url") or "",
    ]
    conn.execute(
        "UPDATE content_blocks SET title=%s, body=%s, cta_label=%s, cta_url=%s,"
        " image_url=%s, updated_at=%s WHERE block_key=%s",
        vals + [now, fields.get("block_key")],
    )
    conn.commit()


# --- Public enquiries ------------------------------------------------------ #
ENQUIRY_FIELDS = (
    "enquiry_ref", "customer_id", "ticket_id", "source", "contact_method",
    "contact_details", "message", "received_at", "first_name", "last_name",
    "email", "phone", "business_name", "enquiry_type", "device_type",
    "device_make", "device_model", "serial_number", "problem_description",
    "urgency", "preferred_service", "preferred_date", "preferred_contact",
    "location_suburb", "consent_privacy", "source_page", "status", "updated_at",
)


def next_enquiry_ref():
    return "ENQ-" + uuid.uuid4().hex[:10].upper()


def save_enquiry(conn, fields):
    fields = dict(fields)
    fields["enquiry_ref"] = fields.get("enquiry_ref") or next_enquiry_ref()
    fields["received_at"] = fields.get("received_at") or db.now_iso()
    fields["updated_at"] = db.now_iso()
    fields["status"] = fields.get("status") or "new"
    values = [fields.get(k) for k in ENQUIRY_FIELDS]
    conn.execute(
        "INSERT INTO enquiries (%s) VALUES (%s)"
        % (", ".join(ENQUIRY_FIELDS), ", ".join(["%s"] * len(ENQUIRY_FIELDS))),
        values,
    )
    conn.commit()
    new_id = db._last_insert_id(conn)
    return new_id, fields["enquiry_ref"]


def enquiry_by_id(conn, enquiry_id):
    return conn.execute("SELECT * FROM enquiries WHERE id = %s", (enquiry_id,)).fetchone()


def enquiry_by_ref(conn, ref):
    return conn.execute("SELECT * FROM enquiries WHERE enquiry_ref = %s", (ref,)).fetchone()


def enquiries_list(conn, status=None, search="", limit=200):
    sql = "SELECT * FROM enquiries WHERE 1=1"
    params = []
    if status:
        sql += " AND status = %s"
        params.append(status)
    if search:
        sql += " AND (first_name LIKE %s OR last_name LIKE %s OR email LIKE %s OR enquiry_ref LIKE %s)"
        params += ["%" + search + "%"] * 4
    sql += " ORDER BY id DESC LIMIT %s"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def set_enquiry_status(conn, enquiry_id, status, notes=None):
    conn.execute(
        "UPDATE enquiries SET status = %s, staff_notes = COALESCE(%s, staff_notes),"
        " updated_at = %s WHERE id = %s",
        (status, notes, db.now_iso(), enquiry_id),
    )
    conn.commit()


def link_enquiry_ticket(conn, enquiry_id, ticket_id):
    conn.execute(
        "UPDATE enquiries SET ticket_id = %s, updated_at = %s WHERE id = %s",
        (ticket_id, db.now_iso(), enquiry_id),
    )
    conn.commit()


# --- Customer portal accounts --------------------------------------------- #
def account_by_email(conn, email):
    return conn.execute(
        "SELECT * FROM customer_accounts WHERE lower(email) = lower(%s)", (email,)
    ).fetchone()


def account_by_customer(conn, customer_id):
    return conn.execute(
        "SELECT * FROM customer_accounts WHERE customer_id = %s", (customer_id,)
    ).fetchone()


def create_customer_account(conn, customer_id, email, password_hash, verified=False):
    token = secrets.token_urlsafe(24)
    conn.execute(
        "INSERT INTO customer_accounts (customer_id, email, password_hash, email_verified,"
        " verification_token, created_at) VALUES (%s,%s,%s,%s,%s,%s)",
        (customer_id, email, password_hash, 1 if verified else 0, token, db.now_iso()),
    )
    conn.commit()
    return token


def update_customer_account(conn, account_id, **fields):
    allowed = {
        "email_verified", "verification_token", "reset_token", "reset_expires",
        "status", "last_login", "password_hash",
    }
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    sets = ", ".join("%s = %%s" % k for k in data)
    conn.execute(
        "UPDATE customer_accounts SET %s WHERE id = %%s" % sets,
        list(data.values()) + [account_id],
    )
    conn.commit()


# --- Secure quote review links -------------------------------------------- #
def create_quote_token(conn, quote_id, purpose="review", ttl_days=30):
    from datetime import datetime, timedelta, timezone

    raw = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    expires = (datetime.now(timezone.utc) + timedelta(days=ttl_days)).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO quote_access_tokens (quote_id, token_hash, purpose, created_at, expires_at)"
        " VALUES (%s,%s,%s,%s,%s)",
        (quote_id, digest, purpose, db.now_iso(), expires),
    )
    conn.commit()
    return raw


def quote_token_lookup(conn, raw_token):
    if not raw_token:
        return None
    digest = hashlib.sha256(raw_token.encode()).hexdigest()
    return conn.execute(
        "SELECT * FROM quote_access_tokens WHERE token_hash = %s", (digest,)
    ).fetchone()


def mark_quote_token_used(conn, token_id):
    conn.execute(
        "UPDATE quote_access_tokens SET used_at = %s WHERE id = %s", (db.now_iso(), token_id)
    )
    conn.commit()


# --- Notifications & consent ---------------------------------------------- #
def add_notification(conn, recipient, template_key, subject="", body="",
                     audience="customer", related_type=None, related_id=None,
                     status="queued", channel="email", error=None):
    conn.execute(
        "INSERT INTO notifications (recipient, audience, channel, template_key, subject, body,"
        " status, related_type, related_id, error, created_at)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (recipient, audience, channel, template_key, subject, body, status,
         related_type, related_id, error, db.now_iso()),
    )
    conn.commit()
    return db._last_insert_id(conn)


def notifications_list(conn, limit=100):
    return conn.execute(
        "SELECT * FROM notifications ORDER BY id DESC LIMIT %s", (limit,)
    ).fetchall()


def add_consent(conn, consent_type, wording, email=None, customer_id=None,
                channel=None, session_ref=None, ip_hash=None):
    conn.execute(
        "INSERT INTO consent_records (customer_id, email, consent_type, wording, channel,"
        " session_ref, ip_hash, recorded_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
        (customer_id, email, consent_type, wording, channel, session_ref, ip_hash, db.now_iso()),
    )
    conn.commit()


# --- Brand assets (stored in DB so they survive redeploys) ---------------- #
def save_asset(conn, asset_key, filename, mime_type, data):
    conn.execute(
        "INSERT INTO site_assets (asset_key, filename, mime_type, data, updated_at)"
        " VALUES (%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE"
        " filename = VALUES(filename), mime_type = VALUES(mime_type),"
        " data = VALUES(data), updated_at = VALUES(updated_at)",
        (asset_key, filename, mime_type, data, db.now_iso()),
    )
    conn.commit()


def asset(conn, asset_key):
    return conn.execute(
        "SELECT * FROM site_assets WHERE asset_key = %s", (asset_key,)
    ).fetchone()


def delete_asset(conn, asset_key):
    conn.execute("DELETE FROM site_assets WHERE asset_key = %s", (asset_key,))
    conn.commit()


# --- Mail log -------------------------------------------------------------- #
def save_email_message(conn, fields):
    conn.execute(
        "INSERT INTO email_messages (message_id, direction, from_email, to_email, subject,"
        " body, ticket_id, customer_id, status, error, created_at)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (
            fields.get("message_id"), fields.get("direction", "inbound"),
            fields.get("from_email"), fields.get("to_email"), fields.get("subject"),
            fields.get("body"), fields.get("ticket_id"), fields.get("customer_id"),
            fields.get("status", "pending"), fields.get("error"), db.now_iso(),
        ),
    )
    conn.commit()


def email_message_by_id(conn, message_id):
    return conn.execute(
        "SELECT * FROM email_messages WHERE message_id = %s", (message_id,)
    ).fetchone() if message_id else None


def email_messages(conn, limit=100):
    return conn.execute(
        "SELECT * FROM email_messages ORDER BY id DESC LIMIT %s", (limit,)
    ).fetchall()


def mark_email_status(conn, row_id, status):
    conn.execute(
        "UPDATE email_messages SET status = %s WHERE id = %s", (status, row_id)
    )
    conn.commit()


# --- Administrator-editable mail settings --------------------------------- #
def mail_settings_map(conn):
    rows = conn.execute("SELECT setting_key, setting_value FROM mail_settings").fetchall()
    return {r["setting_key"]: (r["setting_value"] or "") for r in rows}


def set_mail_setting(conn, key, value):
    conn.execute(
        "INSERT INTO mail_settings (setting_key, setting_value, updated_at) VALUES (%s,%s,%s)"
        " ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value), updated_at = VALUES(updated_at)",
        (key, value, db.now_iso()),
    )
    conn.commit()


def delete_mail_setting(conn, key):
    conn.execute("DELETE FROM mail_settings WHERE setting_key = %s", (key,))
    conn.commit()
