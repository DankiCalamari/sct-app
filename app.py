"""SCT Customer & Service Management System - HTTP application server.

Zero external dependencies (stdlib only). Routing is decorator-driven, templates
use Jinja2, persistence uses MySQL (see ``db.py``).  The app boots with a
single-process, multi-threaded HTTP server; sessions are HMAC-signed cookies.

Run:
    python app.py
"""
import contextvars
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import mimetypes
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from email import policy
from email.parser import BytesParser

import jinja2

import auth
import config
import db as db_mod
from emailer import send_email

BASE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(BASE, "templates")
STATIC_DIR = os.path.join(BASE, "static")

env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATE_DIR), autoescape=True)
env.globals["brand"] = {
    "primary": "#20252B", "orange": "#D96C36", "amber": "#F2B544",
    "cream": "#F7F3EA", "green": "#718477",
}

STATUS_COLORS = {
    "new_enquiry": "bg-slate-400 text-white",
    "awaiting_assessment": "bg-blue-100 text-blue-800",
    "awaiting_quote": "bg-amber-100 text-amber-800",
    "awaiting_customer_approval": "bg-purple-100 text-purple-800",
    "approved": "bg-green-100 text-green-800",
    "scheduled": "bg-blue-200 text-blue-800",
    "in_progress": "bg-amber-100 text-amber-800",
    "awaiting_parts": "bg-orange-100 text-orange-800",
    "awaiting_customer": "bg-yellow-100 text-yellow-800",
    "completed": "bg-emerald-100 text-emerald-800",
    "ready_for_collection": "bg-teal-100 text-teal-800",
    "closed": "bg-slate-400 text-white",
    "cancelled": "bg-red-100 text-red-800",
}
PAGINATE = 12
PRIORITY_COLORS = {
    "low": "bg-emerald-100 text-emerald-800",
    "medium": "bg-blue-100 text-blue-800",
    "high": "bg-orange-100 text-orange-800",
    "urgent": "bg-red-100 text-red-800",
}
STATUS_LABELS = {
    "new_enquiry": "New enquiry", "awaiting_assessment": "Awaiting assessment",
    "awaiting_quote": "Awaiting quote", "awaiting_customer_approval": "Awaiting customer approval",
    "approved": "Approved", "scheduled": "Scheduled", "in_progress": "In progress",
    "awaiting_parts": "Awaiting parts", "awaiting_customer": "Awaiting customer",
    "completed": "Completed", "ready_for_collection": "Ready for collection",
    "closed": "Closed", "cancelled": "Cancelled",
}

g = {}
_request_ctx = contextvars.ContextVar("request", default=None)


# --------------------------------------------------------------------------- #
# Request wrapper
# --------------------------------------------------------------------------- #
class Request:
    """Thin, thread-safe view over the raw ``BaseHTTPRequestHandler``."""

    def __init__(self, handler):
        self.handler = handler
        self.method = handler.command
        self.path = handler.path
        self.headers = handler.headers
        self._form = None
        self._json = None
        qs = self.path.split("?", 1)
        self.query = urllib.parse.parse_qs(qs[1] if len(qs) > 1 else "", keep_blank_values=True)

    # -- bodies ------------------------------------------------------------ #
    def _read_bytes(self):
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            n = int(length)
        except (TypeError, ValueError):
            return b""
        return self.handler.rfile.read(n)

    def _read_text(self):
        return self._read_bytes().decode("utf-8", errors="replace")

    @property
    def json(self):
        if self._json is None:
            ctype = self.headers.get("Content-Type", "")
            if "application/json" in ctype:
                try:
                    self._json = json.loads(self._read_text())
                except Exception:
                    self._json = {}
            else:
                self._json = {}
        return self._json

    def _parse_urlencoded(self):
        body = self._read_text()
        return urllib.parse.parse_qs(body, keep_blank_values=True)

    def _parse_multipart(self):
        ctype = self.headers.get("Content-Type", "")
        boundary = None
        if "boundary=" in ctype:
            boundary = ctype.split("boundary=", 1)[1].strip().strip('"')
        if not boundary:
            return self._parse_urlencoded()
        # BytesParser needs MIME headers in the byte stream to recognise the
        # multipart container; the HTTP headers alone are not enough.
        raw = (
            b'Content-Type: multipart/form-data; boundary="' + boundary.encode() + b'"\r\n'
            b'MIME-Version: 1.0\r\n\r\n' + self._read_bytes()
        )
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        fields, files = {}, []
        for part in msg.iter_parts():
            name = part.get_param("name", header="content-disposition")
            fn = part.get_filename()
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if fn:
                files.append({"name": name, "filename": fn, "content": payload or b"",
                              "ctype": ctype})
            elif payload is not None:
                fields.setdefault(name, []).append(payload.decode("utf-8", errors="replace"))
        return {"field": fields, "file": files}

    @property
    def form(self):
        if self._form is None:
            ctype = self.headers.get("Content-Type", "")
            self._form = self._parse_multipart() if "multipart/form-data" in ctype else self._parse_urlencoded()
        return self._form


# --------------------------------------------------------------------------- #
# Session / template helpers
# --------------------------------------------------------------------------- #
def current_request():
    return _request_ctx.get()


def get_session():
    token = request_cookies().get("sct_session")
    return auth.get_session_user(token)


def request_cookies():
    req = current_request()
    raw = req.headers.get("Cookie", "") if req else ""
    out = {}
    for part in raw.split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            out[k] = v
    return out


def set_g_user(user):
    g["user"] = user


def get_g_user():
    user = g.get("user") or {}
    # The session stores the primary key as "user_id"; expose it as "id" too
    # so route handlers that read get_g_user()["id"] work uniformly.
    if user and "id" not in user and "user_id" in user:
        user = dict(user)
        user["id"] = user["user_id"]
    return user


def flash(category, message):
    g.setdefault("flash", []).append({"category": category, "message": message})


def get_flashed():
    out = g.get("flash", [])
    g["flash"] = []
    return out


def redirect(url):
    return {"__redirect__": url}


# Internal templates refer to routes by handler name. This map keeps links
# pointing at the real paths (the old helper produced /customers_list etc.).
NAMED_ROUTES = {
    "dashboard": "/",
    "customers_list": "/customers",
    "customer_new": "/customers/new",
    "customer_detail": "/customers/<cid>",
    "tickets_list": "/tickets",
    "ticket_new": "/tickets/new",
    "ticket_detail": "/tickets/<tid>",
    "appointments_list": "/appointments",
    "appointment_detail": "/appointments",
    "quotes_list": "/quotes",
    "invoices_list": "/invoices",
    "service_records": "/customers/<cid>/service",
    "admin_users": "/admin/users",
    "audit": "/audit",
    "logout": "/logout",
}


def url_for(name, **params):
    if name == "static" and "filename" in params:
        return "/static/" + str(params["filename"])
    path = NAMED_ROUTES.get(name, "/" + name)
    # A zero id is used by "Cancel" / section links that should go to the list.
    if any(str(v) in ("0", "") for v in params.values()):
        if name == "service_records":
            return "/customers"
        return "/" + name.replace("_list", "").replace("_detail", "s")
    for key, value in params.items():
        path = path.replace("<%s>" % key, str(value))
        path = path.replace("<int:%s>" % key, str(value))
    return path


