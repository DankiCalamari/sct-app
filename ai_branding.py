"""AI Branding Studio — Cloudflare Workers AI image generation.

This module implements the full feature inside the existing SCT application:
server-side generation, persistent image storage, usage accounting, a library,
regeneration, downloads, deletion and administrator configuration.

It follows the same conventions as the rest of the app: stdlib HTTP, Jinja2
templates, the MySQL schema (migrations), audit logging, and the existing
role-based authentication (``admin`` / ``technician`` / ``viewer``).

Images are stored on persistent disk (``data/ai_images/`` — the same durable
data volume as the rest of the app) with metadata in ``ai_images``. Large
binaries are never placed in the database.
"""
import datetime
import json
import os
import threading
import time
import uuid

import cloudflare_ai
import config
import db

STYLES = [
    "Minimalist",
    "Modern Australian",
    "Corporate",
    "Professional",
    "Geometric",
    "Abstract",
    "Outback inspired",
    "Photorealistic",
    "Illustrative",
    "Vintage",
    "Contemporary",
]

# Style influence added to the prompt (users' own words are always kept first).
STYLE_PROMPTS = {
    "Minimalist": "minimalist, clean composition, lots of negative space, simple shapes, restrained palette",
    "Modern Australian": "modern Australian design, coastal and outback influences, natural light, contemporary",
    "Corporate": "corporate professional look, clean, trustworthy, business-friendly composition",
    "Professional": "professional studio quality, polished, crisp, well-lit",
    "Geometric": "geometric shapes, bold lines, abstract geometry, structured layout",
    "Abstract": "abstract art, flowing forms, imaginative, expressive",
    "Outback inspired": "outback inspired, earthy tones, wide open landscapes, red earth and sky, Australian flavour",
    "Photorealistic": "photorealistic, realistic, high detail, natural lighting, photograph",
    "Illustrative": "illustrative, hand-drawn style, clean linework, editorial illustration",
    "Vintage": "vintage, retro, nostalgic, warm faded tones, classic feel",
    "Contemporary": "contemporary, modern, sleek, trendy, current design",
}

# SCT brand preset (optional, opt-in per image).
BRAND_TEXT = (
    "Sunset Country Tech brand: professional, approachable, trustworthy, modern, "
    "affordable, Australian, friendly and technically capable. "
    "Palette: charcoal #20252B, burnt orange #D96C36, warm amber #F2B544, "
    "cream #F7F3EA, eucalyptus green #718477. "
    "Typography feel: Space Grotesk, Exo 2, Inter. "
    "Australian identity, warm sunset light, clear and friendly presentation."
)

DEFAULT_MODEL = (config.CLOUDFLARE_AI_MODEL or cloudflare_ai.DEFAULT_MODEL).strip()
DEFAULT_FALLBACK = (config.CLOUDFLARE_FALLBACK_MODEL or cloudflare_ai.FALLBACK_MODEL).strip()

# Sensible defaults, overridable from ai_settings.
DEFAULT_SETTINGS = {
    "ai_enabled": "1",
    "default_model": config.CLOUDFLARE_AI_MODEL,
    "fallback_model": config.CLOUDFLARE_FALLBACK_MODEL,
    "default_width": "1024",
    "default_height": "1024",
    "per_user_daily_limit": "20",
    "global_daily_limit": "200",
    "neurons_per_image_estimate": "100",
    "allowed_styles": json.dumps(STYLES),
    "timeout_seconds": str(config.AI_TIMEOUT),
}

# Per-user generate rate limit (abuse protection) — sliding window.
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS = {}  # user_id -> [monotonic timestamps]
RATE_WINDOW_SECONDS = 60
RATE_MAX_REQUESTS = 10


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #
def _ai_dir():
    d = os.path.join(config.DATA_DIR, "ai_images")
    os.makedirs(d, exist_ok=True)
    return d


