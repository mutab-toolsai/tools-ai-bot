import logging, time, datetime, os
from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as M, LabeledPrice
from telegram.ext import (Application, CommandHandler, CallbackQueryHandler, MessageHandler, PreCheckoutQueryHandler, ContextTypes, filters)
import config as C, db, admin
from i18n import t, T
import chat_engine as chat, tts_engine as tts, stt_engine as stt, plugins_engine as plugins
logging.basicConfig(level=logging.INFO)
for _n in ("httpx", "httpcore"): logging.getLogger(_n).setLevel(logging.WARNING)   # keep the bot token out of logs
log = logging.getLogger("probot")

def uname(u): return "@" + u.username if u.username else u.first_name
def is_owner(uid): return bool(uid) and uid == C.OWNER_ID or uid in _owner_ids
_owner_ids = set()   # ids learned from OWNER_USERNAME match

async def gate(update, ctx, feature=None):
    """Registers user, enforces ban/expiry/limits. Returns (user, plan, lang) or None."""
    eu = update.effective_user
    u = db.get_user(eu.id, uname(eu))
    if admin.is_owner(eu): _owner_ids.add(eu.id)
    lang = u["lang"]
    msg = update.effective_message or update.callback_query.message
    if db.get_setting("maint", "0") == "1" and not is_owner(eu.id):
        await msg.reply_text("🛠 صيانة، ارجع بعد شوي / Maintenance, back soon."); return None
    if u["banned"]: await msg.reply_text(t("banned", lang)); return None
    plan, _ = db.effective_plan(u)
    if feature:
        if plan == "expired" and not is_owner(eu.id):
            await msg.reply_text(t("expired", lang)); return None
        lim = C.LIMITS["pro" if is_owner(eu.id) else plan][feature]
        if lim is not None and db.used(eu.id, feature) >= lim:
            await msg.reply_text(t("limit", lang, n=lim)); return None
    return u, plan, lang

def back_kb(lang): return M([[B(t("btn_back", lang), callback_data="m:home")]])

def menu_kb(lang, owner=False):
    k = lambda key, cb: B(t(key, lang), callback_data=cb)
    return M(([[B("🛠 Admin", callback_data="a:home")]] if owner else []) + [[k("btn_chat", "m:chat"), k("btn_tts", "m:tts")],
              [k("btn_stt", "m:stt"), k("btn_clone", "m:clone")],
              [k("btn_dub", "m:dub"), k("btn_code", "m:code")],
              [k("btn_apk", "m:apk"), k("btn_video", "m:video")],
              [k("btn_plans", "m:plans"), k("btn_gift", "m:gift")],
              [k("btn_acct", "m:acct"), k("btn_lang", "m:lang")]])

def left_text(u, plan, lang):
    _, exp = db.effective_plan(u)
    if not exp: return ""
    return t("left", lang, d=datetime.datetime.utcfromtimestamp(exp).strftime("%Y-%m-%d %H:%M UTC"))

async def show_menu(msg, u, lang):
    plan, _ = db.effective_plan(u)
    if is_owner(u["id"]): plan_name = "👑 Owner"
    else: plan_name = T["plan_names"][lang][plan]
    await msg.reply_text(t("welcome", lang, name=uname_from_row(u), plan=plan_name, left=left_text(u, plan, lang)), reply_markup=menu_kb(lang, is_owner(u["id"])))

def uname_from_row(u): return u["username"] or str(u["id"])

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    eu = update.effective_user
    u = db.get_user(eu.id, uname(eu))
    ctx.user_data.clear()
    if ctx.args and ctx.args[0].startswith("g_"):
        res, r = db.redeem(eu.id, ctx.args[0][2:])
        lang = db.get_user(eu.id)["lang"]
        await update.message.reply_text(t("gift_ok", lang, plan=r["plan"].title(), d=r["days"]) if res == "ok" else T["gift_bad"][res][lang])
    await update.message.reply_text(t("choose_lang", "ar"), reply_markup=M([[B("🇸🇦 العربية", callback_data="l:ar"), B("🇬🇧 English", callback_data="l:en")]]))

async def menu_cmd(update, ctx):
    g = await gate(update, ctx)
    if g: ctx.user_data.clear(); await show_menu(update.message, db.get_user(update.effective_user.id), g[2])

