"""Admin JSON API for the "لوحة التحكم AI Tools" Android app.

Mounted on the bot's aiohttp server (register(wa, ptb_app)). Bearer-token auth via the
ADMIN_API_TOKEN env var; when unset every /api route answers 401. Privacy fence: this
API exposes profile/stat metadata only — never message contents, never message bodies.
"""
import os, io, time, hmac, asyncio, logging, tempfile
from aiohttp import web
import db, config as C, group_tools
import plugins_engine as plugins

log = logging.getLogger("probot")
API_VERSION = "3.1"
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
        except group_tools.GroupError as e:
            return _err(str(e), 403)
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
                                  "link": f"https://t.me/tools_ai_pro_bot?start=g_{code}"})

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

    async def group_info(request):
        try: cid = int(request.match_info["cid"])
        except Exception: return _err("bad chat_id")
        row = next((r for r in db.list_chats() if r["chat_id"] == cid), None)
        out = {"chat": row, "muted": db.list_muted(cid)}
        try:
            chat = await ptb_app.bot.get_chat(cid)
            out["title"] = chat.title or ""
        except Exception: pass
        try: out["member_count"] = await ptb_app.bot.get_chat_member_count(cid)
        except Exception as e: out["member_count_error"] = e.__class__.__name__
        bot = ptb_app.bot
        try:
            out["bot_status"], out["bot_rights"] = await group_tools.bot_snapshot(bot, cid)
        except Exception:
            out["bot_status_error"] = True
        try:
            out["operator_status"], out["operator_rights"] = await group_tools.operator_snapshot(bot, cid)
        except Exception:
            out["operator_status_error"] = True
        # Keep the old payload for older apps. New personal details require confirmed admin roles.
        if (out.get("operator_status") in group_tools.ADMIN and out.get("bot_status") in group_tools.ADMIN
                and row and row.get("gtype") in ("group", "supergroup")):
            try:
                admins = await asyncio.wait_for(bot.get_chat_administrators(cid), timeout=5)
                out["admins"] = [{"uid": a.user.id, "name": group_tools.label(a.user.full_name, 100),
                                  "username": a.user.username or "", "status": a.status} for a in admins]
            except Exception:
                out["admins_error"] = True
            def empty_member(uid):
                return {"uid": uid, "name": "", "username": ""}
            async def named_member(uid):
                try:
                    user = (await bot.get_chat_member(cid, uid)).user
                    return {"uid": uid, "name": group_tools.label(user.full_name, 100),
                            "username": user.username or ""}
                except Exception:
                    return empty_member(uid)
            # Bound the added traffic and response time; all IDs remain available.
            uids = out["muted"]
            try:
                named = await asyncio.wait_for(asyncio.gather(*(named_member(uid) for uid in uids[:10])), timeout=5)
            except asyncio.TimeoutError:
                named = [empty_member(uid) for uid in uids[:10]]
            out["muted_members"] = named + [empty_member(uid) for uid in uids[10:]]
        return web.json_response({"ok": True, **out})

    async def group_messages(request):
        try: cid = int(request.match_info["cid"])
        except Exception: return _err("bad chat_id")
        limit = min(int(request.query.get("limit", "30")), 100)
        return web.json_response({"ok": True, "messages": db.chat_msgs(cid, limit)})

    async def _tg(request, fn, *a, **k):
        try:
            r = await fn(*a, **k)
            return web.json_response({"ok": True, "result": r} if isinstance(r, (str, int)) else {"ok": True})
        except Exception as e:
            return _err(f"telegram: {e.__class__.__name__}", 502)

    async def group_delete(request):
        try:
            body = await request.json(); cid = int(body["chat_id"]); mid = int(body["message_id"])
        except Exception: return _err("chat_id and message_id required")
        return await _tg(request, ptb_app.bot.delete_message, cid, mid)

    async def group_unpin(request):
        try:
            body = await request.json(); cid = int(body["chat_id"])
        except Exception: return _err("chat_id required")
        mid = body.get("message_id")
        try:
            if mid: await ptb_app.bot.unpin_chat_message(cid, int(mid))
            else: await ptb_app.bot.unpin_all_chat_messages(cid)
            return web.json_response({"ok": True})
        except Exception as e: return _err(f"telegram: {e.__class__.__name__}", 502)

    async def group_rename(request):
        try:
            body = await request.json(); cid = int(body["chat_id"]); title = str(body["title"]).strip()
        except Exception: return _err("chat_id and title required")
        if not title: return _err("empty title")
        r = await _tg(request, ptb_app.bot.set_chat_title, cid, title[:255])
        try: db.upsert_chat(cid, title[:255], "group")
        except Exception: pass
        return r

    async def group_desc(request):
        try:
            body = await request.json(); cid = int(body["chat_id"]); desc = str(body.get("description", ""))
        except Exception: return _err("chat_id required")
        return await _tg(request, ptb_app.bot.set_chat_description, cid, desc[:255])

    async def moderation(request, action):
        try:
            body = await request.json(); cid = int(body["chat_id"]); uid = int(body["user_id"])
            reason = body.get("reason", "")
            on = body.get("on", True)
            if uid <= 0 or not isinstance(reason, str) or len(reason) > 300 or not isinstance(on, bool):
                raise ValueError
        except Exception: return _err("بيانات العضو أو السبب غير صحيحة")
        if action == 'mute' and not on:
            await group_tools.check(ptb_app.bot, cid, actor_right="can_restrict_members")
            db.mute(cid, uid, False)
            return web.json_response({"ok": True, "muted": db.list_muted(cid)})
        notice = await group_tools.moderate(ptb_app.bot, cid, uid, action, reason)
        return web.json_response({"ok": True, "notice": notice})

    async def group_ban(request): return await moderation(request, 'ban')

    async def group_settings(request):
        cid = int(request.match_info['cid'])
        chat = await group_tools.check(ptb_app.bot, cid, actor_right="can_change_info")
        if request.method == 'GET':
            return web.json_response({"ok": True, "settings": db.get_gset(cid), "title": chat.title or ""})
        try:
            body = await request.json()
            if not isinstance(body, dict) or not body or (body.keys() - db.GSET_DEFAULTS.keys()): raise ValueError
            for key, val in body.items():
                if key == 'welcome_text':
                    if not isinstance(val, str) or len(val) > 2000: raise ValueError
                elif type(val) is not bool: raise ValueError
        except Exception: return _err("إعدادات غير صالحة. الحد الأقصى للقوانين ٢٠٠٠ حرف")
        return web.json_response({"ok": True, "settings": db.set_gset(cid, **body)})

    async def group_unban(request):
        try:
            body = await request.json(); cid = int(body["chat_id"]); uid = int(body["user_id"])
        except Exception: return _err("chat_id and user_id required")
        await group_tools.check(ptb_app.bot, cid, right="can_restrict_members", actor_right="can_restrict_members")
        return await _tg(request, ptb_app.bot.unban_chat_member, cid, uid, only_if_banned=True)

    async def group_invite(request):
        try:
            body = await request.json(); cid = int(body["chat_id"])
        except Exception: return _err("chat_id required")
        try:
            link = await ptb_app.bot.export_chat_invite_link(cid)
            return web.json_response({"ok": True, "link": link})
        except Exception as e: return _err(f"telegram: {e.__class__.__name__}", 502)

    async def group_mute(request): return await moderation(request, 'mute')

    async def voices(request):
        vs = await plugins.el_voices()
        return web.json_response({"ok": True, "voices": [{"id": v, "name": n, "category": c} for v, n, c in vs],
                                  "sts_secs_used": db.sts_used_month(), "sts_secs_cap": C.ELEVENLABS_STS_MONTHLY_SECONDS})

    async def _voice_upload(request):
        data = await request.post()
        try: cid = int(data.get("chat_id", ""))
        except Exception: return None, None, None, _err("chat_id required")
        f = data.get("file")
        if f is None or not getattr(f, "file", None): return None, None, None, _err("file field required")
        raw = f.file.read()
        if not raw: return None, None, None, _err("empty file")
        if len(raw) > 20 * 1024 * 1024: return None, None, None, _err("file too large", 413)
        ext = os.path.splitext(getattr(f, "filename", "") or "")[1] or ".m4a"
        return cid, raw, ext, None

    async def _send_voice_bytes(cid, ogg):
        try:
            m = await ptb_app.bot.send_voice(cid, io.BytesIO(ogg))
            return web.json_response({"ok": True, "chat_id": cid, "message_id": m.message_id})
        except Exception as e:
            return _err(f"telegram: {e.__class__.__name__}", 502)

    async def voice_send(request):
        """Publish his own voice note to a chat (owner request Dec 10 2026)."""
        cid, raw, ext, err = await _voice_upload(request)
        if err: return err
        ok, res = await plugins.to_ogg_opus(raw, ext)
        if not ok: return _err(f"convert: {res}", 502)
        return await _send_voice_bytes(cid, res)

    async def voice_convert(request):
        """Speech-to-speech: his recording in a chosen AI voice, then published (owner request Dec 10 2026)."""
        data = await request.post()
        vid = str(data.get("voice_id", "") or "")
        if not vid: return _err("voice_id required")
        try: cid = int(data.get("chat_id", ""))
        except Exception: return _err("chat_id required")
        f = data.get("file")
        if f is None or not getattr(f, "file", None): return _err("file field required")
        raw = f.file.read()
        if not raw: return _err("empty file")
        if len(raw) > 10 * 1024 * 1024: return _err("file too large", 413)
        ext = os.path.splitext(getattr(f, "filename", "") or "")[1] or ".m4a"
        src = tempfile.mktemp(suffix=ext)
        try:
            with open(src, "wb") as fh: fh.write(raw)
            secs = await plugins.probe_secs(src)
        finally:
            try: os.remove(src)
            except Exception: pass
        if db.sts_used_month() + max(int(secs), 1) > C.ELEVENLABS_STS_MONTHLY_SECONDS:
            return _err("sts_budget", 429)
        ok, res = await plugins.el_sts(vid, raw, "voice" + ext)
        if not ok: return _err(f"sts: {res}", 502)
        ok2, ogg = await plugins.to_ogg_opus(res, ".mp3")
        if not ok2: return _err(f"convert: {ogg}", 502)
        db.sts_bump(int(secs) if secs > 0 else 5)
        return await _send_voice_bytes(cid, ogg)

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
    wa.router.add_get("/api/group/{cid}", _guard(group_info))
    wa.router.add_get("/api/group/{cid}/messages", _guard(group_messages))
    wa.router.add_get("/api/group/{cid}/settings", _guard(group_settings))
    wa.router.add_post("/api/group/{cid}/settings", _guard(group_settings))
    wa.router.add_post("/api/group/delete", _guard(group_delete))
    wa.router.add_post("/api/group/unpin", _guard(group_unpin))
    wa.router.add_post("/api/group/rename", _guard(group_rename))
    wa.router.add_post("/api/group/desc", _guard(group_desc))
    wa.router.add_post("/api/group/ban", _guard(group_ban))
    wa.router.add_post("/api/group/unban", _guard(group_unban))
    wa.router.add_post("/api/group/invite", _guard(group_invite))
    wa.router.add_post("/api/group/mute", _guard(group_mute))
    wa.router.add_get("/api/voices", _guard(voices))
    wa.router.add_post("/api/voice/send", _guard(voice_send))
    wa.router.add_post("/api/voice/convert", _guard(voice_convert))
