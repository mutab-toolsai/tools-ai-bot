"""Owner + co-admin panel, Arabic-first (follows the admin's chosen language). All navigation edits the current message in place."""
import os, re
from telegram import InlineKeyboardButton as _IB, InlineKeyboardMarkup as M
import re as _re
_EMOJI = _re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2190-\u21FF\u2300-\u23FF\uFE0F\u200D]")
def B(text, *a, **kw): return _IB(_EMOJI.sub("", str(text)).strip(), *a, **kw)
import config as C, db

def is_owner(user):
    if not user: return False
    if C.OWNER_ID and user.id == C.OWNER_ID: return True
    ow = (C.OWNER_USERNAME or "").lstrip("@").lower()
    return bool(ow and user.username and user.username.lower() == ow)

def is_adm(user):
    return bool(user) and (is_owner(user) or db.is_admin(user.id))

def lang_of(user):
    try: return db.get_user(user.id)["lang"]
    except Exception: return "ar"

def L(lang, ar, en): return ar if lang == "ar" else en

async def edit(q, text, kb=None, parse_mode=None):
    try:
        return await q.edit_message_text(text, reply_markup=kb, parse_mode=parse_mode)
    except Exception:
        return await q.message.reply_text(text, reply_markup=kb, parse_mode=parse_mode)

def kb_main(lang, owner):
    rows = [[B(L(lang, "🎟 إنشاء كود", "🎟 Create code"), callback_data="a:newcode"),
             B(L(lang, "🔗 رابط دعوة", "🔗 Invite link"), callback_data="a:newlink")],
            [B(L(lang, "📋 الأكواد", "📋 Codes"), callback_data="a:codes"),
             B(L(lang, "👥 المستخدمون", "👥 Users"), callback_data="a:users")],
            [B(L(lang, "➕ أزرار مخصصة", "➕ Custom buttons"), callback_data="a:cust")],
            [B(L(lang, "📣 بث للجميع", "📣 Broadcast"), callback_data="a:bcast"),
             B(L(lang, "📊 إحصائيات", "📊 Stats"), callback_data="a:stats")]]
    if owner:
        rows += [[B(L(lang, "🧹 مسح كل الرسائل", "🧹 Wipe all messages"), callback_data="a:wipeall")],
                 [B(L(lang, "🛠 صيانة", "🛠 Maintenance"), callback_data="a:maint"),
                  B(L(lang, "⏸ إيقاف مؤقت", "⏸ Pause"), callback_data="a:pause")],
                 [B(L(lang, "🔒 قفل البوت", "🔒 Lock bot"), callback_data="a:lock"),
                  B(L(lang, "⛔ إيقاف البوت", "⛔ Stop bot"), callback_data="a:stop")],
                 [B(L(lang, "🔄 إعادة تشغيل", "🔄 Restart"), callback_data="a:restart")]]
    rows.append([B(L(lang, "⬅️ القائمة", "⬅️ Menu"), callback_data="m:home")])
    return M(rows)

def back_admin(lang): return M([[B(L(lang, "⬅️ لوحة التحكم", "⬅️ Admin"), callback_data="a:home")]])

def pick_plan(lang, next_step):
    return M([[B("⭐ Plus", callback_data=f"a:{next_step}:plus"), B("👑 Pro", callback_data=f"a:{next_step}:pro")],
              [B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data="a:home")]])

async def open_panel(msg, edit_msg=False):
    lang = "ar"
    if edit_msg:
        try: return await msg.edit_text("🛠 لوحة التحكم / Admin panel", reply_markup=kb_main(lang, True))
        except Exception: pass
    await msg.reply_text("🛠 لوحة التحكم / Admin panel", reply_markup=kb_main(lang, True))

def code_line(r, lang):
    secs = r["secs"] if "secs" in r.keys() and r["secs"] else r["days"] * 86400
    return f"`{r['code']}` {r['plan']} {db.fmt_secs(secs, lang)}  {r['used']}/{r['max_uses']}"

