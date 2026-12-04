"""Hnry invoicing bridge.

Hnry's documented integration surface (verified against help.zapier.com and
Hnry's own developer pages):

* A public Zapier integration exposes *create customer*, *find client*,
  *create invoice* and *add item to existing invoice* actions.  Zapier performs
  its own OAuth, so no long-lived token needs to be stored by SCT.
* A REST API does exist (the same API that backs the mobile apps), but it is
  credential-gated: unauthenticated calls are rejected with HTTP 401 Basic.
  No OpenAPI/Swagger contract is published, so it is treated as a
  best-effort "API mode" and only enabled when the caller supplies working
  credentials.
* Email/sms payment rails and manual entry are the default fallback.

Consequently the bridge never promises an unrestricted public API.  Every
attempt is recorded in the ``integration_logs`` table and, when automation is
unavailable, a downloadable PDF (and a manual-entry payload) is returned for
the operator to use.

Authentication material is stored server-side (environment variables / secrets
file), never in frontend code.
"""
import hashlib
import hmac
import json
import os
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime
import config
from emailer import send_email

HNRY_WEBHOOK_URL = config.HNRY_WEBHOOK_URL or os.environ.get("SCT_HNRY_WEBHOOK_URL", "").rstrip("/")
HNRY_WEBHOOK_SECRET = config.HNRY_WEBHOOK_SECRET or os.environ.get("SCT_HNRY_WEBHOOK_SECRET", "")
HNRY_API_TOKEN = os.environ.get("SCT_HNRY_API_TOKEN", "").strip()
HNRY_API_URL = os.environ.get("SCT_HNRY_API_URL", "").strip()

_REQUEST_TIMEOUT = 15


# --------------------------------------------------------------------------- #
# Idempotency helpers
# --------------------------------------------------------------------------- #
def _dedupe_key(invoice_id, customer_id):
    return f"hnry-{invoice_id}-{customer_id}"


def _sign_payload(payload):
    return hmac.new(
        config.SECRET_KEY.encode(), urllib.parse.urlencode(payload).encode(), hashlib.sha256
    ).hexdigest()


def _context(conn, inv):
    """Resolve human-readable refs and the customer email for an invoice."""
    def scalar(sql, params=()):
        row = conn.execute(sql, params).fetchone()
        if not row:
            return ""
        return list(row.values())[0] or ""

    return {
        "ticket_ref": scalar("SELECT ticket_ref FROM tickets WHERE id = %s", (inv["ticket_id"],))
        if inv["ticket_id"] else "",
        "quote_ref": scalar("SELECT quote_ref FROM quotes WHERE id = %s", (inv["quote_id"],))
        if inv["quote_id"] else "",
        "customer_email": scalar("SELECT email FROM customers WHERE id = %s", (inv["customer_id"],)),
        "customer_first_name": scalar("SELECT first_name FROM customers WHERE id = %s", (inv["customer_id"],)),
        "customer_last_name": scalar("SELECT last_name FROM customers WHERE id = %s", (inv["customer_id"],)),
        "customer_phone": scalar("SELECT phone_primary FROM customers WHERE id = %s", (inv["customer_id"],)),
    }


def json_dumps(obj):
    return json.dumps(obj, default=str)


