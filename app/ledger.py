"""SQLite is the authority for owner requests and receipts. All writes happen on the event loop."""
import os,time,hashlib,sqlite3,json,uuid,logging,asyncio,shutil
from pathlib import Path
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
import agenda,artifacts,brief
from brain import clean,dump,ROOT,DATA,owner_title
SH=ZoneInfo('Asia/Shanghai')
def now():return datetime.now(SH)
def fmt(ts):return datetime.fromtimestamp(ts,SH).strftime('%m-%d %H:%M')
def digest(t):return hashlib.sha256(t.encode()).hexdigest()[:26]
def day0(d):return datetime.fromisoformat(d).replace(tzinfo=SH).timestamp()
def ident():return uuid.uuid4().hex[:10]
def short(text,n=120):return ' '.join(clean(text).split())[:n]
log=logging.getLogger('ledger')
class Ledger:
 def __init__(self,db=DATA/'pa.db'):
    self.dbfile=Path(db);agenda.DB=self.dbfile
    with agenda.db():pass
    self.db=sqlite3.connect(db,timeout=3,isolation_level=None)
    self.db.row_factory=sqlite3.Row
    self.db.executescript('''
    PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS messages(
      id TEXT PRIMARY KEY, platform TEXT, mid TEXT, ts REAL, role TEXT, text TEXT, status TEXT,
      file TEXT, sha TEXT, ticket TEXT, version INTEGER, attempts INTEGER DEFAULT 0, due REAL DEFAULT 0,
      last_try REAL, receipt_at REAL, UNIQUE(platform,mid));
    CREATE TABLE IF NOT EXISTS ordered_delivery(id TEXT PRIMARY KEY,parent TEXT);
    CREATE TABLE IF NOT EXISTS mirrors(id TEXT PRIMARY KEY,parent TEXT,receipt_required INTEGER);
    CREATE INDEX IF NOT EXISTS mirror_parent ON mirrors(parent);
    CREATE INDEX IF NOT EXISTS msg_time ON messages(ts);
    CREATE INDEX IF NOT EXISTS outbox ON messages(status,due);
    CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,kind TEXT,state TEXT,created REAL,updated REAL,
      platform TEXT,ref TEXT,title TEXT,body TEXT,version INTEGER DEFAULT 1,sid TEXT DEFAULT '',result TEXT DEFAULT '');
    CREATE INDEX IF NOT EXISTS active_jobs ON jobs(state);
    CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT,ts REAL);
    CREATE TABLE IF NOT EXISTS facts(id TEXT PRIMARY KEY,kind TEXT,text TEXT,source TEXT,ts REAL);
    CREATE VIRTUAL TABLE IF NOT EXISTS lookup USING fts5(id UNINDEXED,text, tokenize='trigram');
    CREATE TABLE IF NOT EXISTS audit(ts REAL,kind TEXT,name TEXT,elapsed REAL,error TEXT);
    CREATE TABLE IF NOT EXISTS actions(
      ref TEXT, fingerprint TEXT, tool TEXT, state TEXT, ts REAL, receipt TEXT DEFAULT '',
      PRIMARY KEY(ref,fingerprint));
    CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,ts REAL,category TEXT,sid TEXT,detail TEXT,done INTEGER);
    ''')
    self.wake=asyncio.Event()
 def sql(self,s,*a):return self.db.execute(s,a)
 def rows(self,s,*a):return [dict(r) for r in self.sql(s,*a)]
 def row(self,s,*a):return next(iter(self.rows(s,*a)),None)
 def transaction(self):
    from contextlib import contextmanager
    @contextmanager
    def tx():
        self.sql('BEGIN IMMEDIATE')
        try:yield
        except BaseException:self.sql('ROLLBACK');raise
        else:self.sql('COMMIT')
    return tx()
 def set(self,key,value):self.sql("insert or replace into state values(?,?,?)",key,dump(value),time.time())
 def get(self,key,default=None):
    r=self.row('select value from state where key=?',key)
    return json.loads(r['value']) if r else default
 def audit(self,kind,name,elapsed=0,error=''):
    self.sql('insert into audit values(?,?,?,?,?)',time.time(),kind,name,elapsed,error)
 def fact(self,kind,text,source,ts=None,key=None):
    t=short(text,500)
    if len(t)<3 or '已隐藏' in t:return
    k=key or digest(kind+t)
    self.sql('insert or replace into facts values(?,?,?,?,?)',k,kind,t,source,ts or time.time())
    self.sql('delete from lookup where id=?',k);self.sql('insert into lookup values(?,?)',k,t)
 def facts(self,q,limit=5):
    import re
    words=set(re.findall('[a-zA-Z0-9_.-]{3,}',q[:300]))
    for s in re.findall('[\u4e00-\u9fff]{3,}',q[:180]):
        words.update(s[i:i+3] for i in range(len(s)-2))
    refs=[]
    if words:
        phrase=' OR '.join('"'+w+'"' for w in sorted(words)[:64])
        refs=self.rows('select f.* from facts f join lookup on lookup.id=f.id where lookup match ? order by rank,f.ts desc limit ?',phrase,limit)
    if not refs and q.strip():refs=self.rows('select * from facts where instr(lower(text),lower(?))>0 order by ts desc limit ?',q[:80],limit)
    return refs
 def ingest(self,platform,mid,text,ts,role='user',live=False):
    if platform not in ('feishu','weixin') or not mid or role not in ('assistant','user'):return False
    key='in.'+digest(platform+mid)
    if role=='assistant' and self.row("select 1 from messages where platform=? and text=? and role='assistant' and abs(ts-?)<120 and status in ('sent','sending','unknown','pending')",platform,text,ts):return False
    text=clean(text)[:48000]
    if not text:return False
    # A history lookup may reach the DB before a delayed live event or REST backfill.
    if live and role=='user' and self.sql("""update messages set text=?,ts=?,status='received'
        where id=? and platform=? and mid=? and role='user' and status='history'""",text,ts,key,platform,mid).rowcount:
        return True
    return self.sql('insert or ignore into messages(id,platform,mid,ts,role,text,status) values(?,?,?,?,?,?,?)',
               key,platform,mid,ts,role,text,'received' if live and role=='user' else 'history').rowcount==1
 def history(self,platform='',query='',date='',limit=24,skip=''):
    params=[skip];cond="id<>? and status in ('history','received','processing','processed','sent')"
    if date:
        t=day0(date);cond+=' and ts>=? and ts<?';params+=[t,t+86400]
    if platform:cond+=' and platform=?';params+=[platform]
    if query:cond+=' and instr(lower(text),lower(?))>0';params+=[query]
    return self.rows("select id,platform,ts,role,text from messages where "+cond+" order by ts desc,rowid desc limit ?",*params,min(int(limit),200))[::-1]
 def job(self,i):return self.row('select * from jobs where id=?',i)
 def create(self,kind,platform,ref,title,body,state='queued',key=None):
    i=key or ident();t=time.time()
    self.sql('insert into jobs(id,kind,state,created,updated,platform,ref,title,body) values(?,?,?,?,?,?,?,?,?)',i,kind,state,t,t,platform,ref,short(title),dump(body))
    return i
 def mark(self,i,state,result='',sid=''):
    self.sql("update jobs set state=?,updated=?,result=?,sid=case when ?='' then sid else ? end where id=?",state,time.time(),clean(result)[:5000],sid,sid,i)
 def supersede(self,i,state='paused'):
    self.sql('update jobs set version=version+1,state=?,updated=? where id=?',state,time.time(),i)
    self.sql("update messages set status='cancelled' where ticket=? and status='pending'",i)
    self.sql("""update messages set status='cancelled' where status in ('waiting','pending')
              and id in (select mirrors.id from mirrors join messages p on p.id=mirrors.parent where p.ticket=?)""",i)
 def queue(self,key,text,platform='feishu',file=None,ticket=None,ver=None,sha=None):
    if platform not in ('feishu','weixin'):raise ValueError()
    if file:platform='feishu'
    txt=clean(brief.plain(text) or text) if platform=='weixin' else clean(text)
    if not txt:raise ValueError('空消息')
    key=str(uuid.uuid5(uuid.NAMESPACE_URL,'xiaoban/'+key))
    old=self.row('select status from messages where id=?',key)
    if not old:
        self.sql("insert into messages(id,platform,ts,role,text,status,file,sha,ticket,version) values(?,?,?,'assistant',?,'pending',?,?,?,?)",
                 key,platform,time.time(),txt,str(file) if file else None,sha,ticket,ver)
        self.wake.set()
    return key
 def report(self,key,text,*,origin='feishu',title='',files=(),ticket=None,ver=None,
            urgent=False,force_feishu=False,summary_limit=380):
    """Mirror after confirmed primary delivery; urgent short alerts can send in parallel."""
    from contextlib import nullcontext
    import channels
    text=clean(text) or ('附件　'+Path(files[0][0]).name if files else '')
    if not text:raise ValueError('空消息')
    full=bool(force_feishu or files or len(text)>600)
    platform='feishu' if full or urgent else origin
    mirror=platform=='feishu' and (urgent or origin=='weixin')
    if self.get('weixin')=='未配置':
        platform='feishu';mirror=False
    stale=self.get('weixin') in (channels.REFRESH,channels.LOGIN)
    with nullcontext() if self.db.in_transaction else self.transaction():
        msgid=str(uuid.uuid5(uuid.NAMESPACE_URL,'xiaoban/'+key+'/0'))
        if self.row('select 1 from messages where id=?',msgid):return msgid
        if stale and (mirror or platform=='weixin'):
            platform='feishu';mirror=False
            text+='\n'+self._wx_hint()
        ids=[]
        for n,part in enumerate(brief.chunks(text)):
            ids.append(self.queue(key+'/'+str(n),part,platform,ticket=ticket,ver=ver))
        for n,(path,sha,_) in enumerate(files):
            ids.append(self.queue(key+'/file/'+str(n),'[文件] '+Path(path).name,file=path,sha=sha,ticket=ticket,ver=ver))
        last=ids[-1]
        if not ticket:
            for prev,step in zip(ids,ids[1:]):self.sql('insert into ordered_delivery values(?,?)',step,prev)
        if mirror:
            msg=brief.preview(title,text,summary_limit,bool(files)) if full else brief.clip(brief.plain(text) or text,summary_limit)
            wx=self.queue(key+'/short',msg,'weixin')
            self.sql("insert into mirrors values(?,?,?)",wx,last,int(full))
            if full:self.sql("update messages set status='waiting' where id=?",wx)
        return msgid
 def _wx_hint(self):
    import channels
    return channels.LOGIN if self.get('weixin')==channels.LOGIN else brief.REFRESH_NOTE
 def _stop_mirrors(self,key):
    self.sql("""update messages set status='cancelled' where status in ('waiting','pending')
              and id in (select id from mirrors where parent=?)""",key)
 def ready(self,key):
    r=self.row('select * from messages where id=?',key)
    if not r or r['status']!='pending':return
    if not r['ticket']:
        prev=self.row("select status from messages where id=(select parent from ordered_delivery where id=?)",key)
        if prev and prev['status']!='sent':
            if prev['status'] in ('cancelled','failed'):
                self.sql("update messages set status='cancelled' where id=?",key)
                self._stop_mirrors(key)
            return
    if r['ticket']:
        j=self.job(r['ticket'])
        if j and j['state']=='delivery_check' and j['version']==r['version']:return
        if not j or j['version']!=r['version'] or j['state'] not in ('delivering','active'):
            self.sql("update messages set status='cancelled' where id=?",key)
            self._stop_mirrors(key)
            return
        if self.row("select 1 from messages where ticket=? and version=? and rowid<(select rowid from messages where id=?) and status<>'sent'",r['ticket'],r['version'],key):return
        if self.row("select 1 from messages where role='user' and status in ('received','processing') and ts>? and id<>? and ts>?",j['created'],j['ref'],time.time()-55):return
    return r
 def receipt(self,r,mid):
    with self.transaction():
        t=time.time()
        self.sql("delete from messages where platform=? and mid=? and role='assistant' and status='history'",r['platform'],mid)
        self.sql("update messages set status='sent',ts=?,receipt_at=?,mid=? where id=?",t,t,mid,r['id'])
        if r['ticket'] and not self.row("select 1 from messages where ticket=? and version=? and status<>'sent'",r['ticket'],r['version']):
            job=self.job(r['ticket'])
            final='partial' if job and json.loads(job['body']).get('outcome')=='partial' else 'delivered'
            self.sql("update jobs set state=?,updated=? where id=? and state='delivering' and version=?",final,t,r['ticket'],r['version'])
        self.sql("""update messages set status='pending' where status='waiting'
                 and id in (select id from mirrors where parent=? and receipt_required=1)""",r['id'])
        self.wake.set()
 def failure(self,r,safe=False):
    key=r['id'];attempt=r['attempts']+1
    retry=safe or (r['platform']=='feishu' and time.time()-r['ts']<3200)
    if r['platform']=='weixin':
        mirror=self.row('select * from mirrors where id=?',key)
        if mirror:
            self.sql("update messages set status=? where id=?",'failed' if safe else 'unknown',key)
            if safe:
                hint=self._wx_hint()
                if not self.sql("update messages set text=text||char(10)||? where id=? and status='pending' and file is null",hint,mirror['parent']).rowcount:
                    self.queue('wx-refresh/'+str(now().date()),hint)
            return
        if safe:
            self.sql("update messages set platform='feishu',status='pending',due=0,text=text||char(10)||? where id=?",self._wx_hint(),key)
            return
    state='pending' if retry and attempt<7 else ('failed' if safe else 'unknown')
    self.sql('update messages set status=?,due=? where id=?',state,time.time()+min(300,2**attempt*3),key)
    if state in ('failed','unknown'):
        if state=='failed':self._stop_mirrors(key)
        if r['ticket']:self.sql("update jobs set state='delivery_check' where id=? and version=?",r['ticket'],r['version'])
        if r['file']:self.queue('failed/'+key,f'{owner_title()}，'+Path(r['file']).name+' 暂时没拿到发送回执，文件已保留，我会等核实后再发。')
        elif r['platform']=='weixin':self.queue('unknown/'+key,'微信没拿到回执，改在这里提醒你。\n'+r['text'])
 async def deliver(self,r):
    import channels
    key=r['id']
    if r['file']:
        try:
            p=Path(r['file'])
            if p.resolve()!=p or hashlib.sha256(p.read_bytes()).hexdigest()!=r['sha']:raise ValueError()
        except Exception:
            self.sql("update messages set status='failed' where id=?",key)
            self._stop_mirrors(key)
            if r['ticket']:self.sql("update jobs set state='delivery_check',updated=? where id=? and version=?",time.time(),r['ticket'],r['version'])
            self.queue('filefail/'+key,owner_title()+'，附件 '+p.name+' 在发送前发生了变化，已保留正文，未发这份附件。');return
    if not self.ready(key):return
    self.sql("update messages set status='sending',attempts=attempts+1,last_try=? where id=?",time.time(),key)
    try:
        mid=await asyncio.to_thread(channels.send,r['platform'],key,r['text'],r['file'])
        if not mid:raise RuntimeError()
        self.receipt(r,mid)
    except Exception as e:
        self.audit('delivery',r['platform'],0,type(e).__name__)
        if r['platform']=='weixin' and str(e) in (channels.REFRESH,channels.LOGIN):self.set('weixin',str(e))
        self.failure(r,getattr(e,'safe_retry',False))
 async def outbox(self):
    while True:
        self.wake.clear()
        try:
            pending=self.rows("select id from messages where status='pending' and due<=? order by rowid limit 50",time.time())
            batch={}
            for item in pending:
                r=self.ready(item['id'])
                if r:batch.setdefault(r['platform'],r)
            if batch:
                await asyncio.gather(*(self.deliver(r) for r in batch.values()));continue
        except Exception as e:log.error('outbox %s',type(e).__name__)
        try:await asyncio.wait_for(self.wake.wait(),1.5)
        except TimeoutError:pass
 async def reconcile(self):
    import channels
    inflight=self.rows("select * from messages where status in ('sending','unknown')")
    remote=[]
    if any(r['platform']=='feishu' for r in inflight):
        try:remote=await asyncio.to_thread(channels.recent,100)
        except Exception:pass
    for r in inflight:
        found=[m for m in remote if m['role']=='assistant' and m['platform']==r['platform'] and
               r['last_try']-2<=m['ts']<=r['last_try']+90 and
               (m['text']==r['text'] or r['file'] and Path(r['file']).name in m['text'])
               and not self.row("select 1 from messages where mid=? and status='sent'",m['mid'])]
        if len(found)==1:
            if r['ticket']:self.sql("update jobs set state='delivering' where id=? and state='delivery_check' and version=?",r['ticket'],r['version'])
            self.receipt(r,found[0]['mid'])
        elif r['status']=='sending':self.failure(r)
 def snapshot(self,i,base,name,after=0):
    data,info=artifacts.inspect(base,name,after)
    sha=hashlib.sha256(data).hexdigest()
    folder=ROOT/'work/delivery'/(i+'-'+sha[:12])
    folder.mkdir(parents=True,exist_ok=True)
    target=folder/Path(name).name
    if target.exists():
        if target.is_symlink() or target.read_bytes()!=data:raise ValueError()
    else:
        with target.open('xb') as f:f.write(data);f.flush();os.fsync(f.fileno())
        target.chmod(0o400)
    return str(target),sha,info
