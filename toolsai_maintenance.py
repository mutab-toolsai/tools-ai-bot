"""Opt-in Render candidate. ToolsAI preview inputs and notice acknowledgements stay on Render."""
import asyncio, hmac, json, math, re, sqlite3, time, uuid
from collections import OrderedDict
from contextlib import closing, contextmanager
from aiohttp import web
from toolsai_preview import Action, Audience, Kind, Notice, Promotion

async def authorization_snapshot(hmac_token, presented):
    return isinstance(hmac_token,str) and len(hmac_token)>=32 and hmac.compare_digest(presented,'Bearer '+hmac_token)

class Store:
    def __init__(self, connect, pg=False): self.connect,self.pg=connect,pg
    @classmethod
    def sqlite(cls,path): return cls(lambda:sqlite3.connect(path,timeout=5))
    @contextmanager
    def cursor(self):
        with closing(self.connect()) as c, c, closing(c.cursor()) as q: yield q
    def run(self,q,sql,vals=()): return q.execute(sql.replace('?', '%s') if self.pg else sql,vals)
    def init(self):
        with self.cursor() as q:
            q.execute('CREATE TABLE IF NOT EXISTS maintenance_jobs_v2 (id TEXT PRIMARY KEY, state TEXT NOT NULL, expires BIGINT NOT NULL, payload TEXT NOT NULL)')
    def put(self,j):
        # The sandbox database gets only opaque job reference, timestamps, and action.
        minimal={'id':j['id'],'due':j['due'],'expires':j['expires'],'action':j['fields'].get('action')}
        with self.cursor() as q:self.run(q,"INSERT INTO maintenance_jobs_v2 VALUES (?,'draft',?,?)",(j['id'],j['expires'],json.dumps(minimal)))
    def get(self,i):
        with self.cursor() as q:
            self.run(q,'SELECT state,payload FROM maintenance_jobs_v2 WHERE id=?',(i,)); row=q.fetchone()
            return (row[0],json.loads(row[1])) if row else (None,None)
    def change(self,i,old,new,*,process_before=None):
        with self.cursor() as q:
            if process_before is None:
                self.run(q,'UPDATE maintenance_jobs_v2 SET state=? WHERE id=? AND state=?',(new,i,old))
            else:
                self.run(q,'SELECT payload FROM maintenance_jobs_v2 WHERE id=? AND state=?',(i,old)); row=q.fetchone()
                if not row:return False
                payload=json.loads(row[0]);payload['process_before']=process_before
                self.run(q,'UPDATE maintenance_jobs_v2 SET state=?,payload=? WHERE id=? AND state=?',(new,json.dumps(payload),i,old))
            return q.rowcount==1
    def purge(self,prior):
        with self.cursor() as q:self.run(q,'DELETE FROM maintenance_jobs_v2 WHERE expires < ?',(prior,))

