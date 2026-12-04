"""Public website, enquiry capture, customer sign-in and customer portal.

Registered from app.py against a separate PUBLIC_ROUTER. Host-based dispatch
in app.py decides which router serves a request, so the existing internal app
keeps working exactly as before on its original paths.
"""
import collections
import os
import secrets
import threading
import time
import urllib.parse

import auth
import config
import db
import site_data
from emailer import send_email

# Simple in-memory rate limit (per client IP, sliding window).
_RATE = collections.defaultdict(collections.deque)
_RATE_LOCK = threading.Lock()
_RATE_WINDOW = 600
_RATE_MAX = 6

ENQUIRY_TYPES = [
    "General enquiry", "IT support", "Business IT support", "Remote assistance",
    "On-site assistance", "Quote request", "Other",
]
URGENCY_PRIORITY = {
    "low": "low", "normal": "medium", "high": "high", "urgent": "urgent",
}
PUBLIC_PAGES = {
    "about": "about", "privacy": "privacy", "terms": "terms",
    "service-terms": "service-terms", "remote-support-consent": "remote-support-consent",
}


def register(router, h):
    """Register all public routes. ``h`` is the helper bundle supplied by app.py."""
    render = h["render"]
    redirect = h["redirect"]
    now_iso = h["now"]
    setting = site_data.setting

    def fval(req, key, default=""):
        form = req.form
        values = form.get("field", {}).get(key) if "field" in form else form.get(key)
        return (values[0] if values else default) or default

    def uploads(req):
        return req.form.get("file", []) if "field" in req.form else []

    def lines(value):
        return [ln.strip() for ln in (value or "").splitlines() if ln.strip()]

    def qsl(req, key, default=""):
        values = req.query.get(key) or []
        return values[0] if values else default

    def allowed_ip(req):
        try:
            ip = req.handler.client_address[0]
        except Exception:
            ip = "unknown"
        cutoff = time.time() - _RATE_WINDOW
        with _RATE_LOCK:
            hits = _RATE[ip]
            while hits and hits[0] < cutoff:
                hits.popleft()
            if len(hits) >= _RATE_MAX:
                return False
            hits.append(time.time())
        return True

    def base_ctx(req, page_title=None, meta_description=None, canonical_path=None):
        conn = db.get_connection()
        try:
            settings = site_data.settings_map(conn)
            pages = site_data.service_pages(conn)
            areas = site_data.service_areas(conn)
        finally:
            conn.close()
        path = canonical_path or urllib.parse.urlparse(req.path).path
        site_url = (settings.get("website") or "").rstrip("/")
        return {
            "settings": settings,
            "nav_services": pages,
            "nav_areas": areas,
            "page_title": page_title or settings.get("business_name", "Sunset Country Tech"),
            "meta_description": meta_description or settings.get("footer_note", ""),
            "canonical": site_url + path if site_url else "",
            "current_path": urllib.parse.urlparse(req.path).path,
            "enquiry_types": ENQUIRY_TYPES,
            "form_ts": int(time.time()),
            "now_year": time.strftime("%Y"),
        }

    def pub_render(template, req, **ctx):
        merged = base_ctx(req, ctx.pop("page_title", None), ctx.pop("meta_description", None),
                          ctx.pop("canonical_path", None))
        merged.update(ctx)
        return render("public/" + template, **merged)

    def not_found(req=None):
        req = req or h["current_request"]()
        return {"__html__": pub_render("404.html", req, page_title="Page not found"),
                "__status__": 404}

    h["public_not_found"] = not_found

    # ------------------------------------------------------------------ #
    # Static marketing pages
    # ------------------------------------------------------------------ #
    @router.route("/", ["GET"])
    def home(req):
        conn = db.get_connection()
        try:
            blocks = site_data.content_blocks(conn)
            pages = site_data.service_pages(conn)
            areas = site_data.service_areas(conn)
            faqs = site_data.faqs(conn)[:4]
        finally:
            conn.close()
        s = base_ctx(req)["settings"]
        return pub_render(
            "home.html", req,
            page_title=s.get("hero_heading", "Sunset Country Tech"),
            meta_description=s.get("hero_subheading", ""),
            blocks=blocks, services=pages[:6], areas=areas[:5], faqs=faqs,
        )

    @router.route("/services", ["GET"])
    def services(req):
        conn = db.get_connection()
        try:
            pages = site_data.service_pages(conn)
        finally:
            conn.close()
        return pub_render("services.html", req, page_title="Services",
                          meta_description="Practical IT support and technology services in Mildura and Sunraysia.",
                          services=pages)

    @router.route("/services/<slug>", ["GET"])
    def service_detail(req, slug):
        conn = db.get_connection()
        try:
            page = site_data.service_page(conn, slug)
        finally:
            conn.close()
        if page is None:
            return not_found(req)
        return pub_render(
            "service_detail.html", req, page=page,
            page_title=page["title"] + " | Sunset Country Tech",
            meta_description=page["meta_description"] or page["short_description"],
            problems=lines(page["common_problems"]), includes=lines(page["what_includes"]),
            expects=lines(page["what_to_expect"]), faqs=lines(page["faq"]),
        )

    @router.route("/service-area", ["GET"])
    def service_area(req):
        conn = db.get_connection()
        try:
            areas = site_data.service_areas(conn, active_only=False)
            intro = site_data.content_block(conn, "service_area_intro")
        finally:
            conn.close()
        return pub_render("service_area.html", req, areas=areas, intro=intro,
                          page_title="Service Area",
                          meta_description="Areas serviced by Sunset Country Tech in the Sunraysia region.")

    @router.route("/faq", ["GET"])
    def faq(req):
        conn = db.get_connection()
        try:
            items = site_data.faqs(conn)
        finally:
            conn.close()
        grouped = {}
        for item in items:
            grouped.setdefault(item["category"] or "General", []).append(item)
        return pub_render("faq.html", req, grouped=grouped, page_title="Frequently Asked Questions",
                          meta_description="Answers to common questions about Sunset Country Tech.")

    for url_slug, page_slug in PUBLIC_PAGES.items():
        def make_page(page_slug):
            def page(req):
                conn = db.get_connection()
                try:
                    row = site_data.website_page(conn, page_slug)
                finally:
                    conn.close()
                if row is None:
                    return not_found(req)
                return pub_render(
                    "content.html", req, page=row, page_title=row["title"],
                    meta_description=row["meta_description"] or "",
                    paragraphs=lines(row["body"]),
                    review_required=bool(row["review_required"]),
                )
            return page
        router.route("/" + url_slug, ["GET"])(make_page(page_slug))

    # ------------------------------------------------------------------ #
    # Forms
    # ------------------------------------------------------------------ #
    @router.route("/contact", ["GET", "POST"])
    def contact(req):
        if req.method == "POST":
            return submit_enquiry(req, "General enquiry", "/contact")
        return pub_render("contact.html", req, page_title="Contact",
                          meta_description="Contact Sunset Country Tech in Mildura.",
                          values={}, errors={})

    @router.route("/support/request", ["GET", "POST"])
    def support_request(req):
        if req.method == "POST":
            return submit_enquiry(req, "IT support", "/support/request")
        return pub_render("request.html", req, page_title="Request Support",
                          meta_description="Request technology support from Sunset Country Tech.",
                          values={}, errors={}, mode="support")

    @router.route("/quote", ["GET", "POST"])
    def quote_request(req):
        if req.method == "POST":
            return submit_enquiry(req, "Quote request", "/quote")
        return pub_render("request.html", req, page_title="Request a Quote",
                          meta_description="Ask Sunset Country Tech for a quote.",
                          values={}, errors={}, mode="quote")

    @router.route("/enquiry/success", ["GET"])
    def enquiry_success(req):
        conn = db.get_connection()
        try:
            row = site_data.enquiry_by_ref(conn, qsl(req, "ref"))
        finally:
            conn.close()
        if row is None:
            return not_found(req)
        return pub_render("success.html", req, enquiry=row, page_title="Request received",
                          meta_description="Your enquiry has been received.")

    def submit_enquiry(req, default_type, back_url):
        if not allowed_ip(req):
            h["flash"]("error", "Too many submissions. Please try again shortly or call 0415 474 056.")
            return redirect(back_url)
        if fval(req, "website"):  # honeypot
            return redirect("/enquiry/success?ref=spam")
        submitted_at = fval(req, "_ts")
        if submitted_at and submitted_at.isdigit() and time.time() - int(submitted_at) < 3:
            h["flash"]("error", "That form was submitted too quickly. Please try again.")
            return redirect(back_url)

        values = {
            "first_name": fval(req, "first_name").strip(),
            "last_name": fval(req, "last_name").strip(),
            "email": fval(req, "email").strip().lower(),
            "phone": fval(req, "phone").strip(),
            "business_name": fval(req, "business_name").strip(),
            "enquiry_type": fval(req, "enquiry_type") or default_type,
            "device_type": fval(req, "device_type").strip(),
            "device_make": fval(req, "device_make").strip(),
            "device_model": fval(req, "device_model").strip(),
            "serial_number": fval(req, "serial_number").strip(),
            "problem_description": fval(req, "description").strip(),
            "urgency": fval(req, "urgency") or "normal",
            "preferred_service": fval(req, "preferred_service").strip(),
            "preferred_date": fval(req, "preferred_date").strip(),
            "preferred_contact": fval(req, "preferred_contact") or "email",
            "location_suburb": fval(req, "location_suburb").strip(),
            "consent_privacy": 1 if fval(req, "consent") else 0,
        }
        errors = {}
        if not values["first_name"]:
            errors["first_name"] = "Enter your first name."
        if not values["last_name"]:
            errors["last_name"] = "Enter your last name."
        if "@" not in values["email"] or "." not in values["email"].split("@")[-1]:
            errors["email"] = "Enter a valid email address."
        if len(values["problem_description"]) < 10:
            errors["description"] = "Tell us a little more about the problem (at least 10 characters)."
        if not values["consent_privacy"]:
            errors["consent"] = "Please agree to the privacy policy."
        if errors:
            h["flash"]("error", "Please correct the highlighted fields.")
            return pub_render("request.html" if back_url != "/contact" else "contact.html", req,
                              page_title="Check your details", values=values, errors=errors,
                              mode="quote" if back_url == "/quote" else "support")

        conn = db.get_connection()
        try:
            duplicates = db.find_duplicates(conn, values["first_name"], values["last_name"],
                                            values["email"], values["phone"])
            if duplicates:
                customer_id = duplicates[0][0]["id"]
                matched = "existing record (%s)" % duplicates[0][1]
            else:
                customer_id = db.save_customer(conn, {
                    "first_name": values["first_name"], "last_name": values["last_name"],
                    "email": values["email"], "phone_primary": values["phone"],
                    "business_name": values["business_name"] or None,
                    "customer_type": "business" if values["business_name"] else "individual",
                    "preferred_contact": values["preferred_contact"],
                    "status": "active",
                    "notes": "Created from %s enquiry." % values["enquiry_type"],
                })
                matched = "new record"

            enquiry_fields = dict(values)
            enquiry_fields.update({
                "customer_id": customer_id,
                "source": "website",
                "contact_method": values["preferred_contact"],
                "contact_details": values["email"] + (" / " + values["phone"] if values["phone"] else ""),
                "message": values["problem_description"],
                "source_page": back_url,
                "status": "new",
            })
            enquiry_id, ref = site_data.save_enquiry(conn, enquiry_fields)

            ticket_id = db.save_ticket(conn, {
                "customer_id": customer_id,
                "enquiry_id": enquiry_id,
                "source": "enquiry",
                "title": str("%s — %s %s" % (
                    values["enquiry_type"], values["device_make"], values["device_model"]
                )).strip(" —")[:255],
                "description": values["problem_description"],
                "device_make": values["device_make"],
                "device_model": values["device_model"],
                "serial_imei": values["serial_number"],
                "symptoms": values["problem_description"],
                "priority": URGENCY_PRIORITY.get(values["urgency"], "medium"),
                "status": "new_enquiry",
            })
            site_data.link_enquiry_ticket(conn, enquiry_id, ticket_id)

            saved_files = []
            for item in uploads(req)[:5]:
                name = os.path.basename(item.get("filename") or "attachment")
                ext = os.path.splitext(name)[1].lower()
                ctype = item.get("ctype") or "application/octet-stream"
                if ext not in config.ALLOWED_UPLOAD_EXT or ctype not in config.ALLOWED_UPLOAD_MIMES:
                    continue
                payload = item.get("content") or b""
                if len(payload) > config.MAX_CONTENT_LENGTH:
                    continue
                stored = secrets.token_hex(16) + ext
                path = os.path.join(config.UPLOAD_DIR, stored)
                with open(path, "wb") as fh:
                    fh.write(payload)
                db.save_upload(conn, name, stored, ctype, len(payload), None, "enquiry", enquiry_id)
                saved_files.append(name)

            support_email = setting(conn, "email", "support@sunsetcountry.tech")
            body = (
                "New enquiry %s\n\nName: %s %s\nEmail: %s\nPhone: %s\nBusiness: %s\n"
                "Type: %s\nUrgency: %s\nSuburb: %s\n\n%s\n\nMatched customer: %s\nAttachments: %s"
            ) % (ref, values["first_name"], values["last_name"], values["email"], values["phone"],
                 values["business_name"] or "-", values["enquiry_type"], values["urgency"],
                 values["location_suburb"] or "-", values["problem_description"], matched,
                 ", ".join(saved_files) or "none")
            result = send_email(support_email, "New SCT enquiry " + ref, body)
            site_data.add_notification(
                conn, support_email, "new_enquiry", "New SCT enquiry " + ref, body,
                audience="staff", related_type="enquiry", related_id=enquiry_id,
                status="sent" if result.get("mode") in ("sent", "logged") else "failed",
                error=result.get("error"),
            )
            ack = (
                "Hi %s,\n\nThanks for contacting Sunset Country Tech. We have received your request "
                "and assigned it reference %s.\n\nWe will be in touch using your preferred contact "
                "method. If you need to add anything, quote this reference number.\n\n"
                "Sunset Country Tech\nsupport@sunsetcountry.tech | 0415 474 056"
            ) % (values["first_name"], ref)
            ack_result = send_email(values["email"], "We received your request — " + ref, ack)
            site_data.add_notification(
                conn, values["email"], "enquiry_acknowledgement", "We received your request — " + ref,
                ack, related_type="enquiry", related_id=enquiry_id,
                status="sent" if ack_result.get("mode") in ("sent", "logged") else "failed",
                error=ack_result.get("error"),
            )
            site_data.add_consent(
                conn, "privacy_policy", "I agree to the privacy policy.",
                email=values["email"], customer_id=customer_id, channel="website",
                session_ref=ref, ip_hash=secrets.token_hex(16),
            )
        finally:
            conn.close()
        return redirect("/enquiry/success?ref=" + urllib.parse.quote(ref))

    # ------------------------------------------------------------------ #
    # Secure quote review (token is hashed at rest; never guessable)
    # ------------------------------------------------------------------ #
    @router.route("/quote/review/<token>", ["GET", "POST"])
    def quote_review(req, token):
        conn = db.get_connection()
        try:
            token_row = site_data.quote_token_lookup(conn, token)
            if token_row is None:
                return not_found(req)
            from datetime import datetime, timezone
            if token_row["expires_at"]:
                try:
                    if datetime.fromisoformat(token_row["expires_at"]) < datetime.now(timezone.utc):
                        return pub_render("quote_expired.html", req, page_title="Link expired")
                except ValueError:
                    pass
            quote = db.quote_by_id(conn, token_row["quote_id"])
            if quote is None:
                return not_found(req)
            items = db.quote_line_items(conn, quote["id"])
            customer = db.customer_by_id(conn, quote["customer_id"])
            message = ""
            if req.method == "POST":
                decision = fval(req, "decision")
                name = fval(req, "name").strip()
                email = fval(req, "email").strip().lower()
                comment = fval(req, "comment").strip()
                if decision not in ("approved", "declined") or not name or "@" not in email:
                    message = "Please provide your name, a valid email and choose an option."
                elif quote["status"] not in ("draft", "sent", "viewed"):
                    message = "This quote has already been responded to."
                else:
                    db.save_quote_approval(conn, quote["id"], name, email, comment)
                    db.update_quote_status(conn, quote["id"], decision)
                    site_data.mark_quote_token_used(conn, token_row["id"])
                    note = "%s quote %s by %s (%s). %s" % (
                        quote["quote_ref"], decision, name, email, comment
                    )
                    support_email = setting(conn, "email", "support@sunsetcountry.tech")
                    result = send_email(support_email, "Quote " + decision + " — " + quote["quote_ref"], note)
                    site_data.add_notification(
                        conn, support_email, "quote_" + decision, "Quote " + decision, note,
                        audience="staff", related_type="quote", related_id=quote["id"],
                        status="sent" if result.get("mode") in ("sent", "logged") else "failed",
                        error=result.get("error"),
                    )
                    return pub_render("quote_result.html", req, quote=quote, decision=decision,
                                      page_title="Quote " + decision)
        finally:
            conn.close()
        return pub_render("quote_review.html", req, quote=quote, items=items, customer=customer,
                          token=token, message=message, page_title="Review quote " + quote["quote_ref"])

    # ------------------------------------------------------------------ #
    # Customer authentication + portal (separate from staff sessions)
    # ------------------------------------------------------------------ #
    def customer_session(req):
        token = h["request_cookies"]().get("sct_customer")
        sess = auth.get_session_user(token)
        if not sess or sess.get("role") != "customer":
            return None
        return sess

    def portal_guard(req):
        sess = customer_session(req)
        if sess is None:
            return redirect("/login?next=" + urllib.parse.quote(req.path))
        return sess

    @router.route("/login", ["GET", "POST"])
    def customer_login(req):
        if customer_session(req):
            return redirect("/portal")
        message = ""
        if req.method == "POST":
            action = fval(req, "action")
            email = fval(req, "email").strip().lower()
            conn = db.get_connection()
            try:
                if action == "register":
                    ref = fval(req, "reference").strip().upper()
                    password = fval(req, "password")
                    if len(password) < 10:
                        message = "Use a password of at least 10 characters."
                    else:
                        acct = site_data.account_by_email(conn, email)
                        if acct:
                            message = "An account already exists for that email."
                        else:
                            row = conn.execute(
                                "SELECT c.id FROM customers c JOIN enquiries e ON e.customer_id = c.id"
                                " WHERE lower(c.email)=lower(%s) AND e.enquiry_ref=%s LIMIT 1",
                                (email, ref),
                            ).fetchone()
                            if row is None:
                                message = "We could not match that email and reference number."
                            else:
                                site_data.create_customer_account(
                                    conn, row["id"], email, auth.hash_password(password)
                                )
                                message = "Account created. Sign in below."
                else:
                    password = fval(req, "password")
                    acct = site_data.account_by_email(conn, email)
                    if acct and acct["status"] == "active" and auth.verify_password(password, acct["password_hash"]):
                        token = auth.create_session(acct["customer_id"], "customer", email)
                        site_data.update_customer_account(conn, acct["id"], last_login=now_iso())
                        nxt = qsl(req, "next") or "/portal"
                        if not nxt.startswith("/") or nxt.startswith("//"):
                            nxt = "/portal"
                        return {"__redirect__": nxt, "__cookie__": token,
                                "__cookie_name__": "sct_customer"}
                    message = "Incorrect email or password."
            finally:
                conn.close()
        return pub_render("login.html", req, page_title="Customer login", message=message,
                          registering=fval(req, "action") == "register")

    @router.route("/logout-customer", ["POST"])
    def customer_logout(req):
        auth.delete_session(h["request_cookies"]().get("sct_customer"))
        return {"__redirect__": "/", "__cookie__": "", "__cookie_name__": "sct_customer",
                "__cookie_delete__": True}

    @router.route("/portal", ["GET"])
    def portal(req):
        sess = portal_guard(req)
        if isinstance(sess, dict) and "__redirect__" in sess:
            return sess
        conn = db.get_connection()
        try:
            customer = db.customer_by_id(conn, sess["user_id"])
            tickets = db.tickets_list(conn, customer_id=sess["user_id"], limit=50)
            quotes = conn.execute(
                "SELECT * FROM quotes WHERE customer_id = %s ORDER BY id DESC LIMIT 50",
                (sess["user_id"],),
            ).fetchall()
            appointments = db.appointments_list(conn, customer_id=sess["user_id"], limit=50)
            invoices = db.invoices_list(conn, customer_id=sess["user_id"], limit=50)
            services = db.service_records(conn, customer_id=sess["user_id"], limit=50)
            notes = db.work_notes(conn, sess["user_id"], note_type="customer", limit=50)
        finally:
            conn.close()
        return pub_render("portal.html", req, page_title="My account", customer=customer,
                          tickets=tickets, quotes=quotes, appointments=appointments,
                          invoices=invoices, services=services, notes=notes)

    @router.route("/portal/quotes/<int:qid>/review", ["GET"])
    def portal_quote_link(req, qid):
        sess = portal_guard(req)
        if isinstance(sess, dict) and "__redirect__" in sess:
            return sess
        conn = db.get_connection()
        try:
            quote = db.quote_by_id(conn, qid)
            if quote is None or quote["customer_id"] != sess["user_id"]:
                return not_found(req)
            token = site_data.create_quote_token(conn, qid)
        finally:
            conn.close()
        return redirect("/quote/review/" + token)

    # ------------------------------------------------------------------ #
    # SEO endpoints
    # ------------------------------------------------------------------ #
    @router.route("/robots.txt", ["GET"])
    def robots(req):
        conn = db.get_connection()
        try:
            site = (site_data.setting(conn, "website", "") or "").rstrip("/")
        finally:
            conn.close()
        body = "User-agent: *\nAllow: /\nSitemap: %s/sitemap.xml\n" % site
        return {"__raw__": body, "__content_type__": "text/plain"}

    @router.route("/sitemap.xml", ["GET"])
    def sitemap(req):
        conn = db.get_connection()
        try:
            pages = site_data.service_pages(conn)
            site = (site_data.setting(conn, "website", "") or "").rstrip("/")
        finally:
            conn.close()
        urls = ["/", "/services", "/about", "/contact", "/support/request", "/quote",
                "/service-area", "/faq", "/privacy", "/terms", "/service-terms",
                "/remote-support-consent"]
        urls += ["/services/" + p["slug"] for p in pages]
        xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        xml += "".join("<url><loc>%s%s</loc></url>" % (site, u) for u in urls)
        xml += "</urlset>"
        return {"__raw__": xml, "__content_type__": "application/xml"}
