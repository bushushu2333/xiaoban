"""Read desktop activity and supervise local CLI runs. Business state belongs to pa.db.
Each private spool contains a durable native CLI receipt and a transient events stream.
No PA database writes, message delivery or secondary task scheduler in this module.
"""
import asyncio, json, os, re, secrets, sqlite3, subprocess, tempfile, time
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote

import alert_info as alerts, harness, watch, worker_cli as cli
from privacy import scrub
from artifacts import relative
from private_config import Stop
from platform_compat import IS_WIN, is_owned_by_me, kill_pid_tree, popen_group_kwargs
import harness_router as router
from harness_router import harness_health

HOME=Path.home()
ROOT=Path(__file__).resolve().parents[1]
RUNS=ROOT/'data/runs'
WORK=ROOT/'work'
HOOKS=ROOT/'data/signals/queue'
FINISHED={'completed','interrupted','failed','cancelled','error','idle'}
LIVE={}
STARTING={}
RATE=re.compile(r'(?i)\b(?:429|502|503|529)\b|rate.limit|overloaded|insufficient_quota|usage.limit|余额不足|额度.*用完|限流')
DENIED=re.compile(r'(?i)operation not permitted|permission denied|sandbox.*denied|沙箱.{0,10}拒绝.{0,10}(读取|访问)')
RISK=re.compile(r'(?i)\b(?:git\s+push|git\s+reset\s+--hard|rm\s+-(?:rf|fr)|scp\s|rsync\s|DROP\s+(?:DATABASE|TABLE)|gh\s+pr\s+create|kubectl\s+apply)\b|(?:清空|删除|覆盖|重启|部署到|写入)(?:全部|所有|生产|线上|正式站)|(?:群发|发邮件给|公开发布)')

def _provider(name):
    val=str(name or '').lower().strip()
    return {'claude code':'claude','claude-code':'claude','agy':'antigravity','mausbot':'openmausbot'}.get(val,val)

def _row(r):
    return dict(**({'desktop_visible':r['desktop_visible']} if 'desktop_visible' in r else {}),id=r['session_id'],session_id=r['session_id'],provider=r['provider'],title=alerts.topic(r['title']) or r['title'][:46],
                cwd=scrub(r['cwd']),status=r['status'],ts=r['_ts']/1000,turn_id=r['turn_id'],read_only=harness.read_only(r['provider']))

def sessions(query='',limit=10,provider=''):
    """Catalog lookup only. Explicit body searches are handled by read()."""
    limit=min(50,max(1,int(limit)))
    key=_provider(provider)
    terms=[x.strip().casefold() for x in query.split('|') if x.strip()][:12]
    if len(terms)==1 and _provider(terms[0]) in harness.NAMES:
        key=_provider(terms.pop())
    rows,errors=harness._rows(key)
    if errors and not rows:raise RuntimeError('、'.join(errors))
    found=[]
    for row in rows:
        if row['archived']:continue
        meta=(row['title']+' '+row['cwd']).casefold()
        if terms and not any(t in meta for t in terms):continue
        found.append(_row(row))
        if len(found)==limit:break
    return found

def latest(item):
    """Small, timestamped status, never raw shell output or inferred success."""
    sid=item.get('session_id')
    if not sid:return
    detail=harness.read(sid,'',item['provider'],limit=1)
    if len(detail['sessions'])!=1:return
    row=detail['sessions'][0]
    for k in ('updated_at','latest_output','recent_tools','latest_command','desktop_visible'):
        if k in row:item[k]=row[k]

def read(provider='',session_id='',query='',limit=6,offset=0,fulltext=False):
    provider=_provider(provider)
    if not (session_id or query):
        return harness.list_sessions(provider,limit,offset)
    out=harness.read(session_id,query,provider,limit,offset,mode='fulltext' if fulltext else 'task')
    for row in out['sessions']:row['id']=row['session_id']
    return out

