"""Sidecar bridge for the installed Antigravity agentapi. No credential collection."""
from pathlib import Path
import asyncio, contextlib, hashlib, http.client, json, os, re, secrets, sqlite3, subprocess, sys, tempfile, time
from platform_compat import IS_WIN, is_owned_by_me, is_private_mode, lock_file, open_lock_file
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT/'data'
RUNS = DATA/'runs'
WORK = ROOT/'work/antigravity'
BRAIN = Path.home()/'.gemini/antigravity/brain'
AGENT = Path.home()/'.gemini/antigravity/bin'/('agentapi.exe' if IS_WIN else 'agentapi')
BEAT = DATA/'agy-heartbeat'
UUID = re.compile(r'[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}',re.I)
WAIT = 150
OFF = 'Antigravity 尚未接单。请在 Automations 启用「小伴 · Antigravity 派单」，点 Run Now 或等一分钟，再重新派单。'

def _write(path, doc):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, encoding='utf-8', delete=False) as out:
        json.dump(doc, out, ensure_ascii=False)
        out.flush()
        os.fsync(out.fileno())
    os.replace(out.name, path)

def ready():
    try:
        return (AGENT.is_file() and BEAT.is_file() and not BEAT.is_symlink() and
                is_owned_by_me(BEAT.stat(), effective=True) and 0 <= time.time()-BEAT.stat().st_mtime < 110)
    except OSError:
        return False

def _base(job):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', job): raise ValueError('跟单号无效。')
    base = RUNS/job
    if base.resolve()!=base: raise ValueError('跟单目录无效。')
    return base

def _order(job,auto=False):
    """The sidecar never accepts instructions from a user-owned work directory."""
    with contextlib.closing(sqlite3.connect((DATA/'pa.db').as_uri()+'?mode=ro',uri=True)) as db:
        row=db.execute("""SELECT j.body,j.version,j.created FROM jobs j JOIN messages m ON m.id=j.ref
        WHERE j.id=? AND j.kind='harness' AND j.state IN ('active','running')
        AND m.role='user' AND m.platform IN ('feishu','weixin') AND m.platform=j.platform
        AND m.status IN ('processing','processed') AND m.mid IS NOT NULL""",(job,)).fetchone()
    if not row: raise ValueError('原委托已结束，未投递。')
    body=json.loads(row[0])
    if auto:
        if body.get('provider','auto')!='auto' or body.get('session_id') or body.get('cwd'):
            raise ValueError('不是新建的自动派单。')
    elif body.get('provider') not in ('antigravity','agy'): raise ValueError('委托来源不匹配。')
    if not 0 <= time.time()-row[2] < (21600 if auto else WAIT): raise ValueError('派单已过期，未重发。')
    return body,row[1]

