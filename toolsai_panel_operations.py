from __future__ import annotations
import asyncio, hashlib, hmac, io, json, logging, re, secrets, shutil, time, unicodedata, wave
from contextlib import closing, contextmanager
import sqlite3
from aiohttp import web
from toolsai_group_policy import PanelGroups, GroupDenied
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter

log=logging.getLogger("toolsai.panel_notices")

REMOTE = {'server_stop', 'server_restart', 'server_update'}
LABELS = {
 'server_stop':('إيقاف خادم البوت','stopping the bot server'),
 'server_restart':('إعادة تشغيل خادم البوت','restarting the bot server'),
 'server_update':('تحديث خادم البوت','updating the bot server'),
 'bot_stop':('إيقاف البوت','stopping the bot'), 'bot_start':('تشغيل البوت','starting the bot'),
 'bot_restart':('إعادة تشغيل البوت','restarting the bot'),
 'maintenance_on':('تفعيل وضع الصيانة','enabling maintenance mode'),
 'maintenance_off':('إنهاء وضع الصيانة','ending maintenance mode'),
 'pause_on':('إيقاف البوت مؤقتًا','pausing the bot'), 'pause_off':('إنهاء الإيقاف المؤقت','unpausing the bot'),
 'lock_on':('قفل البوت','locking the bot'), 'lock_off':('فتح البوت','unlocking the bot'),
 'code_create':('إنشاء كود اشتراك','creating a subscription code'),
 'code_delete':('حذف كود اشتراك','deleting a subscription code'),
}

EDITABLE={'server_stop','server_restart','bot_start'}
DELAYABLE={'server_stop','server_restart'}
MAX_DELAY=900
SOUND_SLOTS={'countdown':3, 'execution':12}
SOUND_UPLOAD_LIMIT=512*1024
SOUND_REVISION=re.compile(r'[0-9a-f]{32}')