def _event(e,info,reason=''):
    name,ask,answer=info
    title=alerts.topic(name) or alerts.topic(ask) or watch.phrase(e.get('project'))
    state={'turn_completed':'done','turn_failed':'failed','key_result':'key'}[e['status']]
    text=reason or watch.phrase(answer,100,result=True)
    if state=='failed':text='本轮失败，'+(reason or '未取得错误详情，请查看原会话')
    if not title or not text or text==title:return
    return dict(id=e['id'],provider=_provider(e['assistant']),session_id=e['session_id'],turn_id=e['turn_id'],
                title=title,text=text,kind=state,urgent=state!='done',ts=e['ts'])

def _hooks(since):
    byapp={}
    for p in HOOKS.glob('*.json'):
        try:
            st=p.lstat()
            if p.is_symlink() or not is_owned_by_me(st) or st.st_mtime<since or st.st_size>16384:continue
            e=json.loads(p.read_bytes())
            app=e.get('assistant')
            ts=datetime.fromisoformat(e['time'].replace('Z','+00:00')).timestamp()
            if e.get('status') not in alerts.WAIT or app not in watch.PATHS or ts<since:continue
            if app not in byapp:
                rows,_=harness._rows(_provider(app))
                byapp[app]={alerts.session_key(app,r['session_id']):r for r in rows if not r['archived']}
            r=byapp[app].get(e.get('session_key'))
            if not r or r['status'] in FINISHED:continue
            if e.get('turn_key') and r['provider']=='codex' and alerts._key(app,r['session_id'],r['turn_id'])!=e['turn_key']:continue
            title=alerts.topic(r['title']) or alerts.topic(e.get('project'))
            reason=alerts._brief(e.get('reason'),72)
            if not title or not reason:continue
            auth=e['status']=='waiting_approval'
            yield dict(id=e['id'],provider=r['provider'],session_id=r['session_id'],turn_id=r['turn_id'],
                       title=title,text=('等你授权，' if auth else '等你拍板，')+reason,
                       kind='approval' if auth else 'question',urgent=True,ts=ts)
        except (KeyError,ValueError,TypeError,OSError):continue

def events(since):
    lo,hi=int(since*1000),int(time.time()*1000)
    result=list(_hooks(since))
    for app in watch.PATHS:
        try:
            with watch.source(HOME,app) as db:
                for e in watch.completed(HOME,app,lo,hi):
                    args=db,e['session_id'],e['turn_id']
                    info=(watch._codex if app=='Codex' else watch._zcode)(*args)
                    reason=alerts.failure(db,app,*args[1:]) if e['status']=='turn_failed' else ''
                    if event:=_event(e,info,reason):result.append(event)
        except (OSError,sqlite3.Error,ValueError,TypeError):continue
    for e,sid,info in watch._claude(HOME,lo,hi):
        if event:=_event(e,info):result.append(event)
    return sorted(result,key=lambda e:e['ts'])

def _folder(job):
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,100}',str(job)):raise ValueError('跟单号无效。')
    return RUNS/str(job)

def _save(folder,r):
    with tempfile.NamedTemporaryFile(dir=folder,mode='w',encoding='utf-8',delete=False) as f:
        json.dump(r,f,ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,folder/'receipt.json')

def _files(r):
    """Only explicit references to this round's artifacts. Delivery independently validates bytes."""
    cwd=Path(r['cwd'])
    body=unquote(r['text'])
    out=[]
    dirs=[cwd]
    for depth in range(6):
        nxt=[]
        for d in dirs[:24]:
            try:
                for p in d.iterdir():
                    path=str(p.relative_to(cwd))
                    if p.name.startswith('.') or p.is_symlink() or path not in body:continue
                    if p.is_dir():nxt.append(p)
                    elif p.is_file() and p.stat().st_mtime>=r['created']:
                        try:relative(cwd,path)
                        except ValueError:continue
                        out.append(str(p))
            except OSError:continue
        dirs=nxt
        if not dirs:break
    return out[:8]

def _outcome(status,text):
    if status!='done':return status,text
    body,_,line=text.rstrip().rpartition('\n')
    state=line.strip().strip('`').strip()
    if state in ('ZZ_STATUS=done','ZZ_STATUS=blocked','ZZ_STATUS=partial','ZZ_STATUS=failed'):
        if not body.strip():return 'response','助手未提供可验证的输出，未重复执行。'
        return state.split('=',1)[1],body.rstrip()
    # CLI exit 0 only proves that a reply was generated.
    return 'response',text

