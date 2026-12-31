"""Official desktop CLI only. Neither a running process nor anonymous loopback read access is consent."""
import asyncio,json,os,re,subprocess,time
from pathlib import Path
from urllib.parse import urlsplit
from privacy import scrub
from platform_compat import IS_WIN,build_path,find_bin

ROOT=Path(__file__).resolve().parents[1]

def _cli():
    if os.environ.get('XIAOBAN_MAUSBOT_BIN'):
        return Path(os.environ['XIAOBAN_MAUSBOT_BIN']).expanduser()
    if IS_WIN:
        candidates=[Path(os.environ.get('LOCALAPPDATA') or Path.home()/'AppData/Local')/'Programs',
                    Path(os.environ.get('ProgramFiles') or 'C:/Program Files')]
        for base in candidates:
            script=base/'OpenMausBot/resources/server/openmausbot.js'
            if script.is_file():return script
        return script
    return Path('/Applications/OpenMausBot.app/Contents/Resources/server/openmausbot.js')

CLI=_cli()
NODE=find_bin('node',fallback='/usr/local/bin/node')
ENV=dict(HOME=str(Path.home()),PATH=build_path(),LANG='en_US.UTF-8',TERM='dumb')
if IS_WIN:
    for k in ('USERPROFILE','APPDATA','LOCALAPPDATA','SystemRoot','ComSpec','TEMP','TMP'):
        if os.environ.get(k):ENV[k]=os.environ[k]

def _local(args,timeout=.35):
    p=subprocess.run([NODE,str(CLI),*args,'--json'],timeout=timeout,env=ENV,stdin=subprocess.DEVNULL,
        capture_output=True,cwd=Path.home())
    if p.returncode:raise ValueError()
    return json.loads(p.stdout)

def ready(cfg):
    if not CLI.is_file() or not os.access(NODE,os.X_OK):return False,'未找到 OpenMausBot 官方命令'
    try:
        deadline=time.monotonic()+.43
        info=_local(['whoami'])
        if not info.get('ok') or info.get('botShell') or urlsplit(info['url']).hostname not in ('localhost','127.0.0.1','::1'):
            return False,'请切换至本机 OpenMausBot 本人工作区'
        if info['identity']['kind'] in ('none','anonymous','bot') or not set(info['session'].get('scopes',[])).intersection({'client','admin'}):
            return False,'请先用 OpenMausBot 官方 login 在桌面授权并指定专用机器人'
        bot=cfg.get('openmausbot_id','')
        if not isinstance(bot,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{8,96}',bot):
            return False,'请在设置中指定已授权的专用 openmausbot_id'
        rows=_local(['bots','--url',info['url']],max(.01,deadline-time.monotonic()))['bots']
        selected=next((x for x in rows if x.get('id')==bot),None)
        model=str((selected or {}).get('modelSelection') or '').lower()
        if not selected or not model or any(str(k).lower() in model for k in (cfg.get('blocked_gateways') or []) if k):
            return False,'请核实专用机器人及其主力模型'
        return True,'本机专用机器人已授权'
    except (OSError,KeyError,ValueError,TypeError,subprocess.TimeoutExpired):
        return False,'请启动 OpenMausBot 并检查本机登录'

async def invoke(cfg,job,folder,r,instruction,on_start,save):
    """Do not replay a send whose outcome is uncertain, even if the CLI exits."""
    from worker_cli import GUARD
    ok,why=await asyncio.to_thread(ready,cfg)
    if not ok:return 'offline',why
    target=cfg['openmausbot_id']
    url=(await asyncio.to_thread(_local,['whoami']))['url']
    if urlsplit(url).hostname not in ('localhost','127.0.0.1','::1'):return 'offline','仅允许本机桌面工作区'
    argv=[NODE,str(CLI),'run','--bot',target,'-','--json','--wait','none','--send-id',job,
          '--task',r['requested'] or 'new','--url',url]
    if (folder/'cancel').exists():return 'blocked','已停止派单。'
    prompt=instruction+'\n仅使用本次指定工作目录 '+r['cwd']+'\n'+GUARD
    proc=await asyncio.create_subprocess_exec(*argv,cwd=r['cwd'],env=ENV,stdin=-1,stdout=-1,stderr=-3)
    r['used']=True;save(folder,r)
    try:
        async with asyncio.timeout(20):data,_=await proc.communicate(prompt.encode())
        sent=json.loads(data)
        sid=sent['threadId']
        if proc.returncode or not re.fullmatch(r'[\w-]{8,96}',sid) or (r['requested'] and r['requested']!=sid):
            raise ValueError()
        r.update(session_id=sid,started=time.time())
        save(folder,r)
        await on_start(sid)
        proc=await asyncio.create_subprocess_exec(NODE,str(CLI),'wait','--thread',sid,'--url',url,'--json',
                  '--timeout','6h','--since',str(sent.get('since') or int(r['created']*1000)),cwd=r['cwd'],
                  env=ENV,stdin=-3,stdout=-1,stderr=-3)
        async with asyncio.timeout(21610):data,_=await proc.communicate()
        result=json.loads(data)
        if result.get('threadId')!=sid:raise ValueError()
        reply=scrub((result.get('reply') or {}).get('text',''))
        if result['state']=='completed' and reply and proc.returncode==0:return 'done',reply
        if result['state']=='needs-input':return 'blocked',reply or '请在 OpenMausBot 检查待确认问题。'
    except (RuntimeError,TimeoutError,TypeError,KeyError,ValueError,OSError):
        pass
    finally:
        if proc.returncode is None:
            proc.terminate();await proc.wait()
    return 'unknown','OpenMausBot 投递或完成状态待核实，未重复派单。'

def records(home,session_id,since):
    # Keep only PA-owned native receipts, never inspect unrelated bots or team history.
    import sqlite3,contextlib
    db=ROOT/'data/pa.db'
    if not db.is_file():return
    with contextlib.closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=.2)) as c:
        sql="""select id,sid,title,updated,state,body,result from jobs where kind='harness' and sid<>''
        and (json_extract(body,'$.provider')='openmausbot' or json_extract(body,'$.active_provider')='openmausbot')
        and updated>=? order by updated desc limit 100"""
        seen=set()
        for job,sid,title,updated,state,body,answer in c.execute(sql,(since/1000,)):
            if sid in seen or session_id and session_id!=sid:continue
            seen.add(sid)
            source=json.loads(body)
            cwd=source.get('cwd','')
            if re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',job):
                receipt=db.parent/'runs'/job/'receipt.json'
                try:proof=json.loads(receipt.read_bytes())
                except (OSError,ValueError):proof={}
                if proof.get('session_id')==sid and proof.get('provider')=='openmausbot':
                    cwd=proof.get('cwd',cwd)
                    state=proof.get('status',state)
            data=[('assistant',answer or ''),('user',source.get('instruction',''))]
            yield (sid,cwd,title,int(updated*1000),state,job,False,False,None,data)
