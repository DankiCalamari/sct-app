"""Cloudflare Workers AI image-generation client.

Talks to the Cloudflare REST API directly with the standard library so the
app stays dependency-free (stdlib + Jinja2 + pymysql + PyJWT).

API reference: https://developers.cloudflare.com/workers-ai/

Endpoint::

    POST https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}

Auth: ``Authorization: Bearer <CLOUDFLARE_API_TOKEN>``

Model request formats (important):
  * ``@cf/black-forest-labs/flux-2-klein-4b`` (FLUX.2 Klein)
      -> multipart/form-data with ``prompt``, ``negative_prompt``, ``width``,
         ``height``, ``steps``, ``guidance``, ``seed``.
  * ``@cf/black-forest-labs/flux-1-schnell`` (FLUX.1 Schnell)
      -> JSON body ``{"prompt", "width", "height", "seed"}``. Schnell does not
         accept a negative prompt; it is silently omitted.

Both models return either a JSON envelope ``{"result": {"image": "<base64>", ...}}``
or a raw binary image (PNG/JPEG), depending on the model/edge. This module
normalises both cases.
"""
import base64
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request

import config

API_BASE = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{model}"
MODELS_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/models"

# Resolutions accepted by FLUX. All dimensions are multiples of 16 and within
# the range FLUX accepts (256–1536 per side, 1:1 to 2:1 area constraints are
# not strictly enforced by the API, but these presets are safe).
ASPECT_PRESETS = [
    ("1:1", 1024, 1024),
    ("4:3", 1024, 768),
    ("3:4", 768, 1024),
    ("7:4", 1344, 768),
    ("4:7", 768, 1344),
    ("16:9", 1216, 832),
    ("9:16", 832, 1216),
]

DEFAULT_MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
FALLBACK_MODEL = "@cf/black-forest-labs/flux-1-schnell"
MODEL_LABELS = {
    DEFAULT_MODEL: "FLUX.2 Klein 4B (default)",
    FALLBACK_MODEL: "FLUX.1 Schnell (fast)",
}

# Which models support a negative prompt and multipart input.
MULTIPART_MODELS = {DEFAULT_MODEL}
NEGATIVE_SUPPORTED = {DEFAULT_MODEL}


class AIError(Exception):
    """Raised for any image-generation failure (with a user-safe message)."""

    def __init__(self, message, *, status=None, model=None, retryable=False):
        super().__init__(message)
        self.message = message
        self.status = status
        self.model = model
        self.retryable = retryable


def _cfg():
    return {
        "account_id": (config.CLOUDFLARE_ACCOUNT_ID or "").strip(),
        "token": (config.CLOUDFLARE_API_TOKEN or "").strip(),
        "model": (config.CLOUDFLARE_AI_MODEL or DEFAULT_MODEL).strip(),
        "fallback": (config.CLOUDFLARE_FALLBACK_MODEL or FALLBACK_MODEL).strip(),
        "timeout": int(getattr(config, "AI_TIMEOUT", 90) or 90),
    }


def credentials_ready():
    c = _cfg()
    return bool(c["account_id"] and c["token"])


# --------------------------------------------------------------------------- #
# HTTP plumbing (stdlib only)
# --------------------------------------------------------------------------- #
def _build_multipart(fields, files=None):
    """Build a multipart/form-data body. ``fields``: dict[str, str]. ``files``:
    list of (fieldname, filename, content_type, bytes)."""
    files = files or []
    boundary = "sct-ai-__%x__" % (os.urandom(8).hex() and int.from_bytes(os.urandom(8), "big"))
    parts = []
    for k, v in fields.items():
        parts.append(
            ("--" + boundary + "\r\n").encode()
            + ('Content-Disposition: form-data; name="%s"\r\n\r\n' % k).encode()
            + str(v).encode()
            + b"\r\n"
        )
    for fieldname, filename, ctype, data in files:
        parts.append(
            ("--" + boundary + "\r\n").encode()
            + ('Content-Disposition: form-data; name="%s"; filename="%s"\r\n' % (fieldname, filename)).encode()
            + ("Content-Type: %s\r\n\r\n" % ctype).encode()
            + data
            + b"\r\n"
        )
    parts.append(("--" + boundary + "--\r\n").encode())
    body = b"".join(parts)
    return body, "multipart/form-data; boundary=" + boundary


def _sniff_image_mime(data):
    """Detect the real image format from magic bytes.

    Workers AI does not always tell us the format (Klein returns a raw JPEG
    base64 with no mime field), and the previous code defaulted to PNG. Sniffing
    the bytes keeps the saved extension and served Content-Type correct.
    """
    if not data:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM":
        return "image/bmp"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "image/tiff"
    return None


