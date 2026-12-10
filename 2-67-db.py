import sqlite3, time, secrets, datetime
from config import DB_PATH, TRIAL_DAYS
import os, threading
DATABASE_URL = os.environ.get("DATABASE_URL", "") or os.environ.get("PGHOST", "")   # Postgres (Supabase etc.) for durable storage; else local SQLite

# --- Persistent PG connection (v1.9 latency fix) ---
# Before v1.9 EVERY query opened a fresh Postgres+SSL connection to Supabase; a single
# user message needed 8+ round trips of connection setup and the bot felt slow. Now one
# connection is kept alive, pinged when idle, and rebuilt transparently when Supabase drops it.
_pg_lock = threading.Lock()
_pg_state = {"conn": None, "ts": 0.0}

def _pg_connect():
    import psycopg2, psycopg2.extras
    if os.environ.get("PGHOST"):   # PGHOST/PGUSER/PGPASSWORD/PGDATABASE/PGPORT env (keeps the password out of a URL)
        return psycopg2.connect(cursor_factory=psycopg2.extras.RealDictCursor, sslmode="require", connect_timeout=8)
    return psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor, connect_timeout=8)

def _pg_get():
    """Return a live shared PG connection, reconnecting when dropped or stale-idle."""
    import psycopg2
    with _pg_lock:
        c = _pg_state["conn"]
        if c is not None and not c.closed:
            try:
                if time.time() - _pg_state["ts"] > 240:   # Supabase idles connections out; probe cheaply
                    cur = c.cursor(); cur.execute("SELECT 1"); cur.close(); c.commit()
                _pg_state["ts"] = time.time()
                return c
            except psycopg2.Error:
                try: c.close()
                except Exception: pass
                _pg_state["conn"] = None
        c = _pg_connect()
        _pg_state["conn"] = c; _pg_state["ts"] = time.time()
        return c

class _PG:
    """Context manager over the shared connection: commit/rollback per use, never close it."""
    def __init__(self):
        import psycopg2
        self._p = psycopg2
        self.c = _pg_get()
    def execute(self, sql, args=()):
        try:
            cur = self.c.cursor(); cur.execute(sql.replace("?", "%s"), args); return cur
        except self._p.Error:   # dead connection mid-flight: reconnect once and retry
            try: self.c.close()
            except Exception: pass
            with _pg_lock: _pg_state["conn"] = None
            self.c = _pg_get()
            cur = self.c.cursor(); cur.execute(sql.replace("?", "%s"), args); return cur
    def __enter__(self): return self
    def __exit__(self, et, ev, tb):
        try:
            (self.c.rollback if et else self.c.commit)()
        except self._p.Error:
            try: self.c.close()
            except Exception: pass
            with _pg_lock: _pg_state["conn"] = None

def _c():
    if DATABASE_URL: return _PG()
    c = sqlite3.connect(DB_PATH); c.row_factory = sqlite3.Row; return c
def init():
    with _c() as c:
        alts = ("ALTER TABLE codes ADD COLUMN secs BIGINT", "ALTER TABLE users ADD COLUMN lang_set INTEGER DEFAULT 0",
                "CREATE TABLE IF NOT EXISTS admins(uid BIGINT PRIMARY KEY)",
                "CREATE TABLE IF NOT EXISTS msgs(uid BIGINT, mid BIGINT, ts BIGINT, kind TEXT, body TEXT)",
                "CREATE TABLE IF NOT EXISTS gmsgs(chat_id BIGINT, mid BIGINT, uid BIGINT, ts BIGINT, fname TEXT, body TEXT)",
                "CREATE TABLE IF NOT EXISTS muted(chat_id BIGINT, uid BIGINT, ts BIGINT, PRIMARY KEY(chat_id, uid))")
        if DATABASE_URL:
            alts = tuple(a.replace("ADD COLUMN ", "ADD COLUMN IF NOT EXISTS ") for a in alts)
        for alt in alts:
            try: c.execute(alt)
            except Exception:
                try: c.c.rollback()
                except Exception: pass
        for stmt in """
        CREATE TABLE IF NOT EXISTS users(id BIGINT PRIMARY KEY, username TEXT, lang TEXT DEFAULT 'ar',
          first_seen BIGINT, plan TEXT DEFAULT 'trial', plan_until BIGINT DEFAULT 0, banned INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS usage(uid BIGINT, day TEXT, feature TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(uid,day,feature));
        CREATE TABLE IF NOT EXISTS codes(code TEXT PRIMARY KEY, plan TEXT, days INTEGER, max_uses INTEGER, used INTEGER DEFAULT 0, created BIGINT, secs BIGINT);
        CREATE TABLE IF NOT EXISTS redeemed(code TEXT, uid BIGINT, ts BIGINT, PRIMARY KEY(code,uid));
        CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS chats(chat_id BIGINT PRIMARY KEY, title TEXT, gtype TEXT, added_ts BIGINT, last_seen BIGINT, active INTEGER DEFAULT 1);
        """.split(";"):
            if stmt.strip(): c.execute(stmt)