class PanelNotices:
    def __init__(self, *, store, panel_auth, actor, scope, transport, service_actions, relay,
                 gate_secret, epoch="fixture", promo_guard=None, purge_interval=5, process_probe=None, process_id=None, execution_allowed=True, clock=lambda:int(time.time()*1000), sleep=asyncio.sleep, max_recipients=12):
        self.store,self.panel_auth,self.actor,self.scope,self.transport=store,panel_auth,actor,scope,transport
        self.actions,self.relay,self.gate_secret,self.clock,self.sleep=service_actions,relay,gate_secret,clock,sleep
        self.max_recipients=max_recipients;self.tasks=set();self.epoch=epoch;self.promo_guard=promo_guard
        self.private=OrderedDict();self.running={};self.purge_interval=purge_interval;self.purger=None
        self.process_probe=process_probe;self.process_id=process_id
        self.execution_allowed=execution_allowed
    def register(self, app):
        self.store.init()
        for stem,viewer in [('preview',self.preview),('confirm',self.confirm),('cancel',self.cancel),('status',self.status),('stop-gate',self.gate)]:
            app.router.add_post('/api/maintenance-v1/'+stem,viewer)
        app.on_startup.append(self.startup)
        app.on_cleanup.append(self.cleanup)
    async def startup(self,_):
        self.purger=asyncio.create_task(self.cleanup_loop())
    async def cleanup_loop(self):
        while True:
            await asyncio.sleep(self.purge_interval)
            self.purge_private()
    def purge_private(self):
        now=self.clock()
        for i in list(self.private):
            if now>self.private[i]['expires']:
                self.private.pop(i,None)
                t=self.running.get(i)
                if t and not t.done():t.cancel()
        return len(self.private)
    def clear_private(self,i):
        self.private.pop(i,None)
    async def cleanup(self,_):
        pending=list(self.tasks)
        if self.purger:pending.append(self.purger)
        for task in pending:task.cancel()
        if pending:await asyncio.gather(*pending,return_exceptions=True)
        self.private.clear();self.running.clear()
    async def panel(self,request):
        if not self.actor or not self.panel_auth(request):raise web.HTTPUnauthorized()
        return await self.body(request)
    @staticmethod
    async def body(request):
        if request.content_length is None or request.content_length>12000:raise web.HTTPBadRequest()
        try:
            j=await request.json()
            if not isinstance(j,dict):raise ValueError()
            return j
        except (ValueError,TypeError):raise web.HTTPBadRequest() from None
    @staticmethod
    def reply(j,status=200):return web.json_response(j,status=status,headers={'Cache-Control':'no-store'})
    async def permitted(self,j):
        if j['actor']!=self.actor or j['epoch']!=self.epoch:return False
        try:
            for i in j['recipients']:
                if not await self.scope(self.actor,i):return False
        except Exception:return False
        return True
    async def preview(self,req):
        b=await self.panel(req); now=self.clock()
        self.store.purge(now-3600000)
        try:
            ids=b['recipients']
            if not isinstance(ids,list) or not 1<=len(ids)<=self.max_recipients:raise ValueError()
            if not all(type(x) is int and x and abs(x)<2**52 for x in ids):raise ValueError()
            ids=sorted(set(ids)); kind=b['kind']; fields=b['fields']
            if not isinstance(fields,dict):raise ValueError()
            if kind=='notice':
                action=Action(fields['action']); lead=fields['lead_seconds']
                if type(lead) is not int:raise ValueError()
                if action==Action.MIGRATION and not 1<=len(fields['destination'].strip())<=160:raise ValueError()
                if action==Action.SERVER_START:
                    return self.reply({'error':'use_separate_manual_recovery_preview_no_notice_while_down'},409)
                if hasattr(self.actions,'available') and not self.actions.available(action):return self.reply({'error':'action_adapter_not_qualified'},409)
                groups=frozenset(x for x in ids if x<0)
                audiences=frozenset(Audience.APPROVED_GROUPS if x<0 else Audience.ELIGIBLE_BOT_DMS for x in ids)
                n=Notice(action,lead,audiences,groups,fields.get('reason_ar',''),fields.get('reason_en',''))
                due=b['due']
                if type(due) is not int or due%1000 or not now+lead*1000+5000<=due<=now+3600000:raise ValueError()
                fields={**fields,'lead_seconds':lead}; text=self.notice_text(n,fields,lead,due,initial=True)
            elif kind=='promotion':
                promo=Promotion(**{**fields,'kind':Kind(fields['kind'])});text=promo.text();due=None
                self.check_promo(promo)
                if self.promo_guard and not await self.promo_guard(promo,{'recipients':ids}):return self.reply({'error':'promotion_source_not_verified'},403)
            else:raise ValueError()
            j={'id':uuid.uuid4().hex,'actor':self.actor,'kind':kind,'recipients':ids,'fields':fields,
                'text':text,'due':due,'expires':due+30000 if due else now+300000,'target':'Tools AI on Render','epoch':self.epoch}
        except (ValueError,AssertionError,KeyError,TypeError,AttributeError):return self.reply({'error':'invalid_preview'},400)
        if not await self.permitted(j):return self.reply({'error':'recipient_or_actor_not_verified'},403)
        self.purge_private()
        if len(self.private)>=64:return self.reply({'error':'private_preview_capacity'},429)
        self.store.put(j);self.private[j['id']]=j
        return self.reply({'state':'draft','preview':j})
    @staticmethod
    def check_promo(p):
        if p.kind==Kind.GROUP_LINK and not re.fullmatch(r'https://t\.me/(\+|joinchat/)[A-Za-z0-9_-]+',p.link):raise ValueError()
        if p.kind==Kind.PLAN_LINK and not re.fullmatch(r'https://t\.me/tools_ai_pro_bot\?start=g_[A-Za-z0-9_-]+',p.link):raise ValueError()
    @staticmethod
    def notice_text(n,fields,remaining,due,initial=False):
        t=n.initial_text(due//1000) if initial else n.text(remaining,due//1000)
        if n.action==Action.MIGRATION:
            d=fields['destination'].strip();t+=f'\n\nالوجهة / Destination: {d}'
        return t
    async def exact(self,req):
        b=await self.panel(req); ident=b.get('id')
        if not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{32}',ident):raise web.HTTPNotFound()
        state,meta=self.store.get(ident)
        if not meta:raise web.HTTPNotFound()
        self.purge_private()
        return b,state,meta,self.private.get(ident)
    async def confirm(self,req):
        if not self.execution_allowed:
            await self.panel(req)
            return self.reply({"error":"maintenance_locked"},409)
        b,state,_,j=await self.exact(req)
        if not j or b.get('review')!=j or set(b)!={'id','review'} or state!='draft':return self.reply({'error':'exact_review_required'},409)
        deadline=j['due']-j['fields']['lead_seconds']*1000 if j['due'] else j['expires']
        if self.clock()>=deadline or not await self.permitted(j):return self.reply({'error':'late_or_not_verified'},409)
        if not self.store.change(j['id'],'draft','delivering'):return self.reply({'error':'already_claimed'},409)
        task=asyncio.create_task(self.run(j));self.tasks.add(task);self.running[j['id']]=task
        task.add_done_callback(self.tasks.discard)
        task.add_done_callback(lambda _, ident=j['id']:self.release_task(ident))
        return self.reply({'state':'delivering','id':j['id']},202)
    def release_task(self,i):
        self.running.pop(i,None)
        try: state,_=self.store.get(i)
        except Exception: state=None
        if state!='relay_queued':self.clear_private(i)
    async def cancel(self,req):
        _,state,j,_private=await self.exact(req)
        if state in ('draft','delivering','notice_accepted','relay_queued') and self.store.change(j['id'],state,'canceled'):
            self.clear_private(j['id'])
            pending=self.running.get(j['id'])
            if pending and not pending.done():pending.cancel()
            if state=='relay_queued':
                try: await self.relay('cancel',{'id':j['id']})
                except Exception: pass
            return self.reply({'state':'canceled_local','existing_notices_not_recalled':True,'may_require_provider_readback':state=='relay_queued'})
        return self.reply({'error':'not_cancelable'},409)
    async def status(self,req):
        _,state,j,_private=await self.exact(req); result={'state':state,'id':j['id'],'due':j['due']}
        if state in ('relay_queued','relay_authorized','canceled') and j.get('action')==Action.SERVER_STOP:
            try:result['relay']=await self.relay('status',{'id':j['id']})
            except Exception:result['relay']={'error':'unavailable'}
        if state in ('restart_requested_not_confirmed','restart_authorized','dispatching','outcome_unknown') and j.get('process_before') and self.process_probe:
            try:
                instance,healthy=await self.process_probe()
                result['restart_readback']='healthy_new_process_observed' if healthy is True and instance and instance!=j['process_before'] else 'not_verified'
            except Exception: result['restart_readback']='not_verified'
        return self.reply(result)
    async def gate(self,req):
        if not await authorization_snapshot(self.gate_secret,req.headers.get('Authorization','')):raise web.HTTPUnauthorized()
        if not self.execution_allowed:return self.reply({"allowed":False})
        b=await self.body(req);i=b.get('id')
        if set(b) not in ({'id','due','expires'},{'id','due','expires','action'}) or ('action' in b and b.get('action')!=Action.SERVER_RESTART):raise web.HTTPBadRequest()
        if not isinstance(i,str) or not re.fullmatch('[a-f0-9]{32}',i):raise web.HTTPBadRequest()
        state,_meta=self.store.get(i); j=self.private.get(i)
        is_restart=b.get('action')==Action.SERVER_RESTART
        expected='dispatching' if is_restart else 'relay_queued'
        action=Action.SERVER_RESTART if is_restart else Action.SERVER_STOP
        allowed=bool(j and state==expected and j['fields'].get('action')==action and
            b.get('due')==j['due'] and b.get('expires')==j['expires'] and j['due']<=self.clock()<=j['expires'] and await self.permitted(j))
        # Compete atomically with cancel. Once this wins, the relay may dispatch: do not offer cancel.
        claimed=allowed and self.private.get(i) is j and self.clock()<=j['expires'] and self.store.change(i,expected,'restart_authorized' if is_restart else 'relay_authorized')
        if claimed:self.clear_private(i)
        return self.reply({'allowed':bool(claimed)})
    async def run(self,j):
        if not self.execution_allowed:return
        i=j['id']; phase='delivering'; receipts={}
        try:
            n=None
            if j['kind']=='promotion' and self.promo_guard:
                f=j['fields'];p=Promotion(**{**f,'kind':Kind(f['kind'])})
                if not await self.promo_guard(p,j):self.store.change(i,phase,'source_changed_no_notice');return
            if j['due']:
                fs=j['fields']; ids=j['recipients']; groups=frozenset(x for x in ids if x<0)
                n=Notice(Action(fs['action']),fs['lead_seconds'],frozenset(Audience.APPROVED_GROUPS if x<0 else Audience.ELIGIBLE_BOT_DMS for x in ids),groups,fs.get('reason_ar',''),fs.get('reason_en',''))
            for recipient in j['recipients']:
                if self.store.get(i)[0]!=phase:return
                if not await self.scope(self.actor,recipient):raise ValueError('no longer eligible')
                receipts[recipient]=await self.transport.send(recipient,j['text'])
                if not receipts[recipient]:raise ValueError('unacknowledged')
            if not n:self.store.change(i,phase,'promotion_accepted');return
            if self.clock()>j['due']-n.lead_seconds*1000:
                self.store.change(i,phase,'notice_too_late_no_action');return
            if not self.store.change(i,phase,'notice_accepted'):return
            phase='notice_accepted'
            if n.action==Action.SERVER_STOP:
                if not self.store.change(i,phase,'relay_queued'):return
                phase='relay_queued'
                result=await self.relay('queue',{k:j[k] for k in ('id','due','expires')})
                if result.get('state')!='scheduled':self.store.change(i,phase,'relay_not_scheduled');return
            next_edit=self.clock()+10000
            while self.clock()<j['due']:
                await self.sleep(max(0,min(next_edit,j['due'])-self.clock())/1000)
                if self.store.get(i)[0]!=phase:return
                now=self.clock()
                if 0<j['due']-now<=n.lead_seconds*1000:
                    remaining=max(1,math.ceil((j['due']-now)/1000))
                    for recipient, mid in receipts.items():
                        if self.store.get(i)[0]!=phase or self.clock()>=j['due']:break
                        try:
                            if await self.scope(self.actor,recipient):await self.transport.edit(recipient,mid,self.notice_text(n,j['fields'],remaining,j['due']))
                        except Exception: pass
                next_edit=self.clock()+10000
            if n.action==Action.SERVER_STOP:return
            if self.clock()>j['expires'] or not await self.permitted(j):self.store.change(i,phase,'gate_not_verified');return
            if n.action==Action.MIGRATION:self.store.change(i,phase,'notice_only_no_migration');return
            marker=self.process_id if n.action in (Action.SERVER_RESTART,Action.BOT_RESTART) else None
            if not self.store.change(i,phase,'dispatching',process_before=marker):return
            phase='dispatching'
            if n.action==Action.SERVER_RESTART and getattr(self.actions,'external_restart',False):
                result=await self.relay('restart',{k:j[k] for k in ('id','due','expires')});r=result.get('state','outcome_unknown')
                self.store.change(i,'restart_authorized',r) or self.store.change(i,phase,r)
            else:
                r=await self.actions.execute(n.action);self.store.change(i,phase,r)
        except Exception:
            fallback={'delivering':'partial_or_uncertain_notice_no_action','dispatching':'outcome_unknown','relay_queued':'queue_outcome_unknown_no_authorization'}
            self.store.change(i,phase,fallback.get(phase,'failed_no_action'))
