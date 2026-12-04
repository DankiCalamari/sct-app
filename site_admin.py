"""Internal administration for website content and the public enquiry inbox."""
import os
import urllib.parse

import db
import site_data
from emailer import mail_config, send_email, test_imap, test_smtp


def register(router, h):
    render = h["render"]
    redirect = h["redirect"]
    flash = h["flash"]
    admin_required = h["admin_required"]

    def fval(req, key, default=""):
        form = req.form
        values = form.get("field", {}).get(key) if "field" in form else form.get(key)
        return (values[0] if values else default) or default

    def qv(req, key, default=""):
        values = req.query.get(key) or []
        return values[0] if values else default

    def field(name, label, value="", kind="text", extra=""):
        return {"name": name, "label": label, "value": value, "kind": kind, "extra": extra}

    def section(req, template="admin/website_section.html", **ctx):
        ctx.setdefault("active", "website")
        ctx.setdefault("delete_base", (req.path or "").rstrip("/"))
        ctx.setdefault("sections", [
            ("Settings", "/admin/website/settings"),
            ("Logo & favicon", "/admin/website/logo"),
            ("Service pages", "/admin/website/services"),
            ("FAQs", "/admin/website/faqs"),
            ("Service areas", "/admin/website/areas"),
            ("Legal & info pages", "/admin/website/pages"),
            ("Homepage blocks", "/admin/website/blocks"),
        ])
        return render(template, **ctx)

    def uploaded_files(req):
        form = req.form
        return form.get("file", []) if "field" in form else []

    # ------------------------------------------------------------------ #
    # Brand assets (logo / favicon)
    # ------------------------------------------------------------------ #
    @router.route("/admin/website/logo", ["GET", "POST"])
    @admin_required
    def admin_logo(req):
        conn = db.get_connection()
        try:
            if req.method == "POST":
                key = fval(req, "asset_key")
                if key not in ("logo", "favicon"):
                    key = "logo"
                if fval(req, "action") == "clear":
                    site_data.delete_asset(conn, key)
                    flash("success", key.title() + " reset to the default.")
                else:
                    files = uploaded_files(req)
                    if not files:
                        flash("error", "Choose an image file first.")
                    else:
                        item = files[0]
                        name = os.path.basename(item.get("filename") or "logo")
                        ext = os.path.splitext(name)[1].lower()
                        ctype = item.get("ctype") or "application/octet-stream"
                        allowed = {
                            ".png": "image/png", ".jpg": "image/jpeg",
                            ".jpeg": "image/jpeg", ".svg": "image/svg+xml",
                            ".webp": "image/webp", ".ico": "image/x-icon",
                        }
                        payload = item.get("content") or b""
                        if ext not in allowed or len(payload) > 2 * 1024 * 1024:
                            flash("error", "Use a PNG, JPG, SVG, WebP or ICO image under 2 MB.")
                        else:
                            site_data.save_asset(conn, key, name, allowed[ext], payload)
                            flash("success", key.title() + " uploaded.")
                return {"__redirect__": "/admin/website/logo"}
            assets = {k: site_data.asset(conn, k) for k in ("logo", "favicon")}
        finally:
            conn.close()
        return section(req, template="admin/logo.html", title="Logo & favicon",
                       heading="Logo & favicon", assets=assets, rows=[], fields=[])

    # ------------------------------------------------------------------ #
    # Mail / communications
    # ------------------------------------------------------------------ #
    @router.route("/admin/mail", ["GET"])
    @admin_required
    def admin_mail(req):
        conn = db.get_connection()
        try:
            rows = site_data.email_messages(conn, limit=200)
        finally:
            conn.close()
        return render("admin/mail.html", messages=rows, active="mail")

    @router.route("/admin/mail/<int:mid>/reply", ["POST"])
    @admin_required
    def admin_mail_reply(req, mid):
        body = fval(req, "body").strip()
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT * FROM email_messages WHERE id = %s", (mid,)).fetchone()
            if row is None:
                flash("error", "Message not found.")
            elif not body:
                flash("error", "Reply cannot be empty.")
            else:
                subject = row["subject"] if row["subject"].lower().startswith("re:") else "Re: " + (row["subject"] or "")
                result = send_email(row["from_email"], subject, body)
                if result.get("mode") in ("sent", "logged"):
                    site_data.mark_email_status(conn, mid, "replied")
                    flash("success", "Reply sent.")
                else:
                    flash("error", "Send failed: " + str(result.get("error", "unknown")))
        finally:
            conn.close()
        return {"__redirect__": "/admin/mail"}

    @router.route("/admin/export.sql", ["GET"])
    @admin_required
    def admin_export(req):
        """Admin-only SQL data dump for migrating to a new host."""
        conn = db.get_connection()
        try:
            tables = [list(r.values())[0] for r in conn.execute("SHOW TABLES").fetchall()]
            lines = ["SET FOREIGN_KEY_CHECKS=0;"]
            for table in tables:
                if table == "schema_version":
                    continue
                cols = [r["Field"] for r in conn.execute("SHOW COLUMNS FROM `%s`" % table).fetchall()]
                rows = conn.execute("SELECT * FROM `%s`" % table).fetchall()
                if not rows:
                    continue
                values = []
                for row in rows:
                    cells = []
                    for col in cols:
                        value = row[col]
                        if value is None:
                            cells.append("NULL")
                        elif isinstance(value, (bytes, bytearray)):
                            cells.append("X'%s'" % bytes(value).hex())
                        elif isinstance(value, bool):
                            cells.append("1" if value else "0")
                        elif isinstance(value, (int, float)):
                            cells.append(str(value))
                        else:
                            text = str(value).replace("\\", "\\\\").replace("'", "''")
                            cells.append("'" + text + "'")
                    values.append("(" + ",".join(cells) + ")")
                lines.append(
                    "INSERT INTO `%s` (%s) VALUES %s;"
                    % (table, ",".join("`%s`" % c for c in cols), ",".join(values))
                )
            lines.append("SET FOREIGN_KEY_CHECKS=1;")
        finally:
            conn.close()
        return {"__raw__": "\n".join(lines), "__content_type__": "application/sql"}

    @router.route("/admin/mail/diagnose", ["GET"])
    @admin_required
    def admin_mail_diagnose(req):
        import socket
        cfg = mail_config()
        ports = {}
        for label, port in (("smtp_465", 465), ("smtp_587", 587), ("imap_993", 993)):
            host = cfg["imap_host"] if label == "imap_993" else cfg["smtp_host"]
            try:
                sock = socket.create_connection((host, port), timeout=8)
                sock.close()
                ports[label] = "open"
            except Exception as exc:
                ports[label] = str(exc)
        smtp_result = test_smtp(cfg.get("email_reply_to") or cfg.get("email_from"))
        imap_result = test_imap()
        return {"__json__": {
            "host": cfg["smtp_host"], "port": cfg["smtp_port"],
            "security": cfg.get("smtp_security"), "ports": ports,
            "smtp": smtp_result, "imap": imap_result,
        }}

    @router.route("/admin/mail/settings", ["GET", "POST"])
    @admin_required
    def admin_mail_settings(req):
        keys = [
            "email_method", "email_from", "email_reply_to",
            "smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_security",
            "imap_enabled", "imap_host", "imap_port", "imap_user",
            "imap_password", "imap_use_ssl", "imap_mailbox", "imap_poll_seconds",
        ]
        conn = db.get_connection()
        try:
            if req.method == "POST":
                action = fval(req, "action")
                if action == "test_smtp":
                    recipient = fval(req, "test_to") or mail_config()["email_reply_to"]
                    result = test_smtp(recipient)
                    flash("success" if result["ok"] else "error",
                          "SMTP test sent to " + recipient if result["ok"]
                          else "SMTP test failed: " + str(result["error"]))
                elif action == "test_imap":
                    result = test_imap()
                    flash("success" if result["ok"] else "error",
                          "IMAP connection OK" if result["ok"]
                          else "IMAP test failed: " + str(result["error"]))
                else:
                    for key in keys:
                        if key.endswith("_password"):
                            if fval(req, "clear_" + key):
                                site_data.delete_mail_setting(conn, key)
                            elif fval(req, key):
                                site_data.set_mail_setting(conn, key, fval(req, key))
                            continue
                        value = fval(req, key)
                        if value:
                            site_data.set_mail_setting(conn, key, value)
                        else:
                            site_data.delete_mail_setting(conn, key)
                    flash("success", "Mail settings saved.")
                return {"__redirect__": "/admin/mail/settings"}
            stored = site_data.mail_settings_map(conn)
        finally:
            conn.close()
        cfg = mail_config()
        return render(
            "admin/mail_settings.html",
            stored=stored,
            cfg=cfg,
            has_smtp_password=bool(cfg.get("smtp_password")),
            has_imap_password=bool(cfg.get("imap_password")),
            active="mail",
        )

    # ------------------------------------------------------------------ #
    # Enquiry inbox
    # ------------------------------------------------------------------ #
    @router.route("/enquiries", ["GET"])
    @admin_required
    def enquiries(req):
        conn = db.get_connection()
        try:
            rows = site_data.enquiries_list(conn, status=qv(req, "status") or None,
                                            search=qv(req, "search"))
        finally:
            conn.close()
        return render("admin/enquiries.html", rows=rows, active="enquiries",
                      status=qv(req, "status"), search=qv(req, "search"))

    @router.route("/enquiries/<int:eid>", ["GET"])
    @admin_required
    def enquiry_detail(req, eid):
        conn = db.get_connection()
        try:
            row = site_data.enquiry_by_id(conn, eid)
            ticket = db.ticket_by_id(conn, row["ticket_id"]) if row and row["ticket_id"] else None
            uploads = db.file_uploads_by_ref(conn, "enquiry", eid) if row else []
        finally:
            conn.close()
        if row is None:
            return {"__redirect__": "/enquiries"}
        return render("admin/enquiry_detail.html", row=row, ticket=ticket, uploads=uploads,
                      active="enquiries")

    @router.route("/enquiries/<int:eid>/status", ["POST"])
    @admin_required
    def enquiry_status(req, eid):
        conn = db.get_connection()
        try:
            site_data.set_enquiry_status(conn, eid, fval(req, "status"),
                                         fval(req, "notes") or None)
        finally:
            conn.close()
        flash("success", "Enquiry updated.")
        return {"__redirect__": "/enquiries/%s" % eid}

    # ------------------------------------------------------------------ #
    # Website settings
    # ------------------------------------------------------------------ #
    @router.route("/admin/website", ["GET"])
    @admin_required
    def website_home(req):
        return {"__redirect__": "/admin/website/settings"}

    @router.route("/admin/website/settings", ["GET", "POST"])
    @admin_required
    def website_settings(req):
        conn = db.get_connection()
        try:
            if req.method == "POST":
                for key in site_data.settings_map(conn):
                    value = fval(req, "s_" + key)
                    site_data.set_setting(conn, key, value)
                flash("success", "Website settings saved.")
                return {"__redirect__": "/admin/website/settings"}
            settings = site_data.settings_map(conn)
        finally:
            conn.close()
        fields = [field("s_" + k, k.replace("_", " ").title(), v,
                        "textarea" if k in ("footer_note", "announcement", "hero_subheading") else "text")
                  for k, v in settings.items()]
        return section(req, title="Website settings", heading="Settings", fields=fields,
                       form_action="/admin/website/settings", rows=[], allow_create=False)

    # ------------------------------------------------------------------ #
    # Service pages
    # ------------------------------------------------------------------ #
    @router.route("/admin/website/services", ["GET", "POST"])
    @admin_required
    def admin_services(req):
        conn = db.get_connection()
        try:
            if req.method == "POST":
                data = {k: fval(req, k) for k in (
                    "slug", "title", "short_description", "overview", "common_problems",
                    "what_includes", "what_to_expect", "faq", "meta_title", "meta_description",
                    "is_published", "sort_order")}
                if fval(req, "id"):
                    data["id"] = int(fval(req, "id"))
                site_data.save_service_page(conn, data)
                flash("success", "Service page saved.")
                return {"__redirect__": "/admin/website/services"}
            editing_id = qv(req, "edit")
            editing = site_data.service_page_by_id(conn, int(editing_id)) if editing_id.isdigit() else None
            rows = site_data.service_pages(conn, published_only=False)
        finally:
            conn.close()
        fields = [
            field("slug", "Slug", editing["slug"] if editing else ""),
            field("title", "Title", editing["title"] if editing else ""),
            field("short_description", "Short description", editing["short_description"] if editing else ""),
            field("overview", "Overview", editing["overview"] if editing else "", "textarea"),
            field("common_problems", "Common problems (one per line)", editing["common_problems"] if editing else "", "textarea"),
            field("what_includes", "What it includes (one per line)", editing["what_includes"] if editing else "", "textarea"),
            field("what_to_expect", "What to expect (one per line)", editing["what_to_expect"] if editing else "", "textarea"),
            field("faq", "FAQ (one question per line)", editing["faq"] if editing else "", "textarea"),
            field("meta_title", "SEO title", editing["meta_title"] if editing else ""),
            field("meta_description", "SEO description", editing["meta_description"] if editing else "", "textarea"),
            field("sort_order", "Sort order", editing["sort_order"] if editing else "0", "number"),
            field("is_published", "Published", "1", "checkbox_on" if editing and editing["is_published"] else "checkbox"),
        ]
        if editing:
            fields.append(field("id", "", editing["id"], "hidden"))
        return section(req, title="Service pages", heading="Service pages", rows=rows,
                       row_label=lambda r: r["title"], row_edit="/admin/website/services?edit=%s",
                       fields=fields, form_action="/admin/website/services",
                       form_title="Edit service" if editing else "Add service")

    @router.route("/admin/website/services/<int:pid>/delete", ["POST"])
    @admin_required
    def admin_service_delete(req, pid):
        site_data.delete_service_page(db.get_connection(), pid)
        flash("success", "Service page deleted.")
        return {"__redirect__": "/admin/website/services"}

    # ------------------------------------------------------------------ #
    # FAQs
    # ------------------------------------------------------------------ #
    @router.route("/admin/website/faqs", ["GET", "POST"])
    @admin_required
    def admin_faqs(req):
        conn = db.get_connection()
        try:
            if req.method == "POST":
                data = {k: fval(req, k) for k in ("question", "answer", "category", "sort_order", "is_published")}
                if fval(req, "id"):
                    data["id"] = int(fval(req, "id"))
                site_data.save_faq(conn, data)
                flash("success", "FAQ saved.")
                return {"__redirect__": "/admin/website/faqs"}
            editing_id = qv(req, "edit")
            editing = site_data.faq_by_id(conn, int(editing_id)) if editing_id.isdigit() else None
            rows = site_data.faqs(conn, published_only=False)
        finally:
            conn.close()
        fields = [
            field("question", "Question", editing["question"] if editing else ""),
            field("answer", "Answer", editing["answer"] if editing else "", "textarea"),
            field("category", "Category", editing["category"] if editing else "General"),
            field("sort_order", "Sort order", editing["sort_order"] if editing else "0", "number"),
            field("is_published", "Published", "1", "checkbox_on" if editing and editing["is_published"] else "checkbox"),
        ]
        if editing:
            fields.append(field("id", "", editing["id"], "hidden"))
        return section(req, title="FAQs", heading="FAQs", rows=rows,
                       row_label=lambda r: r["question"], row_edit="/admin/website/faqs?edit=%s",
                       fields=fields, form_action="/admin/website/faqs",
                       form_title="Edit FAQ" if editing else "Add FAQ")

    @router.route("/admin/website/faqs/<int:fid>/delete", ["POST"])
    @admin_required
    def admin_faq_delete(req, fid):
        site_data.delete_faq(db.get_connection(), fid)
        flash("success", "FAQ deleted.")
        return {"__redirect__": "/admin/website/faqs"}

    # ------------------------------------------------------------------ #
    # Service areas
    # ------------------------------------------------------------------ #
    @router.route("/admin/website/areas", ["GET", "POST"])
    @admin_required
    def admin_areas(req):
        conn = db.get_connection()
        try:
            if req.method == "POST":
                data = {k: fval(req, k) for k in ("name", "description", "is_primary", "is_active", "sort_order")}
                if fval(req, "id"):
                    data["id"] = int(fval(req, "id"))
                site_data.save_area(conn, data)
                flash("success", "Service area saved.")
                return {"__redirect__": "/admin/website/areas"}
            editing_id = qv(req, "edit")
            editing = site_data.area_by_id(conn, int(editing_id)) if editing_id.isdigit() else None
            rows = site_data.service_areas(conn, active_only=False)
        finally:
            conn.close()
        fields = [
            field("name", "Name", editing["name"] if editing else ""),
            field("description", "Description", editing["description"] if editing else ""),
            field("sort_order", "Sort order", editing["sort_order"] if editing else "0", "number"),
            field("is_primary", "Primary area", "1", "checkbox_on" if editing and editing["is_primary"] else "checkbox"),
            field("is_active", "Active", "1", "checkbox_on" if not editing or editing["is_active"] else "checkbox"),
        ]
        if editing:
            fields.append(field("id", "", editing["id"], "hidden"))
        return section(req, title="Service areas", heading="Service areas", rows=rows,
                       row_label=lambda r: r["name"], row_edit="/admin/website/areas?edit=%s",
                       fields=fields, form_action="/admin/website/areas",
                       form_title="Edit area" if editing else "Add area")

    @router.route("/admin/website/areas/<int:aid>/delete", ["POST"])
    @admin_required
    def admin_area_delete(req, aid):
        site_data.delete_area(db.get_connection(), aid)
        flash("success", "Service area deleted.")
        return {"__redirect__": "/admin/website/areas"}

    # ------------------------------------------------------------------ #
    # Legal / information pages
    # ------------------------------------------------------------------ #
    @router.route("/admin/website/pages", ["GET", "POST"])
    @admin_required
    def admin_pages(req):
        conn = db.get_connection()
        try:
            if req.method == "POST":
                data = {k: fval(req, k) for k in (
                    "slug", "title", "body", "meta_title", "meta_description", "is_published")}
                if fval(req, "id"):
                    data["id"] = int(fval(req, "id"))
                site_data.save_website_page(conn, data)
                flash("success", "Page saved.")
                return {"__redirect__": "/admin/website/pages"}
            editing_id = qv(req, "edit")
            editing = None
            if editing_id.isdigit():
                editing = conn.execute("SELECT * FROM website_pages WHERE id = %s", (editing_id,)).fetchone()
            rows = site_data.website_pages(conn)
        finally:
            conn.close()
        fields = [
            field("slug", "URL slug", editing["slug"] if editing else ""),
            field("title", "Title", editing["title"] if editing else ""),
            field("body", "Body", editing["body"] if editing else "", "textarea"),
            field("meta_title", "SEO title", editing["meta_title"] if editing else ""),
            field("meta_description", "SEO description", editing["meta_description"] if editing else "", "textarea"),
            field("is_published", "Published", "1", "checkbox_on" if not editing or editing["is_published"] else "checkbox"),
        ]
        if editing:
            fields.append(field("id", "", editing["id"], "hidden"))
        return section(req, title="Information pages", heading="Information pages", rows=rows,
                       row_label=lambda r: r["title"], row_edit="/admin/website/pages?edit=%s",
                       fields=fields, form_action="/admin/website/pages",
                       form_title="Edit page" if editing else "Add page",
                       note="Legal pages are marked for business review. Confirm wording before publication.")

    # ------------------------------------------------------------------ #
    # Homepage blocks
    # ------------------------------------------------------------------ #
    @router.route("/admin/website/blocks", ["GET", "POST"])
    @admin_required
    def admin_blocks(req):
        conn = db.get_connection()
        try:
            if req.method == "POST":
                data = {k: fval(req, k) for k in ("block_key", "title", "body", "cta_label", "cta_url", "image_url")}
                site_data.save_content_block(conn, data)
                flash("success", "Content block saved.")
                return {"__redirect__": "/admin/website/blocks"}
            rows = [dict(r) for r in site_data.content_blocks(conn).values()]
            editing_key = qv(req, "edit")
            editing = site_data.content_block(conn, editing_key) if editing_key else None
        finally:
            conn.close()
        fields = [
            field("block_key", "Key", editing["block_key"] if editing else "", "select",
                  extra=",".join(r["block_key"] for r in rows)),
            field("title", "Title", editing["title"] if editing else ""),
            field("body", "Body", editing["body"] if editing else "", "textarea"),
            field("cta_label", "Button label", editing["cta_label"] if editing else ""),
            field("cta_url", "Button URL", editing["cta_url"] if editing else ""),
            field("image_url", "Image URL", editing["image_url"] if editing else ""),
        ]
        return section(req, title="Homepage blocks", heading="Homepage blocks", rows=rows,
                       row_label=lambda r: r["block_key"], row_edit="/admin/website/blocks?edit=%s",
                       fields=fields, form_action="/admin/website/blocks", form_title="Edit block")

    # ------------------------------------------------------------------ #
    # Secure quote review links
    # ------------------------------------------------------------------ #
    @router.route("/admin/quotes/<int:qid>/review-link", ["GET"])
    @admin_required
    def review_link(req, qid):
        conn = db.get_connection()
        try:
            quote = db.quote_by_id(conn, qid)
            token = site_data.create_quote_token(conn, qid)
        finally:
            conn.close()
        if quote is None:
            return {"__redirect__": "/quotes"}
        return render("admin/review_link.html", quote=quote,
                      link="/quote/review/" + token, active="quotes")