async def callbacks(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query; await q.answer()
    eu = update.effective_user; data = q.data
    if data.startswith("a:"):
        return await admin.on_callback(update, ctx) if admin.is_owner(eu) or is_owner(eu.id) else None
    if data == "m:home":
        g = await gate(update, ctx)
        return await show_menu(q.message, g[0], g[2]) if g else None
    if data.startswith("l:"):
        db.get_user(eu.id, uname(eu)); db.set_lang(eu.id, data[2:])
        return await show_menu(q.message, db.get_user(eu.id), data[2:])
    g = await gate(update, ctx)
    if not g: return
    u, plan, lang = g
    cmd = data.split(":", 1)[1]
    if data.startswith("buy:"):
        return await send_invoice(q.message, ctx, cmd, lang)
    ctx.user_data.pop("mode", None)
    if cmd == "lang":
        return await q.message.reply_text(t("choose_lang", lang), reply_markup=M([[B("🇸🇦 العربية", callback_data="l:ar"), B("🇬🇧 English", callback_data="l:en")]]))
    if cmd == "plans":
        txt = t("plans_text", lang, plus=plan_desc("plus", lang), pro=plan_desc("pro", lang))
        rows = [[B(f"{p.title()} - {C.STARS_PRICE[p]} ⭐", callback_data=f"buy:{p}")] for p in ("plus", "pro") if C.STARS_PRICE[p]]
        return await q.message.reply_text(txt, reply_markup=M(rows + [[B(t("btn_back", lang), callback_data="m:home")]]))
    if cmd == "acct":
        lim = C.LIMITS["pro" if is_owner(eu.id) else plan]
        use = "\n".join(f"• {f}: {db.used(eu.id, f)}/{lim[f]}" for f in ("chat", "tts", "stt", "clone", "code"))
        return await q.message.reply_text(t("acct", lang, id=eu.id, plan=T["plan_names"][lang][plan], left=left_text(u, plan, lang), use=use))
    if cmd == "gift":
        ctx.user_data["mode"] = "gift"; return await q.message.reply_text(t("gift_ask", lang), reply_markup=back_kb(lang))
    if cmd in ("dub", "code", "apk", "video"):
        return await q.message.reply_text(t("soon", lang), reply_markup=back_kb(lang))
    # feature modes (gated)
    feat = {"chat": "chat", "tts": "tts", "stt": "stt", "clone": "clone"}[cmd]
    if await gate(update, ctx, feat) is None: return
    if cmd == "clone" and not plugins.ENABLED["clone"]:
        return await q.message.reply_text(t("clone_off", lang), reply_markup=back_kb(lang))
    ctx.user_data["mode"] = cmd
    lim = C.LIMITS["pro" if is_owner(eu.id) else plan]
    await q.message.reply_text({"chat": t("chat_on", lang), "tts": t("tts_on", lang, n=lim["tts_chars"]),
        "stt": t("stt_on", lang), "clone": t("clone_on", lang)}[cmd], reply_markup=back_kb(lang))

def plan_desc(p, lang):
    l = C.LIMITS[p]
    if lang == "ar":
        return f"استنساخ صوت {l['clone']}/يوم • نص لكلام حتى {l['tts_chars']} حرف • بناء كود {l['code']}/يوم • دردشة {l['chat']}/يوم"
    return f"{l['clone']} voice clones/day • TTS up to {l['tts_chars']} chars • {l['code']} code builds/day • {l['chat']} chats/day"

async def send_invoice(msg, ctx, plan, lang):
    if plan not in C.STARS_PRICE or not C.STARS_PRICE[plan]: return
    await ctx.bot.send_invoice(msg.chat_id, f"Tools AI {plan.title()}", f"{C.PLAN_DAYS} days", f"plan:{plan}", "XTR", [LabeledPrice(plan.title(), C.STARS_PRICE[plan])], provider_token="")

async def precheckout(update, ctx): await update.pre_checkout_query.answer(ok=True)
async def paid(update, ctx):
    plan = update.message.successful_payment.invoice_payload.split(":")[1]
    db.grant(update.effective_user.id, plan, C.PLAN_DAYS)
    lang = db.get_user(update.effective_user.id)["lang"]
    await update.message.reply_text(t("gift_ok", lang, plan=plan.title(), d=C.PLAN_DAYS))

async def text_in(update, ctx):
    g = await gate(update, ctx)
    if not g: return
    u, plan, lang = g; uid = u["id"]; mode = ctx.user_data.get("mode"); txt = update.message.text
    if await admin.on_text(update, ctx): return
    try:
        if mode == "gift":
            res, r = db.redeem(uid, txt); ctx.user_data.pop("mode")
            if res == "ok": return await update.message.reply_text(t("gift_ok", lang, plan=r["plan"].title(), d=r["days"]))
            return await update.message.reply_text(T["gift_bad"][res][lang])
        if mode == "chat":
            if await gate(update, ctx, "chat") is None: return
            h = ctx.user_data.setdefault("hist", [])
            h.append({"role": "user", "content": txt}); del h[:-12]
            await ctx.bot.send_chat_action(update.effective_chat.id, "typing")
            ans = await chat.ask([{"role": "system", "content": "You are Tools AI, a helpful assistant. Reply in the user's language."}] + h)
            h.append({"role": "assistant", "content": ans}); db.bump(uid, "chat")
            return await update.message.reply_text(ans[:4000])
        if mode == "tts":
            if await gate(update, ctx, "tts") is None: return
            lim = C.LIMITS["pro" if is_owner(uid) else plan]["tts_chars"]
            path = await tts.speak(txt[:lim]); db.bump(uid, "tts")
            with open(path, "rb") as f: await update.message.reply_voice(f)
            return os.remove(path)
        if mode == "clone" and ctx.user_data.get("sample"):
            if await gate(update, ctx, "clone") is None: return
            ok, res = await plugins.clone_voice(ctx.user_data["sample"], txt[:C.LIMITS["pro" if is_owner(uid) else plan]["tts_chars"]])
            if not ok: return await update.message.reply_text(t("error", lang))
            db.bump(uid, "clone"); return await update.message.reply_voice(res)
    except Exception:
        log.exception("handler error"); return await update.message.reply_text(t("error", lang))
    await show_menu(update.message, u, lang)

async def voice_in(update, ctx):
    g = await gate(update, ctx)
    if not g: return
    u, plan, lang = g; mode = ctx.user_data.get("mode")
    if mode not in ("stt", "clone"): return await show_menu(update.message, u, lang)
    f = await (update.message.voice or update.message.audio).get_file()
    path = f"/tmp/{u['id']}_{int(time.time())}.ogg"; await f.download_to_drive(path)
    try:
        if mode == "stt":
            if await gate(update, ctx, "stt") is None: return
            await update.message.reply_text(await stt.transcribe(path)); db.bump(u["id"], "stt"); os.remove(path)
        else:
            ctx.user_data["sample"] = path
            await update.message.reply_text({"ar": "تمام، الحين أرسل النص.", "en": "Got it, now send the text."}[lang])
    except Exception:
        log.exception("voice error"); await update.message.reply_text(t("error", lang))

# ---- admin (owner only) ----
def owner_only(fn):
    async def w(update, ctx):
        if not (is_owner(update.effective_user.id) or admin.is_owner(update.effective_user)): return
        return await fn(update, ctx)
    return w
async def myid(update, ctx): await update.message.reply_text(f"Your Telegram ID: {update.effective_user.id}")
@owner_only
async def a_help(update, ctx):
    await admin.open_panel(update.message)
    await update.message.reply_text("/gen <plus|pro> <days> <count> [max_uses]\n/grant <@user|id> <plus|pro> <days>\n/revoke <@user|id>\n/ban <@user|id>\n/unban <@user|id>\n/stats\n/broadcast <text>\n/user <@user|id>")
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
    db.init()
    app = Application.builder().token(C.BOT_TOKEN).build()
    for name, fn in [("start", start), ("menu", menu_cmd), ("myid", myid), ("admin", a_help), ("gen", a_gen), ("grant", a_grant),
                     ("revoke", a_revoke), ("ban", a_ban), ("unban", a_ban), ("stats", a_stats), ("user", a_user), ("broadcast", a_broadcast)]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(PreCheckoutQueryHandler(precheckout))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, paid))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, voice_in))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_in))
    if C.WEBHOOK_URL:
        app.run_webhook(listen="0.0.0.0", port=C.PORT, url_path=C.BOT_TOKEN, webhook_url=f"{C.WEBHOOK_URL}/{C.BOT_TOKEN}", secret_token=C.WEBHOOK_SECRET)
    else:
        app.run_polling()
if __name__ == "__main__": main()
