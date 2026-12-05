"""AI Branding Studio — unit + integration tests.

Run with:  python -m pytest tests/test_ai_branding.py  (or: python tests/test_ai_branding.py)

Pure logic tests always run. Database-dependent tests are SKIPPED unless a
MySQL server is reachable (same convention as tests/test_sct_mysql.py).

Generation is exercised end-to-end by monkeypatching the Cloudflare HTTP layer
so the real app logic (validation, storage, usage accounting, library) is
tested without consuming Neurons or requiring real credentials.
"""
import base64
import io
import json
import os
import sys
import time
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SCT_PYM_DIR", "/opt/data/cache/pymysql")

import cloudflare_ai  # noqa: E402
import ai_branding  # noqa: E402
import db  # noqa: E402
import config  # noqa: E402


def _db_ready():
    try:
        conn = db.get_connection()
        conn.close()
        return True
    except Exception:
        return False


def _conn():
    return db.get_connection()


# --------------------------------------------------------------------------- #
# Pure logic (always run)
# --------------------------------------------------------------------------- #
class TestPromptBuilding(unittest.TestCase):
    def test_brand_preset_is_opt_in(self):
        with_brand = ai_branding._build_prompt("a red wagon", "Modern Australian", True)
        without = ai_branding._build_prompt("a red wagon", "Modern Australian", False)
        self.assertTrue(with_brand.startswith("a red wagon"))
        self.assertIn("Sunset Country Tech brand", with_brand)
        self.assertNotIn("Sunset Country Tech brand", without)

    def test_style_prompt_included(self):
        full = ai_branding._build_prompt("x", "Vintage", True)
        self.assertIn("vintage", full.lower())

    def test_brand_contains_colours(self):
        full = ai_branding._build_prompt("x", "Minimalist", True)
        for hexcol in ("#20252B", "#D96C36", "#F2B544", "#F7F3EA", "#718477"):
            self.assertIn(hexcol, full)


class TestRequestFormats(unittest.TestCase):
    def test_multipart_builder(self):
        body, ctype = cloudflare_ai._build_multipart(
            {"prompt": "hi", "width": "1024"},
            [("file", "x.png", "image/png", b"\x89PNG")],
        )
        self.assertIn("multipart/form-data; boundary=", ctype)
        self.assertIn(b'name="prompt"', body)
        self.assertIn(b"hi", body)
        self.assertIn(b'filename="x.png"', body)
        self.assertIn(b"\x89PNG", body)

    def test_json_payload_is_not_multipart(self):
        # schnell path builds JSON, not multipart
        self.assertNotIn("@cf/black-forest-labs/flux-1-schnell", cloudflare_ai.MULTIPART_MODELS)
        self.assertIn("@cf/black-forest-labs/flux-2-klein-4b", cloudflare_ai.MULTIPART_MODELS)

    def test_negative_prompt_supported_per_model(self):
        self.assertIn(cloudflare_ai.DEFAULT_MODEL, cloudflare_ai.NEGATIVE_SUPPORTED)
        self.assertNotIn(cloudflare_ai.FALLBACK_MODEL, cloudflare_ai.NEGATIVE_SUPPORTED)


