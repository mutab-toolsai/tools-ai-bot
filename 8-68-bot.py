import logging, time, datetime, os, io, re, subprocess, asyncio
from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M, LabeledPrice
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler, MessageHandler, PreCheckoutQueryHandler, ContextTypes, filters, ApplicationHandlerStop)
import config as C, db, admin, panel_api, group_tools

_IB = B
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2190-\u21FF\u2300-\u23FF\uFE0F\u200D]")
def _clean(x): return _EMOJI.sub("", str(x)).strip()
def B(text, *a, **kw): return _IB(_clean(text), *a, **kw)
from i18n import t, T
import chat_engine as chat, tts_engine as tts, stt_engine as stt, plugins_engine as plugins, video_engine as ve
logging.basicConfig(level=logging.INFO)
for _n in ("httpx", "httpcore"): logging.getLogger(_n).setLevel(logging.WARNING)   # keep the bot token out of logs
log = logging.getLogger("probot")

def uname(u): return "@" + u.username if u.username else u.first_name

def owner_ok(uid=None, username=None):
    """Single owner check used everywhere: numeric id (reliable) or username, case-insensitive."""
    if C.OWNER_ID and uid and uid == C.OWNER_ID: return True
    ow = (C.OWNER_USERNAME or "").lstrip("@").lower()
    if ow and username and str(username).lstrip("@").lower() == ow: return True
    return False

def admin_ok(eu):
    return owner_ok(eu.id, eu.username) or db.is_admin(eu.id)

async def edit(q, text, kb=None, parse_mode=None):
    """Button presses edit the current message; fall back to a new message only if edit fails."""
    try:
        return await q.edit_message_text(text, reply_markup=kb, parse_mode=parse_mode)
    except Exception:
        return await q.message.reply_text(text, reply_markup=kb, parse_mode=parse_mode)

async def gate(update, ctx, feature=None):
    """Registers user, enforces ban/expiry/permissions/limits. Returns (user, plan, lang) or None.
    v1.10: one bundled DB round trip (db.gate_data) instead of ~13 sequential ones."""
    eu = update.effective_user
    _tg = time.time()
    d = db.gate_data(eu.id, uname(eu), feature)
    _tg = time.time() - _tg
    log.info("timing: gate=%.2fs%s", _tg, f" feat={feature}" if feature else "")
    u = d["user"]
    lang = u["lang"]
    own = owner_ok(eu.id, eu.username)
    msg = update.effective_message or update.callback_query.message
    adm = own or d["is_admin"]
    if not adm:
        if d["stop"] == "1": return None
        if d["maint"] == "1":
            await msg.reply_text("🛠 صيانة، ارجع بعد شوي / Maintenance, back soon."); return None
        if d["pause"] == "1":
            await msg.reply_text(t("paused", lang)); return None
        if d["lock"] == "1":
            await msg.reply_text(t("locked", lang)); return None
    if u["banned"]: await msg.reply_text(t("banned", lang)); return None
    plan, _ = db.effective_plan(u)
    if feature:
        if plan == "expired" and not own:
            await msg.reply_text(t("expired", lang)); return None
        if not own and not d["perm"]:
            await msg.reply_text(t("perm_off", lang)); return None
        lim = C.LIMITS["pro" if own else plan][feature]
        if lim is not None and d["used"] >= lim:
            await msg.reply_text(t("limit", lang, n=lim)); return None
    return u, plan, lang

def back_kb(lang): return M([[B(t("btn_back", lang), callback_data="m:home")]])

def menu_kb(lang, owner=False):
    k = lambda key, cb: B(t(key, lang), callback_data=cb)
    rows = ([[B("🛠 لوحة التحكم Admin", callback_data="a:home")]] if owner else []) + [[k("btn_chat", "m:chat"), k("btn_tts", "m:tts")],
              [k("btn_sfx", "m:sfx"), k("btn_reverse", "m:reverse")],
              [k("btn_voices", "m:voices"), k("btn_silence", "m:silence")],
              [k("btn_vch", "m:vch")],
              [k("btn_stt", "m:stt"), k("btn_isolate", "m:isolate")],
              [k("btn_separate", "m:separate")],
              [k("btn_clone", "m:clone"), k("btn_dub", "m:dub")],
              [k("btn_code", "m:code"), k("btn_apk", "m:apk")],
              [k("btn_video", "m:video"), k("btn_plans", "m:plans")],
              [k("btn_gift", "m:gift"), k("btn_acct", "m:acct")],
              [k("btn_about", "m:about"), k("btn_lang", "m:lang")]]
    for i, cb in enumerate(db.get_buttons()):
        if cb["kind"] == "url": rows.append([B(cb["label"], url=cb["value"])])
        else: rows.append([B(cb["label"], callback_data=f"cb:{i}")])
    return M(rows)

def left_text(u, plan, lang):
    _, exp = db.effective_plan(u)
    if not exp: return ""
    return t("left", lang, d=datetime.datetime.utcfromtimestamp(exp).strftime("%Y-%m-%d %H:%M UTC"))

def uname_from_row(u): return u["username"] or str(u["id"])

