"""Owner + co-admin panel, Arabic-first (follows the admin's chosen language). All navigation edits the current message in place."""
import os, re
from telegram import InlineKeyboardButton as _IB, InlineKeyboardMarkup as M
import re as _re
_EMOJI = _re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2190-\u21FF\u2300-\u23FF\uFE0F\u200D]")
def B(text, *a, **kw): return _IB(_EMOJI.sub("", str(text)).strip(), *a, **kw)
import config as C, db, group_tools
import io, plugins_engine as plugins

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

def home_text(lang):
    """Panel home with a live quick-stats strip (counts only, no content)."""
    try:
        s = db.stats()
        strip = L(lang, f"\n👥 {s['users']} مستخدم · 💎 {s['paid']} مشترك · 🎟 {s['codes']} كود · 📨 {s['today_uses']} استخدام اليوم",
                        f"\n👥 {s['users']} users · 💎 {s['paid']} paid · 🎟 {s['codes']} codes · 📨 {s['today_uses']} uses today")
    except Exception:
        strip = ""
    return "🛠 " + L(lang, "لوحة التحكم", "Admin panel") + strip

def kb_main(lang, owner):
    rows = [[B(L(lang, "🎟 إنشاء كود", "🎟 Create code"), callback_data="a:newcode"),
             B(L(lang, "🔗 رابط دعوة", "🔗 Invite link"), callback_data="a:newlink")],
            [B(L(lang, "📋 الأكواد", "📋 Codes"), callback_data="a:codes"),
             B(L(lang, "👥 المستخدمون", "👥 Users"), callback_data="a:users")],
            [B(L(lang, "🔎 بحث عن مستخدم", "🔎 Find user"), callback_data="a:find")],
            [B(L(lang, "➕ أزرار مخصصة", "➕ Custom buttons"), callback_data="a:cust"),
             B(L(lang, "📣 بث للجميع", "📣 Broadcast"), callback_data="a:bcast")],
            [B(L(lang, "👥 المجموعات", "👥 Groups"), callback_data="a:groups")],
            [B(L(lang, "📊 إحصائيات", "📊 Stats"), callback_data="a:stats"),
             B(L(lang, "⚙️ النظام", "⚙️ System"), callback_data="a:sys")]]
    rows.append([B(L(lang, "⬅️ القائمة", "⬅️ Menu"), callback_data="m:home")])
    return M(rows)

def kb_sys(lang, owner):
    """System toggles grouped in one screen, each labeled with its live state."""
    def on(k): return db.get_setting(k, "0") == "1"
    rows = [[B(L(lang, "🛠 صيانة: ", "🛠 Maintenance: ") + (L(lang, "مفعّلة", "ON") if on("maint") else L(lang, "ملغاة", "OFF")), callback_data="a:maint")]]
    if owner:
        rows += [[B(L(lang, "⏸ إيقاف مؤقت: ", "⏸ Pause: ") + ("ON" if on("pause") else "OFF"), callback_data="a:pause")],
                 [B(L(lang, "🔒 قفل البوت: ", "🔒 Lock: ") + ("ON" if on("lock") else "OFF"), callback_data="a:lock")],
                 [B(L(lang, "⛔ إيقاف البوت: ", "⛔ Stop: ") + ("ON" if on("stop") else "OFF"), callback_data="a:stop")],
                 [B(L(lang, "🔄 إعادة تشغيل", "🔄 Restart"), callback_data="a:restart"),
                  B(L(lang, "🧹 مسح سجل الرسائل", "🧹 Wipe msg log"), callback_data="a:wipeall")]]
    rows.append([B(L(lang, "⬅️ لوحة التحكم", "⬅️ Admin"), callback_data="a:home")])
    return M(rows)

def back_admin(lang): return M([[B(L(lang, "⬅️ لوحة التحكم", "⬅️ Admin"), callback_data="a:home")]])

def pick_plan(lang, next_step):
    return M([[B("⭐ Plus", callback_data=f"a:{next_step}:plus"), B("👑 Pro", callback_data=f"a:{next_step}:pro")],
              [B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data="a:home")]])

async def open_panel(msg, edit_msg=False):
    lang = "ar"
    if edit_msg:
        try: return await msg.edit_text(home_text(lang), reply_markup=kb_main(lang, True))
        except Exception: pass
    await msg.reply_text(home_text(lang), reply_markup=kb_main(lang, True))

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
             B("✅ " + L(lang, "فك الحظر", "Unban") if u["banned"] else "🚫 " + L(lang, "حظر", "Ban"), callback_data=f"a:bn:{i}:{0 if u['banned'] else 1}")]]
    # message-content view and remote deletion are fenced off (privacy): no user-text
    # viewing and no deleting messages in other people's chats until properly scoped.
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