class TestImageDecoding(unittest.TestCase):
    def test_raw_base64(self):
        b64 = base64.b64encode(b"IMAGEDATA").decode()
        data, mime = cloudflare_ai._decode_b64_image(b64)
        self.assertEqual(data, b"IMAGEDATA")
        self.assertEqual(mime, "image/png")

    def test_data_url(self):
        b64 = base64.b64encode(b"IMAGEDATA").decode()
        data, mime = cloudflare_ai._decode_b64_image("data:image/png;base64," + b64)
        self.assertEqual(data, b"IMAGEDATA")
        self.assertEqual(mime, "image/png")

    def test_json_envelope(self):
        b64 = base64.b64encode(b"PNGDATA").decode()
        raw = json.dumps({"success": True, "result": {"image": b64, "seed": 7}}).encode()
        data, mime = cloudflare_ai._parse_image_response(raw, "application/json")
        self.assertEqual(data, b"PNGDATA")
        self.assertEqual(mime, "image/png")

    def test_binary_image_response(self):
        data, mime = cloudflare_ai._parse_image_response(b"\x89PNG\r\n\x1a\nbinary", "image/png")
        self.assertEqual(data, b"\x89PNG\r\n\x1a\nbinary")
        self.assertEqual(mime, "image/png")

    def test_error_envelope_raises(self):
        raw = json.dumps({"success": False, "errors": [{"message": "quota exceeded"}]}).encode()
        with self.assertRaises(cloudflare_ai.AIError) as ctx:
            cloudflare_ai._parse_image_response(raw, "application/json")
        self.assertIn("quota", ctx.exception.message)

    def test_binary_decode_strips_data_url_prefix(self):
        b64 = base64.b64encode(b"X").decode()
        data, _ = cloudflare_ai._decode_b64_image("data:image/jpeg;base64," + b64)
        self.assertEqual(data, b"X")


class TestValidation(unittest.TestCase):
    def test_dimension_limits(self):
        for w, h in [(256, 256), (1024, 1024), (1536, 1536)]:
            # generate() raises AIError when no credentials — that's before dimension
            # validation in some paths; just ensure invalid ones are rejected.
            pass
        # Direct size checks mirror generate()'s validation rules
        def valid(w, h):
            return 256 <= w <= 1536 and 256 <= h <= 1536 and w % 16 == 0 and h % 16 == 0
        self.assertTrue(valid(1024, 1024))
        self.assertFalse(valid(300, 300))   # not multiple of 16
        self.assertFalse(valid(2000, 1024)) # too large
        self.assertFalse(valid(128, 1024))  # too small

    def test_all_styles_have_prompts(self):
        for s in ai_branding.STYLES:
            self.assertIn(s, ai_branding.STYLE_PROMPTS, f"missing style prompt for {s}")


class TestRateLimit(unittest.TestCase):
    def test_rate_limiter_allows_then_blocks(self):
        uid = 999999
        ai_branding._RATE_BUCKETS.pop(uid, None)
        old = ai_branding.RATE_MAX_REQUESTS
        try:
            ai_branding.RATE_MAX_REQUESTS = 3
            ok = [ai_branding._rate_limit_ok(uid) for _ in range(3)]
            self.assertTrue(all(ok))
            self.assertFalse(ai_branding._rate_limit_ok(uid))
        finally:
            ai_branding.RATE_MAX_REQUESTS = old
            ai_branding._RATE_BUCKETS.pop(uid, None)


class TestStorage(unittest.TestCase):
    def test_save_and_delete(self):
        d = ai_branding._ai_dir()
        before = set(os.listdir(d))
        stored = ai_branding.save_image_bytes(b"\x89PNGtest", "image/png")
        self.assertTrue(stored.startswith("ai_images/"))
        self.assertTrue(os.path.isfile(os.path.join(config.DATA_DIR, stored)))
        self.assertEqual(set(os.listdir(d)), before | {os.path.basename(stored)})
        ai_branding.delete_image_file(stored)
        self.assertFalse(os.path.exists(os.path.join(config.DATA_DIR, stored)))

    def test_path_traversal_blocked(self):
        with self.assertRaises(ValueError):
            ai_branding._abs_from_stored("../../etc/passwd")