def escape(s):
    if s is None:
        return ""
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&#39;"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def asset_url(key):
    """Return the URL for a database-backed brand asset, or None if unset."""
    conn = db_mod.get_connection()
    try:
        return "/logo/" + key if site_data.asset(conn, key) else None
    except Exception:
        return None
    finally:
        conn.close()


def render(template, **ctx):
    t = env.get_template(template)
    return t.render(
        ctx,
        g=g,
        logo_url=asset_url("logo"),
        favicon_url=asset_url("favicon"),
        escape=escape,
        url_for=url_for,
        STATUS_COLORS=STATUS_COLORS,
        PRIORITY_COLORS=PRIORITY_COLORS,
        STATUS_LABELS=STATUS_LABELS,
        config=config,
        datetime=datetime,
        get_flashed=get_flashed,
        flash=flash,
        flash_list=g.get("flash", []),
    )


def require(*roles):
    def deco(handler):
        def wrapper(req, **params):
            user = get_session()
            if user is None or user["role"] not in roles:
                nxt = urllib.parse.quote(req.path) if req else ""
                return redirect("/login" + (f"?next={nxt}" if nxt else ""))
            set_g_user(user)
            return handler(req, **params)

        return wrapper

    return deco


def admin_required(handler):
    return require("admin")(handler)


def login_required(handler):
    def wrapper(req, **params):
        user = get_session()
        if user is None:
            nxt = urllib.parse.quote(req.path) if req else ""
            return redirect("/login" + (f"?next={nxt}" if nxt else ""))
        set_g_user(user)
        return handler(req, **params)

    return wrapper


def render_result(result):
    if isinstance(result, str):
        return result
    if isinstance(result, dict) and "__redirect__" in result:
        return result
    ctx = dict(result)
    template = ctx.pop("template", "base.html")
    return render(template, **ctx)


# --------------------------------------------------------------------------- #
# Router
# --------------------------------------------------------------------------- #
class Router:
    def __init__(self):
        self.routes = []

    def route(self, path, methods=None):
        methods = methods or ["GET"]

        def deco(fn):
            self.routes.append((path, methods, fn))
            return fn

        return deco

    def match(self, path, method):
        for route_path, methods, fn in self.routes:
            if method in methods:
                m = re.match(re_path(route_path), path)
                if m:
                    params = m.groupdict()
                    # re_path captures <int:name> as a plain string and the
                    # "int" converter type is otherwise ignored, so convert
                    # the declared integer params here. Without this, routes
                    # that format/int-arithmetic the id (e.g. the download
                    # filename) would break on the string value.
                    for key in re.findall(r"<int:([^>]+)>", route_path):
                        if key in params:
                            try:
                                params[key] = int(params[key])
                            except (TypeError, ValueError):
                                pass
                    return fn, params
        return None, {}


def re_path(p):
    def _replace(m):
        param = m.group(1)
        if ":" in param:
            ctype, name = param.split(":", 1)
        else:
            ctype, name = None, param
        if ctype == "path":
            return f"(?P<{name}>.+?)"
        return f"(?P<{name}>[^/]+?)"
    return re.sub(r"<([^>]+)>", _replace, p) + "$"


re_compile = re.compile


# --------------------------------------------------------------------------- #
# HTTP handler
# --------------------------------------------------------------------------- #
class SCTHandler(BaseHTTPRequestHandler):
    server_version = "SCTApp/1.0"

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_HEAD(self):
        self._handle("HEAD")

    def _handle(self, method):
        req = Request(self)
        _request_ctx.set(req)
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        host = (self.headers.get("Host") or "").split(":", 1)[0].strip().lower()
        public_hosts = {h.strip().lower() for h in config.PUBLIC_HOSTS if h.strip()}
        is_public = host in public_hosts
        router = PUBLIC_ROUTER if is_public else ROUTER
        handler, params = router.match(path, method)
        if handler is None:
            if is_public and PUBLIC_HELPERS.get("public_not_found"):
                result = PUBLIC_HELPERS["public_not_found"]()
            else:
                self.send_json(404, {"error": "Not found"})
                return
        else:
            try:
                result = handler(req, **params)
            except Exception as exc:  # noqa: BLE001
                self.send_json(500, {"error": "Internal error", "details": str(exc)})
                return
        if result is None:
            # Response already sent by the handler (e.g. static_file)
            return
        if isinstance(result, tuple) and len(result) == 2:
            # (response, status) from a handler
            payload, status = result
            if isinstance(payload, dict):
                if "__redirect__" in payload:
                    self.send_response(302)
                    self.send_header("Location", payload["__redirect__"])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if "__json__" in payload:
                    self.send_json(200, payload["__json__"])
                    return
            self.send_json(int(status), payload)
            return
        if isinstance(result, dict) and "__raw__" in result:
            raw = result["__raw__"]
            payload = raw if isinstance(raw, bytes) else str(raw).encode("utf-8")
            ctype = str(result.get("__content_type__", "text/plain"))
            self.send_response(int(result.get("__status__", 200)))
            self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") or ctype == "application/xml" else ""))
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", str(result.get("__cache_control__", "public, max-age=3600")))
            if result.get("__content_disposition__"):
                self.send_header("Content-Disposition", str(result["__content_disposition__"]))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if req.method != "HEAD":
                self.wfile.write(payload)
            return
        if isinstance(result, dict):
            cookie = result.get("__cookie__")
            if "__redirect__" in result:
                self.send_response(302)
                if cookie or result.get("__cookie_delete__"):
                    self.send_session_cookie(
                        cookie or "", result.get("__cookie_name__", "sct_session"),
                        bool(result.get("__cookie_delete__")),
                    )
                self.send_header("Location", result["__redirect__"])
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if "__json__" in result:
                self.send_json(200, result["__json__"])
                return
        if isinstance(result, dict) and "__html__" in result:
            self.send_html(str(result["__html__"]), int(result.get("__status__", 200)))
            return
        try:
            self.send_html(render_result(result))
        except Exception as exc:  # noqa: BLE001
            self.send_json(500, {"error": "Render error", "details": str(exc)})

    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=()")

    def send_html(self, html, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html.encode("utf-8"))))
        self._security_headers()
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def send_json(self, status, payload):
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def send_session_cookie(self, token, name="sct_session", delete=False):
        if delete:
            value = f"{name}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        else:
            value = f"{name}={token}; Path=/; HttpOnly; SameSite=Lax"
        self.send_header("Set-Cookie", value)

    def log_message(self, fmt, *args):  # quieter logging
        pass


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #
ROUTER = Router()
PUBLIC_ROUTER = Router()
PUBLIC_HELPERS = {}

@ROUTER.route("/static/<path:filename>", ["GET", "HEAD"])
def static_file(req, filename):
    """Serve static assets with the correct MIME type (CSS/JS) so browsers do not block them."""
    static_dir = STATIC_DIR
    safe_path = os.path.realpath(os.path.join(static_dir, filename))
    if not safe_path.startswith(static_dir):
        return {"error": "Not found"}, 404
    if not os.path.isfile(safe_path):
        return {"error": "Not found"}, 404
    ext = os.path.splitext(safe_path)[1].lower()
    mime = mimetypes.guess_type(safe_path)[0] or "application/octet-stream"
    with open(safe_path, "rb") as f:
        data = f.read()
    req.handler.send_response(200)
    req.handler.send_header("Content-Type", mime)
    req.handler.send_header("Content-Length", len(data))
    req.handler.end_headers()
    if req.method != "HEAD":
        req.handler.wfile.write(data)
    return None