def _user_view(uid, lang, viewer_owner):
    u = db.find_user(str(uid))
    if not u: return None
    p, _ = db.effective_plan(u)
    txt = f"@{u['username']} ({u['id']})\n" + L(lang, "الخطة", "plan") + f": {p}  " + L(lang, "محظور", "banned") + f": {u['banned']}\n\n🔐 " + L(lang, "صلاحيات الميزات:", "Feature permissions:")
    return txt, user_kb(u, lang, viewer_owner)

async def show_user(q, uid, lang, viewer_owner):
    v = _user_view(uid, lang, viewer_owner)
    if not v: return await edit(q, L(lang, "غير موجود", "not found"), back_admin(lang))
    await edit(q, v[0], v[1])

async def make_and_send(q, ctx, plan, secs, uses, link, lang):
    code = db.make_codes(plan, max(1, secs // 86400), 1, uses, secs=secs)[0]
    dur = db.fmt_secs(secs, lang)
    if link:
        url = f"https://t.me/{ctx.bot.username}?start=g_{code}"
        await edit(q, f"🔗 {plan.title()} / {dur} / {uses} " + L(lang, "استخدام", "uses") + f"\n{url}\n\nCode: {code}", back_admin(lang))
    else:
        await edit(q, f"🎟 {plan.title()} / {dur} / {uses} " + L(lang, "استخدام", "uses") + f"\n{code}", back_admin(lang))

# --- v1.9 cascading duration picker (link/code flow) ---
# Flow: unit -> amount -> (hours) -> (minutes) -> uses -> done. All state rides in the
# callback data (a:xx:L:P:y:mo:d:h:m) because admin scratch state is popped on each press.
MO, D, H = 2592000, 86400, 3600

def _secs(y, mo, d, h, m): return y*31536000 + mo*MO + d*D + h*H + m*60

def casc_text(lang, y=0, mo=0, d=0, h=0):
    parts = []
    if y: parts.append(f"{y} " + L(lang, "سنة", "y"))
    if mo: parts.append(f"{mo} " + L(lang, "شهر", "mo"))
    if d: parts.append(f"{d} " + L(lang, "يوم", "d"))
    if h: parts.append(f"{h} " + L(lang, "ساعة", "h"))
    cur = " ".join(parts)
    return (L(lang, "⏱ المدة: ", "⏱ Duration: ") + cur + "\n") if cur else ""

def kb_unit(lang, lk, plan):
    """Step 1: pick the unit."""
    rows = [[B(L(lang, "دقائق", "Minutes"), callback_data=f"a:du:{lk}:{plan}:min"),
             B(L(lang, "ساعات", "Hours"), callback_data=f"a:du:{lk}:{plan}:hr")],
            [B(L(lang, "أيام", "Days"), callback_data=f"a:du:{lk}:{plan}:day"),
             B(L(lang, "شهور", "Months"), callback_data=f"a:du:{lk}:{plan}:mon")],
            [B(L(lang, "سنوات", "Years"), callback_data=f"a:du:{lk}:{plan}:yr")],
            [B(L(lang, "✍️ مخصص (اكتبها)", "✍️ Custom (type it)"), callback_data=f"a:du:{lk}:{plan}:cust")],
            [B(L(lang, "⬅️ لوحة التحكم", "⬅️ Admin"), callback_data="a:home")]]
    return M(rows)

def _grid(btns, per, back):
    rows = [btns[i:i+per] for i in range(0, len(btns), per)]
    rows.append(back)
    return M(rows)

def kb_amount(lang, lk, plan, unit):
    """Step 2: amount buttons for the chosen unit."""
    back = [B(L(lang, "⬅️ الوحدة", "⬅️ Unit"), callback_data=f"a:np2:{lk}:{plan}")]
    if unit == "min":
        ns = list(range(1, 11)) + [15, 20, 30, 45]
        return _grid([B(L(lang, f"{n} دقيقة", f"{n} min"), callback_data=f"a:df:{lk}:{plan}:0:0:0:0:{n}") for n in ns], 4, back)
    if unit == "hr":
        ns = list(range(1, 13)) + [18, 24]
        return _grid([B(L(lang, f"{n} ساعة", f"{n} h"), callback_data=f"a:dh:{lk}:{plan}:0:0:0:{n}") for n in ns], 4, back)
    if unit == "day":
        return _grid([B(L(lang, f"{n} يوم", f"{n} d"), callback_data=f"a:dy:{lk}:{plan}:0:0:{n}") for n in range(1, 8)], 4, back)
    if unit == "mon":
        return _grid([B(L(lang, f"{n} شهر", f"{n} mo"), callback_data=f"a:dd:{lk}:{plan}:0:{n}") for n in range(1, 13)], 4, back)
    if unit == "yr":
        return _grid([B(L(lang, f"{n} سنة", f"{n} y"), callback_data=f"a:dmo:{lk}:{plan}:{n}") for n in (1, 2, 3, 5)], 4, back)

def kb_months(lang, lk, plan, y):
    back = [B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data=f"a:du:{lk}:{plan}:yr")]
    return _grid([B(L(lang, f"{n} شهر", f"{n} mo"), callback_data=f"a:dd:{lk}:{plan}:{y}:{n}") for n in range(0, 12)], 4, back)

def kb_days(lang, lk, plan, y, mo):
    back = [B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data=(f"a:dmo:{lk}:{plan}:{y}" if y else f"a:du:{lk}:{plan}:mon"))]
    ns = list(range(0, 8)) + [10, 14, 21, 28, 30]
    return _grid([B(L(lang, f"{n} يوم", f"{n} d"), callback_data=f"a:dy:{lk}:{plan}:{y}:{mo}:{n}") for n in ns], 4, back)