def _finish(folder,r,status,text):
    status,text=_outcome(status,text or '')
    r.update(status=status,text=scrub(text)[:6000],ended=time.time())
    if (folder/'cancel').is_file():r.update(status='blocked',text='已取消自动交付。')
    if r['status'] in ('done','partial'):r.update(files=_files(r))
    # A normal TemporaryDirectory exits cleanly. After a process crash, remove only
    # the worker's private ephemeral ZCode credentials, never owner config.
    if r.get('provider') in ('zcode','opencode'):
        for temp in folder.glob('tmp*/auth.json'):
            if temp.is_symlink() or temp.parent.is_symlink():continue
            temp.unlink(missing_ok=True)
            try:temp.parent.rmdir()
            except OSError:pass
    _save(folder,r)
    (folder/'stream').unlink(missing_ok=True)
    return r

def _brief_reply(text):
    text=scrub(text)
    return text if len(text)<=6100 else text[:6000]+'\n…\n'+text[-75:]

def _consume(f,r):
    while True:
        offset=f.tell()
        raw=f.readline()
        if not raw:return
        if not raw.endswith(b'\n'):
            f.seek(offset)
            return
        try:e=json.loads(raw)
        except ValueError:
            if raw.strip():r['bad_stream']=True
            continue
        if not isinstance(e,dict):
            r['bad_stream']=True
            continue
        kind=e.get('type')
        if 'tool' in str(kind) or kind in ('command_execution','file_change'):r['used']=True
        if r.get('provider')=='opencode':
            part=e.get('part') or {}
            if kind=='step_start' and not r.get('started'):
                sid=e.get('sessionID','')
                if not cli.ID.fullmatch(sid) or (r.get('requested') and sid!=r['requested']):raise RuntimeError('OpenCode 会话不一致')
                r.update(session_id=sid,started=time.time(),turn_id=part.get('messageID',''))
            if kind=='step_finish' and part.get('reason')=='stop':r['finished']=True
            if kind=='text':r['text']=_brief_reply(part.get('text') or '')
            if kind=='error':r['error']=scrub(str((e.get('error') or {}).get('data',{}).get('message') or '执行中断'))[:200]
            continue
        if kind=='thread.started':
            r['thread']=e.get('thread_id')
            r['thread_time']=time.time()
        if kind=='turn.started' or (kind=='system' and e.get('subtype')=='init'):
            sid=r.get('thread') or e.get('session_id') or e.get('sessionId')
            if not isinstance(sid,str) or not cli.ID.fullmatch(sid) or (r['requested'] and sid!=r['requested']):
                raise RuntimeError('会话回执不匹配。')
            r.update(session_id=sid,turn_id=e.get('turnId') or e.get('turn_id') or '',started=time.time())
        item=e.get('item') or {}
        if kind=='item.completed' and item.get('type')=='agent_message':
            r['text']=_brief_reply(item.get('text') or '')
        elif kind=='result':
            body=e.get('result') or e.get('response') or r['text']
            if isinstance(body,dict):body=body.get('text') or ''
            r.update(finished=not e.get('is_error') and not e.get('error'),text=_brief_reply(body))
            if not r['finished']:r['error']=r['text'] or e.get('subtype','')
        elif kind in ('turn.completed','turn.finished'):
            r.update(finished=True,text=_brief_reply(e.get('text') or r['text']))
        elif kind in ('turn.failed','turn.error','error'):
            payload=e.get('payload') or {}
            err=e.get('error') or e.get('message') or (payload.get('error') if isinstance(payload,dict) else None)
            r['error']=scrub((err.get('message') if isinstance(err,dict) else err) or '执行中断')[:500]
        elif kind in ('assistant','text','message','message.completed'):
            msg=e.get('message') or e
            if not isinstance(msg,dict) or msg.get('role','assistant')!='assistant':continue
            content=msg.get('content') or msg.get('text')
            if isinstance(content,list) and any(x.get('type')=='tool_use' for x in content if isinstance(x,dict)):r['used']=True
            if isinstance(content,(str,list)) and (text:=harness._text(content)):r['text']=_brief_reply(text)
        if item.get('type') in ('tool_call','command_execution','file_change','mcp_tool_call','collab_tool_call'):r['used']=True

