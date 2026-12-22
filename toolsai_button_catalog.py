from __future__ import annotations
import re, secrets, sqlite3
from contextlib import closing, contextmanager
from aiohttp import web

FEATURES = {
 'home':('القائمة الرئيسية','Main menu','m:home'), 'help':('المساعدة','Help','help'),
 'chat':('دردشة الذكاء الاصطناعي','AI chat','m:chat'), 'tts':('نص إلى صوت','Text to speech','m:tts'),
 'stt':('صوت إلى نص','Speech to text','m:stt'), 'sfx':('مؤثرات صوتية','Sound effects','m:sfx'),
 'reverse':('عكس الصوت','Reverse audio','m:reverse'), 'voices':('قائمة الأصوات','Voice list','m:voices'),
 'silence':('حذف الصمت','Remove silence','m:silence'), 'voice_fx':('تغيير الصوت','Voice effects','m:vch'),
 'isolate':('عزل الصوت','Voice isolation','m:isolate'), 'separate':('فصل المسارات','Audio separation','m:separate'),
 'clone':('استنساخ الصوت','Voice cloning','m:clone'), 'dub':('دبلجة','Dubbing','m:dub'),
 'code':('مساعد البرمجة','Coding assistant','m:code'),
 'video':('إنشاء فيديو','Video editor','m:video'), 'plans':('الخطط والأسعار','Plans and prices','m:plans'),
 'gift':('تفعيل كود هدية','Redeem gift code','m:gift'), 'account':('حسابي','My account','m:acct'),
 'about':('حول البوت','About the bot','m:about'), 'lang':('اختيار اللغة','Choose language','m:lang'),
 'voice_deep':('صوت عميق','Deep voice','m:vch:deep'), 'voice_female':('صوت نسائي','Female voice effect','m:vch:female'),
 'voice_child':('صوت طفل','Child voice effect','m:vch:kid'), 'voice_robot':('صوت روبوت','Robot voice','m:vch:robot'),
 'voice_radio':('صوت الراديو','Radio voice','m:vch:radio'), 'voice_echo':('صدى الصوت','Echo voice','m:vch:echo'),
 **{f'silence_{n}':(f'حذف الصمت، النمط {n}',f'Remove silence, preset {n}',f'm:silence:{n}') for n in '1234'},
}
RESERVED = {'start','restart','menu','myid','admin','gen','grant','revoke','ban','unban','stats','user','broadcast','help','chat','tts','stt','video','gift','plans','about','lang'}

_PROVIDER = {'sfx':'sfx','voices':'elabs','clone':'clone','dub':'dub','isolate':'isolate','separate':'separate'}
_TTS_STYLES = {'normal':('عادي','Normal'),'slow':('بطيء','Slow'),'fast':('سريع','Fast'),'warm':('دافئ','Warm'),'bright':('حيوي','Bright')}

def build_features(voices, styles, video_minutes, plugins):
    out = {k:v for k,v in FEATURES.items() if k not in _PROVIDER or plugins.get(_PROVIDER[k])}
    for voice,label in voices:
        if re.fullmatch(r'[a-zA-Z]{2,3}(?:-[A-Za-z]{2,8}){1,3}-[A-Za-z0-9]+Neural',voice):
            out['tts_voice_'+voice] = ('قراءة النص: '+label, 'Text to speech: '+voice, 'v:'+voice)
    out['tts_voice_default'] = ('قراءة النص: اختيار الصوت تلقائيًا', 'Text to speech: automatic voice', 'v:auto')
    for key,(ar,en) in _TTS_STYLES.items():
        if key in styles:out['tts_style_'+key]=('أسلوب قراءة النص: '+ar,'Text to speech style: '+en,'vs:'+key)
    for d in sorted(set(video_minutes)):
        if type(d) is int and 1<=d<=30:out['video_'+str(d)]=(f'فيديو: قالب {d} دقيقة', f'Video: {d}-minute preset',f'm:vd:{d}')
    return out