def _abs_from_stored(stored):
    """Resolve a stored path safely, preventing traversal outside the data dir.

    ``stored`` is relative to ``DATA_DIR`` (e.g. ``ai_images/<uuid>.png``).
    """
    base = os.path.realpath(config.DATA_DIR)
    candidate = os.path.realpath(os.path.join(base, stored))
    if candidate != base and not candidate.startswith(base + os.sep):
        raise ValueError("Invalid image path.")
    return candidate


def _ext_for_mime(mime):
    if "jpeg" in mime or "jpg" in mime:
        return ".jpg"
    if "png" in mime:
        return ".png"
    if "webp" in mime:
        return ".webp"
    if "gif" in mime:
        return ".gif"
    return ".bin"


def save_image_bytes(data, mime):
    """Write bytes atomically and return the relative storage path."""
    d = _ai_dir()
    stored = "ai_images/%s%s" % (uuid.uuid4().hex, _ext_for_mime(mime or "image/png"))
    abs_path = os.path.join(d, os.path.basename(stored))
    tmp = abs_path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, abs_path)
    return stored


def delete_image_file(stored):
    if not stored:
        return
    try:
        abs_path = _abs_from_stored(stored)
        if os.path.isfile(abs_path):
            os.remove(abs_path)
    except (OSError, ValueError):
        pass


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #
def get_settings(conn):
    out = dict(DEFAULT_SETTINGS)
    try:
        rows = conn.execute("SELECT setting_key, setting_value FROM ai_settings").fetchall()
        for r in rows:
            out[r["setting_key"]] = r["setting_value"] if r["setting_value"] is not None else ""
    except Exception:
        pass
    return out