def _target(provider,session_id,cwd,job,title=''):
    default=WORK/str(job) if session_id or cwd else router.workspace(job,title)
    row={}
    if session_id:
        allowed=bool(re.fullmatch(r'[a-zA-Z0-9_-]{8,96}',session_id)) if provider=='openmausbot' else bool(cli.ID.fullmatch(session_id))
        if not allowed:raise ValueError('请给出完整会话编号。')
        rows,_=harness._rows(provider,session_id)
        if len(rows)!=1 or rows[0]['archived']:raise ValueError('未唯一定位未归档会话。')
        row=rows[0]
        if cwd and Path(cwd)!=default and Path(cwd).expanduser().resolve()!=Path(row['cwd']).resolve():
            raise ValueError('目标目录和原会话不符。')
        cwd=row['cwd']
    p=Path(cwd or default).expanduser()
    if p==default:p.mkdir(mode=0o700,exist_ok=True)
    if not p.is_absolute() or not p.is_dir() or p.resolve()!=p or not is_owned_by_me(p.stat()) or scrub(str(p))!=str(p):
        raise ValueError('项目路径不可用，未执行。')
    private=any(p.is_relative_to(base) and p!=base and not any(s.startswith('.') for s in p.relative_to(base).parts)
                for base in (WORK, HOME/'.zcode/workspace'))
    source=any(p.is_relative_to(base) and not any(s.startswith('.') for s in p.relative_to(base).parts)
               for base in (ROOT/'app',ROOT/'tests'))
    ordinary=(p.is_relative_to(HOME) or p.is_relative_to(Path('/Volumes'))) and not any(s.startswith('.') for s in p.parts)
    if not (private or source) and (not ordinary or p in (HOME,HOME/'Desktop',HOME/'Documents',HOME/'Downloads',HOME/'Library')
                        or p.is_relative_to(HOME/'Library') or str(p.parent) in ('/','/Volumes')):
        raise ValueError('请指定具体的普通项目目录。')
    return p,row

def _resolve_turn(r):
    app=harness.NAMES[r['provider']]
    if app not in watch.PATHS or not r.get('session_id'):return
    codex=app=='Codex'
    table,idcol,unit=('thread_turns','thread_id',1) if codex else ('turn_usage','session_id',1000)
    with watch.source(HOME,app) as db:
        if r.get('turn_id'):where,fields='turn_id=?',[r['turn_id']]
        else:where,fields='started_at>=? AND turn_id<>?',[int(r['created']*unit)-1,r.get('previous','')]
        rows=db.execute(f'SELECT turn_id,status,completed_at FROM {table} WHERE {idcol}=? AND {where} ORDER BY started_at LIMIT 2',
                        (r['session_id'],*fields)).fetchall()
        if len(rows)!=1:return
        turn,status,end=rows[0]
        r['turn_id']=turn
        if not end:return
        if status!='completed':return 'failed',alerts.failure(db,app,r['session_id'],turn) or '没有正常结束。'
        answer=(watch._codex if codex else watch._zcode)(db,r['session_id'],turn)[2]
        if answer:return 'done',answer

def _pidstamp(pid):
    if not pid:return ''
    if IS_WIN:return harness._win_pidstamp(pid)
    if os.getpgid(pid)!=pid:return ''
    p=subprocess.run(['/bin/ps','-o','uid=,lstart=,comm=','-p',str(pid)],capture_output=True,text=True,timeout=2,env={'LC_ALL':'C','PATH':'/usr/bin:/bin'})
    return p.stdout.strip() if not p.returncode else ''

def _alive(r):
    try:return bool(r.get('stamp')) and _pidstamp(r.get('pid'))==r['stamp']
    except (OSError,subprocess.SubprocessError):return False