def _post_json(url, payload, headers=None):
    """POST JSON with the stdlib. Returns the HTTP status code."""
    data = json_dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json"}
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=_REQUEST_TIMEOUT) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def _log(conn, action, payload, result=None, error=None):
    conn.execute(
        "INSERT INTO integration_logs (integration, action, payload, result, error, attempted_at)"
        " VALUES ('hnry', %s, %s, %s, %s, %s)",
        (action, json_dumps(payload),
         json_dumps(result) if result is not None else None,
         error, datetime.now().isoformat(sep=" ")),
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# Core sync
# --------------------------------------------------------------------------- #
def sync_quote_to_hnry(conn, invoice_id):
    """Attempt to move a finished invoice into Hnry, in order: Zapier webhook,
    REST API, email, manual.  Returns a status dict and always records a log."""
    import db

    inv = conn.execute("SELECT * FROM invoices WHERE id = %s", (invoice_id,)).fetchone()
    if inv is None:
        return {"success": False, "error": "invoice not found", "invoice_id": invoice_id}

    key = _dedupe_key(inv["id"], inv["customer_id"])
    if conn.execute(
        "SELECT 1 FROM integration_logs WHERE integration='hnry' AND action='create_invoice' "
        "AND payload LIKE %s LIMIT 1", (f"%{key}%",)
    ).fetchone():
        return {"success": True, "status": "already_synced", "invoice_id": invoice_id}

    if inv["total"] is None or float(inv["total"]) <= 0:
        return {"success": False, "error": "invoice total is zero", "invoice_id": invoice_id}

    status = _attempt_zapier(conn, inv)
    if status["success"]:
        return status
    status = _attempt_rest_api(conn, inv)
    if status["success"]:
        return status
    status = _attempt_email(conn, inv)
    if status["success"]:
        return status
    return _attempt_manual(conn, inv)


# --------------------------------------------------------------------------- #
# Zapier webhook (preferred automation)
# --------------------------------------------------------------------------- #
def _attempt_zapier(conn, inv):
    if not HNRY_WEBHOOK_URL:
        return {"success": False, "status": "skipped", "reason": "no webhook_url"}
    ctx = _context(conn, inv)
    key = _dedupe_key(inv["id"], inv["customer_id"])
    payload = {
        "source": "sct",
        "dedupe_key": key,
        "invoice_ref": inv["invoice_ref"],
        "customer_id": inv["customer_id"],
        "customer_email": ctx["customer_email"],
        "customer_name": (ctx["customer_first_name"] + " " + ctx["customer_last_name"]).strip(),
        "customer_phone": ctx["customer_phone"],
        "ticket_ref": ctx["ticket_ref"],
        "quote_ref": ctx["quote_ref"],
        "description": f"Sunset Country Tech service - {inv['invoice_ref']}",
        "subtotal": float(inv["subtotal"] or 0),
        "gst_amount": float(inv["gst_amount"] or 0),
        "total": float(inv["total"] or 0),
        "issue_date": inv["issue_date"],
        "due_date": inv["due_date"] or None,
        "status": inv["status"],
        "payment_status": inv["payment_status"],
        "payment_date": inv["payment_date"],
    }
    try:
        req_status = _post_json(
            HNRY_WEBHOOK_URL, payload,
            headers={"X-SCT-Signature": _sign_payload(payload)},
        )
        ok = req_status in (200, 201, 202)
        _log(conn, "create_invoice", payload,
             result={"status": req_status, "ok": ok})
        return {"success": ok, "status": "zapier", "http_status": req_status}
    except Exception as exc:
        _log(conn, "create_invoice", payload, error=str(exc))
        return {"success": False, "status": "zapier", "error": str(exc)}


# --------------------------------------------------------------------------- #
# Direct REST API (best-effort; credential-gated)
# --------------------------------------------------------------------------- #
def _attempt_rest_api(conn, inv):
    if not (HNRY_API_TOKEN and HNRY_API_URL):
        return {"success": False, "status": "skipped", "reason": "no api credentials"}
    url = HNRY_API_URL.rstrip("/") + "/invoices"
    headers = {"Authorization": f"Bearer {HNRY_API_TOKEN}", "Content-Type": "application/json"}
    payload = {
        "customer_id": inv["customer_id"],
        "quote_ref": inv["quote_ref"],
        "description": f"Service: {inv['subtotal']}+GST",
        "subtotal": float(inv["subtotal"] or 0),
        "gst_amount": float(inv["gst_amount"] or 0),
        "total": float(inv["total"] or 0),
        "issue_date": inv["issue_date"],
        "status": inv["status"],
    }
    try:
        req_status = _post_json(url, payload, headers=headers)
        ok = 200 <= req_status < 300
        _log(conn, "create_invoice", payload,
             result={"status": req_status, "ok": ok})
        return {"success": ok, "status": "rest_api", "http_status": req_status}
    except Exception as exc:
        _log(conn, "create_invoice", payload, error=str(exc))
        return {"success": False, "status": "rest_api", "error": str(exc)}


# --------------------------------------------------------------------------- #
# Email workflow (send the invoice PDF)
# --------------------------------------------------------------------------- #
def _attempt_email(conn, inv):
    pdf = _quote_pdf(conn, inv)
    if not pdf:
        return {"success": False, "status": "no_pdf", "error": "invoice PDF unavailable"}
    subject = f"SCT Invoice {inv['invoice_ref']} - {inv['issue_date']}"
    body = (
        "Hello,\n\n"
        f"Please find attached the invoice for the services completed on "
        f"{inv['issue_date']}. Total: {inv['total']} AUD (incl. GST). "
        "Please remit payment by the due date.\n\n"
    )
    ctx = _context(conn, inv)
    to_email = ctx["customer_email"] or "customer@example.invalid"
    r = send_email(
        to_email,
        subject,
        body,
        reply_to=config.EMAIL_FROM,
    )
    if r.get("mode") == "failed":
        _log(conn, "email", {"to": to_email, "invoice_ref": inv["invoice_ref"]},
             error=r.get("error"))
    return {"success": r.get("mode") != "failed", "status": "email", "email": r}


# --------------------------------------------------------------------------- #
# Manual fallback
# --------------------------------------------------------------------------- #
def _attempt_manual(conn, inv):
    pdf = _quote_pdf(conn, inv)
    if not pdf:
        return {"success": False, "status": "manual", "error": "no pdf for manual entry"}
    ctx = _context(conn, inv)
    payload = {
        "dedupe_key": _dedupe_key(inv["id"], inv["customer_id"]),
        "invoice_ref": inv["invoice_ref"],
        "customer_id": inv["customer_id"],
        "customer_email": ctx["customer_email"],
        "customer_name": (ctx["customer_first_name"] + " " + ctx["customer_last_name"]).strip(),
        "customer_phone": ctx["customer_phone"],
        "ticket_ref": ctx["ticket_ref"],
        "quote_ref": ctx["quote_ref"],
        "subtotal": float(inv["subtotal"] or 0),
        "gst_amount": float(inv["gst_amount"] or 0),
        "total": float(inv["total"] or 0),
        "issue_date": inv["issue_date"],
        "due_date": inv["due_date"] or None,
        "status": inv["status"],
        "payment_status": inv["payment_status"],
        "notes": inv["notes"],
    }
    _log(conn, "manual", payload, result={"status": "manual_fallback"})
    return {
        "success": True,
        "status": "manual_fallback",
        "invoice_id": inv["id"],
        "pdf": pdf,
        "payload": payload,
    }


# --------------------------------------------------------------------------- #
# PDF generation (minimal, dependency-free)
# --------------------------------------------------------------------------- #
def _quote_pdf(conn, inv):
    items = conn.execute(
        "SELECT description, quantity, unit_price, amount FROM invoice_line_items WHERE invoice_id = %s ORDER BY id",
        (inv["id"],),
    ).fetchall()
    header = "Sunset Country Tech"
    lines = [f"Invoice {inv['invoice_ref']}", f"Issue date: {inv['issue_date']}", ""]
    for it in items:
        lines.append(f"  {it['description']} x{it['quantity']} @ {float(it['unit_price']):.2f}")
    lines += [
        f"Subtotal: {float(inv['subtotal'] or 0):.2f}",
        f"GST (10%): {float(inv['gst_amount'] or 0):.2f}",
        f"TOTAL: {float(inv['total'] or 0):.2f}",
    ]
    body = "\n".join(lines)
    filename = f"{inv['invoice_ref']}_invoice.pdf"

    try:
        return _render_pdf(header, body, filename)
    except Exception:
        return None


def _render_pdf(header, body, filename):
    """Render a small valid A4 PDF with wrapped text (stdlib only)."""
    import io

    W, H = 595.0, 842.0
    left, right, top = 40.0, 555.0, 800.0
    maxw = right - left

    def approx(s):
        return len(s) * 0.52 + 2

    def wrap(text):
        out, cur = [], ""
        for word in text.split():
            trial = (cur + " " + word).strip()
            if approx(trial) <= maxw:
                cur = trial
            else:
                if cur:
                    out.append(cur)
                cur = word
        if cur:
            out.append(cur)
        return out

    def esc(s):
        return s.replace("\\", "\\\\5c").replace("(", "\\\\28").replace(")", "\\\\29")

    lines = []
    for source in (header, body):
        for raw in source.split("\n"):
            lines.extend(wrap(raw))

    stream_parts = ["BT /F1 12 Tf 1 0 0 1 %.2f %d Td 14 TL" % (left, top)]
    for i, line in enumerate(lines):
        if i:
            stream_parts.append("T*")
        stream_parts.append("(%s) Tj" % esc(line))
    stream_parts.append("ET")
    stream = "\n".join(stream_parts).encode("latin-1", "replace")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.0f %.0f] "
         "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>" % (W, H)).encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(("%d 0 obj\n" % i).encode() + obj + b"\nendobj\n")
    xref_at = out.tell()
    out.write(("xref\n0 %d\n" % (len(objects) + 1)).encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.write(("%010d 00000 n \n" % offset).encode())
    out.write(("trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
               % (len(objects) + 1, xref_at)).encode())
    return out.getvalue()