def set_setting(conn, key, value):
    conn.execute(
        "INSERT INTO ai_settings (setting_key, setting_value, updated_at) VALUES (%s, %s, %s) "
        "ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value), updated_at = VALUES(updated_at)",
        (key, value, db.now_iso()),
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# Usage
# --------------------------------------------------------------------------- #
def _today():
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def _get_usage_row(conn, user_id):
    try:
        row = conn.execute(
            "SELECT images_generated, neurons_estimated FROM ai_usage "
            "WHERE user_id = %s AND usage_date = %s",
            (user_id, _today()),
        ).fetchone()
        if row:
            return int(row["images_generated"]), int(row["neurons_estimated"] or 0)
    except Exception:
        pass
    return 0, 0


def _get_global_usage(conn):
    try:
        row = conn.execute(
            "SELECT images_generated, neurons_estimated FROM ai_daily_global WHERE usage_date = %s",
            (_today(),),
        ).fetchone()
        if row:
            return int(row["images_generated"]), int(row["neurons_estimated"] or 0)
    except Exception:
        pass
    return 0, 0


def _bump_usage(conn, user_id, neurons):
    today = _today()
    now = db.now_iso()
    # Per-user (upsert + increment, atomic).
    conn.execute(
        "INSERT INTO ai_usage (user_id, usage_date, images_generated, neurons_estimated, created_at, updated_at) "
        "VALUES (%s, %s, 1, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE images_generated = images_generated + 1, "
        "neurons_estimated = neurons_estimated + VALUES(neurons_estimated), updated_at = VALUES(updated_at)",
        (user_id, today, neurons, now, now),
    )
    # Global (upsert + increment, atomic).
    conn.execute(
        "INSERT INTO ai_daily_global (usage_date, images_generated, neurons_estimated, created_at, updated_at) "
        "VALUES (%s, 1, %s, %s, %s) "
        "ON DUPLICATE KEY UPDATE images_generated = images_generated + 1, "
        "neurons_estimated = neurons_estimated + VALUES(neurons_estimated), updated_at = VALUES(updated_at)",
        (today, neurons, now, now),
    )
    conn.commit()


def usage_summary(conn, user_id, is_admin=False):
    settings = get_settings(conn)
    per_user = _int(settings.get("per_user_daily_limit"), 20)
    global_limit = _int(settings.get("global_daily_limit"), 200)
    used, neurons = _get_usage_row(conn, user_id)
    g_used, g_neurons = _get_global_usage(conn)
    return {
        "used_today": used,
        "limit_today": per_user,
        "remaining_today": max(0, per_user - used),
        "global_used_today": g_used,
        "global_limit_today": global_limit,
        "global_remaining_today": max(0, global_limit - g_used),
        "neurons_used_today": neurons,
        "neurons_limit_estimate": per_user * _int(settings.get("neurons_per_image_estimate"), 100),
        "is_admin": bool(is_admin),
    }


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# Images
# --------------------------------------------------------------------------- #
def _image_row_to_dict(row, include_binary=False):
    if row is None:
        return None
    out = {
        "id": row["id"],
        "prompt": row["prompt"],
        "negative_prompt": row.get("negative_prompt") or "",
        "style": row["style"],
        "model": row["model_used"],
        "width": int(row["width"]),
        "height": int(row["height"]),
        "aspect_ratio": row.get("aspect_ratio"),
        "created_at": row["created_at"],
        "is_sct_brand": bool(row.get("is_sct_brand")),
        "seed": row.get("seed"),
        "parent_image_id": row.get("parent_image_id"),
        "size_bytes": int(row.get("size_bytes") or 0),
        "mime_type": row.get("mime_type") or "image/png",
    }
    if include_binary:
        out["storage_path"] = row.get("storage_path")
    return out


def list_images(conn, user_id, is_admin=False, limit=50, offset=0, include_unavailable=False):
    if is_admin:
        rows = conn.execute(
            "SELECT * FROM ai_images ORDER BY id DESC LIMIT %s OFFSET %s",
            (limit, offset),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM ai_images WHERE user_id = %s ORDER BY id DESC LIMIT %s OFFSET %s",
            (user_id, limit, offset),
        ).fetchall()
    return [_image_row_to_dict(r) for r in rows]


def get_image(conn, image_id, user_id=None, is_admin=False):
    row = conn.execute("SELECT * FROM ai_images WHERE id = %s", (image_id,)).fetchone()
    if row is None:
        return None
    if not is_admin and user_id is not None and int(row["user_id"]) != int(user_id):
        return None
    return _image_row_to_dict(row, include_binary=True)


def count_images(conn, user_id=None, is_admin=False):
    if is_admin:
        row = conn.execute("SELECT COUNT(*) AS n FROM ai_images").fetchone()
    else:
        row = conn.execute("SELECT COUNT(*) AS n FROM ai_images WHERE user_id = %s", (user_id,)).fetchone()
    return int(list(row.values())[0]) if row else 0


# --------------------------------------------------------------------------- #
# Prompt construction
# --------------------------------------------------------------------------- #
def _build_prompt(user_prompt, style, use_brand):
    pieces = [user_prompt.strip()]
    style_text = STYLE_PROMPTS.get(style)
    if style_text:
        pieces.append(style_text)
    if use_brand:
        pieces.append(BRAND_TEXT)
    return " ".join(pieces)


# --------------------------------------------------------------------------- #
# Rate limiting (in-process, per user)
# --------------------------------------------------------------------------- #
def _rate_limit_ok(user_id):
    now = time.monotonic()
    with _RATE_LOCK:
        bucket = _RATE_BUCKETS.setdefault(user_id, [])
        # drop old
        while bucket and now - bucket[0] > RATE_WINDOW_SECONDS:
            bucket.pop(0)
        if len(bucket) >= RATE_MAX_REQUESTS:
            return False
        bucket.append(now)
        return True


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #
def generate_image(req, user, data, conn=None):
    """Validate and generate. Returns a JSON-ready dict (success=True)."""
    settings = get_settings(conn)
    if _int(settings.get("ai_enabled"), 1) != 1:
        return _err("AI image generation is disabled by the administrator.", 403)

    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return _err("Please describe the image you want to generate.", 400)
    if len(prompt) > 2000:
        return _err("Prompt is too long (max 2000 characters).", 400)
    negative = (data.get("negative_prompt") or "").strip()
    if len(negative) > 500:
        return _err("Negative prompt is too long (max 500 characters).", 400)

    style = data.get("style") or "Modern Australian"
    allowed = json.loads(settings.get("allowed_styles") or "[]")
    if isinstance(allowed, list) and allowed and style not in allowed:
        # If the admin restricted styles, enforce it.
        if set(allowed) != set(STYLES):
            return _err("That style is not available right now.", 400)

    width = int(data.get("width") or settings.get("default_width") or 1024)
    height = int(data.get("height") or settings.get("default_height") or 1024)
    if width < 256 or height < 256 or width > 1536 or height > 1536 or width % 16 or height % 16:
        return _err("Invalid image size. Use one of the provided aspect ratios.", 400)

    aspect = None
    for label, w, h in cloudflare_ai.ASPECT_PRESETS:
        if w == width and h == height:
            aspect = label
            break

    model = data.get("model") or settings.get("default_model")
    model = (model or "").strip()
    if not model:
        return _err("No model configured.", 500)
    if model not in {settings.get("default_model"), settings.get("fallback_model")}:
        return _err("That model is not available.", 400)

    if not cloudflare_ai.credentials_ready():
        return _err("AI image generation is not configured on the server.", 503)

    # Abuse protection: per-user rate limit.
    if not _rate_limit_ok(user["id"]):
        return _err("Too many generation requests. Please wait a moment and try again.", 429)

    # Quotas.
    per_user = _int(settings.get("per_user_daily_limit"), 20)
    global_limit = _int(settings.get("global_daily_limit"), 200)
    used, _ = _get_usage_row(conn, user["id"])
    g_used, _ = _get_global_usage(conn)
    if used >= per_user:
        return _err("You have reached your daily image generation limit. Try again tomorrow.", 429)
    if g_used >= global_limit:
        return _err("The daily AI generation limit has been reached. Try again tomorrow.", 429)

    timeout = _int(settings.get("timeout_seconds"), config.AI_TIMEOUT)
    use_brand = bool(data.get("use_brand"))
    full_prompt = _build_prompt(prompt, style, use_brand)
    seed = data.get("seed")
    try:
        seed = int(seed) if seed not in (None, "", "random") else None
    except (TypeError, ValueError):
        seed = None

    try:
        result = cloudflare_ai.generate(
            full_prompt,
            negative_prompt=negative if model in cloudflare_ai.NEGATIVE_SUPPORTED else "",
            width=width,
            height=height,
            seed=seed,
            model=model,
            fallback=True,
            timeout=timeout,
        )
    except cloudflare_ai.AIError as e:
        db.log_audit(conn, user["id"], "ai_generate_failed", "ai_image", None,
                     {"prompt": prompt[:200], "style": style, "model": model, "error": e.message})
        return _err(e.message or "Image generation failed.", 502, retryable=getattr(e, "retryable", False))

    # Persist the image + metadata.
    mime = result.get("mime") or "image/png"
    try:
        stored = save_image_bytes(result["bytes"], mime)
    except OSError:
        db.log_audit(conn, user["id"], "ai_store_failed", "ai_image", None, {"error": "disk write failed"})
        return _err("Could not save the generated image. Please try again.", 500)

    created_at = db.now_iso()
    try:
        cur = conn.execute(
            "INSERT INTO ai_images (user_id, prompt, negative_prompt, style, model_used, width, height, "
            "aspect_ratio, storage_path, mime_type, size_bytes, is_sct_brand, seed, parent_image_id, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (user["id"], prompt, negative or None, style, result["model"], width, height, aspect,
             stored, mime, len(result["bytes"]), 1 if use_brand else 0, seed, None, created_at),
        )
        image_id = db._last_insert_id(conn)
        _bump_usage(conn, user["id"], _int(settings.get("neurons_per_image_estimate"), 100))
        db.log_audit(conn, user["id"], "ai_generate", "ai_image", image_id,
                     {"prompt": prompt[:200], "style": style, "model": result["model"],
                      "width": width, "height": height, "brand": use_brand})
    except Exception:
        # Do not leave an orphaned file behind if the metadata insert fails.
        delete_image_file(stored)
        raise

    row = conn.execute("SELECT * FROM ai_images WHERE id = %s", (image_id,)).fetchone()
    return _ok({
        "success": True,
        "image": _image_row_to_dict(row, include_binary=True),
        "image_url": "/ai/images/%s/file" % image_id,
        "download_url": "/ai/images/%s/download" % image_id,
        "usage": usage_summary(conn, user["id"], is_admin=(user.get("role") == "admin")),
    }, conn=conn, user=user)