def cancel(job_id):
    if (_folder(job_id)/'antigravity.json').is_file():
        import agy_client
        return agy_client.cancel(job_id)
    folder=_folder(job_id)
    if not (folder/'receipt.json').is_file():return dict(stopped=False,reason='未找到运行回执。')
    (folder/'cancel').touch(mode=0o600)
    r=json.loads((folder/'receipt.json').read_bytes())
    if r.get('steer')=='pending':
        from codex_transport import withdraw
        if withdraw(r['session_id'],r['turn_id'],r.get('nonce')):
            return dict(stopped=False,reason='已取回尚未送出的补充，没有停止原任务。')
    if r['status']=='running' and _alive(r):
        kill_pid_tree(r['pid'],force=False)
        return dict(stopped=True,reason='已向本次派出的本机进程发送终止信号。')
    return dict(stopped=False,reason='已禁止自动交付，未向无法确认归属的进程发送终止信号。')

def recover(job_id):
    if (_folder(job_id)/'antigravity.json').is_file():
        import agy_client
        return agy_client.recover(job_id)
    folder=_folder(job_id)
    unknown=dict(status='unknown',text='未取得对应任务回执，未重发。',session_id='',files=[])
    if not (folder/'receipt.json').is_file():return unknown
    r=json.loads((folder/'receipt.json').read_bytes())
    if r['status']!='running' or str(job_id) in LIVE:return r
    # Another process may own a live diagnostic run. A different locale can
    # change ps output, so never take over solely because PID text differs.
    if r.get('owner_pid') and r['owner_pid']!=os.getpid():
        if IS_WIN:
            # os.kill(pid, 0) terminates the target on Windows.
            try:
                if _pidstamp(r['owner_pid']):return r
            except (OSError,subprocess.SubprocessError):return r
        else:
            try:os.kill(r['owner_pid'],0)
            except ProcessLookupError:pass
            else:return r
    if r.get('steer'):
        if r['steer']!='steered':
            from codex_transport import delivery
            receipt=delivery(r['session_id'],r['turn_id'],r.get('nonce',''),r['created']+180) or {}
            if receipt.get('turn_id')!=r['turn_id'] or receipt.get('state')!='emitted':
                if time.time()-r['created']<182:return r
                return _finish(folder,r,'blocked','原轮没有收取本次补充，未另开任务。')
            r['steer']='steered'
            _save(folder,r)
    else:
        if _alive(r):
            if not r.get('session_id') and (folder/'stream').is_file():
                with (folder/'stream').open('rb') as f:_consume(f,r)
                if r.get('session_id'):_save(folder,r)
            return r
        if (folder/'stream').is_file():
            with (folder/'stream').open('rb') as f:_consume(f,r)
            if r.get('finished') and r.get('session_id') and r['text']:
                return _finish(folder,r,'done',r['text'])
    if result:=_resolve_turn(r):return _finish(folder,r,*result)
    if r.get('steer') and time.time()-r['created']<21600:return r
    if time.time()-r['created']<30:return r
    return _finish(folder,r,'unknown','中断后无法确认该轮的完成状态，未自动重发。')

async def _steer(folder,r,row,instruction,on_start):
    from codex_transport import steer,delivery
    sid=row['session_id']
    if r['provider']!='codex' or row['status']!='inProgress' or not row['turn_id']:
        return _finish(folder,r,'blocked','无法确认此运行中会话可接收补充，没有并行派单。')
    r.update(steer='pending',session_id=sid,turn_id=row['turn_id'],nonce=secrets.token_hex(12))
    _save(folder,r)
    proof=await asyncio.to_thread(steer,sid,row['turn_id'],instruction+'\n'+cli.GUARD,'feishu',r['nonce'])
    while proof and proof.get('state') in ('pending','claimed') and time.time()-r['created']<182:
        if (folder/'cancel').exists():
            from codex_transport import withdraw
            await asyncio.to_thread(withdraw,sid,row['turn_id'],r['nonce'])
            return _finish(folder,r,'blocked','已取消。')
        if time.time()-r['created']>3:
            try:finished=await asyncio.to_thread(_resolve_turn,r)
            except (OSError,sqlite3.Error):finished=None
            if finished:
                proof=delivery(sid,row['turn_id'],r['nonce'],r['created']+180)
                if proof and not proof['ok']:
                    from codex_transport import withdraw
                    await asyncio.to_thread(withdraw,sid,row['turn_id'],r['nonce'])
                break
        await asyncio.sleep(1)
        proof=delivery(sid,row['turn_id'],r['nonce'],r['created']+180)
    if not proof or not proof.get('ok') or proof.get('turn_id')!=row['turn_id']:
        return _finish(folder,r,'blocked',(proof or {}).get('error') or '原轮未确认收取本次补充，未另开任务。')
    r.update(steer='steered',started=time.time(),receipt=proof['state'])
    _save(folder,r)
    await on_start(sid)
    while time.time()-r['created']<21600 and not (folder/'cancel').exists():
        try:result=await asyncio.to_thread(_resolve_turn,r)
        except (OSError,sqlite3.Error):result=None
        if result:return _finish(folder,r,*result)
        await asyncio.sleep(3)
    return _finish(folder,r,'unknown','未取得该轮最终结果。')