async def normalize_sound(data,limit):
    if data.startswith(b'RIFF') and data[8:12]==b'WAVE': fmt='wav'
    elif len(data)>=12 and data[4:8]==b'ftyp': fmt='mov'
    elif data.startswith(b'OggS'): fmt='ogg'
    elif data.startswith(b'ID3') or len(data)>2 and data[0]==255 and data[1]&224==224: fmt='mp3'
    else:raise ValueError('unsupported_notice_audio')
    binary=shutil.which('ffmpeg')
    if not binary:raise RuntimeError('notice_audio_unavailable')
    source=['-enable_drefs','0','-i','cache:pipe:0'] if fmt=='mov' else ['-i','pipe:0']
    proc=await asyncio.create_subprocess_exec(binary,'-v','error','-nostdin','-protocol_whitelist','pipe,cache',
        '-threads','1','-f',fmt,*source,'-map','0:a:0','-vn','-sn','-dn','-t',str(limit+1),
        '-ar','16000','-ac','1','-c:a','pcm_s16le','-f','s16le','pipe:1',
        stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
    try:
        pcm,_=await asyncio.wait_for(proc.communicate(data),6)
    finally:
        if proc.returncode is None:
            try:proc.kill()
            except ProcessLookupError:pass
            await proc.wait()
    if proc.returncode!=0 or not 1600<=len(pcm):raise ValueError('unsupported_notice_audio')
    if len(pcm)>limit*32000:raise ValueError('notice_audio_too_long')
    result=io.BytesIO()
    with wave.open(result,'wb') as out:
        out.setparams((1,2,16000,0,'NONE','not compressed'));out.writeframes(pcm)
    return result.getvalue(),len(pcm)*1000//32000


def arabic_ok(text):
    return not any(ch.isalpha() and 'ARABIC' not in unicodedata.name(ch,'') for ch in text)

def notice_text(op, reason_ar, custom='', seconds=0):
    ar=LABELS[op][0]
    timing=f'خلال {seconds} ثانية من قبول تيليجرام كل التنبيهات' if seconds else 'بعد قبول تيليجرام كل التنبيهات'
    introduction=f'تنبيه من تولز أي آي: سيتم {ar} {timing}.'
    return introduction+f'\nالسبب: {reason_ar or "إصلاحات روتينية"}.'+('\n'+custom if custom else '')

def reply(data,status=200):return web.json_response(data,status=status,headers={'Cache-Control':'no-store'})

class NoticeReceipts:
    def __init__(self,db):self.db=db
    @contextmanager
    def query(self):
        pg=bool(self.db.DATABASE_URL)
        conn=self.db._pg_connect() if pg else sqlite3.connect(self.db.DB_PATH,timeout=5)
        with closing(conn),conn,closing(conn.cursor()) as cur:
            yield lambda sql,args=(): (cur.execute(sql.replace('?', '%s') if pg else sql,args),cur)[1]
    def init(self):
        with self.query() as q:
            q('CREATE TABLE IF NOT EXISTS toolsai_notice_receipt_v2 (id TEXT PRIMARY KEY, state TEXT NOT NULL, expires BIGINT NOT NULL)')
            q('CREATE TABLE IF NOT EXISTS toolsai_notice_lease_v2 (slot INTEGER PRIMARY KEY, id TEXT NOT NULL, expires BIGINT NOT NULL)')
            q("CREATE TABLE IF NOT EXISTS toolsai_notice_preferences_v2 (action TEXT PRIMARY KEY, active INTEGER NOT NULL, custom TEXT NOT NULL, lead INTEGER NOT NULL, revision BIGINT NOT NULL)")
            binary='BYTEA' if self.db.DATABASE_URL else 'BLOB'
            q(f'CREATE TABLE IF NOT EXISTS toolsai_notice_sounds_v1 (slot TEXT PRIMARY KEY, revision TEXT NOT NULL, duration_ms INTEGER NOT NULL, data {binary} NOT NULL)')
            for op in LABELS:q('INSERT INTO toolsai_notice_preferences_v2(action,active,custom,lead,revision) VALUES (?,1,?,0,0) ON CONFLICT(action) DO NOTHING',(op,''))
    def sound_versions(self):
        with self.query() as q:
            rows=q('SELECT slot,revision,duration_ms FROM toolsai_notice_sounds_v1').fetchall()
            unpacked=(tuple(row.values()) if isinstance(row,dict) else row for row in rows)
            return {slot:{'revision':revision,'duration_ms':duration} for slot,revision,duration in unpacked if slot in SOUND_SLOTS}
    def sound_data(self,slot,revision):
        with self.query() as q:
            row=q('SELECT data FROM toolsai_notice_sounds_v1 WHERE slot=? AND revision=?',(slot,revision)).fetchone()
            return bytes(row['data'] if isinstance(row,dict) else row[0]) if row else None
    def save_sound(self,slot,expected,data,duration):
        revision=secrets.token_hex(16)
        with self.query() as q:
            if expected:
                changed=q('UPDATE toolsai_notice_sounds_v1 SET revision=?,duration_ms=?,data=? WHERE slot=? AND revision=?',
                          (revision,duration,data,slot,expected)).rowcount
            else:
                changed=q('INSERT INTO toolsai_notice_sounds_v1 VALUES (?,?,?,?) ON CONFLICT(slot) DO NOTHING',
                          (slot,revision,duration,data)).rowcount
        return {'revision':revision,'duration_ms':duration} if changed==1 else None
    def preference(self,op):
        with self.query() as q:
            row=q('SELECT active,custom,lead,revision FROM toolsai_notice_preferences_v2 WHERE action=?',(op,)).fetchone()
            if row is None:raise RuntimeError('missing_notice_preference')
            return tuple(row.values()) if isinstance(row,dict) else tuple(row)
    def customize(self,op,body):
        if op not in LABELS or not isinstance(body,dict) or set(body)!={'enabled','text','delay_seconds','revision'}:raise ValueError('invalid_notice_settings')
        active,text,lead,rev=(body[k] for k in ('enabled','text','delay_seconds','revision'))
        if type(active) is not bool or not isinstance(text,str) or type(lead) is not int or type(rev) is not int or rev<0:raise ValueError('invalid_notice_settings')
        text=text.strip()
        if len(text)>600 or (text and op not in EDITABLE) or not 0<=lead<=MAX_DELAY or (lead and op not in DELAYABLE):raise ValueError('invalid_notice_settings')
        if not arabic_ok(text):raise ValueError('arabic_reason_required')
        with self.query() as q:
            changed=q('UPDATE toolsai_notice_preferences_v2 SET active=?,custom=?,lead=?,revision=revision+1 WHERE action=? AND revision=?',(int(active),text,lead,op,rev)).rowcount==1
        return changed
    def claim(self,ident,op,revision):
        with self.query() as q:
            # Serialize committing an effect with concurrent edits to its notice type.
            row=q('SELECT active,revision FROM toolsai_notice_preferences_v2 WHERE action=?'+(' FOR UPDATE' if self.db.DATABASE_URL else ''),(op,)).fetchone()
            if row is None:return False
            active,rev=(row['active'],row['revision']) if isinstance(row,dict) else row
            if active!=1 or rev!=revision:return False
            return q("UPDATE toolsai_notice_receipt_v2 SET state='dispatching' WHERE id=? AND state='notices_accepted' AND expires>=? AND EXISTS (SELECT 1 FROM toolsai_notice_preferences_v2 WHERE action=? AND active=1 AND revision=?)",(ident,int(time.time()),op,revision)).rowcount==1
    def reserve(self,ident,expires):
        with self.query() as q:
            # One operation across processes, including when a provider response is uncertain.
            if q('SELECT 1 FROM toolsai_notice_receipt_v2 WHERE id=?',(ident,)).fetchone():return False
            acquired=q('INSERT INTO toolsai_notice_lease_v2 VALUES (1,?,?) ON CONFLICT(slot) DO UPDATE SET id=excluded.id, expires=excluded.expires WHERE toolsai_notice_lease_v2.expires<?',(ident,expires,int(time.time()))).rowcount==1
            if not acquired:return False
            inserted=q("INSERT INTO toolsai_notice_receipt_v2 VALUES (?,'notifying',?) ON CONFLICT(id) DO NOTHING",(ident,expires)).rowcount==1
            if not inserted:q('DELETE FROM toolsai_notice_lease_v2 WHERE slot=1 AND id=?',(ident,))
            return inserted
    def release(self,ident):
        with self.query() as q:q('DELETE FROM toolsai_notice_lease_v2 WHERE slot=1 AND id=?',(ident,))
    def advance(self,ident,old,new):
        with self.query() as q:return q('UPDATE toolsai_notice_receipt_v2 SET state=? WHERE id=? AND state=? AND expires>=?',(new,ident,old,int(time.time()))).rowcount==1
    def get(self,ident):
        with self.query() as q:
            row=q('SELECT state,expires FROM toolsai_notice_receipt_v2 WHERE id=?',(ident,)).fetchone()
        if not row:return None
        try:return (row['state'],row['expires'])
        except (IndexError,TypeError):return tuple(row)
    def purge(self):
        with self.query() as q:q('DELETE FROM toolsai_notice_receipt_v2 WHERE expires<?',(int(time.time())-86400,))

class PanelOperations:
    def __init__(self,db,bot,*,enabled,remote,restart,gate_secret,remote_ready=None,sleep=asyncio.sleep,delay=asyncio.sleep):
        self.db,self.bot=db,bot
        self.enabled,self.remote,self.restart,self.gate_secret=enabled,remote,restart,gate_secret
        self.sleep=sleep;self.delay=delay;self.remote_ready=remote_ready;self.groups=PanelGroups(bot,db.has_active_group)
        self.store=NoticeReceipts(db);self.drafts={};self.jobs={};self.running=set();self.upload_lock=asyncio.Lock()

    def private_signature(self, users, groups):
        return hashlib.sha256(json.dumps([users,groups],separators=(',',':')).encode()).hexdigest()

    async def audience(self):
        # Registered, non-deleted accounts, including users Telegram may reject. No silent exclusions.
        with self.db._c() as c:
            users=sorted({int(r['id']) for r in c.execute('''SELECT u.id FROM users u LEFT JOIN toolsai_user_controls s ON s.uid=u.id WHERE u.id>0 AND COALESCE(s.deleted,0)=0''').fetchall()})
        potential = sorted({int(r['chat_id']) for r in self.db.list_chats(active_only=True) if int(r['chat_id'])<0 and r['gtype'] in ('group','supergroup')})
        if len(users)+len(potential)>5000:raise ValueError('audience_requires_larger_batch')
        if not potential:return users,[],0
        sem=asyncio.Semaphore(8)
        async def check(cid):
            async with sem:
                if not self.db.has_active_group(cid):raise ValueError('group_removed')
                chat=await self.bot.get_chat(cid)
                if chat.id != cid or chat.type not in ('group','supergroup'):raise ValueError('wrong_group_type')
                member=await self.bot.get_chat_member(cid,me.id)
                return cid if member.status in ('administrator','creator') else None
        async def verify():
            nonlocal me
            me=await self.bot.get_me()
            tasks=[asyncio.create_task(check(cid)) for cid in potential]
            try:return await asyncio.gather(*tasks)
            finally:
                for t in tasks:
                    if not t.done():t.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
        me=None
        try: verified=await asyncio.wait_for(verify(),12)
        except Exception as e:raise ValueError('group_authority_unverified') from e
        groups=[cid for cid in verified if cid is not None]
        return users,groups,len(potential)-len(groups)

    def validate_target(self,op,fields):
        if op=='code_delete':
            with self.db._c() as c:
                if not c.execute('SELECT 1 FROM codes WHERE code=?',(fields['code'].upper(),)).fetchone():raise ValueError('code_no_longer_exists')
        if op=='bot_restart' and self.restart is None:raise ValueError('action_unavailable')

    def prune(self):
        now=int(time.time())
        for d in (self.drafts,self.jobs):
            for k in tuple(d):
                if d[k]['expires']<now and k not in self.running:d.pop(k,None)
        self.store.purge()

    async def preview(self,body):
        if not isinstance(body,dict) or not {'action'}<=set(body)<={'action','reason_ar','reason_en','fields'}:raise ValueError('invalid_review')
        op=body['action']; fields=body.get('fields',{}); a=body.get('reason_ar',''); e=body.get('reason_en','')
        if not isinstance(op,str) or op not in LABELS or not isinstance(fields,dict) or any(not isinstance(x,str) or len(x)>180 or '\n' in x or '\r' in x for x in (a,e)):
            raise ValueError('invalid_review')
        if not arabic_ok(a):raise ValueError('arabic_reason_required')
        if op=='code_create':
            if set(fields)!={'plan','seconds','uses'} or fields['plan'] not in ('plus','pro') or type(fields['seconds']) is not int or not 60<=fields['seconds']<=31536000 or type(fields['uses']) is not int or not 1<=fields['uses']<=100:raise ValueError('invalid_code')
        elif op=='code_delete':
            if set(fields)!={'code'} or not isinstance(fields['code'],str) or not re.fullmatch(r'[A-Za-z0-9-]{1,40}',fields['code']):raise ValueError('invalid_code')
            fields={'code':fields['code'].upper()}
        elif fields:raise ValueError('invalid_review')
        self.validate_target(op,fields)
        self.prune()
        if len(self.drafts)>=50:raise ValueError('too_many_previews')
        users,groups,excluded=await self.audience()
        active,custom,lead,revision=self.store.preference(op)
        ident=secrets.token_hex(16); expire=int(time.time())+180
        preview={'id':ident,'action':op,'label':LABELS[op][0],'fields':fields,'notice':notice_text(op,a.strip(),custom,lead),
                 'notice_type_enabled':bool(active),'delay_seconds':lead,
                 'users':len(users),'groups':len(groups),'groups_without_bot_admin':excluded,'notices_enabled':self.enabled(),
                 'expires':expire}
        self.drafts[ident]={'preview':preview,'audience':self.private_signature(users,groups),'expires':expire,'revision':revision,'reason_ar':a.strip() or 'إصلاحات روتينية'}
        return preview

    async def confirm(self, body):
        if not self.enabled():return reply({'error':'maintenance_locked'},409)
        if not isinstance(body,dict) or set(body)!={'id','review'} or not isinstance(body['id'],str):return reply({'error':'invalid_review'},400)
        ident=body['id']; draft=self.drafts.get(ident)
        if not draft or draft['expires']<time.time() or json.dumps(draft['preview'],sort_keys=True)!=json.dumps(body['review'],sort_keys=True):return reply({'error':'exact_review_required'},409)
        if self.running:return reply({'error':'another_operation_in_progress'},409)
        preview=draft['preview']; total=preview['users']+preview['groups']
        active,_,_,rev=self.store.preference(preview['action'])
        if not active:return reply({'error':'notice_type_disabled'},409)
        if rev!=draft['revision']:return reply({'error':'notice_settings_changed'},409)
        if not total:return reply({'error':'no_eligible_recipients'},409)
        self.validate_target(preview['action'],preview['fields'])
        if self.running or not self.enabled():return reply({'error':'maintenance_locked_or_busy'},409)
        timeout=int(time.time())+max(300,min(1800,total*3))+preview['delay_seconds']
        if not self.store.reserve(ident,timeout):return reply({'error':'another_operation_in_progress'},409)
        job={'expires':timeout,'action':preview['action'],'accepted':0,'required':total,'state':'notifying','revision':rev}
        try:
            versions=self.store.sound_versions()
        except Exception:
            log.warning('notice_sound_unavailable')
            versions={}
        job['audio']={'reason_ar':draft['reason_ar'],'label':preview['label'],
                      'versions':{k:v['revision'] for k,v in versions.items()}}
        self.jobs[ident]=job; self.running.add(ident);self.drafts.pop(ident,None)
        task=asyncio.create_task(self.run(ident,preview,draft['audience'])); job['task']=task
        return reply({'id':ident,'state':'notifying'},202)

    async def run(self,ident,preview,audience_hash):
        job=self.jobs[ident];op=preview['action']; phase='notifying'
        def still_allowed():
            active,_,_,revision=self.store.preference(op)
            return self.enabled() and active and revision==job['revision']
        def end(new):
            if self.store.advance(ident,phase,new):
                job['state']=new
                return
            # A gate response can cross a timeout. Never report no action unless
            # the receipt was actually closed before the gate could claim it.
            current=self.store.get(ident)
            if current and current[0]=='dispatching':
                self.store.advance(ident,'dispatching','provider_outcome_unknown')
                job['state']='provider_outcome_unknown'
            elif current and current[0] in ('notifying','waiting','notices_accepted') and current[1]<time.time():
                job['state']='interrupted_no_action'
            else:job['state']='status_unconfirmed'
        try:
            try: users,groups,excluded=await self.audience()
            except Exception: end('audience_unverified_no_action');return
            if not still_allowed():end('notice_settings_changed_no_action');return
            if audience_hash!=self.private_signature(users,groups) or excluded!=preview['groups_without_bot_admin']:
                end('audience_changed_no_action');return
            try:self.validate_target(op,preview['fields'])
            except ValueError: end('target_unavailable_no_action');return
            if op in REMOTE and self.remote_ready is not None and not await self.remote_ready():
                end('remote_unavailable_no_action');return
            failures={}
            def rejected(kind, reason=None):
                failures[kind]=failures.get(kind,0)+1
                job['notice_failures']=dict(failures)
                if reason:
                    reasons=job.setdefault('notice_failure_reasons',{})
                    reasons[reason]=reasons.get(reason,0)+1
                log.warning('notice_failure action=%s kind=%s accepted=%d required=%d',
                            op,reason or kind,job['accepted'],job['required'])
            for cid in (*users,*groups):
                if not still_allowed():end('notice_settings_changed_no_action');return
                if int(time.time())>job['expires']:
                    end('notice_incomplete_no_action'); return
                try:
                    if cid<0:await asyncio.wait_for(self.groups.check(cid,'message'),8)
                    elif not self.db.has_user(cid):raise ValueError('user_no_longer_registered')
                    sent=await asyncio.wait_for(self.bot.send_message(cid,preview['notice'],disable_web_page_preview=True),12)
                    if not getattr(sent,'message_id',None):raise RuntimeError('not_accepted')
                except (Forbidden, BadRequest) as exc:
                    msg=str(exc).casefold()
                    unreachable=next((reason for needle,reason in (
                        ('chat not found','chat_not_found'), ('bot was blocked by the user','bot_blocked'),
                        ('user is deactivated','user_deactivated'), ("bot can't initiate conversation with a user",'bot_cannot_initiate'))
                        if needle in msg), None)
                    if cid>0 and unreachable:
                        rejected('unreachable_user',unreachable)
                        # A definite refusal cannot count as acceptance, even if
                        # the remaining recipients accept this conditional notice.
                        continue
                    rejected('telegram_rejected');end('notice_incomplete_no_action');return
                except RetryAfter:
                    rejected('rate_limited');end('notice_incomplete_no_action');return
                except (NetworkError, TimeoutError):
                    rejected('telegram_outcome_unknown');end('notice_incomplete_no_action');return
                except (GroupDenied,ValueError):
                    rejected('recipient_changed');end('notice_incomplete_no_action');return
                except Exception:
                    rejected('unexpected');end('notice_incomplete_no_action');return
                job['accepted']+=1
                await self.sleep(0.06)  # Telegram pacing, not a user countdown or launch delay.
            if failures:
                end('notice_incomplete_no_action');return
            lead=preview['delay_seconds']
            if lead:
                if not still_allowed():end('notice_settings_changed_no_action');return
                if not self.store.advance(ident,'notifying','waiting'):
                    end('interrupted_no_action');return
                phase='waiting';job['state']='waiting';job['not_before_ms']=time.time_ns()//1_000_000+lead*1000;job['not_before']=job['not_before_ms']//1000
                await self.delay(lead)
                if not still_allowed():end('notice_settings_changed_no_action');return
                if op in REMOTE and self.remote_ready is not None and not await self.remote_ready():
                    end('remote_unavailable_after_notice_no_action');return
            try: stable=await self.audience()
            except Exception: end('audience_unverified_no_action');return
            if not still_allowed():end('notice_settings_changed_no_action');return
            if stable!=(users,groups,preview['groups_without_bot_admin']):
                end('audience_changed_no_action');return
            try:self.validate_target(op,preview['fields'])
            except ValueError: end('target_unavailable_no_action');return
            if not self.store.advance(ident,phase,'notices_accepted'):
                end('notice_incomplete_no_action');return
            phase='notices_accepted';job['state']=phase
            if op in REMOTE:
                # Gate atomically consumes the receipt. The provider may accept without completing.
                result=await self.remote(op,ident)
                prior=self.store.get(ident)
                if prior and prior[0]=='dispatching':phase='dispatching'
                end('provider_requested' if result=='accepted' and phase=='dispatching' else 'provider_rejected' if result=='rejected' and phase=='dispatching' else 'provider_outcome_unknown' if phase=='dispatching' else 'gate_refused_no_action')
            else:
                if not self.enabled():end('gate_refused_no_action');return
                if not self.store.claim(ident,op,job['revision']):
                    end('gate_refused_no_action');return
                phase='dispatching'
                details=await self.apply_local(op,preview['fields']);job['result']=details
                end('applied' if op!='bot_restart' else 'provider_requested')
        except asyncio.CancelledError:
            end('interrupted_no_action' if phase in ('notifying','waiting') else 'provider_outcome_unknown');raise
        except Exception:
            reported=self.store.get(ident)
            if reported and reported[0]=='dispatching':phase='dispatching'
            end('notice_incomplete_no_action' if phase=='notifying' else 'provider_outcome_unknown' if phase=='dispatching' else 'gate_refused_no_action')
        finally:
            try:
                if job['state'] in ('applied','provider_rejected','notice_incomplete_no_action','audience_unverified_no_action','audience_changed_no_action','target_unavailable_no_action','gate_refused_no_action','interrupted_no_action','remote_unavailable_no_action','remote_unavailable_after_notice_no_action','notice_settings_changed_no_action'):
                    self.store.release(ident)
            finally:
                self.running.discard(ident);job.pop('task',None)

    async def apply_local(self,op,fields):
        switches={'maintenance_on':('maint','1'),'maintenance_off':('maint','0'),'bot_stop':('stop','1'),'bot_start':('stop','0'),
                  'pause_on':('pause','1'),'pause_off':('pause','0'),'lock_on':('lock','1'),'lock_off':('lock','0')}
        if op in switches:
            k,v=switches[op]; self.db.set_setting(k,v)
            if self.db.get_setting(k)!=v:raise RuntimeError('not_verified')
            return {'verified':True}
        if op=='code_create':
            out=self.db.make_codes(fields['plan'],0,1,max_uses=fields['uses'],secs=fields['seconds'])
            code=out[0] if isinstance(out[0],str) else out[0]['code']
            with self.db._c() as c:
                verified=c.execute('SELECT 1 FROM codes WHERE code=? AND plan=? AND secs=? AND max_uses=?',(code,fields['plan'],fields['seconds'],fields['uses'])).fetchone()
            if not verified:raise RuntimeError('not_verified')
            return {'code':code,'link':f'https://t.me/tools_ai_pro_bot?start=g_{code}'}
        if op=='code_delete':
            deleted=self.db.delete_code(fields['code'])
            with self.db._c() as c:
                if c.execute('SELECT 1 FROM codes WHERE code=?',(fields['code'],)).fetchone():raise RuntimeError('not_verified')
            return {'deleted':bool(deleted)}
        if op=='bot_restart' and self.restart is not None:
            self.restart(); return {'requested':True}
        raise RuntimeError('unknown_operation')

    async def gate(self,request):
        want='Bearer '+self.gate_secret
        if len(self.gate_secret)<32 or not hmac.compare_digest(want,request.headers.get('Authorization','')):
            return reply({'allowed':False},401)
        if not self.enabled():return reply({'allowed':False})
        if request.content_length is None or request.content_length>1024:return reply({'allowed':False},400)
        try:body=await request.json()
        except (ValueError, web.HTTPException):return reply({'allowed':False},400)
        if not isinstance(body,dict) or set(body)!={'id','action'} or not isinstance(body['id'],str):return reply({'allowed':False},400)
        job=self.jobs.get(body['id']); action=body['action']
        permitted=bool(job and isinstance(action,str) and action in REMOTE and action==job['action'] and job['accepted']==job['required'])
        return reply({'allowed':permitted and self.enabled() and self.store.claim(body['id'],action,job['revision'])})

    async def cleanup(self,_app):
        tasks=[x['task'] for x in self.jobs.values() if 'task' in x]
        for t in tasks:t.cancel()
        if tasks:await asyncio.gather(*tasks,return_exceptions=True)
        self.jobs.clear();self.drafts.clear()

    def register(self,app,guard):
        self.store.init()
        async def capabilities(_):return reply({'notices':'enabled' if self.enabled() else 'locked','no_countdown':True})
        async def readiness(_):
            if not self.enabled():return reply({'ready':False,'notices':'locked'})
            ready=bool(self.remote_ready and await self.remote_ready())
            return reply({'ready':ready,'notices':'enabled'},200 if ready else 503)
        async def parse(request):
            if request.content_length is None or request.content_length>8192:raise ValueError('invalid_review')
            return await request.json()
        def row(op):
            enabled,text,lead,rev=self.store.preference(op)
            return {'action':op,'label':LABELS[op][0],'enabled':bool(enabled),'text':text,'delay_seconds':lead,
                    'revision':rev,'can_edit_text':op in EDITABLE,'can_set_delay':op in DELAYABLE,'max_delay_seconds':MAX_DELAY}
        async def preferences(_):return reply({'types':[row(op) for op in LABELS]})
        async def preference_update(request):
            op=request.match_info['action']
            try: changed=self.store.customize(op,await parse(request))
            except ValueError as e:return reply({'error':e.args[0] if e.args else 'invalid_notice_settings'},400)
            if not changed:return reply({'error':'notice_settings_changed'},409)
            return reply({'type':row(op)})
        async def preview(request):
            try:return reply({'review':await self.preview(await parse(request))})
            except ValueError as e:return reply({'error':e.args[0] if e.args and isinstance(e.args[0],str) else 'invalid_review'},400)
        async def confirm(request):
            try:return await self.confirm(await parse(request))
            except ValueError:return reply({'error':'could_not_verify_audience'},409)
        async def status(request):
            ident=request.match_info['id']; record=self.store.get(ident)
            if not record:return reply({'error':'operation_not_found'},404)
            job=self.jobs.get(ident)
            if not job:
                shown='provider_outcome_unknown' if record[0]=='dispatching' else ('interrupted_no_action' if record[1]<time.time() else 'status_unconfirmed') if record[0] in ('notifying','waiting','notices_accepted') else record[0]
                return reply({'state':shown})
            info={k:v for k,v in job.items() if k in ('state','action','accepted','required','result','not_before','not_before_ms','notice_failures','notice_failure_reasons','audio')}
            info['server_now_ms']=time.time_ns()//1_000_000
            return reply(info)
        async def sounds(_):
            data=self.store.sound_versions()
            return reply({'slots':{k:{'max_seconds':v,**data.get(k,{})} for k,v in SOUND_SLOTS.items()},
                          'max_upload_bytes':SOUND_UPLOAD_LIMIT})
        async def sound_get(request):
            slot=request.match_info['slot']; revision=request.match_info['revision']
            if slot not in SOUND_SLOTS or not SOUND_REVISION.fullmatch(revision):return reply({'error':'notice_audio_not_found'},404)
            data=self.store.sound_data(slot,revision)
            if data is None:return reply({'error':'notice_audio_not_found'},404)
            return web.Response(body=data,content_type='audio/wav',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
        async def sound_put(request):
            slot=request.match_info['slot']; expected=request.headers.get('X-Notice-Audio-Revision','')
            if slot not in SOUND_SLOTS or expected and not SOUND_REVISION.fullmatch(expected):return reply({'error':'invalid_notice_audio'},400)
            if request.content_length is None or not 1<=request.content_length<=SOUND_UPLOAD_LIMIT:
                return reply({'error':'notice_audio_size'},413)
            if self.upload_lock.locked():return reply({'error':'notice_audio_busy'},409)
            async with self.upload_lock:
                try:
                    data,duration=await normalize_sound(await asyncio.wait_for(request.read(),9),SOUND_SLOTS[slot])
                except ValueError as e:return reply({'error':str(e)},400)
                except (TimeoutError,RuntimeError,OSError):return reply({'error':'notice_audio_unavailable'},503)
                saved=self.store.save_sound(slot,expected,data,duration)
            if not saved:return reply({'error':'notice_audio_changed'},409)
            return reply({'slot':slot,**saved})
        p='/api/panel-v2/operations'
        app.router.add_get(p+'/capabilities',guard(capabilities))
        app.router.add_get(p+'/readiness',guard(readiness))
        app.router.add_get(p+'/preferences',guard(preferences))
        app.router.add_get(p+'/sounds',guard(sounds))
        app.router.add_get(p+'/sounds/{slot}/{revision}',guard(sound_get))
        app.router.add_put(p+'/sounds/{slot}',guard(sound_put))
        app.router.add_post(p+'/preferences/{action}',guard(preference_update))
        app.router.add_post(p+'/preview',guard(preview))
        app.router.add_post(p+'/confirm',guard(confirm))
        app.router.add_get(p+'/status/{id}',guard(status))
        app.router.add_post(p+'/gate',self.gate)
        app.on_cleanup.append(self.cleanup)