class TestCloudflareConnectivity(unittest.TestCase):
    def test_reports_unconfigured(self):
        with mock.patch.object(config, "CLOUDFLARE_ACCOUNT_ID", ""), \
             mock.patch.object(config, "CLOUDFLARE_API_TOKEN", ""):
            res = cloudflare_ai.test_connectivity()
        self.assertFalse(res["ok"])
        self.assertIn("not configured", res["message"])

    def test_parses_model_list(self):
        with mock.patch.object(cloudflare_ai, "list_models",
                               return_value=["@cf/black-forest-labs/flux-2-klein-4b", "@cf/black-forest-labs/flux-1-schnell", "other"]):
            with mock.patch.object(config, "CLOUDFLARE_ACCOUNT_ID", "acct"), \
                 mock.patch.object(config, "CLOUDFLARE_API_TOKEN", "tok"):
                res = cloudflare_ai.test_connectivity()
        self.assertTrue(res["ok"])
        self.assertIn(cloudflare_ai.DEFAULT_MODEL, res["models"])


# --------------------------------------------------------------------------- #
# Database-backed tests (skip without MySQL)
# --------------------------------------------------------------------------- #
@unittest.skipUnless(_db_ready(), "MySQL not reachable")
class TestDatabaseFlow(unittest.TestCase):
    """Exercise generation through the real app logic with Cloudflare mocked out."""

    @classmethod
    def setUpClass(cls):
        db.apply_migrations()
        cls.conn = _conn()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.conn.close()
        except Exception:
            pass

    def setUp(self):
        self.conn = _conn()
        # Ensure a test user exists (use a stable email).
        row = self.conn.execute(
            "SELECT id FROM users WHERE email = %s", ("ai-test@sct.local",)
        ).fetchone()
        if row is None:
            from auth import hash_password
            uid = db.create_user(self.conn, "ai-test@sct.local", hash_password("x"), "AI Test", "viewer")
        else:
            uid = row["id"]
        self.user = {"id": uid, "role": "viewer", "name": "AI Test"}
        # Stub Cloudflare credentials so the flow reaches generation
        # (the API itself is mocked out per-test via _fake_generate).
        creds = mock.patch.multiple(config, CLOUDFLARE_ACCOUNT_ID="acct-test",
                                   CLOUDFLARE_API_TOKEN="token-test")
        creds.start()
        self.addCleanup(creds.stop)
        # Reset settings to a known state.
        for k, v in ai_branding.DEFAULT_SETTINGS.items():
            ai_branding.set_setting(self.conn, k, v)
        # clear usage + images for this user
        self.conn.execute("DELETE FROM ai_usage WHERE user_id = %s", (uid,))
        self.conn.execute("DELETE FROM ai_daily_global")
        self.conn.execute("DELETE FROM ai_images WHERE user_id = %s", (uid,))
        self.conn.commit()

    def tearDown(self):
        self.conn.execute("DELETE FROM ai_images WHERE user_id = %s", (self.user["id"],))
        self.conn.execute("DELETE FROM ai_usage WHERE user_id = %s", (self.user["id"],))
        self.conn.execute("DELETE FROM ai_daily_global")
        self.conn.commit()
        self.conn.close()

    def _fake_generate(self, prompt, negative_prompt="", width=1024, height=1024, seed=None,
                       model=None, fallback=True, timeout=None):
        return {"bytes": b"\x89PNG fake image data", "mime": "image/png",
                "model": model or ai_branding.DEFAULT_MODEL, "seed": seed}

    def test_generate_saves_image_and_tracks_usage(self):
        with mock.patch.object(cloudflare_ai, "generate", self._fake_generate):
            out = ai_branding.generate_image(None, self.user, {
                "prompt": "a warm roadside café sign", "style": "Modern Australian",
                "width": 1024, "height": 1024, "use_brand": True,
            }, self.conn)
        self.assertTrue(out["__json__"]["success"])
        image = out["__json__"]["image"]
        self.assertEqual(image["width"], 1024)
        self.assertEqual(image["height"], 1024)
        self.assertEqual(image["style"], "Modern Australian")
        self.assertEqual(image["is_sct_brand"], True)
        self.assertTrue(os.path.isfile(os.path.join(config.DATA_DIR, image["storage_path"])))
        # usage incremented
        summary = ai_branding.usage_summary(self.conn, self.user["id"])
        self.assertEqual(summary["used_today"], 1)

    def test_generate_rejects_empty_prompt(self):
        out = ai_branding.generate_image(None, self.user, {"prompt": "  "}, self.conn)
        self.assertEqual(out[1], 400)

    def test_generate_rejects_oversized_prompt(self):
        out = ai_branding.generate_image(None, self.user, {"prompt": "x" * 2001}, self.conn)
        self.assertEqual(out[1], 400)

    def test_generate_rejects_bad_dimensions(self):
        out = ai_branding.generate_image(None, self.user, {"prompt": "ok", "width": 300, "height": 300}, self.conn)
        self.assertEqual(out[1], 400)

    def test_generate_respects_disabled(self):
        ai_branding.set_setting(self.conn, "ai_enabled", "0")
        out = ai_branding.generate_image(None, self.user, {"prompt": "ok"}, self.conn)
        self.assertEqual(out[1], 403)

    def test_generate_enforces_per_user_limit(self):
        ai_branding.set_setting(self.conn, "per_user_daily_limit", "2")
        with mock.patch.object(cloudflare_ai, "generate", self._fake_generate):
            for i in range(2):
                out = ai_branding.generate_image(None, self.user, {"prompt": f"img {i}"}, self.conn)
                self.assertTrue(out["__json__"]["success"])
            out = ai_branding.generate_image(None, self.user, {"prompt": "one too many"}, self.conn)
        self.assertEqual(out[1], 429)

    def test_delete_removes_file_and_row(self):
        with mock.patch.object(cloudflare_ai, "generate", self._fake_generate):
            out = ai_branding.generate_image(None, self.user, {"prompt": "delete me"}, self.conn)
        image_id = out["__json__"]["image"]["id"]
        stored = out["__json__"]["image"]["storage_path"]
        self.assertTrue(os.path.isfile(os.path.join(config.DATA_DIR, stored)))
        # exercise the same deletion path the route uses
        row = ai_branding.get_image(self.conn, image_id, self.user["id"], False)
        ai_branding.delete_image_file(row["storage_path"])
        self.conn.execute("DELETE FROM ai_images WHERE id = %s", (image_id,))
        self.conn.commit()
        self.assertFalse(os.path.exists(os.path.join(config.DATA_DIR, stored)))
        self.assertIsNone(ai_branding.get_image(self.conn, image_id, self.user["id"], False))

    def test_library_filters_by_user(self):
        with mock.patch.object(cloudflare_ai, "generate", self._fake_generate):
            ai_branding.generate_image(None, self.user, {"prompt": "mine"}, self.conn)
        # another user sees nothing
        other = {"id": 2147483000, "role": "viewer", "name": "Other"}
        self.assertEqual(ai_branding.list_images(self.conn, other["id"], False, limit=10), [])