async def _spawn(folder,r,plan,instruction,on_start):
    with tempfile.TemporaryDirectory(dir=folder) as tmp, tempfile.TemporaryFile(dir=folder) as err:
        args,env,prompt,fds=cli.command(r['provider'],r['requested'],Path(r['cwd']),instruction,plan,tmp)
        stream=folder/'stream'
        try:
            with stream.open('wb') as output:
                kw=dict(cwd=r['cwd'],env=env,stdin=asyncio.subprocess.PIPE,
                        stdout=output,stderr=err,**popen_group_kwargs())
                if fds and not IS_WIN:kw['pass_fds']=fds
                p=await asyncio.create_subprocess_exec(*args,**kw)
        finally:
            for fd in fds:os.close(fd)
        try:stamp=_pidstamp(p.pid)
        except (OSError,subprocess.SubprocessError):stamp=''
        r.update(pid=p.pid,stamp=stamp,plan=plan)
        _save(folder,r)
        if (folder/'cancel').exists():p.terminate()
        else:p.stdin.write(prompt.encode())
        p.stdin.close()
        with stream.open('rb') as f:
            done=asyncio.create_task(p.wait())
            while True:
                await asyncio.wait([done],timeout=.18 if not r.get('started') else 1)
                prior_thread=r.get('thread');used=r.get('used')
                _consume(f,r)
                if (r.get('thread') and not prior_thread and not r.get('started')) or r.get('used')!=used:
                    _save(folder,r)
                if r.get('started') and not r.get('reported'):
                    try:await asyncio.to_thread(_resolve_turn,r)
                    except (OSError,sqlite3.Error):pass
                    _save(folder,r)
                    try:await on_start(r['session_id'])
                    except Exception:pass
                    r['reported']=True
                if done.done():break
                elapsed=time.time()-r['created']
                if elapsed>21600 or (not r['session_id'] and elapsed>240):
                    r['error']=('执行超过 6 小时，已停止。' if elapsed>21600 else
                                '已获本机线程编号，4 分钟仍无启动回执，请检查网络和 CLI。' if r.get('thread')
                                else '4 分钟未收到本机启动回执，请检查网络和 CLI。')
                    r['launch_timeout']=not r['session_id']
                    try:kill_pid_tree(p.pid,force=False)
                    except ProcessLookupError:pass
                    await asyncio.wait([done],timeout=4)
                    if not done.done():
                        try:kill_pid_tree(p.pid,force=True)
                        except ProcessLookupError:pass
                    await done
                    _consume(f,r)
                    break
            if f.read(1):r['bad_stream']=True
        if p.returncode and not r.get('error') and not r.get('used') and not r.get('started'):
            # Classify startup diagnostics only. Never save stderr containing environment details.
            err.seek(0)
            diag=err.read(32768).decode(errors='replace')
            if RATE.search(diag):r['error']='套餐限流'
            elif DENIED.search(diag):r['error']='沙箱拒绝访问'
        return p.returncode