def kb_hours(lang, lk, plan, y, mo, d):
    back = [B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data=(f"a:dd:{lk}:{plan}:{y}:{mo}" if (y or mo) else f"a:du:{lk}:{plan}:day"))]
    return _grid([B(L(lang, f"{n} ساعة", f"{n} h"), callback_data=f"a:dh:{lk}:{plan}:{y}:{mo}:{d}:{n}") for n in range(0, 24)], 6, back)

def kb_minutes(lang, lk, plan, y, mo, d, h):
    back = [B(L(lang, "⬅️ رجوع", "⬅️ Back"), callback_data=f"a:dy:{lk}:{plan}:{y}:{mo}:{d}" if (y or mo or d) else f"a:du:{lk}:{plan}:hr")]
    return _grid([B(L(lang, f"{n} دقيقة", f"{n} min"), callback_data=f"a:df:{lk}:{plan}:{y}:{mo}:{d}:{h}:{n}") for n in (0, 5, 10, 15, 20, 30, 45)], 4, back)

def kb_uses(lang, lk, plan, secs):
    """Step 3: how many users per code/link, 1-100 plus custom."""
    rows = [[B(str(n), callback_data=f"a:uf:{lk}:{plan}:{secs}:{n}") for n in (1, 2, 3, 5)],
            [B(str(n), callback_data=f"a:uf:{lk}:{plan}:{secs}:{n}") for n in (10, 15, 20, 25)],
            [B(str(n), callback_data=f"a:uf:{lk}:{plan}:{secs}:{n}") for n in (50, 75, 100)],
            [B(L(lang, "✍️ مخصص", "✍️ Custom"), callback_data=f"a:uc:{lk}:{plan}:{secs}")],
            [B(L(lang, "⬅️ لوحة التحكم", "⬅️ Admin"), callback_data="a:home")]]
    return M(rows)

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
    if not is_adm(eu) or update.effective_chat.type != "private": return
    owner = is_owner(eu)
    lang = lang_of(eu)
    parts = q.data.split(":")[1:]; act = parts[0]
    ctx.user_data.pop("adm", None)
    if act == "home": return await edit(q, home_text(lang), kb_main(lang, owner))
    if act == "sys":
        return await edit(q, L(lang, "⚙️ إعدادات النظام:", "⚙️ System settings:"), kb_sys(lang, owner))
    if act in ("newcode", "newlink"):
        return await edit(q, L(lang, "اختر الخطة:", "Pick the plan:"), pick_plan(lang, act + "_p"))
    if act in ("newcode_p", "newlink_p"):
        lk = "1" if act.startswith("newlink") else "0"
        return await edit(q, L(lang, "اختر وحدة المدة:", "Pick the duration unit:"), kb_unit(lang, lk, parts[1]))
    if act == "np2":   # back from amount grid to unit screen
        return await edit(q, L(lang, "اختر وحدة المدة:", "Pick the duration unit:"), kb_unit(lang, parts[1], parts[2]))
    if act == "du":
        lk, plan, unit = parts[1], parts[2], parts[3]
        if unit == "cust":
            ctx.user_data["adm"] = {"step": "dur", "link": lk == "1", "plan": plan}
            return await edit(q, L(lang, "أرسل المدة بالعدد والوحدة، مثال: 10 دقائق، 5 ساعات، 20 يوم، 1 شهر، 1 سنة", "Send the duration as number + unit, e.g. 10 minutes, 5 hours, 20 days, 1 month, 1 year"), back_admin(lang))
        lbl = {"min": L(lang, "كم دقيقة؟", "How many minutes?"), "hr": L(lang, "كم ساعة؟", "How many hours?"), "day": L(lang, "كم يوم؟", "How many days?"), "mon": L(lang, "كم شهر؟", "How many months?"), "yr": L(lang, "كم سنة؟", "How many years?")}[unit]
        return await edit(q, lbl, kb_amount(lang, lk, plan, unit))
    if act == "dmo":   # years chosen -> months
        lk, plan, y = parts[1], parts[2], int(parts[3])
        return await edit(q, casc_text(lang, y=y) + L(lang, "اختر الشهور:", "Pick months:"), kb_months(lang, lk, plan, y))
    if act == "dd":    # months chosen -> days
        lk, plan, y, mo = parts[1], parts[2], int(parts[3]), int(parts[4])
        return await edit(q, casc_text(lang, y=y, mo=mo) + L(lang, "اختر الأيام:", "Pick days:"), kb_days(lang, lk, plan, y, mo))
    if act == "dy":    # days chosen -> hours (his rule: a day or more => ask for the hour)
        lk, plan, y, mo, d = parts[1], parts[2], int(parts[3]), int(parts[4]), int(parts[5])
        return await edit(q, casc_text(lang, y=y, mo=mo, d=d) + L(lang, "اختر الساعة:", "Pick the hour:"), kb_hours(lang, lk, plan, y, mo, d))
    if act == "dh":    # hours chosen -> minutes
        lk, plan, y, mo, d, h = parts[1], parts[2], int(parts[3]), int(parts[4]), int(parts[5]), int(parts[6])
        return await edit(q, casc_text(lang, y=y, mo=mo, d=d, h=h) + L(lang, "اختر الدقائق:", "Pick minutes:"), kb_minutes(lang, lk, plan, y, mo, d, h))
    if act == "df":    # final duration -> uses picker
        lk, plan = parts[1], parts[2]
        y, mo, d, h, m = (int(x) for x in parts[3:8])
        secs = _secs(y, mo, d, h, m)
        if not (60 <= secs <= 10 * 31536000):
            return await edit(q, L(lang, "❌ المدة خارج النطاق (دقيقة إلى ١٠ سنوات).", "❌ Duration out of range (1 min to 10 years)."), back_admin(lang))
        return await edit(q, L(lang, f"⏱ المدة: {db.fmt_secs(secs, lang)}\nاختر عدد المستخدمين/الاستخدامات:", f"⏱ Duration: {db.fmt_secs(secs, lang)}\nPick max users/uses:"), kb_uses(lang, lk, plan, secs))
    if act == "uf":    # final uses -> create
        lk, plan, secs, uses = parts[1], parts[2], int(parts[3]), max(1, min(100000, int(parts[4])))
        return await make_and_send(q, ctx, plan, secs, uses, lk == "1", lang)
    if act == "uc":    # custom uses via text
        ctx.user_data["adm"] = {"step": "uses", "link": parts[1] == "1", "plan": parts[2], "secs": int(parts[3])}
        return await edit(q, L(lang, "أرسل عدد المستخدمين (رقم):", "Send the number of users (a number):"), back_admin(lang))
    if act == "cdel":
        db.delete_code(parts[1])
        return await edit(q, L(lang, "🗑 حذفنا الكود.", "🗑 Code deleted."), back_admin(lang))
    if act == "find":
        ctx.user_data["adm"] = {"step": "find"}
        return await edit(q, L(lang, "أرسل ID المستخدم أو @username:", "Send the user ID or @username:"), back_admin(lang))
    if act == "bcastgo":
        txt = ctx.user_data.pop("bcast_pending", None)
        if not txt: return await edit(q, L(lang, "انتهت الصلاحية، أعد الإرسال.", "Expired, send again."), back_admin(lang))
        n = 0
        for uid in db.all_user_ids():
            try: await ctx.bot.send_message(uid, txt); n += 1
            except Exception: pass
        return await edit(q, L(lang, f"📣 أُرسل البث إلى {n}.", f"📣 Broadcast sent to {n}."), back_admin(lang))
    if act == "bcastno":
        ctx.user_data.pop("bcast_pending", None)
        return await edit(q, L(lang, "أُلغي البث.", "Broadcast canceled."), back_admin(lang))
    if act == "codes":
        rows = db.list_codes()
        if not rows: return await edit(q, L(lang, "لا توجد أكواد.", "No codes."), back_admin(lang))
        lines, kb = [], []
        for r in rows:
            secs = r["secs"] if "secs" in r.keys() and r["secs"] else r["days"] * 86400
            lines.append(f"`{r['code']}` · {r['plan']} · {db.fmt_secs(secs, lang)} · {r['used']}/{r['max_uses']}\nhttps://t.me/{ctx.bot.username}?start=g_{r['code']}")
            kb.append([B(L(lang, "🗑 حذف ", "🗑 Delete ") + r["code"], callback_data=f"a:cdel:{r['code']}")])
        kb.append([B(L(lang, "⬅️ لوحة التحكم", "⬅️ Admin"), callback_data="a:home")])
        return await edit(q, "\n\n".join(lines), M(kb), parse_mode="Markdown")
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
        # fenced: metadata markers only, never message content (privacy scoping)
        uid = int(parts[1]); rows = db.user_msgs(uid)
        lines = ["• " + (L(lang, "🎤 صوتية", "🎤 voice") if r["kind"] == "voice" else L(lang, "✉️ نصية", "✉️ text")) for r in rows]
        return await edit(q, L(lang, f"📨 أنواع آخر رسائل {uid} (بدون محتوى):", f"📨 Last message types of {uid} (no content):") + "\n" + ("\n".join(lines) or L(lang, "لا شيء", "nothing")),
                          M([[B(L(lang, "⬅️ المستخدم", "⬅️ User"), callback_data=f"a:u:{uid}")]]))
    if act == "dm":
        # fenced: deleting messages in a user's own chat is disabled pending proper scoping
        return await edit(q, L(lang, "🔒 حذف رسائل المستخدمين موقوف (خصوصية).", "🔒 Deleting user messages is disabled (privacy)."),
                          M([[B(L(lang, "⬅️ المستخدم", "⬅️ User"), callback_data=f"a:u:{int(parts[1])}")]]))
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
    if act == "groups":
        rows = [r for r in db.list_chats(active_only=True) if r.get("gtype") in ("group", "supergroup")]
        if not rows: return await edit(q, L(lang, "البوت ليس في أي مجموعة بعد. أضفه لمجموعة وارفعه أدمن، وسيظهر هنا.", "The bot is in no group yet. Add it to a group, make it admin, and it shows here."), back_admin(lang))
        kb = [[B(r["title"] or str(r["chat_id"]), callback_data=f"a:gc:{r['chat_id']}")] for r in rows[:25]]
        kb.append([B(L(lang, "⬅️ لوحة التحكم", "⬅️ Admin"), callback_data="a:home")])
        return await edit(q, L(lang, "👥 اختر المجموعة:", "👥 Pick a group:"), M(kb))
    if act == "gc":
        cid = int(parts[1])
        row = next((r for r in db.list_chats() if r["chat_id"] == cid), None)
        title = (row or {}).get("title") or str(cid)
        info = ""
        try:
            cnt = await ctx.bot.get_chat_member_count(cid)
            me = await ctx.bot.get_me(); bm = await ctx.bot.get_chat_member(cid, me.id)
            rights = []
            if getattr(bm, "status", "") == "administrator":
                if getattr(bm, "can_delete_messages", False): rights.append(L(lang, "حذف", "delete"))
                if getattr(bm, "can_pin_messages", False): rights.append(L(lang, "تثبيت", "pin"))
                if getattr(bm, "can_restrict_members", False): rights.append(L(lang, "حظر", "ban"))
                if getattr(bm, "can_change_info", False): rights.append(L(lang, "تغيير الاسم", "rename"))
                if getattr(bm, "can_invite_users", False): rights.append(L(lang, "دعوة", "invite"))
                info = L(lang, f"\nالأعضاء: {cnt} · البوت أدمن بصلاحيات: ", f"\nMembers: {cnt} · bot admin with: ") + ("، ".join(rights) or L(lang, "بدون صلاحيات", "no rights"))
            else:
                info = L(lang, f"\nالأعضاء: {cnt} · البوت ليس أدمن — الصلاحيات محدودة", f"\nMembers: {cnt} · bot is not admin - limited actions")
        except Exception: pass
        muted_n = len(db.list_muted(cid))
        kb = [[B(L(lang, "✉️ إرسال نص", "✉️ Send text"), callback_data=f"a:gsay:{cid}")],
              [B(L(lang, "🎤 رسالة صوتية بصوتك", "🎤 Voice note in your voice"), callback_data=f"a:gv:{cid}")],
              [B(L(lang, "🎙 رسالة صوتية بصوت AI", "🎙 Voice note in an AI voice"), callback_data=f"a:gai:{cid}")],
              [B(L(lang, "📨 الرسائل (حذف/تثبيت/كتم/حظر)", "📨 Messages (delete/pin/mute/ban)"), callback_data=f"a:gm:{cid}:0")],
              [B(L(lang, "🔇 المكتومون", "🔇 Muted") + (f" ({muted_n})" if muted_n else ""), callback_data=f"gml:{cid}".replace("gml", "a:gml"))],
              [B(L(lang, "✏️ تغيير اسم المجموعة", "✏️ Rename group"), callback_data=f"a:grn:{cid}")],
              [B(L(lang, "🔗 رابط دعوة", "🔗 Invite link"), callback_data=f"a:ginv:{cid}")],
              [B(L(lang, "⬅️ المجموعات", "⬅️ Groups"), callback_data="a:groups")]]
        return await edit(q, f"👥 {title}" + info, M(kb))
    if act == "gm":
        cid, page = int(parts[1]), int(parts[2]) if len(parts) > 2 else 0
        rows = db.chat_msgs(cid, 60)
        per = 6; chunk = rows[page*per:(page+1)*per]
        if not chunk: return await edit(q, L(lang, "لا توجد رسائل مسجلة بعد. تُسجل رسائل المجموعة تلقائيا ما دام البوت فيها.", "No logged messages yet. Group messages log automatically while the bot is in it."),
                                        M([[B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{cid}")]]))
        lines, kb = [], []
        for r in chunk:
            lines.append(f"• {r['fname'] or r['uid']}: {r['body'][:120]}")
            kb.append([B("🗑 حذف", callback_data=f"a:gd:{cid}:{r['mid']}"),
                       B("📌 تثبيت", callback_data=f"a:gp:{cid}:{r['mid']}"),
                       B("🔇 كتم", callback_data=f"a:gmu:{cid}:{r['uid']}"),
                       B("🚫 حظر", callback_data=f"a:gba:{cid}:{r['uid']}")])
        nav = []
        if page > 0: nav.append(B(L(lang, "الأحدث", "Newer"), callback_data=f"a:gm:{cid}:{page-1}"))
        if len(rows) > (page+1)*per: nav.append(B(L(lang, "الأقدم", "Older"), callback_data=f"a:gm:{cid}:{page+1}"))
        if nav: kb.append(nav)
        kb.append([B(L(lang, "🔄 تحديث", "🔄 Refresh"), callback_data=f"a:gm:{cid}:{page}"),
                   B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{cid}")])
        return await edit(q, L(lang, "📨 آخر رسائل المجموعة:", "📨 Latest group messages:") + "\n" + "\n".join(lines), M(kb))
    if act == "gd":
        cid, mid = int(parts[1]), int(parts[2])
        try: await ctx.bot.delete_message(cid, mid); msg = L(lang, "🗑 حذفنا الرسالة.", "🗑 Message deleted.")
        except Exception as e: msg = L(lang, "تعذر الحذف: ", "Could not delete: ") + e.__class__.__name__
        return await edit(q, msg, M([[B(L(lang, "⬅️ الرسائل", "⬅️ Messages"), callback_data=f"a:gm:{cid}:0")]]))
    if act == "gp":
        cid, mid = int(parts[1]), int(parts[2])
        try: await ctx.bot.pin_chat_message(cid, mid, disable_notification=True); msg = L(lang, "📌 ثبتنا الرسالة.", "📌 Message pinned.")
        except Exception as e: msg = L(lang, "تعذر التثبيت: ", "Could not pin: ") + e.__class__.__name__
        return await edit(q, msg, M([[B(L(lang, "⬅️ الرسائل", "⬅️ Messages"), callback_data=f"a:gm:{cid}:0")]]))
    if act in ("gmu", "gba"):
        cid, uid = int(parts[1]), int(parts[2])
        ctx.user_data["adm"] = {"step": "gmoderate", "cid": cid, "uid": uid, "action": "mute" if act == "gmu" else "ban"}
        return await edit(q, L(lang, f"العضو رقم {uid}. أرسل سبب الإجراء لنشره في المجموعة، أو أرسل (بدون سبب).", f"Member ID {uid}. Send the reason to post publicly, or send (no reason)."),
                          M([[B(L(lang, "إلغاء", "Cancel"), callback_data=f"a:gm:{cid}:0")]]))
    if act == "gml":
        cid = int(parts[1]); uids = db.list_muted(cid)
        kb = [[B(L(lang, "🔊 فك الكتم عن ", "🔊 Unmute ") + str(u), callback_data=f"a:gum:{cid}:{u}")] for u in uids]
        kb.append([B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{cid}")])
        return await edit(q, L(lang, "🔇 المكتومون في هذه المجموعة:", "🔇 Muted in this group:") if uids else L(lang, "لا يوجد مكتومون.", "No muted members."), M(kb))
    if act == "gum":
        cid, uid = int(parts[1]), int(parts[2]); db.mute(cid, uid, False)
        return await edit(q, L(lang, "🔊 فككنا الكتم.", "🔊 Unmuted."), M([[B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{cid}")]]))
    if act == "gsay":
        ctx.user_data["adm"] = {"step": "gsay", "cid": int(parts[1])}
        return await edit(q, L(lang, "أرسل النص ليُرسل للمجموعة من البوت:", "Send the text to post to the group as the bot:"), back_admin(lang))
    if act == "gv":
        ctx.user_data["adm"] = {"step": "gvoice", "cid": int(parts[1])}
        return await edit(q, L(lang, "سجّل الرسالة الصوتية الآن وأرسلها هنا، وتصل المجموعة بصوتك.", "Record the voice note now and send it here; it reaches the group in your voice."), back_admin(lang))
    if act == "gai":
        vs = await plugins.el_voices()
        if not vs: return await edit(q, L(lang, "أصوات AI غير متاحة الآن (مفتاح ElevenLabs).", "AI voices unavailable (ElevenLabs key)."),
                                     M([[B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{int(parts[1])}")]]))
        cid = int(parts[1]); kb = [[B(n, callback_data=f"a:gaiv:{cid}:{v}")] for v, n, _cat in vs[:20]]
        kb.append([B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{cid}")])
        return await edit(q, L(lang, "اختر صوت AI. سجّل صوتك بعدها ويتحول تلقائيا للصوت المختار ويُرسل للمجموعة.", "Pick the AI voice. Then record your voice; it converts and goes to the group."), M(kb))
    if act == "gaiv":
        ctx.user_data["adm"] = {"step": "gaivoice", "cid": int(parts[1]), "vid": parts[2]}
        return await edit(q, L(lang, "سجّل صوتك الآن وأرسله هنا. يتحول لصوت AI ويُرسل للمجموعة.", "Record your voice now and send it here. It converts to the AI voice and goes to the group."), back_admin(lang))
    if act == "grn":
        ctx.user_data["adm"] = {"step": "grename", "cid": int(parts[1])}
        return await edit(q, L(lang, "أرسل الاسم الجديد للمجموعة:", "Send the new group name:"), back_admin(lang))
    if act == "ginv":
        cid = int(parts[1])
        try: link = await ctx.bot.export_chat_invite_link(cid)
        except Exception as e: return await edit(q, L(lang, "تعذر إنشاء الرابط: ", "Could not create link: ") + e.__class__.__name__,
                                                 M([[B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{cid}")]]))
        return await edit(q, f"🔗 {link}", M([[B(L(lang, "⬅️ المجموعة", "⬅️ Group"), callback_data=f"a:gc:{cid}")]]))
    if act == "stats":
        return await edit(q, "\n".join(f"{k}: {v}" for k, v in db.stats().items()), back_admin(lang))
    if act == "maint":
        on = db.get_setting("maint", "0") != "1"; db.set_setting("maint", "1" if on else "0")
        return await edit(q, L(lang, "⚙️ إعدادات النظام:", "⚙️ System settings:"), kb_sys(lang, owner))
    if act == "pause":
        if not owner: return
        on = db.get_setting("pause", "0") != "1"; db.set_setting("pause", "1" if on else "0")
        return await edit(q, L(lang, "⚙️ إعدادات النظام:", "⚙️ System settings:"), kb_sys(lang, owner))
    if act == "lock":
        if not owner: return
        on = db.get_setting("lock", "0") != "1"; db.set_setting("lock", "1" if on else "0")
        return await edit(q, L(lang, "⚙️ إعدادات النظام:", "⚙️ System settings:"), kb_sys(lang, owner))
    if act == "stop":
        if not owner: return
        on = db.get_setting("stop", "0") != "1"; db.set_setting("stop", "1" if on else "0")
        return await edit(q, L(lang, "⚙️ إعدادات النظام:", "⚙️ System settings:"), kb_sys(lang, owner))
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
    if not st or not is_adm(update.effective_user) or update.effective_chat.type != "private": return False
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
            ctx.user_data.pop("adm", None)
            ctx.user_data["bcast_pending"] = txt
            await msg.reply_text(L(lang, f"📣 معاينة البث:\n\n{txt}\n\nيُرسل لكل المستخدمين. متأكد؟", f"📣 Broadcast preview:\n\n{txt}\n\nGoes to every user. Sure?"),
                                 reply_markup=M([[B(L(lang, "✅ إرسال", "✅ Send"), callback_data="a:bcastgo"), B(L(lang, "❌ إلغاء", "❌ Cancel"), callback_data="a:bcastno")]]))
        elif st["step"] == "gmoderate":
            reason = "" if txt.lower() in ("بدون سبب", "no reason") else txt
            if len(reason) > 300:
                await msg.reply_text(L(lang, "الحد الأقصى للسبب ٣٠٠ حرف.", "The reason must be at most 300 characters."))
                return True
            ctx.user_data.pop("adm", None)
            try:
                result = await group_tools.moderate(ctx.bot, st["cid"], st["uid"], st["action"], reason, update.effective_user.id)
                await msg.reply_text(L(lang, "تم الإجراء، لكن لم يُنشر الإشعار العام." if result == "failed" else "تم الإجراء.", "Action completed, but the public notice failed." if result == "failed" else "Action completed."))
            except group_tools.GroupError as e:
                await msg.reply_text(str(e))
            except Exception:
                await msg.reply_text(L(lang, "تعذر تأكيد الإجراء من تيليجرام.", "Telegram did not confirm the action."))
        elif st["step"] == "gsay":
            ctx.user_data.pop("adm", None)
            try:
                await ctx.bot.send_message(st["cid"], txt)
                await msg.reply_text(L(lang, "✅ أُرسلت للمجموعة.", "✅ Sent to the group."))
            except Exception as e:
                await msg.reply_text(L(lang, "تعذر الإرسال: ", "Could not send: ") + e.__class__.__name__)
        elif st["step"] == "grename":
            ctx.user_data.pop("adm", None)
            try:
                await ctx.bot.set_chat_title(st["cid"], txt[:255])
                db.upsert_chat(st["cid"], txt[:255], "group")
                await msg.reply_text(L(lang, "✅ تغيّر اسم المجموعة.", "✅ Group renamed."))
            except Exception as e:
                await msg.reply_text(L(lang, "تعذر التغيير: ", "Could not rename: ") + e.__class__.__name__)
        elif st["step"] == "find":
            ctx.user_data.pop("adm", None)
            v = _user_view(txt, lang, is_owner(update.effective_user))
            if not v: await msg.reply_text(L(lang, "غير موجود. جرّب ID أو @username صحيح.", "Not found. Try a valid ID or @username."))
            else: await msg.reply_text(v[0], reply_markup=v[1])
    except Exception:
        await msg.reply_text(L(lang, "❌ مدخل غير صحيح. مثال للمدة: 20 يوم أو 10 دقائق. أعد المحاولة من لوحة التحكم.", "❌ Bad input. Duration example: 20 days or 10 minutes. Start again from the panel."))
        ctx.user_data.pop("adm", None)
    return True


async def on_voice(update, ctx):
    """Admin voice steps for group publishing (owner request Dec 10 2026). Returns True when consumed."""
    st = ctx.user_data.get("adm")
    if not st or st.get("step") not in ("gvoice", "gaivoice"): return False
    if not is_adm(update.effective_user): return False
    if update.effective_chat.type != "private": return False
    msg = update.message; lang = lang_of(update.effective_user); cid = st["cid"]
    if not msg.voice:
        await msg.reply_text(L(lang, "أرسل رسالة صوتية (مايك) وليس ملفا.", "Send a voice note (mic), not a file."))
        return True
    if st["step"] == "gvoice":
        ctx.user_data.pop("adm", None)
        try:
            await ctx.bot.send_voice(cid, msg.voice.file_id)
            await msg.reply_text(L(lang, "✅ وصلت المجموعة بصوتك.", "✅ Delivered to the group in your voice."))
        except Exception as e:
            await msg.reply_text(L(lang, "تعذر الإرسال: ", "Could not send: ") + e.__class__.__name__)
        return True
    # gaivoice: speech-to-speech conversion then publish
    vid = st["vid"]
    secs = int(getattr(msg.voice, "duration", 0) or 0)
    if db.sts_used_month() + max(secs, 1) > C.ELEVENLABS_STS_MONTHLY_SECONDS:
        await msg.reply_text(L(lang, "انتهى رصيد تحويل الصوت لهذا الشهر (الخطة المجانية).", "This month's free voice-conversion budget is used up."))
        ctx.user_data.pop("adm", None)
        return True
    try:
        f = await msg.voice.get_file()
        raw = bytes(await f.download_as_bytearray())
    except Exception as e:
        await msg.reply_text(L(lang, "تعذر تحميل الصوت: ", "Could not download audio: ") + e.__class__.__name__)
        return True
    await msg.reply_text(L(lang, "⏳ جاري تحويل صوتك... ثوانٍ.", "⏳ Converting your voice... seconds."))
    ok, res = await plugins.el_sts(vid, raw, "voice.ogg")
    if not ok:
        await msg.reply_text(L(lang, "فشل التحويل: ", "Conversion failed: ") + str(res)[:150])
        return True
    ok2, ogg = await plugins.to_ogg_opus(res, ".mp3")
    if not ok2:
        await msg.reply_text(L(lang, "فشل تجهيز الصوت: ", "Audio prep failed: ") + str(ogg)[:150])
        return True
    ctx.user_data.pop("adm", None)
    db.sts_bump(secs if secs > 0 else 5)
    try:
        bf = io.BytesIO(ogg); bf.name = "voice.ogg"
        await ctx.bot.send_voice(cid, bf)
        await msg.reply_text(L(lang, "✅ وصلت المجموعة بصوت AI.", "✅ Delivered to the group in the AI voice."))
    except Exception as e:
        await msg.reply_text(L(lang, "تعذر الإرسال: ", "Could not send: ") + e.__class__.__name__)
    return True