def _parse_image_response(body, content_type):
    """Normalise a Workers AI response into (image_bytes, mime_type)."""
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype.startswith("image/"):
        return body, ctype
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        raise AIError("Cloudflare returned an unreadable response.")

    if not isinstance(payload, dict):
        raise AIError("Unexpected Cloudflare response.")
    if not payload.get("success", True):
        errs = payload.get("errors") or []
        msg = "Image generation failed."
        if errs:
            first = errs[0] if isinstance(errs, list) else errs
            if isinstance(first, dict):
                msg = first.get("message") or first.get("error") or msg
            elif isinstance(first, str):
                msg = first
        raise AIError(str(msg)[:400])

    result = payload.get("result")
    if result is None:
        result = payload
    if isinstance(result, str):  # bare base64
        return _decode_b64_image(result)
    if isinstance(result, dict):
        img = result.get("image")
        if img is None and isinstance(result.get("data"), str):
            img = result["data"]
        if isinstance(img, str):
            mime = result.get("image_mime") or mimetypes.guess_type("x.png")[0] or "image/png"
            data = _decode_b64_image(img)
            return data[0], data[1]
        if isinstance(img, dict):
            # Some responses nest {"data": "<base64>"} or {"bytes": ...}
            nested = img.get("image") or img.get("data") or img.get("bytes")
            if isinstance(nested, str):
                data = _decode_b64_image(nested)
                return data[0], data[1]
            if isinstance(nested, (bytes, bytearray)):
                raw_bytes = bytes(nested)
                return raw_bytes, _sniff_image_mime(raw_bytes) or "image/png"
    # Last resort: maybe the whole body is base64
    if body and len(body) > 512 and body[:1] not in (b"{", b"["):
        try:
            return _decode_b64_image(body.decode("ascii"))
        except Exception:
            pass
    raise AIError("Cloudflare did not return an image.")


def _decode_b64_image(value):
    """Accept raw base64 or a data: URL; return (bytes, mime)."""
    if not isinstance(value, str) or not value.strip():
        raise AIError("Cloudflare returned an empty image.")
    text = value.strip()
    if text.startswith("data:"):
        header, _, b64 = text.partition(",")
        mime = header.split(";")[0][5:] or "image/png"
        raw = b64
    else:
        mime = "image/png"
        raw = text
    raw = "".join(raw.split())
    try:
        data = base64.b64decode(raw, validate=False)
    except Exception:
        raise AIError("Could not decode the image returned by Cloudflare.")
    if not data:
        raise AIError("Cloudflare returned an empty image.")
    if mime.startswith("image/") is False:
        mime = "image/png"
    sniffed = _sniff_image_mime(data)
    if sniffed:
        mime = sniffed
    return data, mime


def _post(url, data, content_type, token, timeout, headers=None):
    headers = dict(headers or {})
    headers["Authorization"] = "Bearer " + token
    headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read(), resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        body = b""
        try:
            body = e.read() or b""
        except Exception:
            pass
        raise _http_error(e.code, body, url)
    except urllib.error.URLError as e:
        raise AIError("Could not reach Cloudflare. %s" % (e.reason or "network error"), retryable=True)
    except TimeoutError:
        raise AIError("Image generation timed out. Please try again.", retryable=True)


def _http_error(code, body, url):
    msg = "Cloudflare request failed (HTTP %s)." % code
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
        errs = payload.get("errors") or []
        if errs:
            first = errs[0]
            if isinstance(first, dict):
                msg = first.get("message") or msg
            elif isinstance(first, str):
                msg = first
    except Exception:
        pass
    retryable = code in (408, 429, 500, 502, 503, 504)
    return AIError(str(msg)[:400], status=code, retryable=retryable)


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def _run_model(model, prompt, negative_prompt, width, height, seed, timeout):
    c = _cfg()
    url = API_BASE.format(account=c["account_id"], model=model)
    if model in MULTIPART_MODELS:
        fields = {"prompt": prompt, "width": str(width), "height": str(height)}
        if negative_prompt:
            fields["negative_prompt"] = negative_prompt
        if seed is not None:
            fields["seed"] = str(seed)
        body, ctype = _build_multipart(fields)
        raw, resp_ctype = _post(url, body, ctype, c["token"], timeout)
    else:
        payload = {"prompt": prompt, "width": width, "height": height}
        if seed is not None:
            payload["seed"] = seed
        # Schnell: JSON only, no negative prompt.
        data = json.dumps(payload).encode()
        raw, resp_ctype = _post(url, data, "application/json", c["token"], timeout)
    return _parse_image_response(raw, resp_ctype)