# The public website is registered on its own router. Host-based dispatch in
# SCTHandler._handle selects it; the internal app routes are untouched.
PUBLIC_ROUTER.route("/static/<path:filename>", ["GET", "HEAD"])(static_file)
PUBLIC_HELPERS.update({
    "render": render,
    "redirect": redirect,
    "flash": flash,
    "now": now,
    "request_cookies": request_cookies,
    "current_request": current_request,
    "admin_required": admin_required,
    "login_required": login_required,
    "get_g_user": get_g_user,
})
import ai_branding  # noqa: E402
ai_branding.register(ROUTER, PUBLIC_HELPERS)
import public_site  # noqa: E402
import site_admin  # noqa: E402
import site_data  # noqa: E402

public_site.register(PUBLIC_ROUTER, PUBLIC_HELPERS)
site_admin.register(ROUTER, PUBLIC_HELPERS)


@ROUTER.route("/health", ["GET"])
def health(req):
    """Liveness endpoint for Fly.io and other platform health checks."""
    return {"__json__": {"status": "ok", "service": "sct"}}


PUBLIC_ROUTER.route("/health", ["GET"])(health)


@ROUTER.route("/logo/<key>", ["GET"])
def brand_asset(req, key):
    if key not in ("logo", "favicon"):
        return {"__raw__": b"", "__content_type__": "text/plain", "__status__": 404}
    conn = db_mod.get_connection()
    try:
        row = site_data.asset(conn, key)
    finally:
        conn.close()
    if row is None:
        return {"__raw__": b"", "__content_type__": "text/plain", "__status__": 404}
    return {"__raw__": bytes(row["data"]), "__content_type__": row["mime_type"]}


PUBLIC_ROUTER.route("/logo/<key>", ["GET"])(brand_asset)


@ROUTER.route("/login", ["GET", "POST"])
def login(req):
    if get_session():
        return redirect("/")
    if req.method == "POST":
        email = (req.form.get("email") or [""])[0].strip().lower()
        password = (req.form.get("password") or [""])[0]
        conn = db_mod.get_connection()
        try:
            row = db_mod.user_by_email(conn, email)
            if row and auth.verify_password(password, row["password_hash"]) and row["is_active"]:
                token = auth.create_session(row["id"], row["role"], row["name"])
                auth.seed_local_users(conn)
                return {"__redirect__": "/", "__cookie__": token}
            flash("error", "Invalid email or password.")
        finally:
            conn.close()
        return {"__redirect__": "/login"}
    return {"template": "auth/login.html"}


@ROUTER.route("/logout", ["POST"])
def logout(req):
    token = request_cookies().get("sct_session")
    auth.delete_session(token)
    return {"__redirect__": "/login"}


