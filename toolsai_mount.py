"""Narrow Render mount; disabled unless every required value is configured. No secrets or live calls at import."""
import asyncio, os, uuid
from urllib.parse import urlparse
from aiohttp import ClientSession, ClientTimeout, web
from toolsai_maintenance import PanelNotices, Store
from toolsai_preview import Action, Kind

PROCESS_INSTANCE=uuid.uuid4().hex

class TelegramSender:
    def __init__(self,bot):self.bot=bot
    async def send(self,chat,text):
        r=await self.bot.send_message(chat,text,disable_web_page_preview=True,connect_timeout=4,read_timeout=4,write_timeout=4,pool_timeout=4)
        return r.message_id
    async def edit(self,chat,message,text):
        await self.bot.edit_message_text(text,chat_id=chat,message_id=message,disable_web_page_preview=True,connect_timeout=3,read_timeout=3,write_timeout=3,pool_timeout=3)

class Actions:
    external_restart=True
    def __init__(self,db,relay,restart):self.db,self.relay,self.restart=db,relay,restart
    def available(self,a):
        return a in (Action.SERVER_STOP,Action.SERVER_RESTART,Action.MIGRATION,Action.BOT_STOP,Action.BOT_START,Action.MAINTENANCE_ENTER,Action.MAINTENANCE_EXIT) or a==Action.BOT_RESTART and self.restart is not None
    async def execute(self,a):
        if a==Action.BOT_RESTART:
            self.restart()
            return 'restart_requested_not_confirmed'
        spec={Action.BOT_STOP:('stop','1'),Action.BOT_START:('stop','0'),Action.MAINTENANCE_ENTER:('maint','1'),Action.MAINTENANCE_EXIT:('maint','0')}.get(a)
        if spec is None:return 'unavailable_no_action'
        k,v=spec
        if self.db.get_setting(k,'0')==v:return 'already_in_target_state'
        self.db.set_setting(k,v)
        return 'state_readback_verified' if self.db.get_setting(k,'0')==v else 'outcome_unknown'

def postgres_store():
    # New independent transaction boundary; do not use db._PG, which retries individual SQL statements.
    import psycopg2
    def connect():
        if os.environ.get('PGHOST'):
            return psycopg2.connect(sslmode='require',connect_timeout=4)
        return psycopg2.connect(os.environ['DATABASE_URL'],sslmode='require',connect_timeout=4)
    return Store(connect,pg=True)

def mount(app,ptb_app,db,config,group_tools,panel_auth,*,restart=None):
    if os.environ.get('MAINTENANCE_V1_ENABLED')!='1':return False
    relay_base=os.environ.get('MAINTENANCE_RELAY_ORIGIN','')
    outgoing=os.environ.get('MAINTENANCE_RENDER_TO_RELAY',''); incoming=os.environ.get('MAINTENANCE_RELAY_TO_RENDER','')
    parsed=urlparse(relay_base)
    if parsed.scheme!='https' or parsed.port is not None or parsed.username or parsed.password or parsed.path not in ('','/') or parsed.params or parsed.query or parsed.fragment or parsed.hostname!='toolsai-control.tmgapp-k7q2x9.workers.dev':raise ValueError('invalid relay origin')
    if min(len(incoming),len(outgoing))<32 or incoming==outgoing:raise ValueError('independent credentials required')
    epoch=os.environ.get('MAINTENANCE_AUTH_EPOCH','')
    actor=config.OWNER_ID
    if not actor or not epoch:raise ValueError('configured operator and authorization epoch required')
    allow_dm=frozenset(int(x) for x in os.environ.get('MAINTENANCE_DM_ALLOWLIST','').split(',') if x)
    allow_groups=frozenset(int(x) for x in os.environ.get('MAINTENANCE_GROUP_ALLOWLIST','').split(',') if x)
    async def scope(uid,chat):
        if uid!=actor:return False
        if chat<0:
            if chat not in allow_groups:return False
            await group_tools.bot_check(ptb_app.bot,chat)
            await group_tools.check(ptb_app.bot,chat,actor=uid)
            return True
        # Explicit opt-in registry (initial allowlist), then ban check; Telegram send still verifies reachability.
        return chat in allow_dm and chat in db.all_user_ids()
    async def promo_guard(p,j):
        if p.kind==Kind.GROUP_LINK:
            # Only reuse an exact existing invite returned by Telegram; do not generate or replace links.
            if type(p.group_id) is not int or p.group_id>=0 or p.group_id not in allow_groups:return False
            try:
                await group_tools.bot_check(ptb_app.bot,p.group_id,'can_invite_users')
                chat=await group_tools.check(ptb_app.bot,p.group_id,actor=actor,right='can_invite_users',
                                            actor_right='can_invite_users')
                return chat.invite_link==p.link and chat.title==p.group_title
            except Exception:return False
        if p.kind not in (Kind.PLAN_CODE,Kind.PLAN_LINK):return True
        raw=p.code if p.kind==Kind.PLAN_CODE else p.link.rsplit('?start=g_',1)[-1]
        records=[r for r in db.list_codes(100) if r['code']==raw]
        return bool(records and records[0]['plan']==p.plan.lower() and records[0]['max_uses']==p.max_uses and (records[0]['secs'] or records[0]['days']*86400)==p.access_seconds)
    async def relay(op,fields):
        async with ClientSession(timeout=ClientTimeout(total=7)) as session:
            async with session.post(f'{relay_base.rstrip("/")}/maintenance-stop/{op}',json=fields,
                                    headers={'Authorization':f'Bearer {outgoing}'},allow_redirects=False) as r:
                if r.status!=200:return {'error':'unavailable'}
                return await r.json()
    async def process_probe():
        try:db.get_setting('stop','0')
        except Exception:return PROCESS_INSTANCE,False
        return PROCESS_INSTANCE,True
    s=PanelNotices(store=postgres_store(),panel_auth=panel_auth,actor=actor,scope=scope,
        transport=TelegramSender(ptb_app.bot),service_actions=Actions(db,relay,restart),relay=relay,
        gate_secret=incoming,epoch=epoch,promo_guard=promo_guard,process_probe=process_probe,process_id=PROCESS_INSTANCE,
        execution_allowed=os.environ.get("MAINTENANCE_EXECUTION_ENABLED")=="1" and os.environ.get("MAINTENANCE_V2_ENFORCE")!="1")
    s.register(app)
    async def instance(q):
        if not panel_auth(q):raise web.HTTPUnauthorized()
        id,healthy=await process_probe()
        return s.reply({'instance':id,'healthy':healthy},200 if healthy else 503)
    app.router.add_get('/api/maintenance-v1/instance',instance)
    return True