async def show_menu(msg, u, lang, edit_msg=False):
    plan, _ = db.effective_plan(u)
    own = owner_ok(u["id"], u["username"])
    adm = db.is_admin(u["id"])
    plan_name = "👑 Owner" if own else T["plan_names"][lang][plan]
    if adm: plan_name = "👨‍💻 " + plan_name   # developer badge (set from the panel app)
    text = t("welcome", lang, name=uname_from_row(u), plan=plan_name, left=left_text(u, plan, lang))
    kb = menu_kb(lang, own or adm)
    if edit_msg:
        try: return await msg.edit_text(text, reply_markup=kb)
        except Exception: pass
    await msg.reply_text(text, reply_markup=kb)

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    eu = update.effective_user
    log.info("start from id=%s username=%s name=%s", eu.id, eu.username, eu.first_name)
    u = db.get_user(eu.id, uname(eu))
    if u is None:  # get_user inserts and returns None on first contact; read the committed row.
        u = db.get_user(eu.id)
    ctx.user_data.clear()
    if ctx.args and ctx.args[0].startswith("g_"):
        res, r = db.redeem(eu.id, ctx.args[0][2:])
        lang = db.get_user(eu.id)["lang"]
        await update.message.reply_text(t("gift_ok", lang, plan=r["plan"].title(), d=db.fmt_secs((r["secs"] if "secs" in r.keys() and r["secs"] else r["days"] * 86400), lang)) if res == "ok" else T["gift_bad"][res][lang])
    if u["lang_set"] if "lang_set" in u.keys() else False:
        return await show_menu(update.message, db.get_user(eu.id), db.get_user(eu.id)["lang"])
    await update.message.reply_text(t("choose_lang", "ar"), reply_markup=M([[B("🇸🇦 العربية", callback_data="l:ar"), B("🇬🇧 English", callback_data="l:en")]]))

async def menu_cmd(update, ctx):
    g = await gate(update, ctx)
    if g: ctx.user_data.clear(); await show_menu(update.message, db.get_user(update.effective_user.id), g[2])

# --- v1.9 slash commands: reuse the exact button screens via a callback shim ---
class _FakeQ:
    """Looks like a CallbackQuery to the screen code, but answers with a fresh message."""
    def __init__(self, msg, data):
        self.message = msg; self.data = data
    async def answer(self, *a, **k): pass
    async def edit_message_text(self, text, reply_markup=None, parse_mode=None):
        return await self.message.reply_text(text, reply_markup=reply_markup, parse_mode=parse_mode)

def _cb_shim(update, data):
    import types
    return types.SimpleNamespace(callback_query=_FakeQ(update.effective_message, data),
                                 effective_user=update.effective_user,
                                 effective_message=update.effective_message,
                                 effective_chat=update.effective_chat)

def _screen_cmd(data):
    async def handler(update, ctx):
        await callbacks(_cb_shim(update, data), ctx)
    return handler

async def help_cmd(update, ctx):
    g = await gate(update, ctx)
    if not g: return
    await update.message.reply_text(t("help_text", g[2]), reply_markup=back_kb(g[2]))

async def restart_cmd(update, ctx):
    """Wipes the user's current flow state and re-sends the start screen."""
    ctx.user_data.clear()
    await start(update, ctx)

BOT_COMMANDS_AR = [("start", "البداية"), ("restart", "إعادة تشغيل المحادثة"), ("menu", "القائمة الرئيسية"),
                   ("chat", "دردشة AI"), ("tts", "نص إلى كلام"), ("stt", "كلام إلى نص"),
                   ("video", "فيديو AI"), ("gift", "استبدال كود هدية"),
                   ("plans", "الخطط والأسعار"), ("help", "المساعدة"), ("about", "حول البوت"),
                   ("lang", "تغيير اللغة")]
BOT_COMMANDS_EN = [("start", "Start"), ("restart", "Restart the conversation"), ("menu", "Main menu"),
                   ("chat", "AI chat"), ("tts", "Text to speech"), ("stt", "Speech to text"),
                   ("video", "AI video"), ("gift", "Redeem a gift code"),
                   ("plans", "Plans and prices"), ("help", "Help"), ("about", "About the bot"),
                   ("lang", "Change language")]
BOT_COMMANDS = [(n, a + " / " + e) for (n, a), (_, e) in zip(BOT_COMMANDS_AR, BOT_COMMANDS_EN)]

def tts_picker_kb(ctx, lang):
    cur_v = ctx.user_data.get("voice")
    cur_s = ctx.user_data.get("style", "normal")
    rows = [[B(("✅ " if cur_s == s else "") + lbl, callback_data=f"vs:{s}")] for s, lbl in list(tts.STYLE_LABELS.items())[:3]]
    rows.append([B(("✅ " if cur_s == s else "") + lbl, callback_data=f"vs:{s}") for s, lbl in list(tts.STYLE_LABELS.items())[3:]])
    rows.append([B(("✅ " if not cur_v else "") + t("voice_auto", lang), callback_data="v:auto")])
    for i in range(0, len(tts.VOICES), 2):
        row = []
        for vid, lbl in tts.VOICES[i:i+2]:
            row.append(B(("✅ " if cur_v == vid else "") + lbl, callback_data=f"v:{vid}"))
        rows.append(row)
    rows.append([B(t("btn_back", lang), callback_data="m:home")])
    return M(rows)

def voice_label(ctx, lang):
    v = ctx.user_data.get("voice")
    if not v: return t("voice_auto", lang)
    return dict(tts.VOICES).get(v, v)

async def show_tts_picker(q, ctx, lang, lim):
    txt = t("pick_voice", lang, n=lim["tts_chars"], v=voice_label(ctx, lang), st=tts.STYLE_LABELS.get(ctx.user_data.get("style", "normal"), ""))
    await edit(q, txt, tts_picker_kb(ctx, lang))