def today(): return datetime.datetime.utcnow().strftime("%Y-%m-%d")
def get_user(uid, username=None):
    with _c() as c:
        r = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not r:
            c.execute("INSERT INTO users(id,username,first_seen) VALUES(?,?,?)", (uid, username, int(time.time())))
            r = c.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        elif username and r["username"] != username:
            c.execute("UPDATE users SET username=? WHERE id=?", (username, uid))
        return r
def effective_plan(u):
    """Returns (plan, expires_ts). plan in trial/plus/pro/expired"""
    now = time.time()
    if u["plan"] in ("plus", "pro") and u["plan_until"] > now: return u["plan"], u["plan_until"]
    trial_end = u["first_seen"] + TRIAL_DAYS * 86400
    if now < trial_end: return "trial", trial_end
    return "expired", 0
def set_lang(uid, lang):
    with _c() as c: c.execute("UPDATE users SET lang=? WHERE id=?", (lang, uid))
def grant(uid, plan, days):
    with _c() as c:
        r = c.execute("SELECT plan,plan_until FROM users WHERE id=?", (uid,)).fetchone()
        base = max(time.time(), r["plan_until"] if r and r["plan"] == plan else 0)
        c.execute("UPDATE users SET plan=?, plan_until=? WHERE id=?", (plan, int(base + days * 86400), uid))
def revoke(uid):
    with _c() as c: c.execute("UPDATE users SET plan='trial', plan_until=0, first_seen=0 WHERE id=?", (uid,))
def ban(uid, v=1):
    with _c() as c: c.execute("UPDATE users SET banned=? WHERE id=?", (v, uid))
def gate_data(uid, username=None, feature=None):
    """One-round-trip bundle for bot.gate(): user row (auto-registered), admin flag,
    the 4 switch settings, the feature perm, and today's usage. Replaces ~13 sequential
    round trips in the gate (the constant 2.25s 'slow gate'). PG fast path; SQLite and
    any fast-path error fall back to the individual helpers (slow but correct)."""
    def _seq():
        u = get_user(uid, username)
        return {"user": dict(u), "is_admin": is_admin(uid),
                "stop": get_setting("stop", "0"), "maint": get_setting("maint", "0"),
                "pause": get_setting("pause", "0"), "lock": get_setting("lock", "0"),
                "perm": (get_perm(uid, feature) if feature else True),
                "used": (used(uid, feature) if feature else 0)}
    if DATABASE_URL:
        try:
            pk = f"perm:{uid}:{feature}" if feature else ""
            sql = """WITH ins AS (
                INSERT INTO users(id,username,first_seen) VALUES(%s,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *
            ), u AS (
                SELECT * FROM ins UNION ALL
                SELECT * FROM users WHERE id=%s AND NOT EXISTS(SELECT 1 FROM ins)
            )
            SELECT u.*, EXISTS(SELECT 1 FROM admins WHERE admins.uid=u.id) AS is_admin,
                (SELECT v FROM settings WHERE k='stop') AS s_stop,
                (SELECT v FROM settings WHERE k='maint') AS s_maint,
                (SELECT v FROM settings WHERE k='pause') AS s_pause,
                (SELECT v FROM settings WHERE k='lock') AS s_lock,
                (SELECT v FROM settings WHERE k=%s) AS s_perm,
                (SELECT n FROM usage WHERE usage.uid=u.id AND day=%s AND feature=%s) AS used_n
            FROM u"""
            with _c() as c:
                r = dict(c.execute(sql, (uid, username, int(time.time()), uid, pk, today(), feature or "")).fetchone())
            if username and r["username"] != username:
                with _c() as c: c.execute("UPDATE users SET username=? WHERE id=?", (username, uid))
                r["username"] = username
            return {"user": r, "is_admin": bool(r["is_admin"]),
                    "stop": r.get("s_stop") or "0", "maint": r.get("s_maint") or "0",
                    "pause": r.get("s_pause") or "0", "lock": r.get("s_lock") or "0",
                    "perm": ((r.get("s_perm") or "1") != "0") if feature else True,
                    "used": int(r.get("used_n") or 0)}
        except Exception as e:
            print(f"gate_data fast path failed ({e}); using sequential fallback", flush=True)
    return _seq()