async def _single(job_id,provider,cwd,session_id,instruction,on_start,title,*,auto=False):
    if _provider(provider)=='antigravity':
        import agy_client
        return await agy_client.run(job_id,provider,cwd,session_id,instruction,on_start)
    job=str(job_id)
    folder=_folder(job)
    RUNS.mkdir(exist_ok=True,mode=0o700)
    provider=_provider(provider or ('' if session_id else 'codex'))
    r=dict(owner_pid=os.getpid(),provider=provider,session_id='',requested=session_id or '',text='',files=[],created=time.time(),status='running')
    _save(folder,r)
    LIVE[job]=r
    if session_id and session_id in STARTING:
        LIVE.pop(job,None)
        return _finish(folder,r,'blocked','该会话刚收到另一条指令，尚未取得回执。没有重复派单。')
    if session_id:STARTING[session_id]=job
    async def started(sid):
        if STARTING.get(session_id)==job:STARTING.pop(session_id,None)
        await on_start(sid)
    try:
        if not instruction.strip() or scrub(instruction)!=instruction or len(instruction)>24000:
            return _finish(folder,r,'blocked','指令为空、过长或含凭据，未派单。')
        if RISK.search(instruction):return _finish(folder,r,'blocked','指令涉及线上、外发或破坏性操作，请另行确认该步骤。')
        path,row=await asyncio.to_thread(_target,provider,session_id,cwd,job,title)
        provider=provider or row['provider']
        if provider=='openmausbot':
            if session_id and row['status'] not in ('completed','done','partial','failed','blocked'):
                return _finish(folder,r,'blocked','OpenMausBot 原会话状态不明，未重复派单。')
            from maus_client import invoke
            r.update(cwd=str(path)); _save(folder,r)
            status,msg=await invoke(router.settings(),job,folder,r,instruction,started,_save)
            return _finish(folder,r,status,msg)
        if provider not in ('codex','claude','zcode','opencode'):
            return _finish(folder,r,'blocked','该工具仅能查阅，未启动。')
        r.update(cwd=str(path),provider=provider,previous=row.get('turn_id',''))
        if session_id and row['status'] in FINISHED and any(
                x is not r and x.get('session_id')==session_id and x.get('status')=='running' for x in LIVE.values()):
            return _finish(folder,r,'blocked','原会话尚在执行，未另起副本。')
        if session_id and row['status'] not in FINISHED:return await _steer(folder,r,row,instruction,started)
        plans=router.plans(provider)
        for plan in plans:
            if (folder/'cancel').exists():break
            try:code=await _spawn(folder,r,plan,instruction,started)
            except (OSError,KeyError,ValueError,Stop) as exc:
                if r.get('pid'):raise
                if isinstance(exc,OSError):
                    return _finish(folder,r,'offline','本机命令未能启动，请检查程序和工作目录。')
                if provider=='codex':return _finish(folder,r,'offline','本机 Codex 配置不可用，请检查模型与工具设置。')
                continue
            if r['session_id'] and code==0 and r.get('finished') and not r['text']:
                result=await asyncio.to_thread(_resolve_turn,r)
                if result:return _finish(folder,r,*result)
            if r['session_id'] and code==0 and r.get('finished') and r.get('text'):
                return _finish(folder,r,'done',r['text'])
            # Switch only after an explicit capacity rejection and before any tool call.
            if RATE.search(r.get('error','')):router.limit(plan)
            if auto or r.get('used') or r.get('bad_stream') or not RATE.search(r.get('error','')) or plan==plans[-1]:break
            # Explicit orders stay on the chosen harness. Clear old process identity before
            # launching another subscription and, where present, retain the native session.
            for key in ('pid','stamp','plan','started','thread','thread_time'):r.pop(key,None)
            r.update(requested=r.get('session_id') or r['requested'],text='',error='',finished=False,turn_id='')
        error=r.get('error','')
        if not r.get('pid') and not r.get('used'):return _finish(folder,r,'offline','套餐或执行入口暂不可用。')
        reason='套餐限流或额度不足。' if RATE.search(error) else alerts._brief(error,110)
        return _finish(folder,r,'failed',reason or '没有取得可验证的执行结果，未重复派单。')
    except (ValueError,PermissionError) as exc:
        return _finish(folder,r,'blocked',str(exc) if isinstance(exc,ValueError) and '。' in str(exc) else '工作目录或模型配置未通过校验。')
    except Exception as exc:
        return _finish(folder,r,'unknown','执行回执待核对（'+type(exc).__name__+'），不会重复派单。')
    finally:
        LIVE.pop(job,None)
        if STARTING.get(session_id)==job:STARTING.pop(session_id,None)