def _err(message, status=400, retryable=False):
    return ({"success": False, "error": message, "retryable": retryable}, status)


def _ok(payload, conn=None, user=None):
    if conn is not None and user is not None:
        payload["usage"] = usage_summary(conn, user["id"], is_admin=(user.get("role") == "admin"))
    return {"__json__": payload}


# --------------------------------------------------------------------------- #
# Route registration
# --------------------------------------------------------------------------- #
def register(router, h):
    render = h["render"]
    redirect = h["redirect"]
    flash = h["flash"]
    admin_required = h["admin_required"]
    login_required = h["login_required"]

    def qv(req, key, default=""):
        values = req.query.get(key) or []
        return values[0] if values else default

    # ---------------------------------------------------------------- studio
    @router.route("/ai-branding", ["GET"])
    @login_required
    def studio(req):
        from app import get_g_user
        user = get_g_user()
        conn = db.get_connection()
        try:
            settings = get_settings(conn)
            usage = usage_summary(conn, user["id"], is_admin=(user.get("role") == "admin"))
            recent = list_images(conn, user["id"], is_admin=False, limit=12)
            recent_files = [{
                "id": r["id"], "url": "/ai/images/%s/file" % r["id"],
                "style": r["style"], "created_at": r["created_at"], "model": r["model"],
            } for r in recent]
            models = []
            if settings.get("default_model"):
                models.append({"name": settings["default_model"], "label": "FLUX.2 Klein 4B (default)"})
            if settings.get("fallback_model") and settings.get("fallback_model") != settings.get("default_model"):
                models.append({"name": settings["fallback_model"], "label": "FLUX.1 Schnell (fast fallback)"})
            return render(
                "ai_branding/studio.html",
                active="ai_branding",
                title="AI Branding Studio",
                styles=STYLES,
                aspects=cloudflare_ai.ASPECT_PRESETS,
                models=models,
                default_model=settings.get("default_model"),
                default_width=int(settings.get("default_width") or 1024),
                default_height=int(settings.get("default_height") or 1024),
                enabled=_int(settings.get("ai_enabled"), 1) == 1,
                usage=usage,
                recent=recent_files,
                is_admin=(user.get("role") == "admin"),
                credentials_ready=cloudflare_ai.credentials_ready(),
                user_branding={
                    "name": "Sunset Country Tech",
                    "website": "https://sunsetcountry.tech",
                },
            )
        finally:
            conn.close()

    # -------------------------------------------------------------- generate
    @router.route("/api/ai/generate", ["POST"])
    @login_required
    def api_generate(req):
        from app import get_g_user
        user = get_g_user()
        data = req.json or {}
        conn = db.get_connection()
        try:
            return generate_image(req, user, data, conn)
        finally:
            conn.close()

    # ----------------------------------------------------------------- library
    @router.route("/api/ai/images", ["GET"])
    @login_required
    def api_images(req):
        from app import get_g_user
        user = get_g_user()
        is_admin = user.get("role") == "admin"
        limit = min(100, max(1, _int(qv(req, "limit", 24), 24)))
        offset = max(0, _int(qv(req, "offset", 0), 0))
        conn = db.get_connection()
        try:
            total = count_images(conn, user["id"], is_admin=is_admin)
            rows = list_images(conn, user["id"], is_admin=is_admin, limit=limit, offset=offset)
            return _ok({
                "success": True,
                "images": [{"id": r["id"], "url": "/ai/images/%s/file" % r["id"],
                            "download_url": "/ai/images/%s/download" % r["id"],
                            "style": r["style"], "model": r["model"],
                            "width": r["width"], "height": r["height"],
                            "created_at": r["created_at"], "prompt": r["prompt"],
                            "is_sct_brand": r["is_sct_brand"], "parent_image_id": r["parent_image_id"]}
                           for r in rows],
                "total": total,
                "limit": limit,
                "offset": offset,
                "usage": usage_summary(conn, user["id"], is_admin=is_admin),
            }, conn=conn, user=user)
        finally:
            conn.close()

    @router.route("/api/ai/images/<int:image_id>", ["GET"])
    @login_required
    def api_image(req, image_id):
        from app import get_g_user
        user = get_g_user()
        is_admin = user.get("role") == "admin"
        conn = db.get_connection()
        try:
            row = get_image(conn, image_id, user["id"], is_admin=is_admin)
            if row is None:
                return _err("Image not found.", 404)
            return _ok({"success": True, "image": {
                "id": row["id"], "prompt": row["prompt"], "negative_prompt": row["negative_prompt"],
                "style": row["style"], "model": row["model"], "width": row["width"], "height": row["height"],
                "aspect_ratio": row["aspect_ratio"], "created_at": row["created_at"],
                "is_sct_brand": row["is_sct_brand"], "seed": row["seed"],
                "parent_image_id": row["parent_image_id"],
                "url": "/ai/images/%s/file" % image_id,
                "download_url": "/ai/images/%s/download" % image_id,
            }}, conn=conn, user=user)
        finally:
            conn.close()

    # ---------------------------------------------------------------- delete
    @router.route("/api/ai/images/<int:image_id>/delete", ["POST"])
    @login_required
    def api_delete(req, image_id):
        from app import get_g_user
        user = get_g_user()
        is_admin = user.get("role") == "admin"
        conn = db.get_connection()
        try:
            row = get_image(conn, image_id, user["id"], is_admin=is_admin)
            if row is None:
                return _err("Image not found.", 404)
            # Delete file first, then metadata.
            delete_image_file(row["storage_path"])
            conn.execute("DELETE FROM ai_images WHERE id = %s", (image_id,))
            conn.commit()
            db.log_audit(conn, user["id"], "ai_delete", "ai_image", image_id, {"prompt": row["prompt"][:120]})
            return _ok({"success": True, "deleted": image_id}, conn=conn, user=user)
        finally:
            conn.close()

    # ------------------------------------------------------------- regenerate
    @router.route("/api/ai/images/<int:image_id>/regenerate", ["POST"])
    @login_required
    def api_regenerate(req, image_id):
        from app import get_g_user
        user = get_g_user()
        is_admin = user.get("role") == "admin"
        conn = db.get_connection()
        try:
            parent = get_image(conn, image_id, user["id"], is_admin=is_admin)
            if parent is None:
                return _err("Image not found.", 404)
            # Reuse the parent's parameters; new seed unless provided.
            data = {
                "prompt": parent["prompt"],
                "negative_prompt": parent["negative_prompt"] or "",
                "style": parent["style"],
                "width": parent["width"],
                "height": parent["height"],
                "model": parent["model"],
                "use_brand": parent["is_sct_brand"],
                "seed": req.json.get("seed") if req.json else None,
            }
            # Reuse generate_image but link the new image to the parent.
            out = generate_image(req, user, data, conn)
            if isinstance(out, tuple):  # error
                return out
            payload = out["__json__"]
            # Link the newly created image as a child of the parent.
            new_id = payload.get("image", {}).get("id")
            if new_id:
                conn.execute("UPDATE ai_images SET parent_image_id = %s WHERE id = %s", (image_id, new_id))
                conn.commit()
                db.log_audit(conn, user["id"], "ai_regenerate", "ai_image", new_id,
                             {"parent": image_id, "prompt": parent["prompt"][:120]})
            return {"__json__": payload}
        finally:
            conn.close()

    # ------------------------------------------------------------ file serving
    def _require_image_access(image_id, user, is_admin=False):
        conn = db.get_connection()
        try:
            row = conn.execute("SELECT * FROM ai_images WHERE id = %s", (image_id,)).fetchone()
            if row is None:
                return None
            if not is_admin and int(row["user_id"]) != int(user["id"]):
                return None
            return row
        finally:
            conn.close()

    def _serve_image(image_id, user, download=False, is_admin=False):
        row = _require_image_access(image_id, user, is_admin=is_admin)
        if row is None:
            return _err("Image not found.", 404)
        try:
            abs_path = _abs_from_stored(row["storage_path"])
            with open(abs_path, "rb") as fh:
                data = fh.read()
        except (OSError, ValueError):
            return _err("Image file is missing.", 404)
        mime = row["mime_type"] or "application/octet-stream"
        if download:
            fname = "sct-ai-%d.%s" % (image_id, _ext_for_mime(mime).lstrip(".") or "bin")
            return {"__raw__": data, "__content_type__": mime,
                    "__cache_control__": "private, max-age=60",
                    "__content_disposition__": "attachment; filename=\"%s\"" % fname}
        return {"__raw__": data, "__content_type__": mime,
                "__cache_control__": "private, max-age=300"}

    @router.route("/ai/images/<int:image_id>/file", ["GET", "HEAD"])
    @login_required
    def image_file(req, image_id):
        from app import get_g_user
        user = get_g_user()
        return _serve_image(image_id, user, download=False, is_admin=(user.get("role") == "admin"))

    @router.route("/ai/images/<int:image_id>/download", ["GET"])
    @login_required
    def image_download(req, image_id):
        from app import get_g_user
        user = get_g_user()
        return _serve_image(image_id, user, download=True, is_admin=(user.get("role") == "admin"))

    # ------------------------------------------------------------------- usage
    @router.route("/api/ai/usage", ["GET"])
    @login_required
    def api_usage(req):
        from app import get_g_user
        user = get_g_user()
        is_admin = user.get("role") == "admin"
        conn = db.get_connection()
        try:
            summary = usage_summary(conn, user["id"], is_admin=is_admin)
            if is_admin:
                summary["total_images_all_time"] = count_images(conn, None, is_admin=True)
                summary["total_users_generating"] = conn.execute(
                    "SELECT COUNT(DISTINCT user_id) AS n FROM ai_images"
                ).fetchone()["n"]
            return _ok({"success": True, "usage": summary}, conn=conn, user=user)
        finally:
            conn.close()

    # ------------------------------------------------------------ admin settings
    @router.route("/admin/ai-branding", ["GET", "POST"])
    @admin_required
    def admin_ai_settings(req):
        from app import get_g_user
        user = get_g_user()
        conn = db.get_connection()
        try:
            if req.method == "POST":
                form = req.form

                def fv(key, default=""):
                    vals = form.get(key) or [default]
                    return vals[0] if vals else default

                # Allowed styles come from checkbox values named allowed_styles.
                submitted = form.get("allowed_styles") or []
                if isinstance(submitted, str):
                    submitted = [submitted]
                if len(submitted) == 1 and "," in submitted[0]:
                    submitted = [s.strip() for s in submitted[0].split(",") if s.strip()]
                submitted = [s for s in submitted if s in STYLES]

                set_setting(conn, "ai_enabled", "1" if fv("ai_enabled", "0") == "1" else "0")
                set_setting(conn, "default_model", fv("default_model") or DEFAULT_MODEL)
                set_setting(conn, "fallback_model", fv("fallback_model") or DEFAULT_FALLBACK)
                try:
                    set_setting(conn, "default_width", str(max(256, min(1536, int(fv("default_width", "1024"))))))
                except ValueError:
                    set_setting(conn, "default_width", "1024")
                try:
                    set_setting(conn, "default_height", str(max(256, min(1536, int(fv("default_height", "1024"))))))
                except ValueError:
                    set_setting(conn, "default_height", "1024")
                try:
                    set_setting(conn, "per_user_daily_limit", str(max(0, int(fv("per_user_daily_limit", "20")))))
                except ValueError:
                    set_setting(conn, "per_user_daily_limit", "20")
                try:
                    set_setting(conn, "global_daily_limit", str(max(0, int(fv("global_daily_limit", "200")))))
                except ValueError:
                    set_setting(conn, "global_daily_limit", "200")
                try:
                    set_setting(conn, "neurons_per_image_estimate", str(max(0, int(fv("neurons_per_image_estimate", "100")))))
                except ValueError:
                    set_setting(conn, "neurons_per_image_estimate", "100")
                try:
                    set_setting(conn, "timeout_seconds", str(max(10, min(300, int(fv("timeout_seconds", config.AI_TIMEOUT))))))
                except ValueError:
                    set_setting(conn, "timeout_seconds", str(config.AI_TIMEOUT))

                allowed = submitted if submitted else list(STYLES)
                set_setting(conn, "allowed_styles", json.dumps(allowed))
                db.log_audit(conn, user["id"], "ai_settings_update", "ai_settings", None,
                             {"per_user": _int(fv("per_user_daily_limit", "20")),
                              "global": _int(fv("global_daily_limit", "200")),
                              "styles": allowed})
                flash("success", "AI Branding settings saved.")
                return redirect("/admin/ai-branding")

            settings = get_settings(conn)
            usage = usage_summary(conn, user["id"], is_admin=True)
            recent = list_images(conn, None, is_admin=True, limit=30)
            try:
                allowed_styles = json.loads(settings.get("allowed_styles") or "[]")
            except Exception:
                allowed_styles = list(STYLES)
            return render(
                "admin/ai_branding.html",
                active="ai_branding_admin",
                title="AI Branding Studio",
                settings=settings,
                styles=STYLES,
                allowed_styles=allowed_styles,
                aspects=cloudflare_ai.ASPECT_PRESETS,
                models=[
                    {"name": settings.get("default_model"), "label": "FLUX.2 Klein 4B"},
                    {"name": settings.get("fallback_model"), "label": "FLUX.1 Schnell"},
                ],
                usage=usage,
                recent=recent,
                admin_global_pct=(min(100, round(usage["global_used_today"] / usage["global_limit_today"] * 100))
                                  if usage["global_limit_today"] else 0),
                credentials_ready=cloudflare_ai.credentials_ready(),
                account_masked=("***%s" % config.CLOUDFLARE_ACCOUNT_ID[-4:]) if config.CLOUDFLARE_ACCOUNT_ID else "",
            )
        finally:
            conn.close()

    @router.route("/api/ai/settings/test", ["POST"])
    @admin_required
    def api_ai_test(req):
        from app import get_g_user
        user = get_g_user()
        result = cloudflare_ai.test_connectivity()
        conn = db.get_connection()
        try:
            db.log_audit(conn, user["id"], "ai_test", "ai_settings", None,
                         {"ok": result.get("ok"), "message": result.get("message", "")})
        finally:
            conn.close()
        return {"__json__": {"success": bool(result.get("ok")), **result}}
