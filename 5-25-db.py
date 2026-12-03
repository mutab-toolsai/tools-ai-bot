import sqlite3, time, secrets, datetime
from config import DB_PATH, TRIAL_DAYS
import os
DATABASE_URL = os.environ.get("DATABASE_URL", "") or os.environ.get("PGHOST", "")   # Postgres (Supabase etc.) for durable storage; else local SQLite
class _PG:
    def __init__(self):
        import psycopg2, psycopg2.extras
        if os.environ.get("PGHOST"):   # PGHOST/PGUSER/PGPASSWORD/PGDATABASE/PGPORT env (keeps the password out of a URL)
            self.c = psycopg2.connect(cursor_factory=psycopg2.extras.RealDictCursor, sslmode="require")
        else:
            self.c = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
    def execute(self, sql, args=()):
        cur = self.c.cursor(); cur.execute(sql.replace("?", "%s"), args); return cur
    def __enter__(self): return self
    def __exit__(self, et, ev, tb):
        (self.c.rollback if et else self.c.commit)(); self.c.close()
def _c():
    if DATABASE_URL: return _PG()
    c = sqlite3.connect(DB_PATH); c.row_factory = sqlite3.Row; return c
def init():
    with _c() as c:
        for stmt in """
        CREATE TABLE IF NOT EXISTS users(id BIGINT PRIMARY KEY, username TEXT, lang TEXT DEFAULT 'ar',
          first_seen BIGINT, plan TEXT DEFAULT 'trial', plan_until BIGINT DEFAULT 0, banned INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS usage(uid BIGINT, day TEXT, feature TEXT, n INTEGER DEFAULT 0, PRIMARY KEY(uid,day,feature));
        CREATE TABLE IF NOT EXISTS codes(code TEXT PRIMARY KEY, plan TEXT, days INTEGER, max_uses INTEGER, used INTEGER DEFAULT 0, created BIGINT);
        CREATE TABLE IF NOT EXISTS redeemed(code TEXT, uid BIGINT, ts BIGINT, PRIMARY KEY(code,uid));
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
def used(uid, feature):
    with _c() as c:
        r = c.execute("SELECT n FROM usage WHERE uid=? AND day=? AND feature=?", (uid, today(), feature)).fetchone()
        return r["n"] if r else 0
def bump(uid, feature):
    with _c() as c:
        c.execute("INSERT INTO usage(uid,day,feature,n) VALUES(?,?,?,1) ON CONFLICT(uid,day,feature) DO UPDATE SET n=usage.n+1", (uid, today(), feature))
def make_codes(plan, days, count, max_uses=1):
    out = []
    with _c() as c:
        for _ in range(count):
            code = "PB-" + secrets.token_hex(4).upper()
            c.execute("INSERT INTO codes VALUES(?,?,?,?,0,?)", (code, plan, days, max_uses, int(time.time())))
            out.append(code)
    return out
def redeem(uid, code):
    code = code.strip().upper()
    with _c() as c:
        r = c.execute("SELECT * FROM codes WHERE code=?", (code,)).fetchone()
        if not r: return "invalid", None
        if r["used"] >= r["max_uses"]: return "used", None
        if c.execute("SELECT 1 FROM redeemed WHERE code=? AND uid=?", (code, uid)).fetchone(): return "already", None
        c.execute("UPDATE codes SET used=used+1 WHERE code=?", (code,))
        c.execute("INSERT INTO redeemed VALUES(?,?,?)", (code, uid, int(time.time())))
    grant(uid, r["plan"], r["days"])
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
FEATURES = ("chat", "tts", "stt", "clone", "code", "dub")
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