def used(uid, feature):
    with _c() as c:
        r = c.execute("SELECT n FROM usage WHERE uid=? AND day=? AND feature=?", (uid, today(), feature)).fetchone()
        return r["n"] if r else 0
def bump(uid, feature):
    with _c() as c:
        c.execute("INSERT INTO usage(uid,day,feature,n) VALUES(?,?,?,1) ON CONFLICT(uid,day,feature) DO UPDATE SET n=usage.n+1", (uid, today(), feature))
def grant_secs(uid, plan, secs):
    with _c() as c:
        r = c.execute("SELECT plan,plan_until FROM users WHERE id=?", (uid,)).fetchone()
        base = max(time.time(), r["plan_until"] if r and r["plan"] == plan else 0)
        c.execute("UPDATE users SET plan=?, plan_until=? WHERE id=?", (plan, int(base + secs), uid))
def make_codes(plan, days, count, max_uses=1, secs=None):
    out = []
    with _c() as c:
        for _ in range(count):
            code = "PB-" + secrets.token_hex(4).upper()
            c.execute("INSERT INTO codes(code,plan,days,max_uses,used,created,secs) VALUES(?,?,?,?,0,?,?)",
                      (code, plan, days, max_uses, int(time.time()), secs if secs is not None else days * 86400))
            out.append(code)
    return out
def fmt_secs(secs, lang="ar"):
    """Human duration; composes mixed values: 3d 5h 30m -> '3 يوم 5 ساعة 30 دقيقة'."""
    secs = int(secs or 0)
    if secs <= 0: return "0"
    parts = []
    for div, ar, en in ((31536000, "سنة", "y"), (2592000, "شهر", "mo"), (86400, "يوم", "d"), (3600, "ساعة", "h"), (60, "دقيقة", "min")):
        if secs >= div:
            n, secs = divmod(secs, div)
            parts.append(f"{n} {ar}" if lang == "ar" else f"{n}{en}")
    return " ".join(parts) if parts else ("0 دقيقة" if lang == "ar" else "0min")
def set_lang_chosen(uid, lang):
    with _c() as c: c.execute("UPDATE users SET lang=?, lang_set=1 WHERE id=?", (lang, uid))
def is_admin(uid):
    with _c() as c: return bool(c.execute("SELECT 1 FROM admins WHERE uid=?", (uid,)).fetchone())
def set_admin(uid, on):
    with _c() as c:
        if on: c.execute("INSERT INTO admins(uid) VALUES(?) ON CONFLICT(uid) DO NOTHING", (uid,))
        else: c.execute("DELETE FROM admins WHERE uid=?", (uid,))
def log_msg(uid, mid, kind, body=""):
    # privacy fence: message KIND only, never content (the admin panel shows markers only)
    with _c() as c:
        c.execute("INSERT INTO msgs VALUES(?,?,?,?,?)", (uid, mid, int(time.time()), kind, ""))
        c.execute("DELETE FROM msgs WHERE uid=? AND ts < (SELECT coalesce(MIN(ts),0) FROM (SELECT ts FROM msgs WHERE uid=? ORDER BY ts DESC LIMIT 100))", (uid, uid))
def user_msgs(uid, limit=15):
    with _c() as c: return c.execute("SELECT * FROM msgs WHERE uid=? ORDER BY ts DESC LIMIT ?", (uid, limit)).fetchall()
def wipe_msgs(uid=None):
    with _c() as c:
        if uid: c.execute("DELETE FROM msgs WHERE uid=?", (uid,))
        else:
            c.execute("DELETE FROM msgs")
            try: c.execute("DELETE FROM gmsgs")
            except Exception: pass