@ROUTER.route("/", ["GET"])
@login_required
def dashboard(req):
    def qval(key, default=""):
        return (req.query.get(key) or [default])[0]

    conn = db_mod.get_connection()
    try:
        filters = {
            "search": qval("search"), "status": qval("status"),
            "customer_id": qval("customer_id"), "technician": qval("technician"),
            "from": qval("from"), "to": qval("to"),
        }
        try:
            range_days = max(1, min(365, int(qval("range", "30") or 30)))
        except ValueError:
            range_days = 30
        since = (date.today() - timedelta(days=range_days)).isoformat()

        def scalar(sql, params=()):
            row = conn.execute(sql, params).fetchone()
            return list(row.values())[0] if row else 0

        kpi = {
            "total_customers": scalar("SELECT COUNT(*) FROM customers WHERE status != 'archived'"),
            "new_enquiries": scalar("SELECT COUNT(*) FROM tickets WHERE status='new_enquiry'"),
            "active_tickets": scalar(
                "SELECT COUNT(*) FROM tickets WHERE status NOT IN ('completed','closed','cancelled')"),
            "open_jobs": scalar(
                "SELECT COUNT(*) FROM tickets WHERE status IN ('in_progress','awaiting_parts','scheduled')"),
            "awaiting_approval": scalar(
                "SELECT COUNT(*) FROM tickets WHERE status='awaiting_customer_approval'"),
            "upcoming_appointments": scalar(
                "SELECT COUNT(*) FROM appointments "
                "WHERE CONCAT(scheduled_for, ' ', start_time) >= %s AND status NOT IN ('cancelled','no_show')",
                (datetime.now().isoformat(sep=" "),)),
            "outstanding_quotes": scalar(
                "SELECT COUNT(*) FROM quotes WHERE status IN ('sent','viewed')"),
            "unpaid_invoices": scalar(
                "SELECT COUNT(*) FROM invoices WHERE payment_status != 'paid'"),
            "revenue_period": scalar(
                "SELECT COALESCE(SUM(total),0) FROM invoices WHERE payment_status='paid' AND issue_date >= %s",
                (since,)),
            "activity_period": scalar("SELECT COUNT(*) FROM audit_logs WHERE created_at >= %s", (since,)),
            "recent_services": scalar("SELECT COUNT(*) FROM service_records"),
        }
        # Six-month paid revenue series (real data only).
        revenue = []
        today = date.today()
        for i in range(5, -1, -1):
            month = (today.month - 1 - i) % 12 + 1
            year = today.year - ((i + 1 - today.month) // 12) if today.month <= i else today.year
            label = date(year, month, 1).strftime("%b")
            total = scalar(
                "SELECT COALESCE(SUM(total),0) FROM invoices WHERE payment_status='paid' "
                "AND YEAR(issue_date)=%s AND MONTH(issue_date)=%s", (year, month))
            revenue.append({"label": label, "total": float(total or 0)})
        max_revenue = max([r["total"] for r in revenue] + [1])
        for r in revenue:
            r["pct"] = max(3, round(r["total"] / max_revenue * 100)) if r["total"] else 0

        workload = conn.execute(
            "SELECT status, COUNT(*) AS n FROM tickets "
            "WHERE status NOT IN ('closed','cancelled') GROUP BY status ORDER BY n DESC"
        ).fetchall()
        activity = db_mod.audit_logs(conn, limit=8)
        customers = db_mod.customers_list(conn, search=filters["search"], limit=500)
        tickets = db_mod.tickets_list(conn, search=filters["search"], limit=20)
        users = conn.execute("SELECT id, name, role FROM users WHERE is_active=1 ORDER BY role, name").fetchall()
    finally:
        conn.close()
    return {"template": "dashboard.html", "kpi": kpi, "filters": filters,
            "range_days": range_days, "revenue": revenue, "workload": workload,
            "activity": activity, "customers": customers, "tickets": tickets, "users": users}


# ============================= CUSTOMERS ==================================== #
@ROUTER.route("/customers", ["GET"])
@login_required
def customers_list(req):
    conn = db_mod.get_connection()
    try:
        search = (req.query.get("search") or [""])[0]
        status = (req.query.get("status") or [""])[0]
        rows = db_mod.customers_list(conn, search=search, status=status, limit=PAGINATE)
        total = db_mod.count_customers(conn, status=status or None)
    finally:
        conn.close()
    return {"template": "customers/list.html", "customers": rows, "search": search,
            "status": status, "total": total}


@ROUTER.route("/customers/quick", ["POST"])
@login_required
def customer_quick(req):
    def fv(key, default=""):
        return (req.form.get(key) or [default])[0]

    first = fv("first_name").strip()
    last = fv("last_name").strip()
    email = fv("email").strip()
    if not first or not last or not email:
        return {"__json__": {"success": False, "error": "First name, last name and email are required."}}
    conn = db_mod.get_connection()
    try:
        dup = db_mod.count_duplicates(conn, first, last, email, fv("phone_primary"))
        if dup > 0:
            return {"__json__": {"success": False,
                                 "error": "A similar customer already exists. Use the existing record."}}
        cid = db_mod.save_customer(conn, {
            "first_name": first, "last_name": last, "email": email,
            "phone_primary": fv("phone_primary") or None,
            "customer_type": fv("customer_type", "individual"),
            "status": "active",
        })
        c = db_mod.customer_by_id(conn, cid)
        db_mod.log_audit(conn, get_g_user().get("id"), "customer_quick_created", "customer", cid,
                         {"name": first + " " + last})
        return {"__json__": {"success": True, "id": cid,
                             "customer_id": c["customer_id"],
                             "name": f"{first} {last}"}}
    finally:
        conn.close()


@ROUTER.route("/customers/new", ["GET", "POST"])
@login_required
def customer_new(req):
    def fv(key, default=""):
        return (req.form.get(key) or [default])[0]

    if req.method == "POST":
        conn = db_mod.get_connection()
        try:
            fields = {
                "first_name": fv("first_name"),
                "last_name": fv("last_name"),
                "business_name": fv("business_name") or None,
                "email": fv("email"),
                "phone_primary": fv("phone_primary"),
                "phone_alternative": fv("phone_alternative"),
                "customer_type": fv("customer_type", "individual"),
                "billing_address": fv("billing_address") or None,
                "service_address": fv("service_address") or None,
                "preferred_contact": fv("preferred_contact") or None,
                "notes": fv("notes") or None,
                "status": "active",
            }
            if fields["customer_type"] not in ("individual", "business", "organisation"):
                fields["customer_type"] = "individual"
            if fields["preferred_contact"] not in ("email", "phone", "both", "none", None, ""):
                fields["preferred_contact"] = None
            if not fields["first_name"] or not fields["last_name"] or not fields["email"]:
                flash("error", "First name, last name and email are required.")
                return {"template": "customers/form.html", "form": {**fields, "customer_id": ""}}
            dup = db_mod.count_duplicates(conn, fields["first_name"], fields["last_name"],
                                          fields["email"], fields["phone_primary"])
            if dup > 0:
                flash("error", f"Near-duplicate customer record(s) exist ({dup}). Do not create anew.")
                return {"template": "customers/form.html", "form": {**fields, "customer_id": ""}}
            db_mod.save_customer(conn, fields)
            flash("success", "Customer created.")
            return redirect("/customers")
        finally:
            conn.close()
    # GET: show the form (prefilled for editing when customer_id is supplied)
    customer_id = (req.query.get("customer_id") or [""])[0]
    form_fields = {
        "customer_id": customer_id,
        "first_name": "", "last_name": "", "business_name": "", "email": "",
        "phone_primary": "", "phone_alternative": "", "customer_type": "individual",
        "billing_address": "", "service_address": "", "preferred_contact": "",
        "notes": "",
    }
    if customer_id:
        conn = db_mod.get_connection()
        try:
            c = conn.execute("SELECT * FROM customers WHERE id = %s", (customer_id,)).fetchone()
            if c:
                for k in form_fields:
                    if k != "customer_id":
                        form_fields[k] = c[k] if c[k] is not None else ""
        finally:
            conn.close()
    return {"template": "customers/form.html", "form": form_fields}


@ROUTER.route("/customers/<int:cid>", ["GET"])
@login_required
def customer_detail(req, cid):
    conn = db_mod.get_connection()
    try:
        c = conn.execute("SELECT * FROM customers WHERE id = %s", (cid,)).fetchone()
        if not c:
            return {"__redirect__": "/customers"}
        tickets = db_mod.tickets_list(conn, customer_id=cid)
        appointments = db_mod.appointments_list(conn, customer_id=cid)
        quotes = db_mod.quotes_list(conn, customer_id=cid, limit=1000)
        invoices = db_mod.invoices_list(conn, customer_id=cid)
        services = db_mod.service_records(conn, customer_id=cid, limit=50)
        notes = db_mod.work_notes(conn, customer_id=cid)
        devices = db_mod.devices_by_customer(conn, cid)
    finally:
        conn.close()
    return {"template": "customers/detail.html", "c": c, "tickets": tickets,
            "appointments": appointments, "quotes": quotes, "invoices": invoices,
            "services": services, "notes": notes, "devices": devices}


@ROUTER.route("/customers/<int:cid>/edit", ["GET", "POST"])
@login_required
def customer_edit(req, cid):
    def fv(key, default=""):
        return (req.form.get(key) or [default])[0]

    conn = db_mod.get_connection()
    try:
        c = db_mod.customer_by_id(conn, cid)
        if not c:
            return {"__redirect__": "/customers"}
        if req.method == "POST":
            fields = {
                "first_name": fv("first_name"), "last_name": fv("last_name"),
                "business_name": fv("business_name") or None,
                "email": fv("email"), "phone_primary": fv("phone_primary"),
                "phone_alternative": fv("phone_alternative"),
                "customer_type": fv("customer_type", "individual"),
                "billing_address": fv("billing_address") or None,
                "service_address": fv("service_address") or None,
                "preferred_contact": fv("preferred_contact") or None,
                "notes": fv("notes") or None,
                "status": fv("status", "active"),
            }
            if fields["customer_type"] not in ("individual", "business", "organisation"):
                fields["customer_type"] = "individual"
            if fields["preferred_contact"] not in ("email", "phone", "both", "none", None, ""):
                fields["preferred_contact"] = None
            if fields["status"] not in ("active", "inactive", "archived"):
                fields["status"] = "active"
            if not fields["first_name"] or not fields["last_name"] or not fields["email"]:
                flash("error", "First name, last name and email are required.")
                return {"template": "customers/form.html", "form": {**fields, "customer_id": c["customer_id"]}}
            db_mod.update_customer(conn, cid, fields)
            db_mod.log_audit(conn, get_g_user().get("id"), "customer_updated", "customer", cid,
                             {"name": fields["first_name"] + " " + fields["last_name"]})
            flash("success", "Customer updated.")
            return redirect(f"/customers/{cid}")
        return {"template": "customers/form.html", "form": dict(c)}
    finally:
        conn.close()


@ROUTER.route("/customers/<int:cid>/devices", ["POST"])
@login_required
def customer_device_add(req, cid):
    def fv(key, default=""):
        return (req.form.get(key) or [default])[0]

    make, model = fv("make"), fv("model")
    if not make and not model:
        flash("error", "Enter a device make or model.")
        return redirect(f"/customers/{cid}")
    conn = db_mod.get_connection()
    try:
        did = db_mod.save_device(conn, cid, None, make or None, model or None,
                                 fv("serial_imei") or None, fv("device_info") or None)
        db_mod.log_audit(conn, get_g_user().get("id"), "device_added", "device", did,
                         {"customer_id": cid, "make": make, "model": model})
        flash("success", "Device added to customer.")
    finally:
        conn.close()
    return redirect(f"/customers/{cid}")


@ROUTER.route("/customers/<int:cid>/archive", ["POST"])
@login_required
def customer_archive(req, cid):
    conn = db_mod.get_connection()
    try:
        c = db_mod.customer_by_id(conn, cid)
        if c:
            db_mod.update_customer(conn, cid, {"status": "archived"})
            db_mod.log_audit(conn, get_g_user().get("id"), "customer_archived", "customer", cid, {})
            flash("success", "Customer archived.")
    finally:
        conn.close()
    return redirect("/customers")


# ============================== TICKETS ===================================== #
@ROUTER.route("/tickets", ["GET"])
@login_required
def tickets_list(req):
    conn = db_mod.get_connection()
    try:
        search = (req.query.get("search") or [""])[0]
        status = (req.query.get("status") or [""])[0]
        rows = db_mod.tickets_list(conn, search=search, status=status, limit=PAGINATE)
    finally:
        conn.close()
    return {"template": "tickets/list.html", "tickets": rows, "search": search, "status": status}


@ROUTER.route("/tickets/new", ["GET", "POST"])
@login_required
def ticket_new(req):
    def fv(key, default=""):
        return (req.form.get(key) or [default])[0]

    if req.method == "POST":
        conn = db_mod.get_connection()
        try:
            fields = {
                "title": fv("title"),
                "description": fv("description") or None,
                "device_make": fv("device_make") or None,
                "device_model": fv("device_model") or None,
                "serial_imei": fv("serial_imei") or None,
                "symptoms": fv("symptoms") or None,
                "diagnosis": fv("diagnosis") or None,
                "priority": fv("priority", "medium"),
                "status": "new_enquiry",
                "customer_id": fv("customer_id") or None,
                "enquiry_id": fv("enquiry_id") or None,
            }
            device_id = fv("device_id")
            if device_id:
                dev = conn.execute(
                    "SELECT * FROM devices WHERE id = %s AND customer_id = %s",
                    (device_id, fields["customer_id"]),
                ).fetchone()
                if dev:
                    fields["device_make"] = fields["device_make"] or dev["make"]
                    fields["device_model"] = fields["device_model"] or dev["model"]
                    fields["serial_imei"] = fields["serial_imei"] or dev["serial_imei"]
                else:
                    device_id = ""
            if not fields["title"]:
                flash("error", "Ticket title is required.")
                return {"__redirect__": "/tickets/new"}
            tid = db_mod.save_ticket(conn, fields)
            if device_id:
                conn.execute("UPDATE devices SET ticket_id = %s WHERE id = %s", (tid, device_id))
                conn.commit()
            flash("success", "Ticket created.")
            return redirect("/tickets")
        finally:
            conn.close()
    # GET: show the form
    conn = db_mod.get_connection()
    try:
        customers = conn.execute("SELECT * FROM customers ORDER BY last_name").fetchall()
        enquiries = conn.execute("SELECT * FROM enquiries ORDER BY received_at DESC").fetchall()
        devices = conn.execute(
            "SELECT d.*, c.first_name, c.last_name FROM devices d "
            "JOIN customers c ON c.id = d.customer_id ORDER BY c.last_name, d.created_at DESC"
        ).fetchall()
    finally:
        conn.close()
    return {"template": "tickets/form.html", "form": {}, "customers": customers,
            "enquiries": enquiries, "devices": devices}


@ROUTER.route("/tickets/<int:tid>", ["GET"])
@login_required
def ticket_detail(req, tid):
    conn = db_mod.get_connection()
    try:
        t = conn.execute("SELECT * FROM tickets WHERE id = %s", (tid,)).fetchone()
        if not t:
            return {"__redirect__": "/tickets"}
        hist = db_mod.ticket_status_history(conn, tid)
        internal = db_mod.ticket_internal_notes(conn, tid)
        customer_notes = db_mod.ticket_customer_notes(conn, tid)
        files = db_mod.file_uploads_by_ref(conn, "ticket", tid)
        customers = [dict(r) for r in conn.execute("SELECT * FROM customers ORDER BY last_name").fetchall()]
    finally:
        conn.close()
    return {"template": "tickets/detail.html", "t": t, "histories": hist,
            "internal_notes": internal, "customer_notes": customer_notes, "files": files,
            "customers": customers}


@ROUTER.route("/tickets/<int:tid>/status", ["POST"])
@login_required
def ticket_status(req, tid):
    conn = db_mod.get_connection()
    try:
        t = conn.execute("SELECT * FROM tickets WHERE id = %s", (tid,)).fetchone()
        if t:
            new_status = (req.form.get("status") or [t["status"]])[0]
            if new_status != t["status"]:
                db_mod.update_ticket_status(conn, tid, new_status)
        flash("success", "Ticket status updated.")
    finally:
        conn.close()
    return redirect(f"/tickets/{tid}")


@ROUTER.route("/tickets/<int:tid>/internal-note", ["POST"])
@login_required
def ticket_internal_note(req, tid):
    conn = db_mod.get_connection()
    try:
        note = (req.form.get("note") or [""])[0].strip()
        if note:
            db_mod.save_ticket_internal_note(conn, tid, get_g_user().get("id"), note)
            flash("success", "Internal note added.")
        else:
            flash("error", "Note cannot be empty.")
    finally:
        conn.close()
    return redirect(f"/tickets/{tid}")


@ROUTER.route("/tickets/<int:tid>/customer-note", ["POST"])
@login_required
def ticket_customer_note(req, tid):
    conn = db_mod.get_connection()
    try:
        note = (req.form.get("note") or [""])[0].strip()
        if note:
            db_mod.save_ticket_customer_note(conn, tid, get_g_user().get("id"), note)
            flash("success", "Customer update added.")
        else:
            flash("error", "Note cannot be empty.")
    finally:
        conn.close()
    return redirect(f"/tickets/{tid}")


@ROUTER.route("/tickets/<int:tid>/assign", ["POST"])
@login_required
def ticket_assign(req, tid):
    conn = db_mod.get_connection()
    try:
        user_id = int((req.form.get("assigned_to") or ["0"])[0] or 0)
        if user_id:
            db_mod.update_ticket_assigned_to(conn, tid, user_id)
        flash("success", "Ticket assigned.")
    finally:
        conn.close()
    return redirect(f"/tickets/{tid}")


# =========================== APPOINTMENTS =================================== #
@ROUTER.route("/appointments", ["GET"])
@login_required
def appointments_list(req):
    conn = db_mod.get_connection()
    try:
        search = (req.query.get("search") or [""])[0]
        rows = db_mod.appointments_list(conn, search=search, limit=PAGINATE)
    finally:
        conn.close()
    return {"template": "appointments/list.html", "appointments": rows, "search": search}


@ROUTER.route("/appointments/calendar", ["GET"])
@login_required
def calendar(req):
    conn = db_mod.get_connection()
    try:
        rows = db_mod.appointments_list(conn, limit=200)
    finally:
        conn.close()
    return {"template": "appointments/calendar.html", "appointments": rows}


# ============================== QUOTES ====================================== #
@ROUTER.route("/appointments/new", ["GET", "POST"])
@login_required
def appointment_new(req):
    def fv(key, default=""):
        return (req.form.get(key) or [default])[0]

    conn = db_mod.get_connection()
    try:
        if req.method == "POST":
            from datetime import datetime, timedelta
            customer_id = fv("customer_id")
            scheduled_for = fv("scheduled_for")
            start_time = fv("start_time")
            try:
                duration = int(fv("duration_minutes", "60") or 60)
            except ValueError:
                duration = 60
            assigned_to = fv("assigned_to") or None
            try:
                end_time = (datetime.strptime(start_time, "%H:%M") + timedelta(minutes=duration)).strftime("%H:%M:%S")
                start_cmp = start_time if ":" in start_time and len(start_time) == 5 else start_time[:5]
                start_cmp = start_cmp + ":00" if len(start_cmp) == 5 else start_cmp
            except ValueError:
                flash("error", "Enter a valid date and start time.")
                return redirect("/appointments/new")
            if not customer_id or not scheduled_for or not start_cmp:
                flash("error", "Customer, date and start time are required.")
                return redirect("/appointments/new")

            sql = ("SELECT id FROM appointments WHERE scheduled_for = %s AND status != 'cancelled' "
                   "AND start_time < %s AND ADDTIME(start_time, SEC_TO_TIME(duration_minutes*60)) > %s")
            params = [scheduled_for, end_time, start_cmp]
            if assigned_to:
                sql += " AND assigned_to = %s"
                params.append(assigned_to)
            clash = conn.execute(sql, params).fetchone()
            if clash:
                flash("error", "That technician is already booked at this time. Choose another time.")
            else:
                appt_id = db_mod.save_appointment(conn, {
                    "customer_id": customer_id, "ticket_id": fv("ticket_id") or None,
                    "appt_type": fv("appt_type", "workshop_repair"),
                    "scheduled_for": scheduled_for, "start_time": start_cmp,
                    "duration_minutes": duration, "location": fv("location") or None,
                    "notes": fv("notes") or None, "assigned_to": assigned_to,
                    "status": "scheduled",
                })
                flash("success", "Appointment #%s scheduled." % appt_id)
            return redirect("/appointments")
        customers = db_mod.customers_list(conn, limit=500)
        users = conn.execute("SELECT id, name FROM users WHERE is_active=1 ORDER BY name").fetchall()
        tickets = db_mod.tickets_list(conn, limit=500)
    finally:
        conn.close()
    return {"template": "appointments/form.html", "customers": customers,
            "users": users, "tickets": tickets}


@ROUTER.route("/quotes", ["GET"])
@login_required
def quotes_list(req):
    conn = db_mod.get_connection()
    try:
        search = (req.query.get("search") or [""])[0]
        rows = db_mod.quotes_list(conn, search=search, limit=PAGINATE)
    finally:
        conn.close()
    return {"template": "quotes/list.html", "quotes": rows, "search": search}


@ROUTER.route("/quotes/new", ["GET", "POST"])
@login_required
def quote_new(req):
    if req.method == "POST":
        conn = db_mod.get_connection()
        try:
            desc = (req.form.get("desc") or [""])[0]
            customer_id = (req.form.get("customer_id") or [""])[0]
            qty = int((req.form.get("qty") or ["1"])[0])
            unit = float((req.form.get("unit") or ["0"])[0])
            if qty and unit and desc and customer_id:
                from datetime import date, timedelta
                today = date.today()
                subtotal = round(qty * unit, 2)
                gst = round(subtotal * 0.10, 2)
                qid = db_mod.save_quote(conn, {
                    "customer_id": customer_id,
                    "issued_to_email": (req.form.get("issued_to_email") or [""])[0] or None,
                    "terms": (req.form.get("terms") or [""])[0] or None,
                    "issue_date": today.isoformat(),
                    "expiry_date": (today + timedelta(days=30)).isoformat(),
                    "status": "draft",
                    "subtotal": subtotal, "gst_amount": gst, "total": round(subtotal + gst, 2),
                })
                db_mod.save_quote_line_item(conn, qid, desc, qty, unit, subtotal)
                conn.execute(
                    "UPDATE quotes SET subtotal=%s, gst_amount=%s, total=%s WHERE id=%s",
                    (subtotal, gst, round(subtotal + gst, 2), qid),
                )
                conn.commit()
                db_mod.update_quote_status(conn, qid, "sent")
                flash("success", "Quote created and marked as sent.")
            else:
                flash("error", "Customer, description, quantity and unit price are required.")
            return redirect("/quotes/new")
        finally:
            conn.close()
    conn = db_mod.get_connection()
    try:
        customers = db_mod.customers_list(conn, limit=500)
    finally:
        conn.close()
    return {"template": "quotes/form.html", "customers": customers}


@ROUTER.route("/quotes/<int:qid>", ["GET"])
@login_required
def quote_detail(req, qid):
    conn = db_mod.get_connection()
    try:
        q = conn.execute("SELECT * FROM quotes WHERE id = %s", (qid,)).fetchone()
        if not q:
            return {"__redirect__": "/quotes"}
        items = db_mod.quote_line_items(conn, qid)
        via = db_mod.ticket_by_id(conn, q["ticket_id"]) if q["ticket_id"] else None
    finally:
        conn.close()
    return {"template": "quotes/detail.html", "q": q, "items": items, "via": via}


@ROUTER.route("/quotes/<int:qid>/approve", ["GET"])
@login_required
def quote_approve(req, qid):
    conn = db_mod.get_connection()
    try:
        q = conn.execute("SELECT * FROM quotes WHERE id = %s", (qid,)).fetchone()
        if not q:
            return {"__redirect__": "/quotes"}
        items = db_mod.quote_line_items(conn, qid)
    finally:
        conn.close()
    return {"template": "quotes/approve.html", "q": q, "items": items,
            "approval_token": secrets.token_urlsafe(16)}


@ROUTER.route("/quotes/<int:qid>/approve", ["POST"])
@login_required
def quote_record_approval(req, qid):
    def fv(key, default=""):
        return (req.form.get(key) or [default])[0]

    conn = db_mod.get_connection()
    try:
        q = conn.execute("SELECT * FROM quotes WHERE id = %s", (qid,)).fetchone()
        if q:
            db_mod.save_quote_approval(conn, qid, fv("approver_name"),
                                       fv("approver_email"), fv("comment"))
            db_mod.update_quote_status(conn, qid, fv("decision", "approved"))
        flash("success", "Quote decision recorded.")
    finally:
        conn.close()
    return redirect("/quotes")


# ============================== INVOICES ==================================== #
@ROUTER.route("/invoices", ["GET"])
@login_required
def invoices_list(req):
    conn = db_mod.get_connection()
    try:
        search = (req.query.get("search") or [""])[0]
        rows = db_mod.invoices_list(conn, search=search, limit=PAGINATE)
    finally:
        conn.close()
    return {"template": "invoices/list.html", "invoices": rows, "search": search}


@ROUTER.route("/invoices/new", ["GET", "POST"])
@login_required
def invoice_new(req):
    if req.method == "POST":
        conn = db_mod.get_connection()
        try:
            desc = (req.form.get("desc") or [""])[0]
            customer_id = (req.form.get("customer_id") or [""])[0]
            qty = int((req.form.get("qty") or ["1"])[0])
            unit = float((req.form.get("unit") or ["0"])[0])
            if customer_id and desc and qty and unit:
                subtotal = round(qty * unit, 2)
                gst = round(subtotal * 0.10, 2)
                iid = db_mod.save_invoice(conn, {
                    "customer_id": customer_id, "status": "sent", "payment_status": "pending",
                    "issue_date": now().split("T")[0],
                    "subtotal": subtotal, "gst_amount": gst, "total": round(subtotal + gst, 2),
                })
                db_mod.save_invoice_line_item(conn, iid, desc, qty, unit, subtotal)
                conn.execute(
                    "UPDATE invoices SET subtotal=%s, gst_amount=%s, total=%s WHERE id=%s",
                    (subtotal, gst, round(subtotal + gst, 2), iid),
                )
                conn.commit()
                try:
                    from hnry import sync_quote_to_hnry
                    sync = sync_quote_to_hnry(conn, iid)
                    if sync.get("success"):
                        flash("success", f"Invoice {iid} prepared and sent to Hnry ({sync.get('status')}).")
                    else:
                        flash("error", f"Invoice created, but Hnry sync failed: {sync.get('error') or sync.get('status')}")
                except Exception as exc:
                    flash("error", f"Invoice created, but Hnry sync errored: {exc}")
            else:
                flash("error", "Customer, description, quantity and unit price are required.")
            return redirect("/invoices/new")
        finally:
            conn.close()
    conn = db_mod.get_connection()
    try:
        customers = db_mod.customers_list(conn, limit=500)
    finally:
        conn.close()
    return {"template": "invoices/form.html", "customers": customers}


@ROUTER.route("/invoices/<int:iid>", ["GET"])
@login_required
def invoice_detail(req, iid):
    conn = db_mod.get_connection()
    try:
        inv = conn.execute("SELECT * FROM invoices WHERE id = %s", (iid,)).fetchone()
        if not inv:
            return {"__redirect__": "/invoices"}
        items = db_mod.invoice_line_items(conn, iid)
    finally:
        conn.close()
    return {"template": "invoices/detail.html", "inv": inv, "items": items,
            "download": url_for("invoice_pdf", iid=iid),
            "role": get_g_user().get("role")}


@ROUTER.route("/invoices/<int:iid>/sync-hnry", ["POST"])
@login_required
def invoice_sync_hnry(req, iid):
    from hnry import sync_quote_to_hnry
    conn = db_mod.get_connection()
    try:
        inv = conn.execute("SELECT * FROM invoices WHERE id = %s", (iid,)).fetchone()
        if not inv:
            return {"__redirect__": "/invoices"}
        result = sync_quote_to_hnry(conn, iid)
        flash("info", f"Hnry sync: {result.get('status', 'error')}")
    finally:
        conn.close()
    return redirect("/invoices")


@ROUTER.route("/invoices/<int:iid>/delete", ["POST"])
@login_required
def invoice_delete(req, iid):
    if get_g_user().get("role") != "admin":
        flash("error", "Only administrators can delete invoices.")
        return redirect("/invoices")
    conn = db_mod.get_connection()
    try:
        inv = conn.execute("SELECT invoice_ref FROM invoices WHERE id = %s", (iid,)).fetchone()
        if not inv:
            return {"__redirect__": "/invoices"}
        ref = inv["invoice_ref"]
        conn.execute("DELETE FROM invoice_line_items WHERE invoice_id = %s", (iid,))
        conn.execute("DELETE FROM invoices WHERE id = %s", (iid,))
        conn.commit()
        db_mod.log_audit(conn, get_g_user().get("id"), "invoice_deleted", "invoice", iid,
                         {"invoice_ref": ref})
        flash("success", f"Invoice {ref} deleted.")
    finally:
        conn.close()
    return redirect("/invoices")


@ROUTER.route("/invoices/<int:iid>/mark-paid", ["POST"])
@login_required
def invoice_mark_paid(req, iid):
    conn = db_mod.get_connection()
    try:
        inv = conn.execute("SELECT * FROM invoices WHERE id = %s", (iid,)).fetchone()
        if not inv:
            return {"__redirect__": "/invoices"}
        if inv["payment_status"] == "paid":
            flash("info", "Invoice already marked paid.")
            return redirect("/invoices")
        conn.execute(
            "UPDATE invoices SET status='sent', payment_status='paid', payment_date=%s, "
            "updated_at=%s WHERE id=%s",
            (now().split("T")[0], now(), iid),
        )
        conn.commit()
        db_mod.log_audit(conn, get_g_user().get("id"), "invoice_marked_paid", "invoice", iid, {})
        flash("success", "Invoice marked paid (confirmed).")
    finally:
        conn.close()
    return redirect("/invoices")


@ROUTER.route("/invoices/<int:iid>/pdf", ["GET"])
@login_required
def invoice_pdf(req, iid):
    import io
    conn = db_mod.get_connection()
    try:
        inv = conn.execute("SELECT * FROM invoices WHERE id = %s", (iid,)).fetchone()
        if not inv:
            return {"__redirect__": "/invoices"}
        items = conn.execute(
            "SELECT description, quantity, unit_price, amount FROM invoice_line_items WHERE invoice_id = %s ORDER BY id",
            (iid,),).fetchall()
        header = f"Sunset Country Tech\nInvoice {inv['invoice_ref']}\nIssue date: {inv['issue_date']}\n"
        lines = [header]
        for it in items:
            lines.append(f"  {it['description']} x{it['quantity']} @ {float(it['unit_price']):.2f}")
        lines += [
            f"Subtotal: {float(inv['subtotal'] or 0):.2f}",
            f"GST (10%): {float(inv['gst_amount'] or 0):.2f}",
            f"TOTAL: {float(inv['total'] or 0):.2f}",
        ]
        body = "\n".join(lines)
        pdf = _render_pdf(header, body, f"{inv['invoice_ref']}_invoice.pdf")
    finally:
        conn.close()
    if not pdf:
        return {"__redirect__": "/invoices"}
    return {
        "__json__": {
            "pdf": pdf.decode("latin-1"),
            "headers": {
                "Content-Type": "application/pdf",
                "Content-Disposition": f"attachment; filename={inv['invoice_ref']}_invoice.pdf",
            },
        }
    }


# ============================== SERVICE ===================================== #
@ROUTER.route("/customers/<int:cid>/service", ["GET", "POST"])
@login_required
def service_records(req, cid):
    conn = db_mod.get_connection()
    try:
        c = conn.execute("SELECT * FROM customers WHERE id = %s", (cid,)).fetchone()
        if not c:
            return {"__redirect__": "/customers"}
        if req.method == "POST":
            def fv(key, default=""):
                return (req.form.get(key) or [default])[0]
            db_mod.save_service_record(conn, {
                "customer_id": c["id"], "service_date": now().split("T")[0],
                "issue": fv("issue") or None,
                "diagnostics": fv("diagnostics") or None,
                "work_performed": fv("work_performed") or None,
                "parts_used": fv("parts_used") or None,
                "labour_hours": float(fv("labour_hours", "0") or 0),
                "technician_notes": fv("technician_notes") or None,
                "photos": fv("photos") or None,
                "outcome": fv("outcome") or None,
                "warranty": fv("warranty") or None,
            })
            flash("success", "Service record created.")
            return redirect(f"/customers/{cid}/service")
        rows = db_mod.service_records(conn, customer_id=cid)
    finally:
        conn.close()
    return {"template": "service/records.html", "customer": c, "records": rows}


@ROUTER.route("/service-records/<int:sid>/report", ["GET"])
@login_required
def service_report(req, sid):
    conn = db_mod.get_connection()
    try:
        r = conn.execute("SELECT * FROM service_records WHERE id = %s", (sid,)).fetchone()
        if not r:
            return {"__redirect__": "/customers"}
        pdf = build_service_pdf(conn, r)
    finally:
        conn.close()
    if not pdf:
        return {"__redirect__": "/customers"}
    return {"__json__": {"pdf": pdf.decode("latin-1")}}


# ============================== USERS (admin) ================================ #
@ROUTER.route("/admin/users", ["GET", "POST"])
@login_required
@admin_required
def admin_users(req):
    if req.method == "POST":
        def fv(key, default=""):
            return (req.form.get(key) or [default])[0]
        conn = db_mod.get_connection()
        try:
            email = fv("email").strip().lower()
            password = fv("password")
            if email and len(password) >= 10:
                db_mod.create_user(conn, email, auth.hash_password(password),
                                   fv("name") or email, fv("role", "viewer"))
                flash("success", "User created.")
            else:
                flash("error", "A valid email and a password of at least 10 characters are required.")
        finally:
            conn.close()
        return redirect("/admin/users")
    conn = db_mod.get_connection()
    try:
        rows = conn.execute("SELECT * FROM users ORDER BY role, name").fetchall()
    finally:
        conn.close()
    return {"template": "admin/users.html", "users": rows}


# ============================== AUDIT LOG =================================== #
@ROUTER.route("/audit", ["GET"])
@login_required
@admin_required
def audit(req):
    conn = db_mod.get_connection()
    try:
        rows = db_mod.audit_logs(conn, limit=200)
    finally:
        conn.close()
    return {"template": "audit.html", "logs": rows}


# ============================== FILE UPLOAD ================================ #
@ROUTER.route("/upload", ["POST"])
@login_required
def upload(req):
    files = req.form.get("file", [])
    if not isinstance(files, list):
        files = [files]
    uploaded = []
    for f in files:
        if not f.get("filename"):
            continue
        data = f.get("content") or b""
        ext = os.path.splitext(f.get("filename"))[1].lower()
        if ext not in config.ALLOWED_UPLOAD_EXT:
            flash("error", f"File type .{ext} not allowed.")
            continue
        if len(data) > config.MAX_CONTENT_LENGTH:
            flash("error", "File too large.")
            continue
        stored = secrets.token_hex(16) + ext
        with open(os.path.join(config.UPLOAD_DIR, stored), "wb") as fh:
            fh.write(data)
        conn = db_mod.get_connection()
        try:
            db_mod.save_upload(conn, f.get("filename"), stored, f.get("ctype"), len(data),
                               get_g_user()["id"], "ticket", 0)
        finally:
            conn.close()
        uploaded.append(f.get("filename"))
    if uploaded:
        flash("success", f"Uploaded: {', '.join(uploaded)}")
    return redirect("/tickets")


# --------------------------------------------------------------------------- #
# PDF generation helpers
# --------------------------------------------------------------------------- #
def _wrap(text, maxw):
    lines, cur = [], ""
    for w in text.split():
        trial = (cur + " " + w).strip()
        if _approx(trial) <= maxw:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _approx(s):
    return len(s) * 0.52 + 2


def _escape(s):
    return (s.replace("\\", "\\5c").replace("(", "\\28").replace(")", "\\29")
            .replace("\n", "\\n"))


def _render_pdf_text(header, body, width, top, right, left):
    lines = _wrap(body, int((right - left) / 0.52))
    start_y = top - 14 - (len(lines) - 1) * 14
    stream = f"BT /F1 12 Tf 1 0 0 1 {left} {start_y} Td\n({_escape(header)}) Tj\n"
    for ln in lines:
        stream += f"0 -14 0 1 Tm ({_escape(ln)}) Tj\n"
    stream += "ET"
    return stream


def build_service_pdf(conn, rec):
    header = (f"Sunset Country Tech - Service Completion Report\n"
              f"Customer: {rec['customer_id']} | Ticket: {rec['ticket_id'] or '-'}\n"
              f"Device: {rec['device_id'] or '-'} | Service date: {rec['service_date']}")
    body = f"Issue: {rec['issue']}\n"
    if rec["diagnostics"]:
        body += f"Diagnostics: {rec['diagnostics']}\n"
    body += f"Work performed: {rec['work_performed']}\n"
    if rec["parts_used"]:
        body += f"Parts: {rec['parts_used']}\n"
    if rec["technician_notes"]:
        body += f"Notes: {rec['technician_notes']}\n"
    if rec["outcome"]:
        body += f"Outcome: {rec['outcome']}\n"
    if rec["warranty"]:
        body += f"Warranty: {rec['warranty']}\n"
    filename = f"service-report-{rec['id']}.pdf"
    try:
        return _render_pdf(header, body, filename)
    except Exception:
        return None


def _quote_pdf(conn, inv):
    items = conn.execute(
        "SELECT description, quantity, unit_price, amount FROM invoice_line_items WHERE invoice_id = %s ORDER BY id",
        (inv["id"],),
    ).fetchall()
    header = f"Sunset Country Tech\nInvoice {inv['invoice_ref']}\nIssue date: {inv['issue_date']}\n"
    lines = [header]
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
    """Delegate to the working PDF renderer in hnry.py."""
    from hnry import _render_pdf as hnry_render_pdf
    return hnry_render_pdf(header, body, filename)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    if config.ENV == "production" and config.SECRET_KEY.startswith("dev-only"):
        raise SystemExit(
            "SCT_SECRET_KEY must be set to a long random value in production. "
            "Generate one with: python3 -c 'import secrets;print(secrets.token_urlsafe(48))'"
        )
    os.makedirs(config.DATA_DIR, exist_ok=True)
    os.makedirs(config.UPLOAD_DIR, exist_ok=True)
    db_mod.apply_migrations()
    auth.seed_local_users(db_mod.get_connection())

    from emailer import mail_config, poll_inbox

    def _imap_loop():
        while True:
            try:
                if mail_config().get("imap_enabled") == "1":
                    poll_inbox()
            except Exception:
                pass
            time.sleep(max(30, int(mail_config().get("imap_poll_seconds") or 120)))

    threading.Thread(target=_imap_loop, name="sct-imap-poller", daemon=True).start()

    port = int(os.environ.get("SCT_PORT", "8080"))
    use_tls = os.environ.get("SCT_TLS", "0") == "1"
    
    httpd = ThreadingHTTPServer(("0.0.0.0", port), SCTHandler)
    
    if use_tls:
        cert_path = os.environ.get("SCT_CERT_FILE", "/app/cert/cert.pem")
        key_path = os.environ.get("SCT_KEY_FILE", "/app/cert/key.pem")
        import ssl
        ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_context.load_cert_chain(certfile=cert_path, keyfile=key_path)
        httpd.socket = ssl_context.wrap_socket(httpd.socket, server_side=True)
        print(f"SCT app listening on https://0.0.0.0:{port}")
    else:
        print(f"SCT app listening on http://0.0.0.0:{port}")
    
    httpd.serve_forever()


if __name__ == "__main__":
    main()
