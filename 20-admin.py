"""Owner-only admin panel. Menu button appears only for the owner; callbacks and text steps are re-checked on every call."""
import datetime
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M
import config as C, db

def is_owner(user):
    if not user: return False
    if C.OWNER_ID and user.id == C.OWNER_ID: return True
    return bool(C.OWNER_USERNAME and user.username and user.username.lower() == C.OWNER_USERNAME.lower().lstrip("@"))

def kb_main():
    return M([[B("🎟 إنشاء أكواد / Create codes", callback_data="a:newcode")],
              [B("🔗 رابط دعوة / Invite link", callback_data="a:newlink")],
              [B("📋 الأكواد / Codes", callback_data="a:codes"), B("👥 المستخدمون / Users", callback_data="a:users")],
              [B("🎁 منح خطة / Grant plan", callback_data="a:grant"), B("🚫 حظر / Ban", callback_data="a:ban")],
              [B("📣 بث / Broadcast", callback_data="a:bcast"), B("📊 إحصائيات / Stats", callback_data="a:stats")],
              [B("🛠 وضع الصيانة / Maintenance", callback_data="a:maint")],
              [B("⬅️ القائمة / Menu", callback_data="m:home")]])

def pick_plan(next_step):
    return M([[B("⭐ Plus", callback_data=f"a:{next_step}:plus"), B("👑 Pro", callback_data=f"a:{next_step}:pro")]])
def pick_days(step, plan):
    return M([[B(f"{d}d", callback_data=f"a:{step}:{plan}:{d}") for d in (1, 7, 30, 90, 365)]])
def pick_uses(step, plan, days):
    return M([[B(str(n), callback_data=f"a:{step}:{plan}:{days}:{n}") for n in (1, 5, 10, 50, 100)],
              [B("✏️ رقم آخر / Custom", callback_data=f"a:{step}c:{plan}:{days}")]])

async def open_panel(msg):
    await msg.reply_text("🛠 لوحة الأدمن / Admin panel", reply_markup=kb_main())

def code_line(r):
    return f"`{r['code']}` {r['plan']} {r['days']}d  {r['used']}/{r['max_uses']}"

async def make_and_send(msg, ctx, plan, days, uses, link):
    code = db.make_codes(plan, days, 1, uses)[0]
    if link:
        url = f"https://t.me/{ctx.bot.username}?start=g_{code}"
        await msg.reply_text(f"🔗 {plan.title()} / {days}d / {uses} uses\n{url}\n\nCode: {code}")
    else:
        await msg.reply_text(f"🎟 {plan.title()} / {days}d / {uses} uses\n{code}")