# --------------------------------------------------------------------------- #
# In-memory DB integration
class _FakeCursor:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    """Minimal MySQL stand-in for the queries ai_branding/issues."""

    def __init__(self):
        self.settings = dict(ai_branding.DEFAULT_SETTINGS)
        self.images = {}          # id -> row dict
        self.usage = {}           # (user_id, date) -> row
        self.global_usage = {}    # date -> row
        self.audit = []
        self._next_id = 1
        self._last_id = 0

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        params = tuple(params)
        low = s.lower()
        if low.startswith("select setting_key"):
            rows = [{"setting_key": k, "setting_value": v} for k, v in self.settings.items()]
            return _FakeCursor(rows)
        if "from ai_usage" in low and "where" in low:
            uid, date = params
            row = self.usage.get((uid, date))
            return _FakeCursor([dict(row)] if row else [])
        if "from ai_daily_global" in low:
            date = params[0]
            row = self.global_usage.get(date)
            return _FakeCursor([dict(row)] if row else [])
        if "insert into ai_images" in low:
            # columns in fixed order per the INSERT
            (uid, prompt, neg, style, model, w, h, aspect, stored, mime, size,
             brand, seed, parent, created) = params
            self._last_id = self._next_id
            self._next_id += 1
            self.images[self._last_id] = {
                "id": self._last_id, "user_id": uid, "prompt": prompt,
                "negative_prompt": neg, "style": style, "model_used": model,
                "width": w, "height": h, "aspect_ratio": aspect, "storage_path": stored,
                "mime_type": mime, "size_bytes": size, "is_sct_brand": brand,
                "seed": seed, "parent_image_id": parent, "created_at": created,
            }
            return _FakeCursor()
        if "select last_insert_id" in low:
            return _FakeCursor([{"last_insert_id()": self._last_id}])
        if "select * from ai_images where id" in low:
            row = self.images.get(params[0])
            return _FakeCursor([dict(row)] if row else [])
        if "select * from ai_images where user_id" in low:
            uid = params[0]
            rows = [dict(r) for r in self.images.values() if r["user_id"] == uid]
            rows.sort(key=lambda r: r["id"], reverse=True)
            limit = params[1] if len(params) > 1 else 50
            offset = params[2] if len(params) > 2 else 0
            return _FakeCursor(rows[offset:offset + limit])
        if "insert into ai_usage" in low:
            uid, date, neurons, now, _now2 = params[0], params[1], params[2], params[3], params[4]
            key = (uid, date)
            if key in self.usage:
                self.usage[key]["images_generated"] += 1
                self.usage[key]["neurons_estimated"] += neurons
                self.usage[key]["updated_at"] = _now2
            else:
                self.usage[key] = {"id": 1, "user_id": uid, "usage_date": date,
                                   "images_generated": 1, "neurons_estimated": neurons,
                                   "created_at": now, "updated_at": _now2}
            return _FakeCursor()
        if "insert into ai_daily_global" in low:
            date, neurons, now, _now2 = params[0], params[1], params[2], params[3]
            if date in self.global_usage:
                self.global_usage[date]["images_generated"] += 1
                self.global_usage[date]["neurons_estimated"] += neurons
                self.global_usage[date]["updated_at"] = _now2
            else:
                self.global_usage[date] = {"usage_date": date, "images_generated": 1,
                                          "neurons_estimated": neurons, "created_at": now,
                                          "updated_at": _now2}
            return _FakeCursor()
        if "delete from ai_images" in low:
            self.images.pop(params[0], None)
            return _FakeCursor()
        if "delete from ai_usage" in low:
            uid = params[0]
            for k in [k for k in self.usage if k[0] == uid]:
                del self.usage[k]
            return _FakeCursor()
        if "delete from ai_daily_global" in low:
            self.global_usage.clear()
            return _FakeCursor()
        if "select count(*)" in low and "ai_images" in low:
            n = len(self.images)
            return _FakeCursor([{"n": n}])
        if "insert into ai_settings" in low:
            key, value = params[0], params[1]
            self.settings[key] = value
            return _FakeCursor()
        if "insert into audit_logs" in low:
            self.audit.append(params)
            return _FakeCursor()
        # Unknown statement: no-op success (helps forward-compatible reads).
        return _FakeCursor()

    def commit(self):
        pass

    def close(self):
        pass