async def callbacks(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    eu = update.effective_user; data = q.data
    if data.startswith("a:"):
        return await admin.on_callback(update, ctx) if admin_ok(eu) else None
    if data == "m:home":
        g = await gate(update, ctx)
        if not g: return
        ctx.user_data.pop("mode", None)
        return await show_menu(q.message, g[0], g[2], edit_msg=True)
    if data.startswith("l:"):
        db.get_user(eu.id, uname(eu)); db.set_lang_chosen(eu.id, data[2:])
        return await show_menu(q.message, db.get_user(eu.id), data[2:], edit_msg=True)
    g = await gate(update, ctx)
    if not g: return
    u, plan, lang = g
    own = owner_ok(eu.id, eu.username)
    lim = C.LIMITS["pro" if own else plan]
    cmd = data.split(":", 1)[1]
    if data.startswith("buy:"):
        return await send_invoice(q.message, ctx, cmd, lang)
    if data.startswith("cb:"):
        idx = int(cmd); btns = db.get_buttons()
        if 0 <= idx < len(btns) and btns[idx]["kind"] == "text":
            return await edit(q, btns[idx]["value"], back_kb(lang))
        return
    if data.startswith("v:"):
        ctx.user_data["voice"] = None if cmd == "auto" else cmd
        ctx.user_data["mode"] = "tts"
        return await show_tts_picker(q, ctx, lang, lim)
    if data.startswith("vs:"):
        ctx.user_data["style"] = cmd
        ctx.user_data["mode"] = "tts"
        return await show_tts_picker(q, ctx, lang, lim)
    ctx.user_data.pop("mode", None)
    if cmd == "lang":
        return await edit(q, t("choose_lang", lang), M([[B("🇸🇦 العربية", callback_data="l:ar"), B("🇬🇧 English", callback_data="l:en")]]))
    if cmd == "about":
        return await edit(q, t("about_text", lang), back_kb(lang))
    if cmd == "plans":
        txt = t("plans_text", lang, plus=plan_desc("plus", lang), pro=plan_desc("pro", lang))
        rows = [[B(f"{p.title()} - {C.STARS_PRICE[p]} ⭐", callback_data=f"buy:{p}")] for p in ("plus", "pro") if C.STARS_PRICE[p]]
        return await edit(q, txt, M(rows + [[B(t("btn_back", lang), callback_data="m:home")]]))
    if cmd == "acct":
        use = "\n".join(f"• {f}: {db.used(eu.id, f)}/{lim_txt(lim[f])}" for f in ("chat", "tts", "stt", "clone", "code", "dub", "sfx", "video"))
        return await edit(q, t("acct", lang, id=eu.id, plan=T["plan_names"][lang][plan], left=left_text(u, plan, lang), use=use), back_kb(lang))
    if cmd == "gift":
        ctx.user_data["mode"] = "gift"; return await edit(q, t("gift_ask", lang), back_kb(lang))
    if cmd == "apk":
        return await edit(q, t("soon", lang), back_kb(lang))
    if cmd == "video" or cmd.startswith("vd:"):
        if await gate(update, ctx, "video") is None: return
        maxm = 30 if own else C.VIDEO_MAX_MIN.get(plan, 0)
        if cmd == "video":
            picks = [d for d in (C.VIDEO_DUR_PICKS["pro"] if own else C.VIDEO_DUR_PICKS.get(plan, [])) if d <= maxm]
            rows = [B(t("video_min", lang, d=d), callback_data=f"m:vd:{d}") for d in picks]
            kb = M([rows[i:i+3] for i in range(0, len(rows), 3)] + [[B(t("btn_back", lang), callback_data="m:home")]])
            return await edit(q, t("video_pick", lang, m=maxm, n=lim_txt(lim["video"])), kb)
        d = int(cmd.split(":")[1])
        if d > maxm: return await edit(q, t("pro_only", lang), back_kb(lang))
        ctx.user_data["mode"] = f"video:{d}"
        return await edit(q, t("video_ask", lang, d=d), back_kb(lang))
    if cmd in ("clone", "dub", "separate") and not own and plan != "pro":
        return await edit(q, t("pro_only", lang), back_kb(lang))
    if cmd == "reverse":
        ctx.user_data["mode"] = "reverse"; ctx.user_data.pop("rev_wait", None)
        return await edit(q, t("reverse_on", lang), back_kb(lang))
    if cmd == "sfx":
        if not plugins.ENABLED.get("sfx"):
            return await edit(q, t("soon", lang), back_kb(lang))
        if await gate(update, ctx, "sfx") is None: return
        ctx.user_data["mode"] = "sfx"
        return await edit(q, t("sfx_on", lang, n=lim_txt(lim["sfx"]), q=t("sfx_hq" if (own or plan in ("plus", "pro")) else "sfx_std", lang)), back_kb(lang))
    if cmd == "voices" or cmd.startswith("voices:"):
        if not plugins.ENABLED.get("elabs"):
            return await edit(q, t("soon", lang), back_kb(lang))
        page = int(cmd.split(":")[1]) if ":" in cmd else 0
        vs = ctx.bot_data.get("el_voices")
        if not vs or time.time() - ctx.bot_data.get("el_voices_ts", 0) > 3600:
            vs = await plugins.el_voices()
            ctx.bot_data["el_voices"] = vs; ctx.bot_data["el_voices_ts"] = time.time()
        if not vs:
            return await edit(q, t("soon", lang), back_kb(lang))
        per = 8; chunk = vs[page*per:(page+1)*per]
        rows = [[B(f"🎙 {name}", callback_data=f"m:evoice:{vid}")] for vid, name, cat in chunk]
        if (page+1)*per < len(vs): rows.append([B(t("voices_more", lang), callback_data=f"m:voices:{page+1}")])
        rows.append([B(t("btn_back", lang), callback_data="m:home")])
        return await edit(q, t("voices_on", lang, n=lim_txt(lim["elabs"])), M(rows))
    if cmd.startswith("evoice:"):
        vid = cmd.split(":", 1)[1]
        if await gate(update, ctx, "elabs") is None: return
        ctx.user_data["mode"] = "elabs"; ctx.user_data["el_voice"] = vid
        name = next((n for i, n, c in ctx.bot_data.get("el_voices", []) if i == vid), vid)
        return await edit(q, t("evoice_on", lang, v=name), back_kb(lang))
    if cmd == "vch" or cmd.startswith("vch:"):
        if await gate(update, ctx, "vch") is None: return
        if cmd == "vch":
            presets = ("deep", "female", "kid", "robot", "radio", "echo")
            rows = [[B(t(f"vch_{p}", lang), callback_data=f"m:vch:{p}")] for p in presets]
            rows.append([B(t("btn_back", lang), callback_data="m:home")])
            return await edit(q, t("vch_pick", lang), M(rows))
        p = cmd.split(":")[1]
        ctx.user_data["mode"] = f"vch:{p}"
        return await edit(q, t("vch_on", lang, p=t(f"vch_{p}", lang)), back_kb(lang))
    if cmd == "silence" or cmd.startswith("silence:"):
        if not own and plan != "pro":
            return await edit(q, t("pro_only", lang), back_kb(lang))
        if cmd == "silence":
            rows = [[B(t(f"silence_opt{i}", lang), callback_data=f"m:silence:{i}")] for i in "1234"]
            rows.append([B(t("btn_back", lang), callback_data="m:home")])
            return await edit(q, t("silence_pick", lang), M(rows))
        mnum = cmd.split(":")[1]
        ctx.user_data["mode"] = f"silence:{mnum}"
        return await edit(q, t("silence_on", lang, m=t(f"silence_opt{mnum}", lang)), back_kb(lang))
    # feature modes (gated)
    feat = {"chat": "chat", "tts": "tts", "stt": "stt", "clone": "clone", "code": "code", "dub": "dub", "isolate": "isolate", "separate": "separate"}[cmd]
    if await gate(update, ctx, feat) is None: return
    if cmd in ("clone", "dub") and not plugins.ENABLED.get(cmd):
        return await edit(q, t("fish_off", lang), back_kb(lang))
    if cmd == "isolate" and not plugins.ENABLED.get("isolate"):
        return await edit(q, t("soon", lang), back_kb(lang))
    ctx.user_data["mode"] = cmd
    if cmd == "tts":
        return await show_tts_picker(q, ctx, lang, lim)
    await edit(q, {"chat": t("chat_on", lang, n=lim_txt(lim["chat"])),
        "stt": t("stt_on", lang, n=lim_txt(lim["stt"])),
        "clone": t("clone_on", lang, n=lim_txt(lim["clone"])),
        "code": t("code_on", lang, n=lim_txt(lim["code"])),
        "dub": t("dub_on", lang, n=lim_txt(lim["dub"])),
        "isolate": t("isolate_on", lang, q=t("isolate_high" if (own or plan == "pro") else "isolate_std", lang), n=lim_txt(lim["isolate"])),
        "separate": t("separate_on", lang, n=lim_txt(lim["separate"]))}[cmd], back_kb(lang))

def lim_txt(n): return "∞" if n is None else str(n)

def plan_desc(p, lang):
    l = C.LIMITS[p]
    if lang == "ar":
        if p == "pro": return f"كل الميزات الإبداعية بلا حدود (دردشة، نص لكلام، استنساخ، دبلجة، كود، مؤثرات صوتية) • نص لكلام حتى {l['tts_chars']} حرف • أعلى جودة دائماً"
        return f"دردشة {l['chat']}/يوم • نص لكلام حتى {l['tts_chars']} حرف ({l['tts']}/يوم) • استنساخ {l['clone']}/يوم • دبلجة {l['dub']}/يوم • كود {l['code']}/يوم • مؤثرات صوتية {l['sfx']}/يوم"
    if p == "pro": return f"Unlimited creative features (chat, TTS, clone, dub, code, sound effects) • TTS up to {l['tts_chars']} chars • always highest quality"
    return f"{l['chat']} chats/day • TTS up to {l['tts_chars']} chars ({l['tts']}/day) • {l['clone']} clones/day • {l['dub']} dubs/day • {l['code']} code builds/day • {l['sfx']} sound effects/day"

async def send_invoice(msg, ctx, plan, lang):
    if plan not in C.STARS_PRICE or not C.STARS_PRICE[plan]: return
    await ctx.bot.send_invoice(msg.chat_id, f"Tools AI {plan.title()}", f"{C.PLAN_DAYS} days", f"plan:{plan}", "XTR", [LabeledPrice(plan.title(), C.STARS_PRICE[plan])], provider_token="")

async def track_chat(update, ctx):
    """Records groups/channels the bot is in (metadata only, never message content)."""
    try:
        mc = update.my_chat_member
        if mc and mc.chat.type in ("group", "supergroup", "channel"):
            st = mc.new_chat_member.status
            if st in ("member", "administrator"): db.upsert_chat(mc.chat.id, mc.chat.title or "", mc.chat.type)
            elif st in ("left", "kicked"): db.deactivate_chat(mc.chat.id)
            return
        ch = update.effective_chat
        m = update.message
        if ch and m and ch.type in ("group", "supergroup"):
            db.upsert_chat(ch.id, ch.title or "", ch.type)
            if m.new_chat_members:
                try:
                    await group_tools.welcome(ctx.bot, ch.id, [u for u in m.new_chat_members if not u.is_bot])
                except group_tools.GroupError: pass
                return
            if m.from_user and not m.from_user.is_bot and not m.sender_chat:
                if db.is_muted(ch.id, m.from_user.id):
                    try:
                        await group_tools.bot_check(ctx.bot, ch.id, right="can_delete_messages")
                        target = await ctx.bot.get_chat_member(ch.id, m.from_user.id)
                        if target.status not in group_tools.ADMIN and await m.delete():
                            raise ApplicationHandlerStop
                    except group_tools.GroupError: pass
                body = (m.text or m.caption or
                        ("[voice]" if m.voice else "[audio]" if m.audio else "[photo]" if m.photo else
                         "[video]" if m.video else "[sticker]" if m.sticker else "[file]" if m.document else ""))
                if body:
                    db.log_gmsg(ch.id, m.message_id, m.from_user.id, m.from_user.full_name or m.from_user.username or "", body)
    except ApplicationHandlerStop: raise
    except Exception: log.exception("track_chat")

GROUP_CMDS = {
    "ban": ("حظر", "بان", "ban"), "unban": ("فك الحظر", "الغاء الحظر", "إلغاء الحظر", "unban"),
    "mute": ("كتم", "اسكت", "mute"), "unmute": ("فك الكتم", "الغاء الكتم", "إلغاء الكتم", "unmute"),
    "delete": ("احذف", "حذف", "امسح", "delete", "del"),
    "pin": ("ثبت", "تثبيت", "pin"), "unpin": ("فك التثبيت", "الغاء التثبيت", "إلغاء التثبيت", "unpin"),
}

async def group_cmds(update, ctx):
    """Group-Help-bot style moderation (owner request Dec 10 2026): a group admin replies to
    a member's message with a command word (حظر / كتم / حذف / تثبيت ...) and the bot executes
    it on that member or message, within the bot's own admin rights in that group."""
    try:
        m = update.effective_message
        ch = update.effective_chat
        if not m or not ch or ch.type not in ("group", "supergroup"): return
        if m is not update.message or not m.reply_to_message or not m.from_user or m.sender_chat: return
        word, sep, reason = (m.text or "").strip().partition(":") if ":" in (m.text or "") else (m.text or "").strip().partition("：")
        act = next((a for a, words in GROUP_CMDS.items() if word.strip().lower() in words), None)
        if not act or (sep and act not in ("ban", "mute")): return
        rights = {"ban": "can_restrict_members", "unban": "can_restrict_members", "mute": "can_restrict_members",
                  "unmute": "can_restrict_members", "delete": "can_delete_messages", "pin": "can_pin_messages", "unpin": "can_pin_messages"}
        if act not in ("ban", "mute"):
            try: await group_tools.check(ctx.bot, ch.id, m.from_user.id, right=rights[act], actor_right=rights[act])
            except group_tools.GroupError: return
        tgt = m.reply_to_message
        tu = tgt.from_user
        if act in ("ban", "unban", "mute", "unmute") and (not tu or tgt.sender_chat): return
        if act in ("ban", "mute"):
            try:
                notice = await group_tools.moderate(ctx.bot, ch.id, tu.id, act, reason, m.from_user.id)
            except group_tools.GroupPermissionError:
                return
            except group_tools.GroupError as e:
                return await m.reply_text(str(e))
            if act == "mute":
                try: await tgt.delete()
                except Exception: pass
            if notice != "sent":
                await m.reply_text("تم الإجراء، لكن لم يُنشر الإشعار العام." if notice == "failed" else "تم الإجراء.")
        elif act == "unban":
            await ctx.bot.unban_chat_member(ch.id, tu.id, only_if_banned=True); await m.reply_text("تم فك الحظر")
        elif act == "unmute":
            db.mute(ch.id, tu.id, False); await m.reply_text("تم فك الكتم")
        elif act == "delete":
            await tgt.delete(); await m.reply_text("تم الحذف")
        elif act == "pin":
            await ctx.bot.pin_chat_message(ch.id, tgt.message_id, disable_notification=True); await m.reply_text("تم التثبيت")
        elif act == "unpin":
            await ctx.bot.unpin_chat_message(ch.id, tgt.message_id); await m.reply_text("تم فك التثبيت")
    except Exception as e:
        try: await update.effective_message.reply_text({"administrator or creator": ""}.get(str(e), f"تعذر التنفيذ: {str(e) if isinstance(e, group_tools.GroupError) else e.__class__.__name__}"))
        except Exception: pass

async def precheckout(update, ctx): await update.pre_checkout_query.answer(ok=True)
async def paid(update, ctx):
    plan = update.message.successful_payment.invoice_payload.split(":")[1]
    db.grant(update.effective_user.id, plan, C.PLAN_DAYS)
    lang = db.get_user(update.effective_user.id)["lang"]
    await update.message.reply_text(t("gift_ok", lang, plan=plan.title(), d=C.PLAN_DAYS))

CODE_SYS = ("You are Tools AI Code Builder. The user describes a program. Reply with exactly:\n"
            "TITLE: <short title>\nEXT: <file extension, e.g. py, js, html>\n"
            "then the complete, correct, runnable code. Follow the target language's current standard. No explanations, no markdown fences.")

async def text_in(update, ctx):
    _t0 = time.time()
    g = await gate(update, ctx)
    if not g: return
    _t_gate = time.time() - _t0
    u, plan, lang = g; uid = u["id"]; own = owner_ok(uid, update.effective_user.username)
    mode = ctx.user_data.get("mode"); txt = update.message.text
    db.log_msg(uid, update.message.message_id, "text", txt)
    if await admin.on_text(update, ctx): return
    try:
        if mode == "gift":
            res, r = db.redeem(uid, txt); ctx.user_data.pop("mode")
            if res == "ok": return await update.message.reply_text(t("gift_ok", lang, plan=r["plan"].title(), d=db.fmt_secs((r["secs"] if "secs" in r.keys() and r["secs"] else r["days"] * 86400), lang)))
            return await update.message.reply_text(T["gift_bad"][res][lang])
        if mode == "elabs":
            if await gate(update, ctx, "elabs") is None: return
            mk = "elabs_chars:" + time.strftime("%Y-%m")
            used_m = int(db.get_setting(mk, "0") or "0")
            if used_m + len(txt) > C.ELEVENLABS_MONTHLY_BUDGET:
                return await update.message.reply_text(t("elabs_budget", lang))
            await ctx.bot.send_chat_action(update.effective_chat.id, "record_voice")
            ok, res = await plugins.el_tts(ctx.user_data.get("el_voice", ""), txt[:1000])
            if not ok: return await update.message.reply_text(str(res)[:200])
            db.set_setting(mk, str(used_m + len(txt)))
            db.bump(uid, "elabs")
            af = io.BytesIO(res); af.name = "voice.mp3"
            return await update.message.reply_audio(af)
        if mode == "sfx":
            if await gate(update, ctx, "sfx") is None: return
            await ctx.bot.send_chat_action(update.effective_chat.id, "record_voice")
            hq = own or plan in ("plus", "pro")
            res = await plugins.find_sfx(txt, hq)
            if not res: return await update.message.reply_text(t("sfx_none", lang))
            db.bump(uid, "sfx")
            name, audio = res
            f = io.BytesIO(audio); f.name = ("".join(c if c.isalnum() else "_" for c in name) or "sfx") + ".ogg"
            return await update.message.reply_audio(f, caption=f"🔊 {name}", title=name[:64])
        if mode and str(mode).startswith("video:"):
            if ctx.bot_data.get("video_busy"):
                return await update.message.reply_text(t("video_busy", lang))
            if await gate(update, ctx, "video") is None: return
            ctx.user_data.pop("mode", None)
            minutes = int(str(mode).split(":")[1])
            ctx.bot_data["video_busy"] = True
            msg = await update.message.reply_text(t("video_started", lang))
            stage_last = [0.0]
            async def prog(stage):
                if time.time() - stage_last[0] < 12: return
                stage_last[0] = time.time()
                txt = None
                if stage.startswith("scenes:"): txt = t("video_prog_scenes", lang, x=stage.split(":", 1)[1])
                elif stage == "music": txt = t("video_prog_music", lang)
                elif stage == "render": txt = t("video_prog_render", lang)
                if txt:
                    try: await msg.edit_text(txt)
                    except Exception: pass
            try:
                ok, res, title, sources = await ve.make_video(txt, lang, minutes, plan, progress=prog)
                if not ok:
                    log.warning("video failed: %s", res)
                    return await msg.edit_text(t("video_fail", lang))
                size = os.path.getsize(res)
                cap = t("video_done", lang, title=title)
                if size <= 49 * 1024 * 1024:
                    with open(res, "rb") as f:
                        await update.message.reply_video(f, caption=cap, supports_streaming=True)
                else:
                    # split oversized renders into <=45MB parts
                    import math as _m
                    dur_est = max(1, int(minutes * 60 * (48 * 1024 * 1024 / size)))
                    base = res[:-4]
                    subprocess.run(["ffmpeg", "-y", "-i", res, "-c", "copy", "-f", "segment",
                                    "-segment_time", str(dur_est), "-reset_timestamps", "1", base + "_p%d.mp4"],
                                   capture_output=True, timeout=1800)
                    parts = sorted(x for x in os.listdir(os.path.dirname(res)) if x.startswith(os.path.basename(base) + "_p"))
                    for pi, p in enumerate(parts):
                        with open(os.path.join(os.path.dirname(res), p), "rb") as f:
                            await update.message.reply_video(f, caption=cap + f" ({pi+1}/{len(parts)})", supports_streaming=True)
                db.bump(uid, "video")
                try: await msg.delete()
                except Exception: pass
            except Exception:
                log.exception("video job error")
                await update.message.reply_text(t("video_fail", lang))
            finally:
                ctx.bot_data["video_busy"] = False
            return
        if mode == "chat":
            if await gate(update, ctx, "chat") is None: return
            h = ctx.user_data.setdefault("hist", [])
            h.append({"role": "user", "content": txt}); del h[:-12]
            await ctx.bot.send_chat_action(update.effective_chat.id, "typing")
            _t1 = time.time()
            ans = await chat.ask([{"role": "system", "content": "You are Tools AI, a helpful assistant. Reply in the user's language."}] + h)
            log.info("timing: gate=%.2fs llm=%.2fs", _t_gate, time.time() - _t1)
            h.append({"role": "assistant", "content": ans}); db.bump(uid, "chat")
            return await update.message.reply_text(ans[:4000])
        if mode == "code":
            if await gate(update, ctx, "code") is None: return
            await ctx.bot.send_chat_action(update.effective_chat.id, "typing")
            ans = await chat.ask([{"role": "system", "content": CODE_SYS}, {"role": "user", "content": txt}])
            db.bump(uid, "code")
            title, ext, code = "snippet", "txt", ans
            lines = ans.split("\n")
            if lines and lines[0].startswith("TITLE:"): title = lines.pop(0)[6:].strip()[:60]
            if lines and lines[0].startswith("EXT:"): ext = "".join(c for c in lines.pop(0)[4:].strip().lower() if c.isalnum())[:10] or "txt"
            code = "\n".join(lines).strip().strip("`")
            if len(code) > 800:
                f = io.BytesIO(code.encode()); f.name = ("".join(c if c.isalnum() else "_" for c in title) or "code") + "." + ext
                return await update.message.reply_document(f, caption=f"👨‍💻 {title}")
            return await update.message.reply_text(f"👨‍💻 {title}\n\n{code}")
        if mode == "tts":
            if await gate(update, ctx, "tts") is None: return
            lim = C.LIMITS["pro" if own else plan]["tts_chars"]
            path = await tts.speak(txt[:lim], ctx.user_data.get("voice"), ctx.user_data.get("style", "normal")); db.bump(uid, "tts")
            with open(path, "rb") as f: await update.message.reply_voice(f)
            return os.remove(path)
        if mode == "clone" and ctx.user_data.get("sample"):
            if await gate(update, ctx, "clone") is None: return
            ok, res = await plugins.clone_voice(ctx.user_data["sample"], txt[:C.LIMITS["pro" if own else plan]["tts_chars"]])
            if not ok: log.warning("clone failed: %s", res); return await update.message.reply_text(t("error", lang))
            db.bump(uid, "clone"); return await update.message.reply_voice(io.BytesIO(res))
    except Exception:
        log.exception("handler error"); return await update.message.reply_text(t("error", lang))
    await show_menu(update.message, u, lang)

async def voice_in(update, ctx):
    if await admin.on_voice(update, ctx): return
    g = await gate(update, ctx)
    if not g: return
    u, plan, lang = g; uid = u["id"]; mode = ctx.user_data.get("mode")
    db.log_msg(uid, update.message.message_id, "voice", "")
    if mode not in ("stt", "clone", "tts", "dub", "isolate", "separate", "reverse") and not str(mode).startswith("silence:") and not str(mode).startswith("vch:"): return await show_menu(update.message, u, lang)
    va = update.message.voice or update.message.audio
    if getattr(va, "file_size", 0) and va.file_size > 19*1024*1024:
        return await update.message.reply_text({"ar": "الملف الصوتي أكبر من 19 ميجا وما أقدر أحمّله من تيليجرام. قصّه لجزأين وأرسل كل جزء لحاله.", "en": "The audio file is over 19MB, too big for me to download from Telegram. Split it in two and send each part alone."}[lang])
    own0 = owner_ok(uid, update.effective_user.username)
    groq_on = bool(C.GROQ_API_KEY)
    durcap = 0 if own0 else ((3600 if groq_on else 600) if plan == "pro" else (600 if groq_on else 180))
    if durcap and getattr(va, "duration", 0) and va.duration > durcap:
        return await update.message.reply_text({"ar": f"الصوت طويل ({va.duration//60} د). الحد الأقصى {durcap//60} د لخطتك.", "en": f"Audio too long ({va.duration//60} min). Your plan allows {durcap//60} min max."}[lang])
    f = await va.get_file()
    path = f"/tmp/{uid}_{int(time.time())}.ogg"; await f.download_to_drive(path)
    try:
        if str(mode).startswith("vch:"):
            await ctx.bot.send_chat_action(update.effective_chat.id, "record_voice")
            ok, res = await plugins.change_voice(path, str(mode).split(":")[1])
            if not ok: log.warning("vch failed: %s", res); return await update.message.reply_text(t("error", lang))
            db.bump(uid, "vch")
            with open(res, "rb") as ff: await update.message.reply_voice(ff)
            return os.remove(res)
        if str(mode).startswith("silence:"):
            await ctx.bot.send_chat_action(update.effective_chat.id, "record_voice")
            ok, res = await plugins.remove_silence(path, mode.split(":")[1])
            os.remove(path)
            if not ok: return await update.message.reply_text(str(res)[:200])
            with open(res, "rb") as vf: await update.message.reply_voice(vf)
            os.remove(res)
        elif mode == "reverse":
            await ctx.bot.send_chat_action(update.effective_chat.id, "record_voice")
            out = await asyncio.to_thread(plugins.ffmpeg_reverse, path)
            os.remove(path)
            if ctx.user_data.pop("rev_wait", None):
                await update.message.reply_text(t("reverse_result", lang))
                with open(out, "rb") as vf: await update.message.reply_voice(vf)
            else:
                ctx.user_data["rev_wait"] = 1
                await update.message.reply_text(t("reverse_mimic", lang))
                with open(out, "rb") as vf: await update.message.reply_voice(vf)
            os.remove(out)
        elif mode == "stt":
            if await gate(update, ctx, "stt") is None: return
            await update.message.reply_text(await stt.transcribe(path)); db.bump(uid, "stt"); os.remove(path)
        elif mode == "tts":
            if await gate(update, ctx, "tts") is None: return
            said = await stt.transcribe(path); os.remove(path)
            if not said.strip(): return await update.message.reply_text(t("error", lang))
            lim = C.LIMITS["pro" if owner_ok(uid, update.effective_user.username) else plan]["tts_chars"]
            out = await tts.speak(said[:lim], ctx.user_data.get("voice"), ctx.user_data.get("style", "normal")); db.bump(uid, "tts")
            await update.message.reply_text(f"📝 {said[:500]}")
            with open(out, "rb") as vf: await update.message.reply_voice(vf)
            os.remove(out)
        elif mode == "clone":
            ctx.user_data["sample"] = path
            await update.message.reply_text({"ar": "تمام، الحين أرسل النص.", "en": "Got it, now send the text."}[lang])
        elif mode == "isolate":
            if await gate(update, ctx, "isolate") is None: return
            own2 = owner_ok(uid, update.effective_user.username)
            high = own2 or plan == "pro"
            await ctx.bot.send_chat_action(update.effective_chat.id, "record_voice")
            ok, res = await plugins.isolate_voice(path, high)
            os.remove(path)
            if not ok: log.warning("isolate failed: %s", res); return await update.message.reply_text(t("error", lang))
            db.bump(uid, "isolate")
            with open(res, "rb") as vf: await update.message.reply_voice(vf, caption="🎙 " + (t("isolate_high", lang) if high else t("isolate_std", lang)))
            os.remove(res)
        elif mode == "separate":
            if await gate(update, ctx, "separate") is None: return
            await ctx.bot.send_chat_action(update.effective_chat.id, "record_voice")
            ok, res = await plugins.separate_stems(path)
            os.remove(path)
            if not ok:
                log.warning("separate failed: %s", res)
                return await update.message.reply_text(t("separate_err", lang) if res == "mono" else t("error", lang))
            db.bump(uid, "separate")
            voc, mus = res
            with open(voc, "rb") as vf: await update.message.reply_voice(vf, caption=t("separate_vocals", lang))
            with open(mus, "rb") as mf: await update.message.reply_audio(mf, caption=t("separate_music", lang))
            os.remove(voc); os.remove(mus)
        elif mode == "dub":
            if await gate(update, ctx, "dub") is None: return
            said = await stt.transcribe(path)
            if not said.strip(): return await update.message.reply_text(t("error", lang))
            target = "English" if any('\u0600' <= c <= '\u06ff' for c in said) else "Arabic"
            translated = await chat.ask([{"role": "system", "content": f"Translate the user's text to natural {target}. Output only the translation."},
                                         {"role": "user", "content": said}])
            ok, res = await plugins.clone_voice(path, translated[:C.LIMITS["pro" if owner_ok(uid, update.effective_user.username) else plan]["tts_chars"]])
            os.remove(path)
            if not ok: log.warning("dub failed: %s", res); return await update.message.reply_text(t("error", lang))
            db.bump(uid, "dub")
            await update.message.reply_text(f"🎬 {translated[:500]}")
            await update.message.reply_voice(io.BytesIO(res))
    except Exception:
        log.exception("voice error"); await update.message.reply_text(t("error", lang))

# ---- admin (owner only) ----
def owner_only(fn):
    async def w(update, ctx):
        if not owner_ok(update.effective_user.id, update.effective_user.username): return
        return await fn(update, ctx)
    return w
def admin_only(fn):
    async def w(update, ctx):
        if not admin_ok(update.effective_user): return
        return await fn(update, ctx)
    return w
async def myid(update, ctx): await update.message.reply_text(f"Your Telegram ID: {update.effective_user.id}")
@admin_only
async def a_help(update, ctx):
    await admin.open_panel(update.message)
@owner_only
async def a_gen(update, ctx):
    try: plan, days, n = ctx.args[0], int(ctx.args[1]), int(ctx.args[2]); mu = int(ctx.args[3]) if len(ctx.args) > 3 else 1
    except Exception: return await update.message.reply_text("/gen <plus|pro> <days> <count> [max_uses]")
    if plan not in ("plus", "pro") or n > 100: return await update.message.reply_text("plan plus|pro, count<=100")
    await update.message.reply_text("\n".join(db.make_codes(plan, days, n, mu)))
@owner_only
async def a_grant(update, ctx):
    try: x, plan, days = ctx.args[0], ctx.args[1], int(ctx.args[2]); u = db.find_user(x); assert u and plan in ("plus", "pro")
    except Exception: return await update.message.reply_text("/grant <@user|id> <plus|pro> <days> (user must have started the bot)")
    db.grant(u["id"], plan, days); await update.message.reply_text("ok")
@owner_only
async def a_revoke(update, ctx):
    u = db.find_user(ctx.args[0]) if ctx.args else None
    if not u: return await update.message.reply_text("user not found")
    db.revoke(u["id"]); await update.message.reply_text("revoked (trial also ended)")
@owner_only
async def a_ban(update, ctx):
    u = db.find_user(ctx.args[0]) if ctx.args else None
    if not u: return await update.message.reply_text("user not found")
    db.ban(u["id"], 0 if update.message.text.startswith("/unban") else 1); await update.message.reply_text("ok")
@owner_only
async def a_stats(update, ctx): await update.message.reply_text("\n".join(f"{k}: {v}" for k, v in db.stats().items()))
@owner_only
async def a_user(update, ctx):
    u = db.find_user(ctx.args[0]) if ctx.args else None
    if not u: return await update.message.reply_text("user not found")
    p, e = db.effective_plan(u); await update.message.reply_text(f"{u['id']} {u['username']} plan={p} banned={u['banned']} lang={u['lang']}")
@owner_only
async def a_broadcast(update, ctx):
    text = " ".join(ctx.args); n = 0
    for uid in db.all_user_ids():
        try: await ctx.bot.send_message(uid, text); n += 1
        except Exception: pass
    await update.message.reply_text(f"sent to {n}")

def main():
    assert C.BOT_TOKEN, "Set BOT_TOKEN"
    import shutil
    log.info("startup: ffmpeg=%s fish=%s", bool(shutil.which("ffmpeg")), bool(C.FISH_API_KEY))
    db.init()
    app = Application.builder().token(C.BOT_TOKEN).build()
    for name, fn in [("start", start), ("menu", menu_cmd), ("myid", myid), ("admin", a_help), ("gen", a_gen), ("grant", a_grant),
                     ("revoke", a_revoke), ("ban", a_ban), ("unban", a_ban), ("stats", a_stats), ("user", a_user), ("broadcast", a_broadcast),
                     ("help", help_cmd), ("restart", restart_cmd), ("plans", _screen_cmd("m:plans")), ("about", _screen_cmd("m:about")),
                     ("lang", _screen_cmd("m:lang")), ("gift", _screen_cmd("m:gift")), ("chat", _screen_cmd("m:chat")),
                     ("tts", _screen_cmd("m:tts")), ("stt", _screen_cmd("m:stt")), ("video", _screen_cmd("m:video"))]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, paid))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, voice_in))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_in))
    from telegram.ext import ChatMemberHandler
    app.add_handler(ChatMemberHandler(track_chat, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS, track_chat), group=-1)
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND, group_cmds), group=2)
    if C.WEBHOOK_URL:
        from aiohttp import web as _web
        from telegram import Update as _Upd
        async def _health(request):
            try:
                db.get_setting("stop", "0")
                return _web.json_response({"ok": True, "service": "tools-ai-bot"})
            except Exception:
                return _web.json_response({"ok": False}, status=503)
        async def _hook(request):
            if C.WEBHOOK_SECRET and request.headers.get("X-Telegram-Bot-Api-Secret-Token") != C.WEBHOOK_SECRET:
                return _web.Response(status=403)
            try:
                data = await request.json()
            except Exception:
                return _web.Response(status=400)
            await app.update_queue.put(_Upd.de_json(data, app.bot))
            return _web.Response(status=200)
        async def _run():
            await app.initialize(); await app.start()
            from telegram import BotCommand, MenuButtonCommands
            try:
                await app.bot.set_my_commands([BotCommand(n, d) for n, d in BOT_COMMANDS])                 # default scope, bilingual
                await app.bot.set_my_commands([BotCommand(n, d) for n, d in BOT_COMMANDS_AR], language_code="ar")
                await app.bot.set_my_commands([BotCommand(n, d) for n, d in BOT_COMMANDS_EN], language_code="en")
                await app.bot.set_chat_menu_button(menu_button=MenuButtonCommands())                     # the "Menu" button opens the / list
            except Exception: log.exception("set_my_commands failed")
            await app.bot.set_webhook(f"{C.WEBHOOK_URL}/{C.BOT_TOKEN}", secret_token=C.WEBHOOK_SECRET, allowed_updates=_Upd.ALL_TYPES)
            wa = _web.Application(client_max_size=40 * 1024 * 1024)   # panel voice uploads
            wa.router.add_get("/health", _health)
            wa.router.add_post(f"/{C.BOT_TOKEN}", _hook)
            panel_api.register(wa, app)
            import os, toolsai_mount
            toolsai_mount.mount(wa, app, db, C, panel_api.group_tools, panel_api._auth,
                                restart=lambda: asyncio.get_running_loop().call_later(1.0, os._exit, 0))
            runner = _web.AppRunner(wa); await runner.setup()
            await _web.TCPSite(runner, "0.0.0.0", C.PORT).start()
            log.info("webhook+health listening on :%s", C.PORT)
            await asyncio.Event().wait()
        asyncio.run(_run())
    else:
        app.run_polling()
if __name__ == "__main__": main()
