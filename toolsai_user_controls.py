from __future__ import annotations
import re, time, json, sqlite3
from contextlib import closing, contextmanager
from aiohttp import web

MESSAGES = {
 'maintenance':'🛠 البوت في وضع الصيانة لهذا الحساب الآن. / The bot is under maintenance for this account.',
 'blocked':'البوت مقفل لهذا الحساب. / Access for this account is locked.',
 'deleted':'هذا الحساب غير متاح في البوت. / This bot account is unavailable.',
}

class UserUpdateError(Exception):
    def __init__(self, code, status=409): self.code, self.status = code, status

class UserControls:
    def __init__(self, db, owner, days):
        self.db, self.owner, self.days = db, owner, days

    @contextmanager
    def transaction(self):
        pg = bool(self.db.DATABASE_URL)
        conn = self.db._pg_connect() if pg else sqlite3.connect(self.db.DB_PATH, timeout=5)
        if not pg: conn.row_factory = sqlite3.Row
        with closing(conn), conn, closing(conn.cursor()) as cur:
            if not pg: cur.execute('BEGIN IMMEDIATE')
            def exec(sql, values=()):
                cur.execute(sql.replace('?', '%s') if pg else sql,values)
                return cur
            yield exec, pg

    def init(self):
        with self.transaction() as (q,_):
            q('CREATE TABLE IF NOT EXISTS toolsai_user_controls (uid BIGINT PRIMARY KEY, maintenance INTEGER NOT NULL DEFAULT 0, locked INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0)')
            q('CREATE TABLE IF NOT EXISTS toolsai_user_receipts (req TEXT PRIMARY KEY, uid BIGINT NOT NULL, intent TEXT NOT NULL, created BIGINT NOT NULL)')

    def restriction(self, uid):
        if not uid or uid==self.owner: return None
        with self.db._c() as c:
            r=c.execute('SELECT maintenance, locked, deleted FROM toolsai_user_controls WHERE uid=?',(uid,)).fetchone()
        if not r: return None
        return 'deleted' if r['deleted'] else 'maintenance' if r['maintenance'] else 'blocked' if r['locked'] else None

    def page(self, before, limit):
        if type(before) is not int or before<=0 or not 1<=limit<=100: raise UserUpdateError('invalid_page',400)
        with self.db._c() as c:
            rows=c.execute('''SELECT u.id,u.username,u.lang,u.first_seen,u.plan,u.plan_until,u.banned,
                CASE WHEN a.uid IS NOT NULL THEN 1 ELSE 0 END AS developer,
                COALESCE(s.maintenance,0) AS maintenance, COALESCE(s.locked,0) AS locked
                FROM users u LEFT JOIN admins a ON a.uid=u.id LEFT JOIN toolsai_user_controls s ON s.uid=u.id
                WHERE u.id>0 AND u.id<? AND COALESCE(s.deleted,0)=0 ORDER BY u.id DESC LIMIT ?''',(before,limit+1)).fetchall()
        next_before=rows[limit-1]['id'] if len(rows)>limit else None
        return {'users':[self.user(r) for r in rows[:limit]],'next_before':next_before}

    def user(self,row):
        plan,expiry=self.db.effective_plan(row)
        return {'id':row['id'],'username':row['username'] or '', 'lang':row['lang'],
                'plan':plan,'plan_until':expiry,'banned':bool(row['banned']),
                'developer':bool(row['developer']),'locked':bool(row['locked']),'maintenance':bool(row['maintenance']),
                'protected':row['id']==self.owner}

    def detail(self,uid):
        with self.db._c() as c:
            row=c.execute('''SELECT u.id,u.username,u.lang,u.first_seen,u.plan,u.plan_until,u.banned,
                CASE WHEN a.uid IS NOT NULL THEN 1 ELSE 0 END AS developer,
                COALESCE(s.maintenance,0) AS maintenance, COALESCE(s.locked,0) AS locked
                FROM users u LEFT JOIN admins a ON a.uid=u.id LEFT JOIN toolsai_user_controls s ON s.uid=u.id
                WHERE u.id=? AND COALESCE(s.deleted,0)=0''',(uid,)).fetchone()
        if not row: raise UserUpdateError('user_not_found',404)
        return self.user(row)

    def apply(self,uid,body):
        if uid<=0 or not self.owner or uid==self.owner: raise UserUpdateError('protected_owner',403)
        if not isinstance(body,dict): raise UserUpdateError('invalid_review',400)
        op=body.get('action'); req=body.get('request_id')
        if not isinstance(req,str) or not re.fullmatch('[a-f0-9]{32}',req): raise UserUpdateError('invalid_review',400)
        if op in ('lock','maintenance','developer'):
            if set(body)!={'action','request_id','on'} or type(body['on']) is not bool: raise UserUpdateError('invalid_review',400)
        elif op=='grant_month':
            if set(body)!={'action','request_id','plan'} or body['plan'] not in ('plus','pro'): raise UserUpdateError('invalid_review',400)
        elif op=='delete_profile':
            if set(body)!={'action','request_id','confirm'} or body['confirm']!=f'delete:{uid}': raise UserUpdateError('invalid_review',400)
        else: raise UserUpdateError('invalid_action',400)
        canonical=json.dumps({k:v for k,v in body.items() if k!='request_id'},sort_keys=True,separators=(',',':'))
        with self.transaction() as (q,pg):
            # Reserve the key before mutating. On any failure the entire transaction rolls back.
            new=q('INSERT INTO toolsai_user_receipts (req,uid,intent,created) VALUES (?,?,?,?) ON CONFLICT(req) DO NOTHING',(req,uid,canonical,int(time.time()))).rowcount==1
            if not new:
                receipt=q('SELECT uid,intent FROM toolsai_user_receipts WHERE req=?',(req,)).fetchone()
                if not receipt or receipt['uid']!=uid or receipt['intent']!=canonical: raise UserUpdateError('review_changed')
                return {'state':'already_applied','action':op}
            row=q('SELECT id,plan,plan_until FROM users WHERE id=?'+(' FOR UPDATE' if pg else ''),(uid,)).fetchone()
            if not row: raise UserUpdateError('user_not_found',404)
            if op in ('lock','maintenance'):
                column='locked' if op=='lock' else 'maintenance'
                q(f'INSERT INTO toolsai_user_controls (uid,{column}) VALUES (?,?) ON CONFLICT(uid) DO UPDATE SET {column}=excluded.{column}',(uid,int(body['on'])))
            elif op=='developer':
                if body['on']: q('INSERT INTO admins (uid) VALUES (?) ON CONFLICT(uid) DO NOTHING',(uid,))
                else: q('DELETE FROM admins WHERE uid=?',(uid,))
            elif op=='grant_month':
                plan=body['plan']; now=int(time.time())
                if row['plan'] in ('plus','pro') and row['plan']!=plan and (row['plan_until'] or 0)>now:
                    raise UserUpdateError('active_different_plan')
                base=max(now,row['plan_until'] or 0) if row['plan']==plan else now
                q('UPDATE users SET plan=?, plan_until=? WHERE id=?',(plan,base+self.days*86400,uid))
            else:
                if row['plan'] in ('plus','pro') and (row['plan_until'] or 0)>int(time.time()): raise UserUpdateError('active_subscription')
                q('INSERT INTO toolsai_user_controls (uid,deleted) VALUES (?,1) ON CONFLICT(uid) DO UPDATE SET deleted=1,maintenance=0,locked=0',(uid,))
                for sql in ('DELETE FROM users WHERE id=?','DELETE FROM admins WHERE uid=?','DELETE FROM usage WHERE uid=?','DELETE FROM msgs WHERE uid=?'):
                    q(sql,(uid,))
                q('DELETE FROM settings WHERE k LIKE ?',(f'perm:{uid}:%',))
                # Keep the minimal tombstone and redemption ledger so an old code cannot be reused.
        return {'state':'applied','action':op}

    def register(self,app,guard):
        async def page(request):
            try:
                before=int(request.query.get('before',str(2**63-1))); limit=int(request.query.get('limit','40'))
                if not 0<before<2**63: raise ValueError
                return web.json_response(self.page(before,limit))
            except ValueError:return web.json_response({'error':'invalid_page'},status=400)
            except UserUpdateError as e:return web.json_response({'error':e.code},status=e.status)
        def user_id(request):
            i=int(request.match_info['uid'])
            if not 0<i<2**63:raise ValueError
            return i
        async def detail(request):
            try: return web.json_response({'user':self.detail(user_id(request))})
            except UserUpdateError as e:return web.json_response({'error':e.code},status=e.status)
            except ValueError:return web.json_response({'error':'invalid_user'},status=400)
        async def mutate(request):
            try:
                if request.content_length is None or request.content_length>2000:raise ValueError
                return web.json_response(self.apply(user_id(request),await request.json()))
            except UserUpdateError as e:return web.json_response({'error':e.code},status=e.status)
            except ValueError:return web.json_response({'error':'invalid_review'},status=400)
        app.router.add_get('/api/panel-v2/users',guard(page))
        app.router.add_get('/api/panel-v2/users/{uid}',guard(detail))
        app.router.add_post('/api/panel-v2/users/{uid}',guard(mutate))


def install_restriction_handlers(app, controls):
    from telegram.ext import filters, MessageHandler, CallbackQueryHandler, ApplicationHandlerStop
    async def reply_only(update, _ctx):
        user=update.effective_user; chat=update.effective_chat; callback=update.callback_query
        if not user or not chat or (chat.type!='private' and callback is None):return
        mode=controls.restriction(user.id)
        if not mode:return
        if callback:
            if chat.type!='private':
                await callback.answer(MESSAGES[mode],show_alert=True)
                raise ApplicationHandlerStop
            await callback.answer()
        if update.effective_message:
            await update.effective_message.reply_text(MESSAGES[mode])
        raise ApplicationHandlerStop
    private=filters.ChatType.PRIVATE & filters.ALL & ~filters.StatusUpdate.ALL & ~filters.SUCCESSFUL_PAYMENT
    app.add_handler(MessageHandler(private,reply_only),group=-100)
    app.add_handler(CallbackQueryHandler(reply_only),group=-100)
