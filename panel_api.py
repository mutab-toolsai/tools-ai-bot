"""Admin JSON API for the "لوحة التحكم AI Tools" Android app.

Mounted on the bot's aiohttp server (register(wa, ptb_app)). Bearer-token auth via the
ADMIN_API_TOKEN env var; when unset every /api route answers 401. Privacy fence: this
API exposes profile/stat metadata only — never message contents, never message bodies.
"""
import os, time, hmac, asyncio, logging
from aiohttp import web
import db, config as C

log = logging.getLogger("probot")
API_VERSION = "1.0"
SETTINGS_KEYS = ("stop", "maint", "pause", "lock")


def _auth(request):
    t = os.environ.get("ADMIN_API_TOKEN", "")
    h = request.headers.get("Authorization", "")
    return bool(t) and h.startswith("Bearer ") and hmac.compare_digest(h[7:].strip(), t)


def _err(msg, status=400):
    return web.json_response({"ok": False, "error": msg}, status=status)


def _guard(fn):
    async def wrap(request):
        if not _auth(request):
            return _err("unauthorized", 401)
        try:
            return await fn(request)
        except web.HTTPException:
            raise
        except Exception as e:
            log.exception("panel api %s failed", fn.__name__)
            return _err(f"internal: {e.__class__.__name__}", 500)
    return wrap


def _public_user(u):
    """Strip a users row to profile/stat fields."""
    plan, until = db.effective_plan(u)
    return {"id": u["id"], "username": u["username"], "lang": u["lang"],
            "first_seen": u["first_seen"], "plan": plan, "plan_until": until,
            "banned": bool(u["banned"])}


def register(wa, ptb_app):
    """Adds /api/* routes to the existing aiohttp app `wa`. `ptb_app` is the PTB Application."""

    async def ping(request):
        return web.json_response({"ok": True, "api": API_VERSION, "ts": int(time.time())})

    async def overview(request):
        s = db.stats()
        s["groups"] = len(db.list_chats(active_only=True))
        return web.json_response({"ok": True, "api": API_VERSION, "stats": s,
                                  "settings": {k: db.get_setting(k, "0") for k in SETTINGS_KEYS}})

    async def get_settings(request):
        return web.json_response({"ok": True, "settings": {k: db.get_setting(k, "0") for k in SETTINGS_KEYS}})

    async def set_settings(request):
        try:
            body = await request.json()
        except Exception:
            return _err("bad json")
        out = {}
        for k, v in body.items():
            if k in SETTINGS_KEYS and str(v) in ("0", "1"):
                db.set_setting(k, str(v)); out[k] = str(v)
        return web.json_response({"ok": True, "settings": out})

    async def users(request):
        q = request.query.get("q")
        limit = min(int(request.query.get("limit", "50")), 200)
        offset = int(request.query.get("offset", "0"))
        rows = [_public_user(u) for u in db.users_panel(limit, offset, q)]
        return web.json_response({"ok": True, "users": rows})

    async def user_detail(request):
        try:
            uid = int(request.match_info["uid"])
        except Exception:
            return _err("bad uid")
        u = db.get_user(uid)
        if not u:
            return _err("not found", 404)
        d = _public_user(u)
        d["is_admin"] = db.is_admin(uid)
        d["usage_today"] = {f: db.used(uid, f) for f in db.FEATURES}
        d["perms"] = {f: db.get_perm(uid, f) for f in db.FEATURES}
        d["msgs_logged"] = len(db.user_msgs(uid, 100))   # count only; bodies are never stored
        return web.json_response({"ok": True, "user": d})

    async def user_admin(request):
        try:
            uid = int(request.match_info["uid"])
            body = await request.json()
        except Exception:
            return _err("bad uid or json")
        db.set_admin(uid, bool(body.get("on")))
        return web.json_response({"ok": True, "id": uid, "is_admin": db.is_admin(uid)})

    async def codes(request):
        rows = [dict(r) for r in db.list_codes(100)]
        for r in rows:
            r["duration"] = db.fmt_secs(r["secs"], "en") if "secs" in r.keys() and r["secs"] else f'{r["days"]}d'
            r.pop("secs", None)
        return web.json_response({"ok": True, "codes": rows})

    async def code_create(request):
        try:
            body = await request.json()
        except Exception:
            return _err("bad json")
        plan = str(body.get("plan", ""))
        if plan not in ("plus", "pro"):
            return _err("plan must be plus or pro")
        secs = int(body.get("secs", 0) or 0)
        days = int(body.get("days", 0) or 0)
        if secs <= 0 and days <= 0:
            return _err("secs or days required")
        uses = max(1, min(int(body.get("max_uses", 1) or 1), 100))
        out = db.make_codes(plan, days, 1, max_uses=uses, secs=(secs or None))
        first = out[0] if isinstance(out, list) else out
        code = first["code"] if isinstance(first, dict) else first
        return web.json_response({"ok": True, "code": code,
                                  "link": f"https://t.me/tools_ai_pro_bot?start={code}"})

    async def code_delete(request):
        gone = db.delete_code(request.match_info["code"])
        return web.json_response({"ok": gone})

    async def groups(request):
        rows = db.list_chats(active_only=(request.query.get("all") != "1"))
        return web.json_response({"ok": True, "groups": rows})

    async def send(request):
        try:
            body = await request.json()
            cid = int(body["chat_id"]); text = str(body["text"])
        except Exception:
            return _err("chat_id and text required")
        if not text.strip():
            return _err("empty text")
        try:
            m = await ptb_app.bot.send_message(cid, text)
            return web.json_response({"ok": True, "chat_id": cid, "message_id": m.message_id})
        except Exception as e:
            return _err(f"telegram: {e.__class__.__name__}", 502)

    async def pin(request):
        try:
            body = await request.json()
            cid = int(body["chat_id"]); mid = int(body["message_id"])
        except Exception:
            return _err("chat_id and message_id required")
        try:
            await ptb_app.bot.pin_chat_message(cid, mid, disable_notification=bool(body.get("silent")))
            return web.json_response({"ok": True})
        except Exception as e:
            return _err(f"telegram: {e.__class__.__name__}", 502)

    async def broadcast(request):
        try:
            body = await request.json()
            text = str(body["text"])
        except Exception:
            return _err("text required")
        if not text.strip():
            return _err("empty text")
        ids = db.all_user_ids()
        if len(ids) > 500:
            return _err("too many users for one call", 413)
        ok = fail = 0
        for uid in ids:
            try:
                await ptb_app.bot.send_message(uid, text); ok += 1
            except Exception:
                fail += 1
            await asyncio.sleep(0.05)   # stay under Telegram rate limits
        return web.json_response({"ok": True, "sent": ok, "failed": fail})

    wa.router.add_get("/api/ping", _guard(ping))
    wa.router.add_get("/api/overview", _guard(overview))
    wa.router.add_get("/api/settings", _guard(get_settings))
    wa.router.add_post("/api/settings", _guard(set_settings))
    wa.router.add_get("/api/users", _guard(users))
    wa.router.add_get("/api/user/{uid}", _guard(user_detail))
    wa.router.add_post("/api/user/{uid}/admin", _guard(user_admin))
    wa.router.add_get("/api/codes", _guard(codes))
    wa.router.add_post("/api/codes", _guard(code_create))
    wa.router.add_delete("/api/codes/{code}", _guard(code_delete))
    wa.router.add_get("/api/groups", _guard(groups))
    wa.router.add_post("/api/send", _guard(send))
    wa.router.add_post("/api/pin", _guard(pin))
    wa.router.add_post("/api/broadcast", _guard(broadcast))