def user_kb(u, lang, viewer_owner):
    i = u["id"]
    rows = [[B("⭐ Plus " + L(lang, "30 يوم", "30d"), callback_data=f"a:g:{i}:plus:{30*86400}"),
             B("👑 Pro " + L(lang, "30 يوم", "30d"), callback_data=f"a:g:{i}:pro:{30*86400}")],
            [B("⭐ Plus " + L(lang, "7 أيام", "7d"), callback_data=f"a:g:{i}:plus:{7*86400}"),
             B("👑 Pro " + L(lang, "7 أيام", "7d"), callback_data=f"a:g:{i}:pro:{7*86400}")],
            [B(L(lang, "♻️ سحب الخطة", "♻️ Revoke"), callback_data=f"a:rv:{i}"),
             B("✅ " + L(lang, "فك الحظر", "Unban") if u["banned"] else "🚫 " + L(lang, "حظر", "Ban"), callback_data=f"a:bn:{i}:{0 if u['banned'] else 1}")],
            [B(L(lang, "📨 رسائله", "📨 Messages"), callback_data=f"a:ms:{i}"),
             B(L(lang, "🗑 حذف رسائله", "🗑 Delete msgs"), callback_data=f"a:dm:{i}")]]
    if viewer_owner:
        rows.append([B(L(lang, "🛡 إزالة أدمن", "🛡 Remove co-admin") if db.is_admin(i) else L(lang, "🛡 تعيين أدمن", "🛡 Make co-admin"), callback_data=f"a:ad:{i}")])
    prow = []
    for f in db.FEATURES:
        on = db.get_perm(i, f)
        prow.append(B(("✅ " if on else "⛔ ") + f, callback_data=f"a:pf:{i}:{f}"))
        if len(prow) == 3: rows.append(prow); prow = []
    if prow: rows.append(prow)
    rows.append([B(L(lang, "⬅️ المستخدمون", "⬅️ Users"), callback_data="a:users")])
    return M(rows)

async def show_user(q, uid, lang, viewer_owner):
    u = db.find_user(str(uid))
    if not u: return await edit(q, L(lang, "غير موجود", "not found"), back_admin(lang))
    p, _ = db.effective_plan(u)
    await edit(q, f"@{u['username']} ({u['id']})\n" + L(lang, "الخطة", "plan") + f": {p}  " + L(lang, "محظور", "banned") + f": {u['banned']}\n\n🔐 " + L(lang, "صلاحيات الميزات:", "Feature permissions:"), user_kb(u, lang, viewer_owner))