def redeem(uid, code):
    code = code.strip().upper()
    with _c() as c:
        r = c.execute("SELECT * FROM codes WHERE code=?", (code,)).fetchone()
        if not r: return "invalid", None
        if r["used"] >= r["max_uses"]: return "used", None
        if c.execute("SELECT 1 FROM redeemed WHERE code=? AND uid=?", (code, uid)).fetchone(): return "already", None
        c.execute("UPDATE codes SET used=used+1 WHERE code=?", (code,))
        c.execute("INSERT INTO redeemed VALUES(?,?,?)", (code, uid, int(time.time())))
    secs = r["secs"] if "secs" in r.keys() and r["secs"] else r["days"] * 86400
    grant_secs(uid, r["plan"], secs)
    return "ok", r
def _first(cur):
    r = cur.fetchone()
    return list(r.values())[0] if isinstance(r, dict) else r[0]
def stats():
    with _c() as c:
        return {"users": _first(c.execute("SELECT count(*) FROM users")),
                "paid": _first(c.execute("SELECT count(*) FROM users WHERE plan_until>?", (int(time.time()),))),
                "codes": _first(c.execute("SELECT count(*) FROM codes")),
                "redeemed": _first(c.execute("SELECT count(*) FROM redeemed")),
                "today_uses": _first(c.execute("SELECT coalesce(sum(n),0) FROM usage WHERE day=?", (today(),)))}
def all_user_ids():
    with _c() as c: return [r["id"] for r in c.execute("SELECT id FROM users WHERE banned=0").fetchall()]
def find_user(x):
    with _c() as c:
        if x.lstrip("@").isdigit(): return c.execute("SELECT * FROM users WHERE id=?", (int(x.lstrip("@")),)).fetchone()
        return c.execute("SELECT * FROM users WHERE lower(username)=?", (x.lstrip("@").lower(),)).fetchone()