def _identity(body):
    return hashlib.sha256(json.dumps(body,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def _status(sid):
    """Only from the app-injected environment. No socket discovery or credential export."""
    addr=os.environ.get('ANTIGRAVITY_LS_ADDRESS','')
    if not re.fullmatch(r'(localhost|127[.]0[.]0[.]1|\[::1\]):[0-9]{1,5}',addr) or not UUID.fullmatch(sid):return ''
    address,port=addr.rsplit(':',1)
    req=http.client.HTTPConnection(address.strip('[]'),int(port),timeout=4)
    try:
        req.request('POST','/product.v1.ConversationService/GetConversation',
                    json.dumps({'conversationId':sid}),{'Content-Type':'application/json',
                    'Connect-Protocol-Version':'1','x-antigravity-csrf-token':os.environ['ANTIGRAVITY_CSRF_TOKEN']})
        response=req.getresponse()
        if response.status!=200:return ''
        doc=json.loads(response.read(256*1024))
        obj=doc.get('conversation',doc)
        if obj.get('id')==sid:return obj.get('state',{}).get('runState','')
    except (OSError,KeyError,TypeError,ValueError,http.client.HTTPException):pass
    finally:req.close()
    return ''

def _heartbeat():
    if not os.environ.get('ANTIGRAVITY_LS_ADDRESS') or not os.environ.get('ANTIGRAVITY_CSRF_TOKEN') or not os.access(AGENT,os.X_OK):
        raise SystemExit('需要由 Antigravity Automations 运行。')
    _write(BEAT, {'at': time.time()})

@contextlib.contextmanager
def _lock(folder):
    with open_lock_file(folder/'agy.lock') as stream:
        lock_file(stream, blocking=True)
        yield

def _load(folder):
    p=folder/'antigravity.json'
    st=p.stat()
    if p.is_symlink() or not is_owned_by_me(st) or not is_private_mode(st, 0o077):raise ValueError()
    return json.loads(p.read_bytes())

def _end(folder,r,status,text):
    r.update(status=status,text=text[:6000],ended=time.time())
    if status=='done':
        import workers
        r['files']=workers._files(r)
    _write(folder/'receipt.json',r)
    return r

def _logs(sid):
    if not UUID.fullmatch(sid):return
    for name in ('transcript_full.jsonl','transcript.jsonl'):
        p=BRAIN/sid/'.system_generated/logs'/name
        if p.resolve()!=p or not p.is_file():continue
        st=p.stat()
        if st.st_nlink==1 and is_owned_by_me(st, effective=True):yield p

def _response(r):
    """A receipt must match this exact request in a user step. Never use latest by date."""
    from antigravity_read import _visible
    marker=r['marker']
    target=r.get('requested') or r.get('session_id')
    ids=[target] if target else [p.name for p in BRAIN.iterdir() if UUID.fullmatch(p.name)]
    for sid in ids:
        for p in _logs(sid):
            if p.stat().st_mtime < r['created']-2:continue
            hit=False
            answer=''
            for role,body in _visible(p):
                if role=='user':
                    if hit:break
                    hit=marker in body
                elif hit and role=='assistant' and body.strip():
                    answer=body.strip()
            if hit:return sid,answer
    return '',''

def _consume(folder):
    from privacy import scrub
    with _lock(folder):
        if (folder/'cancel').exists() or (folder/'receipt.json').exists() or (folder/'claimed').exists():return
        r=_load(folder)
        try:
            body,v=_order(folder.name,r.get('auto',False))
            if (r['version']!=v or r['identity']!=_identity(body) or r['requested']!=body.get('session_id','') or
                    not 0 <= time.time()-r['created']<WAIT):raise ValueError()
            sid=r['requested']
            if sid and not next(_logs(sid),None):raise ValueError()
            instruction=body['instruction']
            if not instruction.strip() or len(instruction)>24000 or scrub(instruction)!=instruction:raise ValueError()
            if body.get('files'):instruction+='\n约定文件 '+json.dumps(body['files'],ensure_ascii=False)
            prompt=instruction+'\n本轮标识 '+r['marker']+'，请勿复述。\n只处理本地任务，禁止读取凭据、对外发送、发布、部署、修改服务器或破坏性删改。'
            if not sid:prompt+='\n本次工作目录为 '+r['cwd']+'，仅在此目录操作。'
            if body.get('files') or body.get('send_files'):prompt+='\n在最终答复列出产物路径，由小伴负责交付。'
            args=(['send-message','--as-user','--model=pro',sid,prompt] if sid else
                  ['new-conversation','--model=pro','--title='+str(body['title']).replace('\n',' ')[:80],'--',prompt])
        except (ValueError,KeyError,TypeError):
            _end(folder,r,'blocked','委托已变化、过期或缺少有效会话，未投递。')
            return
        # Mark first. After a crash, resolve using the transcript, never run agentapi twice.
        with (folder/'claimed').open('xb') as out:
            out.write(b'1');out.flush();os.fsync(out.fileno())
    try:
        result=subprocess.run([str(AGENT),*args],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL,timeout=20)
        if result.returncode:(folder/'unverified').touch(mode=0o600)
    except (OSError,subprocess.TimeoutExpired):
        (folder/'unverified').touch(mode=0o600)

def recover(job_id):
    from privacy import scrub
    folder=_base(job_id)
    with _lock(folder):
        receipt=folder/'receipt.json'
        if receipt.exists():return json.loads(receipt.read_bytes())
        r=_load(folder)
        if (folder/'cancel').exists():return _end(folder,r,'blocked','本地跟踪已取消。')
        age=time.time()-r['created']
        if not (folder/'claimed').exists():
            if age>WAIT:return _end(folder,r,'blocked','Antigravity 派单未在期限内领取，已撤销。')
            return r
        sid,answer=_response(r)
        if sid:
            if not r['session_id']:
                r.update(session_id=sid,started=time.time())
                _write(folder/'antigravity.json',r)
            if answer and (folder/'idle.json').is_file():
                proof=json.loads((folder/'idle.json').read_bytes())
                if proof=={'sid':sid,'answer':_identity(answer)}:
                    return _end(folder,r,'done',scrub(answer.replace(r['marker'],'')))
        if not r['session_id'] and (folder/'unverified').exists() and age>WAIT-30:
            return _end(folder,r,'unknown','Antigravity 未确认收件，请检查 Automations 的 Runs，未重复派单。')
        if (not r['session_id'] and age>WAIT+30) or age>21600:
            return _end(folder,r,'unknown','Antigravity 未返回可核实的本轮记录，未重复派单。')
        return r

def cancel(job_id):
    folder=_base(job_id)
    with _lock(folder):
        (folder/'cancel').touch(mode=0o600)
        if (folder/'claimed').exists():
            return dict(stopped=False,reason='已停止跟踪，Antigravity 已领取的任务须在原会话中停止。')
        return dict(stopped=True,reason='已撤销尚未领取的派单。')

async def run(job_id,provider,cwd,session_id,instruction,on_start,*,auto=False):
    from workers import RISK
    from privacy import scrub
    folder=_base(job_id)
    def blocked(reason):return dict(status='blocked',provider='antigravity',session_id='',text=reason,files=[])
    if folder.exists() and (not auto or (folder/'antigravity.json').exists()):
        return await asyncio.to_thread(recover,job_id) if (folder/'antigravity.json').exists() else blocked('跟踪单已使用。')
    if not ready():return blocked(OFF)
    if provider not in ('antigravity','agy') or not instruction.strip() or RISK.search(instruction) or scrub(instruction)!=instruction:
        return blocked('请通过小伴单独确认高风险操作。')
    if session_id and not next(_logs(session_id),None):return blocked('找不到目标 Antigravity 会话。')
    try:body,ver=_order(job_id,auto)
    except (ValueError,KeyError):return blocked('找不到有效的主人私聊委托。')
    if body.get('session_id','')!=session_id or not instruction.startswith(body['instruction']):return blocked('委托与会话不匹配，未执行。')
    project=WORK/job_id
    if not session_id and cwd and Path(cwd).expanduser() not in (WORK, project):
        return blocked('Antigravity 新任务使用小伴专用工作区。请留空目录，或指定原会话续跑。')
    if project.resolve()!=project:return blocked('工作区路径异常。')
    project.mkdir(mode=0o700,parents=True,exist_ok=True)
    folder.mkdir(mode=0o700,parents=True,exist_ok=auto)
    if auto:
        if (folder/'cancel').exists() or (folder/'claimed').exists():return blocked('任务已取消或已领取。')
        old=folder/'receipt.json'
        if old.exists():
            import workers
            if not workers._retryable(json.loads(old.read_bytes())):return blocked('已有执行记录，不能重复派单。')
            old.rename(folder/'before-agy.json')
    r=dict(auto=auto,provider='antigravity',status='running',requested=session_id,session_id='',version=ver,identity=_identity(body),
           marker='ZZAGY-'+secrets.token_hex(12),text='',files=[],cwd=str(project),created=time.time())
    _write(folder/'antigravity.json',r)
    # PA's four-second recovery loop will observe the real conversation and handle final delivery.
    return r

def _verify(folder):
    if (folder/'cancel').exists() or (folder/'receipt.json').exists() or not (folder/'claimed').exists():return
    r=_load(folder)
    if time.time()-r['created']>21600:return
    sid,answer=_response(r)
    if not sid or not answer:return
    state=_status(sid)
    if state=='RUN_STATE_IDLE':
        _write(folder/'idle.json',{'sid':sid,'answer':_identity(answer)})
    elif not state and not (folder/'idle.json').exists() and time.time()-r['created']>240:
        with _lock(folder):
            if not (folder/'receipt.json').exists():
                _end(folder,r,'unknown','已看到 Antigravity 原会话回复，但暂不能确认本轮已完成，请在原会话核对。')

if __name__=='__main__':
    if sys.argv[1:]!=['--sidecar']:raise SystemExit(2)
    os.umask(0o077)
    sys.path.insert(0,str(ROOT/'app'))
    _heartbeat()
    for path in RUNS.glob('*/antigravity.json'):
        try:
            if path.parent==_base(path.parent.name) and not (path.parent/'receipt.json').exists():
                _consume(path.parent)
                _verify(path.parent)
        except (OSError,ValueError,KeyError,TypeError,sqlite3.Error):
            print('派单状态暂无法核对，没有重新提交。',file=sys.stderr)