async def make_and_send(q, ctx, plan, secs, uses, link, lang):
    code = db.make_codes(plan, max(1, secs // 86400), 1, uses, secs=secs)[0]
    dur = db.fmt_secs(secs, lang)
    if link:
        url = f"https://t.me/{ctx.bot.username}?start=g_{code}"
        await edit(q, f"🔗 {plan.title()} / {dur} / {uses} " + L(lang, "استخدام", "uses") + f"\n{url}\n\nCode: {code}", back_admin(lang))
    else:
        await edit(q, f"🎟 {plan.title()} / {dur} / {uses} " + L(lang, "استخدام", "uses") + f"\n{code}", back_admin(lang))

DUR_RE = re.compile(r"(\d+)\s*([a-zA-Z\u0600-\u06FF]+)")
UNITS = {"m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60, "د": 60, "دقيقة": 60, "دقائق": 60, "دقايق": 60,
         "h": 3600, "hr": 3600, "hour": 3600, "hours": 3600, "س": 3600, "ساعة": 3600, "ساعات": 3600,
         "d": 86400, "day": 86400, "days": 86400, "يوم": 86400, "ايام": 86400, "أيام": 86400,
         "mo": 2592000, "month": 2592000, "months": 2592000, "شهر": 2592000, "شهور": 2592000, "أشهر": 2592000,
         "y": 31536000, "yr": 31536000, "year": 31536000, "years": 31536000, "سنة": 31536000, "سنوات": 31536000}
def parse_duration(txt):
    m = DUR_RE.search(txt.strip())
    if not m: return None
    n, unit = int(m.group(1)), m.group(2).lower().strip()
    mult = UNITS.get(unit)
    if not mult or n <= 0: return None
    secs = n * mult
    return secs if 60 <= secs <= 10 * 31536000 else None

async def on_callback(update, ctx):
    q = update.callback_query
    eu = update.effective_user
    if not is_adm(eu): return
    owner = is_owner(eu)
    lang = lang_of(eu)
    parts = q.data.split(":")[1:]; act = parts[0]
    ctx.user_data.pop("adm", None)
    if act == "home": return await edit(q, "🛠 لوحة التحكم / Admin panel", kb_main(lang, owner))
    if act in ("newcode", "newlink"):
        return await edit(q, L(lang, "اختر الخطة:", "Pick the plan:"), pick_plan(lang, act + "_p"))
    if act in ("newcode_p", "newlink_p"):
        ctx.user_data["adm"] = {"step": "dur", "link": act.startswith("newlink"), "plan": parts[1]}
        return await edit(q, L(lang, "أرسل المدة بالعدد والوحدة، مثال: 10 دقائق، 5 ساعات، 20 يوم، 1 شهر، 1 سنة", "Send the duration as number + unit, e.g. 10 minutes, 5 hours, 20 days, 1 month, 1 year"), back_admin(lang))
    if act == "codes":
        rows = db.list_codes()
        return await edit(q, "\n".join(code_line(r, lang) for r in rows) or L(lang, "لا توجد أكواد.", "No codes."), back_admin(lang), parse_mode="Markdown")
    if act in ("users", "grant", "ban"):
        rows = db.recent_users(20)
        btns = []
        for r in rows:
            p, _ = db.effective_plan(r)
            tag = p + (" 🚫" if r["banned"] else "") + (" 🛡" if db.is_admin(r["id"]) else "")
            btns.append([B(f"{r['username'] or r['id']} · {tag}", callback_data=f"a:u:{r['id']}")])
        btns.append([B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data="a:home")])
        return await edit(q, L(lang, "👥 اختر مستخدم", "👥 Pick a user"), M(btns))
    if act == "u":
        return await show_user(q, parts[1], lang, owner)
    if act == "pf":
        uid, feat = int(parts[1]), parts[2]
        db.set_perm(uid, feat, not db.get_perm(uid, feat))
        return await show_user(q, uid, lang, owner)
    if act == "ad":
        if not owner: return
        uid = int(parts[1]); db.set_admin(uid, not db.is_admin(uid))
        return await show_user(q, uid, lang, owner)
    if act == "ms":
        uid = int(parts[1]); rows = db.user_msgs(uid)
        lines = []
        for r in rows:
            body = r["body"] or ("🎤" if r["kind"] == "voice" else "")
            lines.append(f"• {body[:80]}")
        return await edit(q, L(lang, f"📨 آخر رسائل {uid}:", f"📨 Last messages of {uid}:") + "\n" + ("\n".join(lines) or L(lang, "لا شيء", "nothing")),
                          M([[B(L(lang, "⬅️ المستخدم", "⬅️ User"), callback_data=f"a:u:{uid}")]]))
    if act == "dm":
        uid = int(parts[1]); rows = db.user_msgs(uid, 100); n = 0
        for r in rows:
            try: await ctx.bot.delete_message(uid, r["mid"]); n += 1
            except Exception: pass
        db.wipe_msgs(uid)
        return await edit(q, L(lang, f"🗑 حذفنا {n} رسالة (رسائل البوت فقط) ومسحنا السجل.", f"🗑 Deleted {n} (bot's own messages) and cleared the log."),
                          M([[B(L(lang, "⬅️ المستخدم", "⬅️ User"), callback_data=f"a:u:{uid}")]]))
    if act == "wipeall":
        if not owner: return
        db.wipe_msgs(); return await edit(q, L(lang, "🧹 مسحنا سجل الرسائل كامل.", "🧹 Message log wiped."), back_admin(lang))
    if act == "g":
        db.grant_secs(int(parts[1]), parts[2], int(parts[3])); return await edit(q, "✅", back_admin(lang))
    if act == "rv":
        db.revoke(int(parts[1])); return await edit(q, L(lang, "✅ سحبت", "✅ revoked"), back_admin(lang))
    if act == "bn":
        db.ban(int(parts[1]), int(parts[2])); return await edit(q, "✅", back_admin(lang))
    if act == "cust":
        btns = db.get_buttons()
        lines = [f"{i+1}. {b['label']} → {'🔗 ' + b['value'] if b['kind'] == 'url' else '💬'}" for i, b in enumerate(btns)]
        kb = [[B(f"🗑 {b['label']}", callback_data=f"a:cd:{i}")] for i, b in enumerate(btns)]
        kb.append([B(L(lang, "➕ إضافة زر", "➕ Add button"), callback_data="a:ca")])
        kb.append([B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data="a:home")])
        return await edit(q, L(lang, "➕ الأزرار المخصصة\n", "➕ Custom buttons\n") + ("\n".join(lines) or L(lang, "لا يوجد", "none")), M(kb))
    if act == "cd":
        db.del_button(int(parts[1])); return await edit(q, "✅", back_admin(lang))
    if act == "ca":
        ctx.user_data["adm"] = {"step": "cust_label"}
        return await edit(q, L(lang, "أرسل اسم الزر:", "Send the button label:"), back_admin(lang))
    if act == "stats":
        return await edit(q, "\n".join(f"{k}: {v}" for k, v in db.stats().items()), back_admin(lang))
    if act == "maint":
        on = db.get_setting("maint", "0") != "1"; db.set_setting("maint", "1" if on else "0")
        return await edit(q, L(lang, "الصيانة ", "Maintenance ") + ("مفعّلة 🔴" if on else "ملغاة 🟢") if lang == "ar" else "Maintenance " + ("ON 🔴" if on else "OFF 🟢"), back_admin(lang))
    if act == "pause":
        if not owner: return
        on = db.get_setting("pause", "0") != "1"; db.set_setting("pause", "1" if on else "0")
        return await edit(q, L(lang, "⏸ الإيقاف المؤقت ", "⏸ Pause ") + ("ON" if on else "OFF"), back_admin(lang))
    if act == "lock":
        if not owner: return
        on = db.get_setting("lock", "0") != "1"; db.set_setting("lock", "1" if on else "0")
        return await edit(q, L(lang, "🔒 القفل ", "🔒 Lock ") + ("ON" if on else "OFF"), back_admin(lang))
    if act == "stop":
        if not owner: return
        on = db.get_setting("stop", "0") != "1"; db.set_setting("stop", "1" if on else "0")
        return await edit(q, L(lang, "⛔ الإيقاف ", "⛔ Stop ") + ("ON - " + L(lang, "البوت لا يرد على أحد غيرك", "users get no reply") if on else "OFF"), back_admin(lang))
    if act == "restart":
        if not owner: return
        await edit(q, L(lang, "🔄 إعادة تشغيل... ارجع بعد دقيقة.", "🔄 Restarting... back in a minute."))
        import os, asyncio
        asyncio.get_running_loop().call_later(1.0, os._exit, 0)   # hard exit AFTER the reply flushes; Render restarts the process (sys.exit here only kills the update dispatcher -> zombie bot)
        return
    if act == "bcast":
        ctx.user_data["adm"] = {"step": "bcast"}
        return await edit(q, L(lang, "📣 أرسل نص البث:", "📣 Send the broadcast text:"), back_admin(lang))