# ---- admin helpers ----
def list_codes(limit=15):
    with _c() as c: return c.execute("SELECT * FROM codes ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
def delete_code(code):
    with _c() as c:
        n = c.execute("SELECT 1 FROM codes WHERE code=?", (code.strip().upper(),)).fetchone()
        c.execute("DELETE FROM codes WHERE code=?", (code.strip().upper(),)); return bool(n)
def recent_users(limit=15):
    with _c() as c: return c.execute("SELECT * FROM users ORDER BY first_seen DESC LIMIT ?", (limit,)).fetchall()
def upsert_chat(cid, title, gtype):
    """Records a group/channel the bot sits in. Metadata only, never message content."""
    now = int(time.time())
    with _c() as c:
        c.execute("INSERT INTO chats(chat_id,title,gtype,added_ts,last_seen,active) VALUES(?,?,?,?,?,1) "
                  "ON CONFLICT(chat_id) DO UPDATE SET title=?, gtype=?, last_seen=?, active=1",
                  (cid, (title or "")[:200], gtype, now, now, (title or "")[:200], gtype, now))
def deactivate_chat(cid):
    with _c() as c: c.execute("UPDATE chats SET active=0, last_seen=? WHERE chat_id=?", (int(time.time()), cid))
def list_chats(active_only=False):
    with _c() as c:
        q = "SELECT * FROM chats" + (" WHERE active=1" if active_only else "") + " ORDER BY last_seen DESC"
        return [dict(r) for r in c.execute(q).fetchall()]
def log_gmsg(cid, mid, uid, fname="", body=""):
    """Group message log powering the owner's group-control features (he asked Dec 10 2026
    to pick real messages to delete/pin in groups where he and the bot are admins). Keeps a
    snippet and the sender's name, capped at the last 60 per chat. Private user chats stay
    fenced: kinds only, never bodies (see log_msg)."""
    with _c() as c:
        c.execute("INSERT INTO gmsgs(chat_id,mid,uid,ts,fname,body) VALUES(?,?,?,?,?,?)",
                  (cid, mid, uid or 0, int(time.time()), (fname or "")[:80], (body or "")[:500]))
        c.execute("DELETE FROM gmsgs WHERE chat_id=? AND ts < (SELECT coalesce(MIN(ts),0) FROM (SELECT ts FROM gmsgs WHERE chat_id=? ORDER BY ts DESC, mid DESC LIMIT 60))", (cid, cid))
def chat_msgs(cid, limit=30):
    with _c() as c: return [dict(r) for r in c.execute("SELECT * FROM gmsgs WHERE chat_id=? ORDER BY ts DESC, mid DESC LIMIT ?", (cid, limit)).fetchall()]
def sts_used_month():
    return int(get_setting("elabs_sts_secs:" + time.strftime("%Y-%m"), "0") or "0")
def sts_bump(secs):
    k = "elabs_sts_secs:" + time.strftime("%Y-%m")
    set_setting(k, str(sts_used_month() + max(0, int(secs))))
def mute(cid, uid, on=True):
    with _c() as c:
        if on:
            return c.execute("INSERT INTO muted(chat_id,uid,ts) VALUES(?,?,?) ON CONFLICT(chat_id,uid) DO NOTHING", (cid, uid, int(time.time()))).rowcount > 0
        return c.execute("DELETE FROM muted WHERE chat_id=? AND uid=?", (cid, uid)).rowcount > 0
def is_muted(cid, uid):
    with _c() as c: return bool(c.execute("SELECT 1 FROM muted WHERE chat_id=? AND uid=?", (cid, uid)).fetchone())
def list_muted(cid):
    with _c() as c: return [r["uid"] if isinstance(r, dict) else r[0] for r in c.execute("SELECT uid FROM muted WHERE chat_id=? ORDER BY ts DESC", (cid,)).fetchall()]
def users_panel(limit=50, offset=0, q=None):
    """User list for the admin API: profile + plan fields, never message content."""
    with _c() as c:
        if q:
            like = f"%{q.lstrip('@').lower()}%"
            rows = c.execute("SELECT * FROM users WHERE CAST(id AS TEXT) LIKE ? OR lower(username) LIKE ? ORDER BY first_seen DESC LIMIT ? OFFSET ?",
                             (f"%{q.lstrip('@')}%", like, limit, offset)).fetchall()
        else:
            rows = c.execute("SELECT * FROM users ORDER BY first_seen DESC LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        return [dict(r) for r in rows]
def set_setting(k, v):
    with _c() as c:
        c.execute("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)")
        c.execute("INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
def get_setting(k, default=None):
    with _c() as c:
        c.execute("CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT)")
        r = c.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return r["v"] if r else default

# ---- v1.3: per-user feature permissions + owner custom buttons ----
FEATURES = ("chat", "tts", "stt", "clone", "code", "dub", "isolate", "vch")
def get_perm(uid, feature):
    """Per-user feature override. None/'' = allowed, '0' = blocked."""
    return get_setting(f"perm:{uid}:{feature}", "1") != "0"
def set_perm(uid, feature, allowed):
    set_setting(f"perm:{uid}:{feature}", "1" if allowed else "0")
def get_buttons():
    import json
    try: return json.loads(get_setting("custom_buttons", "[]"))
    except Exception: return []
def add_button(label, kind, value):
    import json
    btns = get_buttons(); btns.append({"label": label, "kind": kind, "value": value})
    set_setting("custom_buttons", json.dumps(btns, ensure_ascii=False)); return len(btns)
def del_button(idx):
    import json
    btns = get_buttons()
    if 0 <= idx < len(btns): btns.pop(idx); set_setting("custom_buttons", json.dumps(btns, ensure_ascii=False)); return True
    return False

# ---- v3.0: per-group settings (welcome/rules, public modlog, anti-link, service cleanup, lock) ----
GSET_DEFAULTS = {"welcome_on": 1, "welcome_text": "", "modlog_on": 1}
def get_gset(cid):
    """Per-group toggles + welcome/rules text, kept as JSON in the settings k/v table (no schema change)."""
    import json
    try: d = json.loads(get_setting(f"gset:{int(cid)}", "{}") or "{}")
    except Exception: d = {}
    if not isinstance(d, dict): d = {}
    out = dict(GSET_DEFAULTS)
    for k in GSET_DEFAULTS:
        if k in d: out[k] = d[k]
    return out
def set_gset(cid, **fields):
    import json
    cur = get_gset(cid)
    for k, v in fields.items():
        if k in GSET_DEFAULTS: cur[k] = v
    set_setting(f"gset:{int(cid)}", json.dumps(cur, ensure_ascii=False))
    return cur