def _retryable(result):
    if result.get('used') or result.get('steer') or result.get('bad_stream'):return False
    status=result.get('status')
    if status=='offline':return True
    if status not in ('blocked','failed'):return False
    error=result.get('error','')
    if RATE.search(error) or (result.get('launch_timeout') and not result.get('started')):return True
    return bool(DENIED.search(error or (result.get('text','') if result.get('finished') else '')))

async def run(job_id,provider,cwd,session_id,instruction,on_start,*,title='',on_switch=None):
    """One ticket. Only a known pre-action failure of a fresh automatic order may hand off."""
    job=str(job_id)
    folder=_folder(job)
    provider=_provider(provider or ('' if session_id else 'auto'))
    auto=provider=='auto' and not session_id
    if provider=='auto' and session_id:provider=''
    if folder.exists():return await asyncio.to_thread(recover,job)
    if session_id and not provider:
        found,_=await asyncio.to_thread(harness._rows,'',session_id)
        if len(found)==1:provider=found[0]['provider']
    if provider=='antigravity':
        return await _single(job,provider,cwd,session_id,instruction,on_start,title)
    RUNS.mkdir(exist_ok=True,mode=0o700)
    try:folder.mkdir(mode=0o700)
    except FileExistsError:return await asyncio.to_thread(recover,job)
    requested_cwd=cwd
    rows=await asyncio.to_thread(harness_health) if auto or provider=='openmausbot' else {}
    if auto and cwd:
        rows['antigravity']=dict(status='offline',reason='只能在 Antigravity 专用工作区创建新任务')
    queue=[k for k,v in rows.items() if v['status']=='online'] if auto else [provider]
    if provider=='openmausbot' and rows[provider]['status']!='online':queue=[]
    if not queue:
        return _finish(folder,dict(session_id='',provider=provider,files=[],created=time.time()),'blocked',
                       router.explain(rows) if auto else rows[provider]['reason'])
    previous=None
    reason=''
    attempts=[]
    for name in queue:
        if (folder/'cancel').exists():break
        if previous:
            if on_switch:await on_switch(previous,name,reason)
            if (folder/'cancel').exists():break
        if name=='antigravity':
            import agy_client
            result=await agy_client.run(job,name,requested_cwd,'',instruction,on_start,auto=True)
            if result['status']=='running':
                while True:
                    result=await asyncio.to_thread(agy_client.recover,job)
                    if result.get('session_id'):
                        await on_start(result['session_id'])
                        return result
                    if result['status']!='running':break
                    await asyncio.sleep(2)
                if (folder/'claimed').exists() or (folder/'cancel').exists():return result
                (folder/'antigravity.json').rename(folder/'antigravity.expired')
            if result.get('status')=='blocked':result['status']='offline'
        else:
            result=await _single(job,name,cwd,session_id,instruction,on_start,title,auto=auto)
        if result.get('cwd') and name!='antigravity':cwd=result['cwd']
        if not auto or not _retryable(result) or (folder/'cancel').exists():
            if result.get('status')=='offline':result['status']='blocked'
            if attempts:result['handoffs']=attempts
            if name!='antigravity':_save(folder,result)
            return result
        previous=name
        reason=result.get('text','')[:120] or '没有开始执行'
        router.cool(name,reason)
        attempts.append(dict(provider=name,reason=reason))
    summary=await asyncio.to_thread(harness_health)
    if requested_cwd:summary['antigravity']=rows['antigravity']
    reason='已取消，未重复派单。' if (folder/'cancel').exists() else router.explain(summary)
    return _finish(folder,dict(provider='auto',session_id='',created=time.time(),files=[],handoffs=attempts),'blocked',reason)