def generate(prompt, negative_prompt="", width=1024, height=1024, seed=None,
             model=None, fallback=True, timeout=None):
    """Generate an image.

    Returns a dict: ``{"bytes": bytes, "mime": str, "model": model, "seed": seed}``.
    Tries the configured model first; if the primary model is unavailable
    (model-not-found / 404) and a fallback is configured, retries with it.
    """
    if not credentials_ready():
        raise AIError(
            "AI image generation is not configured. Set CLOUDFLARE_ACCOUNT_ID and "
            "CLOUDFLARE_API_TOKEN on the server."
        )
    prompt = (prompt or "").strip()
    if not prompt:
        raise AIError("Please describe the image you want to generate.")
    width = int(width or 1024)
    height = int(height or 1024)
    if width < 256 or height < 256 or width > 1536 or height > 1536:
        raise AIError("Image size must be between 256 and 1536 pixels on each side.")
    if width % 16 or height % 16:
        raise AIError("Image size must be a multiple of 16 pixels.")

    c = _cfg()
    timeout = timeout or c["timeout"]
    primary = (model or c["model"]).strip() or DEFAULT_MODEL
    fallback_model = (c["fallback"] or "").strip()

    candidates = [primary]
    if fallback and fallback_model and fallback_model != primary:
        candidates.append(fallback_model)

    errors = []
    for idx, candidate in enumerate(candidates):
        try:
            data, mime = _run_model(
                candidate, prompt,
                negative_prompt if candidate in NEGATIVE_SUPPORTED else "",
                width, height, seed, timeout,
            )
            sniffed = _sniff_image_mime(data) or mime
            return {"bytes": data, "mime": sniffed or "image/png", "model": candidate, "seed": seed}
        except AIError as e:
            errors.append(e)
            # Auth/quota errors apply to the account — don't silently retry
            # them on the fallback. Model-unavailable (404/400) and transient
            # errors (429/5xx) are worth one fallback attempt.
            if e.status in (401, 403):
                break
            if e.status and e.status not in (404, 400, 429, 500, 502, 503, 504):
                break
            if idx == len(candidates) - 1:
                break
            # Otherwise try the next candidate.

    primary_err = errors[0] if errors else AIError("Unknown error.")
    if len(errors) > 1:
        return _raise_combined(primary_err, errors[1:])
    raise primary_err


def _raise_combined(primary, others):
    msgs = [primary.message] + [e.message for e in others]
    raise AIError("Image generation failed: " + " | ".join(msgs)[:600], status=primary.status, retryable=primary.retryable)


def list_models():
    """Return the list of available model names, or raise AIError."""
    c = _cfg()
    url = MODELS_URL.format(account=c["account_id"])
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + c["token"]})
    try:
        with urllib.request.urlopen(req, timeout=c["timeout"]) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        body = e.read() or b""
        try:
            p = json.loads(body.decode("utf-8", errors="replace"))
            msg = (p.get("errors") or [{}])[0].get("message") if (p.get("errors") or [{}]) else ""
        except Exception:
            msg = ""
        raise AIError("Could not list models (HTTP %s). %s" % (e.code, msg)[:400], status=e.code, retryable=True)
    except (urllib.error.URLError, TimeoutError):
        raise AIError("Could not reach Cloudflare. Check your connection and retry.", retryable=True)
    result = payload.get("result") or []
    if isinstance(result, dict):
        result = result.get("models") or []
    names = []
    for m in result:
        name = m.get("name") if isinstance(m, dict) else None
        if name:
            names.append(name)
    return names


def test_connectivity():
    """Verify account/token and report which configured models are available.

    Returns a dict with ``ok``, ``models``, ``available`` (list of model names
    the account recognises) and ``message``. Does not consume image neurons.
    """
    c = _cfg()
    if not credentials_ready():
        return {"ok": False, "available": [], "models": [],
                "message": "Cloudflare credentials are not configured."}
    try:
        names = list_models()
    except AIError as e:
        return {"ok": False, "available": [], "models": [], "message": e.message}
    configured = [c["model"]] + ([c["fallback"]] if c["fallback"] else [])
    available = [m for m in configured if m in names]
    # Some accounts/plan tiers list models lazily; treat API success as reachable.
    reachable = True
    return {
        "ok": True,
        "reachable": reachable,
        "models": names,
        "available": available,
        "configured": configured,
        "message": ("Cloudflare API reachable. Configured model available."
                    if available else
                    "Cloudflare API reachable, but the configured model was not listed. "
                    "Check your plan/model availability."),
    }


def _default_models():
    return DEFAULT_MODEL