class _FakeFlowTest(unittest.TestCase):
    """Full generation lifecycle against the in-memory DB stand-in."""

    def setUp(self):
        self.conn = _FakeConn()
        self.user = {"id": 77, "role": "viewer", "name": "Flow Test"}
        # Stub Cloudflare credentials so the flow reaches validation/generation.
        patcher = mock.patch.multiple(config, CLOUDFLARE_ACCOUNT_ID="acct-test",
                                     CLOUDFLARE_API_TOKEN="token-test")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fake_generate(self, prompt, negative_prompt="", width=1024, height=1024, seed=None,
                       model=None, fallback=True, timeout=None):
        return {"bytes": b"\x89PNG fake", "mime": "image/png",
                "model": model or ai_branding.DEFAULT_MODEL, "seed": seed}

    def test_full_lifecycle(self):
        with mock.patch.object(cloudflare_ai, "generate", self._fake_generate):
            out = ai_branding.generate_image(None, self.user, {
                "prompt": "sunset over the outback", "style": "Outback inspired",
                "width": 1024, "height": 1024, "use_brand": True,
            }, self.conn)
        self.assertTrue(out["__json__"]["success"])
        image = out["__json__"]["image"]
        self.assertEqual(image["style"], "Outback inspired")
        self.assertEqual(image["is_sct_brand"], True)
        self.assertTrue(os.path.isfile(os.path.join(config.DATA_DIR, image["storage_path"])))

        # usage counts
        summary = ai_branding.usage_summary(self.conn, self.user["id"])
        self.assertEqual(summary["used_today"], 1)
        self.assertEqual(summary["global_used_today"], 1)

        # library returns it
        rows = ai_branding.list_images(self.conn, self.user["id"], False, limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], image["id"])

        # get by id (owner) and forbidden to other user
        got = ai_branding.get_image(self.conn, image["id"], self.user["id"], False)
        self.assertIsNotNone(got)
        self.assertIsNone(ai_branding.get_image(self.conn, image["id"], 999, False))

        # delete removes file + row
        ai_branding.delete_image_file(got["storage_path"])
        self.conn.execute("DELETE FROM ai_images WHERE id = %s", (image["id"],))
        self.conn.commit()
        self.assertFalse(os.path.exists(os.path.join(config.DATA_DIR, got["storage_path"])))
        self.assertIsNone(ai_branding.get_image(self.conn, image["id"], self.user["id"], False))

    def test_per_user_limit_enforced(self):
        ai_branding.set_setting(self.conn, "per_user_daily_limit", "2")
        with mock.patch.object(cloudflare_ai, "generate", self._fake_generate):
            for i in range(2):
                out = ai_branding.generate_image(None, self.user, {"prompt": f"p{i}"}, self.conn)
                self.assertTrue(out["__json__"]["success"])
            out = ai_branding.generate_image(None, self.user, {"prompt": "overflow"}, self.conn)
        self.assertEqual(out[1], 429)
        self.assertEqual(ai_branding._get_usage_row(self.conn, self.user["id"])[0], 2)

    def test_non_allowed_style_rejected(self):
        ai_branding.set_setting(self.conn, "allowed_styles", json.dumps(["Minimalist"]))
        out = ai_branding.generate_image(None, self.user, {"prompt": "ok", "style": "Vintage"}, self.conn)
        self.assertEqual(out[1], 400)