async def on_text(update, ctx):
    """Returns True if consumed."""
    st = ctx.user_data.get("adm")
    if not st or not is_adm(update.effective_user): return False
    msg = update.message; txt = msg.text.strip(); lang = lang_of(update.effective_user)
    try:
        if st["step"] == "dur":
            secs = parse_duration(txt)
            if not secs: raise ValueError("bad duration")
            ctx.user_data["adm"] = {"step": "uses", "link": st["link"], "plan": st["plan"], "secs": secs}
            await msg.reply_text(L(lang, f"المدة: {db.fmt_secs(secs, lang)}. الحين أرسل عدد الاستخدامات/المستخدمين (رقم):", f"Duration: {db.fmt_secs(secs, lang)}. Now send max uses/users (a number):"))
            return True
        if st["step"] == "uses":
            uses = max(1, int(txt))
            code = db.make_codes(st["plan"], max(1, st["secs"] // 86400), 1, uses, secs=st["secs"])[0]
            dur = db.fmt_secs(st["secs"], lang)
            if st["link"]:
                await msg.reply_text(f"🔗 {st['plan'].title()} / {dur} / {uses}\nhttps://t.me/{ctx.bot.username}?start=g_{code}\n\nCode: {code}")
            else:
                await msg.reply_text(f"🎟 {st['plan'].title()} / {dur} / {uses}\n{code}")
            ctx.user_data.pop("adm", None)
        elif st["step"] == "cust_label":
            ctx.user_data["adm"] = {"step": "cust_value", "label": txt[:40]}
            await msg.reply_text(L(lang, "أرسل محتوى الزر: نص يظهر عند الضغط، أو رابط يبدأ بـ http.", "Send the button content: text to show on tap, or a URL starting with http."))
        elif st["step"] == "cust_value":
            kind = "url" if txt.lower().startswith("http") else "text"
            db.add_button(st["label"], kind, txt)
            ctx.user_data.pop("adm", None)
            await msg.reply_text(L(lang, f"✅ أضيف زر «{st['label']}» ويظهر في القائمة الرئيسية.", f"✅ Button «{st['label']}» added to the main menu."))
        elif st["step"] == "bcast":
            ctx.user_data.pop("adm", None); n = 0
            for uid in db.all_user_ids():
                try: await ctx.bot.send_message(uid, txt); n += 1
                except Exception: pass
            await msg.reply_text(f"sent to {n}")
    except Exception:
        await msg.reply_text(L(lang, "❌ مدخل غير صحيح. مثال للمدة: 20 يوم أو 10 دقائق. أعد المحاولة من لوحة التحكم.", "❌ Bad input. Duration example: 20 days or 10 minutes. Start again from the panel."))
        ctx.user_data.pop("adm", None)
    return True