async def on_callback(update, ctx):
    q = update.callback_query
    if not is_owner(update.effective_user): return
    parts = q.data.split(":")[1:]; act = parts[0]; msg = q.message
    ctx.user_data.pop("adm", None)
    if act == "home": return await open_panel(msg)
    if act in ("newcode", "newlink"):
        return await msg.reply_text("Plan?", reply_markup=pick_plan(act + "_p"))
    if act in ("newcode_p", "newlink_p"):
        return await msg.reply_text("Duration?", reply_markup=pick_days(act[:-2] + "_d", parts[1]))
    if act in ("newcode_d", "newlink_d"):
        return await msg.reply_text("Max uses?", reply_markup=pick_uses(act[:-2] + "_u", parts[1], parts[2]))
    if act in ("newcode_u", "newlink_u"):
        return await make_and_send(msg, ctx, parts[1], int(parts[2]), int(parts[3]), act.startswith("newlink"))
    if act in ("newcode_uc", "newlink_uc"):
        ctx.user_data["adm"] = {"step": "uses", "link": act.startswith("newlink"), "plan": parts[1], "days": int(parts[2])}
        return await msg.reply_text("Send max uses (number):")
    if act == "codes":
        rows = db.list_codes()
        return await msg.reply_text("\n".join(code_line(r) for r in rows) or "No codes.", parse_mode="Markdown")
    if act in ("users", "grant", "ban"):
        rows = db.recent_users(20)
        btns = []
        for r in rows:
            p, _ = db.effective_plan(r)
            btns.append([B(f"{r['username'] or r['id']} · {p}{' 🚫' if r['banned'] else ''}", callback_data=f"a:u:{r['id']}")])
        btns.append([B("⬅️ Admin", callback_data="a:home")])
        return await msg.reply_text("👥 اختر مستخدم / Pick a user", reply_markup=M(btns))
    if act == "u":
        u = db.find_user(parts[1])
        if not u: return await msg.reply_text("not found")
        p, _ = db.effective_plan(u)
        i = u["id"]
        kb = M([[B("⭐ Plus 30d", callback_data=f"a:g:{i}:plus:30"), B("👑 Pro 30d", callback_data=f"a:g:{i}:pro:30")],
                [B("⭐ Plus 7d", callback_data=f"a:g:{i}:plus:7"), B("👑 Pro 7d", callback_data=f"a:g:{i}:pro:7")],
                [B("♻️ Revoke", callback_data=f"a:rv:{i}"), B("✅ Unban" if u["banned"] else "🚫 Ban", callback_data=f"a:bn:{i}:{0 if u['banned'] else 1}")],
                [B("⬅️ Users", callback_data="a:users")]])
        return await msg.reply_text(f"@{u['username']} ({i})\nplan: {p}  banned: {u['banned']}", reply_markup=kb)
    if act == "g":
        db.grant(int(parts[1]), parts[2], int(parts[3])); return await msg.reply_text("✅ done", reply_markup=M([[B("⬅️ Admin", callback_data="a:home")]]))
    if act == "rv":
        db.revoke(int(parts[1])); return await msg.reply_text("✅ revoked", reply_markup=M([[B("⬅️ Admin", callback_data="a:home")]]))
    if act == "bn":
        db.ban(int(parts[1]), int(parts[2])); return await msg.reply_text("✅ done", reply_markup=M([[B("⬅️ Admin", callback_data="a:home")]]))
    if act == "stats":
        return await msg.reply_text("\n".join(f"{k}: {v}" for k, v in db.stats().items()))
    if act == "maint":
        on = db.get_setting("maint", "0") != "1"; db.set_setting("maint", "1" if on else "0")
        return await msg.reply_text("Maintenance " + ("ON 🔴 (users blocked)" if on else "OFF 🟢"))
    if act == "bcast":
        ctx.user_data["adm"] = {"step": "bcast"}
        return await msg.reply_text("📣 أرسل نص البث / Send the broadcast text:", reply_markup=M([[B("⬅️ Admin", callback_data="a:home")]]))

async def on_text(update, ctx):
    """Returns True if consumed."""
    st = ctx.user_data.get("adm")
    if not st or not is_owner(update.effective_user): return False
    msg = update.message; txt = msg.text.strip(); ctx.user_data.pop("adm", None)
    try:
        if st["step"] == "uses":
            await make_and_send(msg, ctx, st["plan"], st["days"], max(1, int(txt)), st["link"])
        elif st["step"] == "grant":
            x, plan, days = txt.split(); u = db.find_user(x); assert u and plan in ("plus", "pro")
            db.grant(u["id"], plan, int(days)); await msg.reply_text("✅ done")
        elif st["step"] == "ban":
            un = txt.lower().startswith("un "); u = db.find_user(txt.split()[-1]); assert u
            db.ban(u["id"], 0 if un else 1); await msg.reply_text("✅ done")
        elif st["step"] == "bcast":
            n = 0
            for uid in db.all_user_ids():
                try: await ctx.bot.send_message(uid, txt); n += 1
                except Exception: pass
            await msg.reply_text(f"sent to {n}")
    except Exception:
        await msg.reply_text("❌ bad input / مدخل غير صحيح")
    return True