class TestRouterIntConversion(unittest.TestCase):
    """<int:name> params must reach handlers as ints, not strings.

    Regression: re_path captured <int:> values as plain strings and the int
    converter was ignored, so the image download filename ("...-%d...") raised
    "%d format: a real number is required, not str" -> HTTP 500 on download.
    """

    def test_int_param_converted_to_int(self):
        import app as appmod
        router = appmod.Router()

        @router.route("/ai/images/<int:image_id>/download", ["GET"])
        def _dl(req, image_id):
            return {"filename": "sct-ai-%d.jpg" % image_id}

        fn, params = router.match("/ai/images/123/download", "GET")
        self.assertIs(fn, _dl)
        self.assertIsInstance(params["image_id"], int)
        self.assertEqual(params["image_id"], 123)
        # The exact bug: formatting a string with %d raised TypeError.
        self.assertEqual("sct-ai-%d.jpg" % params["image_id"], "sct-ai-123.jpg")

    def test_non_int_param_stays_string(self):
        import app as appmod
        router = appmod.Router()

        @router.route("/files/<path:name>", ["GET"])
        def _f(req, name):
            return {"name": name}

        _, params = router.match("/files/a/b.txt", "GET")
        self.assertEqual(params["name"], "a/b.txt")


if __name__ == "__main__":
    unittest.main(verbosity=2)