def category(fid):
    if fid.startswith('tts_voice_'):return 'أصوات القراءة'
    if fid.startswith('tts_style_'):return 'أساليب القراءة'
    if fid.startswith('video'):return 'الفيديو'
    if fid.startswith(('voice_','silence_')):return 'معالجة الصوت'
    return 'الميزات الأساسية'

class Catalog:
    def __init__(self, db, features=None):self.db=db;self.features=FEATURES if features is None else features
    @contextmanager
    def query(self):
        pg=bool(self.db.DATABASE_URL)
        conn=self.db._pg_connect() if pg else sqlite3.connect(self.db.DB_PATH,timeout=5)
        if not pg:conn.row_factory=sqlite3.Row
        with closing(conn),conn,closing(conn.cursor()) as cur:
            if not pg:cur.execute('BEGIN IMMEDIATE')
            yield lambda sql,params=(): (cur.execute(sql.replace('?', '%s') if pg else sql,params),cur)[1], pg
    def init(self):
        with self.query() as (q,_):
            q('CREATE TABLE IF NOT EXISTS toolsai_custom_buttons_v2 (id TEXT PRIMARY KEY, label TEXT NOT NULL, placement TEXT NOT NULL, feature TEXT NOT NULL, alias TEXT UNIQUE)')
    def list(self):
        with self.db._c() as c: rows=c.execute('SELECT * FROM toolsai_custom_buttons_v2 ORDER BY id').fetchall()
        return [dict(r) for r in rows ]
    def targets(self, placement):return [r for r in self.list() if r['placement']==placement and r['feature'] in self.features]
    def add(self,d):
        if not isinstance(d,dict) or not {'label','placement','feature'}<=set(d)<={'label','placement','feature','alias'}:raise ValueError('invalid_button')
        label=d['label']; placement=d['placement']; feature=d['feature']; alias=d.get('alias') or None
        if not isinstance(label,str) or not 1<=len(label.strip())<=48 or any(ord(x)<32 or x in '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069' for x in label) or placement not in ('inside','commands') or not isinstance(feature,str) or feature not in self.features:
            raise ValueError('invalid_button')
        if placement=='inside' and alias:raise ValueError('unexpected_command_alias')
        if placement=='commands' and (not isinstance(alias,str) or not re.fullmatch('[a-z][a-z0-9_]{0,31}',alias) or alias in RESERVED):raise ValueError('invalid_command_alias')
        with self.query() as (q,pg):
            if pg:q('LOCK TABLE toolsai_custom_buttons_v2 IN SHARE ROW EXCLUSIVE MODE')
            rows=q('SELECT label,placement,alias FROM toolsai_custom_buttons_v2').fetchall()
            if len(rows)>=80:raise ValueError('button_limit')
            if any(r['placement']==placement and r['label'].casefold()==label.strip().casefold() for r in rows) or any(alias and r['alias']==alias for r in rows):raise ValueError('button_already_exists')
            ident=secrets.token_hex(8)
            q('INSERT INTO toolsai_custom_buttons_v2 (id,label,placement,feature,alias) VALUES (?,?,?,?,?)',(ident,label.strip(),placement,feature,alias))
        return {'id':ident,'label':label.strip(),'placement':placement,'feature':feature,'alias':alias}
    def register(self,app,guard,sync):
        async def listing(_):
            return web.json_response({'features':[{'id':k,'ar':v[0],'en':v[1],'category':category(k)} for k,v in self.features.items()],'buttons':self.list()})
        async def add(request):
            try:
                if request.content_length is None or request.content_length>2048:raise ValueError('invalid_button')
                button=self.add(await request.json())
            except ValueError as e:return web.json_response({'error':str(e)},status=400)
            state='applied'
            if button['placement']=='commands':
                try:await sync()
                except Exception:state='saved_menu_sync_unconfirmed'
            return web.json_response({'state':state,'button':button},status=201)
        app.router.add_get('/api/panel-v2/buttons',guard(listing));app.router.add_post('/api/panel-v2/buttons',guard(add))
