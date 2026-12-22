"""Transactional replacement to wire to both existing redemption entry points after staging QA."""
import time

def redeem(store, uid, code, now=None):
    code=code.strip().upper(); now=int(time.time()) if now is None else int(now)
    with store.cursor() as q:
        def run(sql,args):return store.run(q,sql,args)
        if not store.pg:q.execute('BEGIN IMMEDIATE')
        run('SELECT 1 FROM redeemed WHERE code=? AND uid=?',(code,uid))
        if q.fetchone():return 'already',None
        # This is both the capacity guard and the PostgreSQL lock for all redemptions of this code.
        run('UPDATE codes SET used=used+1 WHERE code=? AND used<max_uses RETURNING code,plan,days,max_uses,used,created,secs',(code,))
        row=q.fetchone()
        if not row:
            run('SELECT 1 FROM redeemed WHERE code=? AND uid=?',(code,uid))
            if q.fetchone():return 'already',None
            run('SELECT 1 FROM codes WHERE code=?',(code,))
            return ('used' if q.fetchone() else 'invalid'),None
        r=dict(zip(('code','plan','days','max_uses','used','created','secs'),row))
        run('INSERT INTO redeemed(code,uid,ts) VALUES(?,?,?) ON CONFLICT(code,uid) DO NOTHING',(code,uid,now))
        if q.rowcount!=1:
            run('UPDATE codes SET used=used-1 WHERE code=?',(code,))
            return 'already',None
        secs=r['secs'] or r['days']*86400
        if r['plan'] not in ('plus','pro') or secs<=0:raise ValueError('invalid plan grant')
        run('UPDATE users SET plan_until=(CASE WHEN plan=? AND plan_until>? THEN plan_until ELSE ? END)+?,plan=? WHERE id=?',
            (r['plan'],now,now,secs,r['plan'],uid))
        if q.rowcount!=1:raise ValueError('subscriber must exist')
        return 'ok',r
