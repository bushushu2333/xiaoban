"""One owner, concurrent turns. Only explicitly authorized operations reach the write boundary."""
import asyncio, re, time, logging, json,uuid
from datetime import timedelta
from pathlib import Path
import agenda,kit,channels
from brain import Brain,ROOT,DATA,dump,clean,EndTurn,Unavailable,owner_title,assistant_name
from ledger import now,fmt,short,digest,ident
log=logging.getLogger('assistant')
def tool(name,desc,fields='',required=''):
    props={}
    for part in fields.split():
        k,_,kind=part.partition(':')
        p={'type':{'int':'integer','bool':'boolean','list':'array'}.get(kind,'string')}
        if kind=='list':p['items']={'type':'string'}
        if '|' in kind:p['enum']=kind.split('|')
        props[k]=p
    return dict(type='function',function=dict(name=name,description=desc,parameters=dict(type='object',properties=props,required=required.split(),additionalProperties=False)))
BASE=[
 tool('history','本人两端私聊收发或过去日记检索，日期 YYYY-MM-DD，省略通道即跨端。','platform:feishu|weixin|diary query date limit:int'),
 tool('recall','查过去的偏好、项目、人际和背景，短关键词。','query','query'),
 tool('remember','主人明确纠正或要求记住时，保存可验证的偏好或事实。','fact','fact'),
 tool('harness_list','列出最近编程任务，含桌面 Codex、ZCode、Claude 和 Antigravity。','query limit:int'),
 tool('harness_read','读真实会话历史和最新输出。按 ID 或简短关键词检索，多组同义词用 | 分隔。纠正或查中途话题用 fulltext=true。','provider:codex|zcode|claude|antigravity session_id query fulltext:bool'),
 tool('orders','查我经手任务、交付状态、待确认问题。','id'),
 tool('harness_new_task','明确新派任务时用。默认独立工作区。Antigravity 新建使用专用目录，留空 cwd。指明约定文件名 files，要求回传附件时 send_files=true。','provider:codex|zcode|claude|antigravity cwd title instruction delivery send_files:bool files:list','provider title instruction'),
 tool('harness_dispatch','向已核实的指定会话传话、改方向或续跑，保留交付约定。','provider:codex|zcode|claude|antigravity session_id title instruction delivery send_files:bool files:list','provider session_id title instruction'),
 tool('control','按跟踪单 ID 暂停交付、取消、恢复，或补充新要求。改要求用 revise，旧版自动失效。','id action:pause|cancel|resume|revise instruction','id action'),
 tool('reminders','个人待办增改和查询。主人列事项先一次 add，tasks 数组每件一项。与已有待办同项目、同目的的照填已有完整标题，工具会去重。对象或项目有差异则分开，缩写严格用原文。不要检索文件或径直执行事项。单件用 task。不同时间必须每项各调用一次 task，不能共用 tasks。at 为北京时间 YYYY-MM-DD HH:MM。重要才 urgent。','action:list|add|done|cancel|reschedule|history task tasks:list id at delay_minutes:int repeat:once|daily|weekly|weekdays urgent:bool query'),
 tool('owner_file','将实际已有的安全文件发到主人飞书，填绝对路径。','path','path'),
 tool('owner_message','仅在主人明确要求转到另一本人通道时使用，不用于常规回复。','platform:feishu|weixin text','platform text'),
 tool('background','复杂多步研究、分析和长报告独立后台处理，只读，不用于普通查询、寒暄和编程派单。','title question','title question')]
READ={'history','recall','harness_read','harness_list','orders','local_read','web_read','ssh_read','github_read','feishu_read','feishu_directory'}
SCHEMAS=BASE+kit.SCHEMAS
NAMES={s['function']['name']:s['function']['parameters'] for s in SCHEMAS}
def pack(r):
    return dict(时间=fmt(r['ts']),端='飞书' if r['platform']=='feishu' else '微信',发言=owner_title() if r['role']=='user' else assistant_name(),消息=r['text'][:550])
def args_ok(name,a):
    if name not in NAMES or not isinstance(a,dict):raise ValueError('没有此工具')
    spec=NAMES[name]
    if not set(spec['required'])<=a.keys() or set(a)-spec['properties'].keys():raise ValueError('缺失或多余参数')
    for k,v in a.items():
        cfg=spec['properties'][k]
        if type(v)!={'integer':int,'string':str,'boolean':bool,'array':list}[cfg['type']] or 'enum' in cfg and v not in cfg['enum']:raise ValueError('参数无效')
        if isinstance(v,list) and (len(v)>(40 if k=='tasks' else 8) or not all(type(i)==str for i in v)):raise ValueError()
    if len(dump(a))>45000 or clean(dump(a))!=dump(a):raise ValueError('参数太长或含凭据')
class PA:
 def __init__(self,d):
    self.d=d;self.brain=Brain(lambda *a:d.audit('model',*a));self.jobs=set();self.live=set()
    self.queries=asyncio.Semaphore(4);self.pool=asyncio.Semaphore(3)
    self.soul=(ROOT/'app/SOUL.md').read_text(encoding='utf-8')
    self.is_live=d.dbfile.resolve()==(DATA/'pa.db').resolve()
 def spawn(self,coro):
    t=asyncio.create_task(coro);self.live.add(t)
    def complete(task):
        self.live.discard(task)
        if not task.cancelled() and (e:=task.exception()):log.error('background %s line %s',type(e).__name__,e.__traceback__.tb_lineno)
    t.add_done_callback(complete);return t
 async def health(self,p,s):
    if self.d.get(p)!=s:self.d.set(p,s);self.d.audit('channel',p,0,'' if s=='ready' else short(s))
 def priority(self):return 'weixin' if self.d.get('weixin')=='ready' else 'feishu'
 async def receive(self,p,mid,text,ts):
    if self.d.ingest(p,mid,text,ts,live=True):
        self.spawn(self.answer('in.'+digest(p+mid)))
 def pending(self):
    return self.d.rows("""select id,title,state,sid from jobs where state not in ('delivered','cancelled','superseded','rejected','done','failed') order by updated desc limit 12""")
 def prompt(self,r):
    d=self.d;q=r['text']
    facts=d.facts(q,4)
    fresh=d.rows("select * from facts where kind in ('偏好','纠正') order by ts desc limit 3")
    memory=list(dict.fromkeys(short(f['text'],145) for f in facts+fresh))
    prior=d.history(limit=14,skip=r['id'])
    history=[pack(x) for x in prior if x['ts']<=r['ts'] and (r['ts']-x['ts']<7200 or x in prior[-3:])]
    for x in history:x['消息']=short(x['消息'],260)
    jobs=self.pending()[:5]
    todos=agenda.listing(24)
    return dump(dict(北京时间=now().strftime('%Y-%m-%d %H:%M %A'),近况=d.get('world',{}) or '尚未刷新',
            当前跟踪单=jobs,待办=[x['task'][:68] for x in todos],背景资料=memory,
            只读旧消息=history,本轮通道=r['platform'],本轮主人原话=q))
 def send_reply(self,r,text):
    if '_notes' in r:
        r['_notes'].append(clean(text))
        return
    limit=1100 if r['platform']=='weixin' else 3700
    text=clean(text)[:14000]
    for pos in range(0,len(text),limit):
        self.d.queue('reply/'+r['id']+'/'+str(pos),text[pos:pos+limit],r['platform'])
 async def _typing(self,mid,stop):
    rid=await channels.typing(mid)
    if not rid:return
    try:
        async with asyncio.timeout(125):await stop.wait()
    except TimeoutError:pass
    finally:await channels.untype(mid,rid)
 async def answer(self,key):
    d=self.d;r=d.row("select * from messages where id=? and status='received'",key)
    if not r:return
    d.sql("update messages set status='processing' where id=?",key)
    start=time.monotonic()
    stop=asyncio.Event()
    if self.is_live and r['platform']=='feishu' and time.time()-r['ts']<150:
        self.spawn(self._typing(r['mid'],stop))
    try:
        vote=re.fullmatch(r'/?(同意|批准|确认执行|拒绝|不同意|取消确认|刚才那个批准)\s*([0-9a-f]{10})?[。！! ]*',r['text'].strip())
        if vote and (vote[2] or vote[1]=='刚才那个批准' or self.direct_vote(r)):
            await self.approval(r,vote[1],vote[2]);return
        async with self.queries:
            await self.respond(r)
    except EndTurn:pass
    except Exception as e:
        import traceback
        self.d.audit('failure','answer',0,type(e).__name__)
        log.error('answer %s %s',type(e).__name__,[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(e.__traceback__)[-5:]])
        self.send_reply(r,f'{owner_title()}，这次没拿到可靠的回复。我保留了你的原话，没有重复执行。')
    finally:
        stop.set()
        d.sql("update messages set status='processed' where id=?",key)
        d.audit('turn',key,round(time.monotonic()-start,2))
 async def respond(self,r,background=False):
    d=self.d
    seen={};receipts=[];evidence=[];repeats=0;added=False
    budget=18 if background else 12
    async def action(name,args):
        nonlocal repeats,added
        start=time.monotonic();err=''
        key=digest(json.dumps([name,args],sort_keys=True,ensure_ascii=False))
        try:
            if key in seen:
                repeats+=1
                if repeats>2:raise EndTurn()
                return '这一步已执行，不重复。请直接依据回执作答或完成其他项。'+seen[key][:320]
            if len(evidence)>=budget:raise EndTurn()
            args_ok(name,args)
            a=dict(args)
            reading=name in READ or (name in ('reminders','board_agenda') and a.get('action','list') in ('list','history'))
            if not reading:
                if background or r.get('role')!='user':
                    return '只读调研，不能执行写入。'
                if name not in ('reminders','remember','background') and time.time()-r['ts']>900 and d.row(
                        "select 1 from messages where role='user' and status!='history' and ts>?",r['ts']):
                    info='较早的消息刚补收，之后你有新消息，我还没执行「'+short(a.get('title') or a.get('impact') or r['text'],48)+'」。请核对是否仍需要执行。'
                    receipts.append(info)
                    return info
                if name=='external_send' and a.get('recipient') in r.get('_unresolved',set()):
                    raise ValueError('有多位同名联系人或群聊，请先让主人选择，不能替主人挑。')
                value=await self.mutate(name,a,r,key)
                if name=='reminders' and a.get('action')=='add':added=True
                receipts.append(value)
            else:
                value=clean(dump(await self.read(name,a,r)))[:12500] or '未查到结果'
        except EndTurn:raise
        except Exception as e:
            err=type(e).__name__
            value=clean(str(e))[:160] if type(e) in (ValueError,PermissionError) else '这一步未成功，不能假设已执行。'
        finally:d.audit('tool',name,round(time.monotonic()-start,2),err)
        seen[key]=value
        evidence.append([name,value[:1000]])
        if len(evidence)>=budget-1:value+='\n请在本轮总结已核实的结果和具体缺口，不再重复查询。'
        return value
    system=self.soul
    if len(r['text'])<32:system+='\n纯寒暄、报喜、搞定、致谢，只回应当前情绪。'
    if background:system+='\n现在执行独立只读调研，用工具取证，直接交付具体报告。禁止写操作或再派单。'
    prompt=self.prompt(r)
    try:
        async with asyncio.timeout(160 if background else 85):
            result=await self.brain.chat(system,prompt,SCHEMAS,action,background,can_retry=lambda:not receipts)
    except (EndTurn,TimeoutError,Unavailable):
        if receipts:result=''
        elif evidence:
            brief=dump(dict(本轮主人问题=r['text'],已查资料=evidence[-9:]))
            try:
                async with asyncio.timeout(22):
                    result=await self.brain.chat(self.soul+'\n根据已有证据直接用两三句回答。工具已关闭。列出具体进展与仍缺的证据，不得虚构操作。',brief,[],action)
            except (TimeoutError,Unavailable,EndTurn):
                result=f'{owner_title()}，关于「'+short(r['text'],42)+'」，我核对了 '+str(len(evidence))+' 处，最后整理结果时没接通模型。没有再派单。'
        else:raise
    if background:return result
    if receipts:
        if added and len(r['text'])>=36:
            import task_check
            extra=await task_check.verify(self,r)
            if extra:
                receipts.append(extra)
                if result:result+='\n'+extra
        # A real receipt is stronger evidence than a model's claim to have saved something.
        notes=[v for v in receipts if not v.startswith('〔另有回执〕')]
        changes=r.get('_agenda',[])
        if len(changes)>1:
            grouped=agenda.receipt([pair for _,items in changes for pair in items])
            notes=[grouped]+[note for note in notes if note not in {v for v,_ in changes}]
        if notes:
            mixed=any(v[0] in READ for v in evidence) and result and not any(v.startswith('未执行') for v in notes)
            self.send_reply(r,result if mixed else '\n'.join(dict.fromkeys(notes)))
        return
    self.send_reply(r,result)
 async def mutate(self,name,a,r,fp):
    """One durable idempotency key per operation, never one write per message."""
    d=self.d
    if name in ('harness_new_task','harness_dispatch','background'):
        fp=digest(dump([name,a.get('provider'),a.get('session_id'),a.get('instruction') or a.get('question'),a.get('cwd','')]))
    old=d.row('select state,receipt from actions where ref=? and fingerprint=?',r['id'],fp)
    if old:return old['receipt'] or '这一步的执行结果待核对，未重复执行。'
    notes=[]
    ctx=dict(r,_notes=notes,_action=fp)
    if name=='reminders':
        batch=a.pop('tasks',None)
        if batch is not None and (not batch or a.get('action')!='add' or 'task' in a):
            raise ValueError('多项新增用 action=add 和非空 tasks 数组。')
        items=[dict(a,task=t) for t in batch] if batch else [a]
        for item in items:
            if item.get('action')=='add' and item.get('task'):
                item['task']=agenda.preserve_codes(item['task'],r['text'])
        with d.transaction():
            rows=agenda.edit_many(items,r['id'],d.db)
            changes=[(a['action'],item) for item in rows]
            result=agenda.receipt(changes)
            d.sql('insert into actions values(?,?,?,?,?,?)',r['id'],fp,name,'done',time.time(),result)
        r.setdefault('_agenda',[]).append((result,changes))
        return result
    d.sql("insert into actions values(?,?,?,'executing',?,'')",r['id'],fp,name,time.time())
    try:
        await self.effect(name,dict(a),ctx)
        result='\n'.join(notes) or '〔另有回执〕已交给跟踪单或发件箱，等待真实回执，不要重复调用。'
        state='recorded'
    except (ValueError,PermissionError) as e:
        result='未执行 · '+short(str(e),160)
        state='blocked'
    except Exception as e:
        d.audit('failure',name,0,type(e).__name__)
        result='这一步没有拿到成功回执，已暂停核对。'
        state='unknown'
    d.sql('update actions set state=?,receipt=? where ref=? and fingerprint=?',state,result,r['id'],fp)
    return result
 async def read(self,name,a,r):
    d=self.d
    if name=='history':
        if a.get('platform')=='diary':
            return d.rows("select title,result from jobs where kind='diary' and title like ? and result like ? order by created desc limit 8",'%'+a.get('date','')+'%','%'+a.get('query','')+'%')
        if a.get('platform','')!='weixin':
            try:
                remote=await asyncio.wait_for(asyncio.to_thread(channels.recent,100),5)
                for x in remote:
                    if x['role']=='assistant' or x['ts']<time.time()-300 or x['ts']<float((DATA/'active-since').read_text() if (DATA/'active-since').exists() else time.time()):d.ingest(**x)
            except Exception:d.audit('read','history',0,'本地记录')
        rows=d.history(skip=r['id'],**a)
        return [pack(x) for x in rows]
    if name=='recall':return d.facts(a['query'],10)
    if name in ('harness_list','harness_read'):
        import workers
        if name=='harness_read' and not a.get('session_id') and not a.get('query'):return '请指定关键词或会话编号。'
        return await asyncio.to_thread(workers.sessions if name=='harness_list' else workers.read,**a)
    if name=='orders':
        return d.rows("select id,title,state,sid,substr(result,1,650) result from jobs where (?='' or id=?) order by updated desc limit 15",a.get('id',''),a.get('id',''))
    if name=='reminders':
        return agenda.listing(done=a.get('action')=='history',query=a.get('query',''),key=a.get('id',''))
    val=await asyncio.to_thread(kit.call,name,a,owner_text=r['text'])
    if name=='feishu_directory' and val.get('ambiguous'):
        named=[x['recipient'] for x in val['items'] if x['name'] in r['text']]
        excluded=r.setdefault('_unresolved',set())
        excluded.update(x['recipient'] for x in val['items'] if x['recipient'] not in r['text'] and named!=[x['recipient']])
    if name=='board_agenda':
        if val.get('live') and not a.get('query') and not a.get('id') and len(val.get('items',[]))==val.get('matches'):
            d.set('board_snapshot',val);d.set('board_ok',time.time())
        elif not val.get('live') and (old:=d.get('board_snapshot')):
            items=[x for x in old['items'] if (not a.get('id') or x['id']==a['id']) and a.get('query','').lower() in dump(x).lower()]
            val=dict(live=False,warning='看板正本暂时不可用，以下是历史快照，回答必须带上时间。',as_of=old['as_of'],items=items[:30],root_counts=old['root_counts'])
        val['个人待办']=agenda.listing(30,query=a.get('query',''))
    return val
 async def effect(self,name,a,r):
    d=self.d;p=r['platform'];key=r['id']
    out=key+'/'+r.get('_action','')
    if name=='remember':
        fact=short(a['fact'],350)
        if not fact:raise ValueError()
        d.fact('偏好',fact,key);return self.send_reply(r,f'记住啦，{owner_title()} ✨\n'+fact)
    if name=='owner_file':
        path=Path(a['path']).expanduser()
        if not path.is_absolute():path=ROOT/'work'/path
        file,sha,_=await asyncio.to_thread(d.snapshot,ident(),path.parent,path.name)
        d.queue(out+'file','[文件] '+path.name,file=file,sha=sha);return
    if name=='owner_message':
        d.queue(out+'forward',a['text'][:1100],a['platform']);return
    if name=='control':return await self.control(r,a)
    if name in ('harness_dispatch','harness_new_task','background'):
        if name=='harness_dispatch':
            old=d.row("select * from jobs where sid=? and kind='harness' and state in ('active','running','delivering','paused','blocked','queued') order by updated desc limit 1",a['session_id'])
            if old:
                a={**json.loads(old['body']),**a}
                if not a.get('instruction','').strip():raise ValueError('还缺少任务内容。')
        if name=='harness_new_task':a.pop('session_id',None)
        if a.get('provider')=='antigravity':
            import agy_client
            if not agy_client.ready():raise ValueError(agy_client.OFF)
        with d.transaction():
            if name=='harness_dispatch' and old:d.supersede(old['id'],'superseded')
            i=d.create('research' if name=='background' else 'harness',p,key,a['title'],a)
        if name=='background':self.send_reply(r,f'{owner_title()}，我去查「'+short(a['title'],50)+'」，查好发到飞书。')
        self.start(i);return
    if name=='board_agenda':
        import task_board
        if not (await asyncio.to_thread(task_board.read,limit=1)).get('live'):
            raise ValueError('本地任务看板正本还没读通，未写入。请先检查 task_board_path 配置和目录权限。')
    risk=await asyncio.to_thread(kit.risk,name,a);payload=dict(name=name,args=a)
    if risk:
        if name=='external_send':
            # Name and ID variants for the same requested send must yield only one card.
            for job in d.rows("select body from jobs where kind='approval' and ref=? and state='waiting_approval'",key):
                prior=json.loads(job['body'])
                if prior['name']=='external_send' and isinstance(prior['args'].get('_version'),dict) and all(prior['args']['_version'].get(k)==a['_version'][k] for k in ('owner','target','text','file')):
                    return
        with d.transaction():
            i=d.create('approval',p,key,risk[:80],payload,'waiting_approval')
            d.queue('approval/'+i,f'{owner_title()}，这一步要你拍板 ✨\n{risk}\n回复「批准 {i}」或「拒绝 {i}」。',p)
        return
    i=d.create('edit',p,key,name,payload,'executing')
    await self.perform(i,r)
 def direct_vote(self,r):
    last=self.d.history(limit=1,skip=r['id'])
    if not last:return False
    last=last[0]
    if last['role']!='assistant' or last['platform']!=r['platform'] or time.time()-last['ts']>180:return False
    return bool(self.d.row("select 1 from jobs where state='waiting_approval' and instr(?,'批准 '||id)>0",last['text']))
 async def approval(self,r,verb,i):
    d=self.d
    rows=d.rows("select * from jobs where state='waiting_approval' and (? is null or id=?)",i,i)
    if not i and not self.direct_vote(r):return self.send_reply(r,f'{owner_title()}，请带上对应编号回复，避免批错。'+''.join(f"\n{j['id']} · {j['title']}" for j in rows[:5]))
    if len(rows)!=1:
        return self.send_reply(r,f'{owner_title()}，没有唯一匹配的待确认项。'+''.join(f"\n{j['id']} · {j['title']}" for j in rows[:5]))
    j=rows[0];i=j['id']
    if verb in ('拒绝','不同意','取消确认'):
        d.mark(i,'rejected');return self.send_reply(r,f'已经停下啦，{owner_title()}。'+j['title'][:60])
    if not d.sql("update jobs set state='executing' where id=? and state='waiting_approval'",i).rowcount:return
    await self.perform(i,r)
 async def perform(self,i,r):
    d=self.d;j=d.job(i);a=json.loads(j['body'])
    try:
        result=await asyncio.to_thread(kit.call,a['name'],a['args'],approved=j['kind']=='approval',owner_text=r['text'])
        if 'error' in result or result.get('exit_code',0)!=0 or result.get('ok') is False:raise RuntimeError()
        d.mark(i,'done',dump(result))
        label={'local_file':'文件已更新','board_agenda':'看板已更新','server_change':'服务器命令执行成功','external_send':'飞书已返回发送回执'}[a['name']]
        detail=result.get('detail') or result.get('path') or result.get('output') or result.get('message_id') or a['args'].get('id','')
        self.send_reply(r,label+' · '+short(detail,480))
    except Exception as e:
        reason=short(str(e),180) if a['name']=='external_send' and type(e) in (ValueError,PermissionError) else ''
        d.mark(i,'needs_review',reason or type(e).__name__)
        self.send_reply(r,f'{owner_title()}，'+(reason or '这一步没有拿到成功回执。')+'已停止，不会自动重试。\n'+j['title'])
 def start(self,i):
    if i in self.jobs:return
    self.jobs.add(i)
    self.spawn(self.execute(i))
 async def control(self,r,a):
    import workers
    d=self.d;i=a['id'];j=d.job(i)
    if not j or j['kind'] not in ('harness','research') or j['state'] in ('cancelled','superseded','delivered','done'):raise ValueError('这张跟踪单已结束或未找到。')
    act=a['action'];body=json.loads(j['body'])
    sending=d.row("select 1 from messages where ticket=? and status in ('sending','sent')",i)
    if act=='resume':
        if j['state']!='paused':raise ValueError('只可以恢复暂停的跟踪单。')
        if j['kind']=='research' or not (DATA/'runs'/i/'receipt.json').exists():
            d.mark(i,'queued');self.start(i)
        else:d.mark(i,'running',sid=j['sid'])
        return self.send_reply(r,f'恢复跟踪啦，{owner_title()}。'+j['title'])
    if act=='revise':
        if not a.get('instruction'):raise ValueError('还缺少具体修改要求。')
        if j['kind']=='harness' and not j['sid']:raise ValueError('会话尚未启动，暂不重复派单。')
        body.update(instruction=a['instruction'],session_id=j['sid'])
        if j['kind']=='research':body.update(question=a['instruction'])
        with d.transaction():
            d.supersede(i,'superseded')
            new=d.create(j['kind'],r['platform'],r['id'],j['title'],body)
        self.start(new);return
    d.supersede(i,'paused' if act=='pause' else 'cancelled')
    info='已暂停自动交付' if act=='pause' else '已取消跟踪和交付'
    if act=='cancel' and j['kind']=='harness':
        result=await asyncio.to_thread(workers.cancel,i)
        info+='。'+result['reason']
    if sending:info+='。已经发出或正在投递的内容无法撤回。'
    self.send_reply(r,info+' · '+j['title'])
 def current(self,j):
    x=self.d.job(j['id'])
    return x and x['state'] in ('running','queued','active') and x['version']==j['version']
 async def execute(self,i):
    import workers
    d=self.d;j=d.job(i);a=json.loads(j['body'])
    try:
        async with self.pool:
            if not self.current(j):return
            d.mark(i,'active')
            if j['kind']=='research':
                source=d.row('select * from messages where id=?',j['ref'])
                source.update(text=a['question']+'\n主人的原话：'+source['text'],ts=j['created'])
                answer=await self.respond(source,True)
                if self.current(j):
                    with d.transaction():
                        d.mark(i,'delivering',answer)
                        for pos in range(0,len(answer),3700):d.queue(i+'/report/'+str(j['version'])+'/'+str(pos),answer[pos:pos+3700],ticket=i,ver=j['version'])
                return
            async def started(sid):
                if not self.current(j):
                    if d.job(i)['state']=='paused':d.sql("update jobs set sid=? where id=?",sid,i)
                    return
                d.mark(i,'running',sid=sid)
                status='已启动'
                if a.get('session_id'):
                    receipt=await asyncio.to_thread(workers.recover,i)
                    if not self.current(j):return
                    status='原轮钩子已递出补充，等执行反馈' if receipt.get('steer') else '续跑已启动'
                d.queue(i+'/started',f"{owner_title()}，{j['title']} · {a['provider']} {status} ✨\n会话 {sid}\n跟踪单 {i}",j['platform'])
            msg=a['instruction']
            if a.get('files'):msg+='\n请交付约定的工作区内文件 '+dump(a['files'])
            if a.get('send_files'):msg+='\n请在最后列出实际产物的文件名，由我负责交付给主人。'
            result=await workers.run(i,a['provider'],a.get('cwd',''),a.get('session_id',''),msg,started)
            await self.complete(j,result)
    except Exception as e:
        d.audit('job',i,0,type(e).__name__)
        if self.current(j):
            d.mark(i,'needs_review')
            d.queue(i+'/issue',f'{owner_title()}，'+j['title']+' 的执行回执暂时核不清，已停下，没重复派单。',self.priority())
    finally:self.jobs.discard(i)
 async def complete(self,j,result):
    if not self.current(j):return
    d=self.d;i=j['id'];a=json.loads(j['body']);status=result['status']
    sid=result.get('session_id','');answer=clean(result.get('text',''))
    if status=='running':
        if result.get('provider')=='antigravity' and not sid:
            d.queue(i+'/queued',j['title']+' 已排队，等待 Antigravity 收件。\n跟踪单 '+i,j['platform'])
        return
    if status=='response':
        with d.transaction():
            d.mark(i,'response',answer,sid)
            d.queue(i+'/reported',f'{owner_title()}，'+j['title']+' 有回复，还未核实完成。\n'+short(answer,450),j['platform'])
        return
    if status!='done':
        with d.transaction():
            d.mark(i,status,answer,sid)
            d.queue(i+'/blocked',f'{owner_title()}，'+j['title']+' 没能完成。\n'+short(answer,260),self.priority())
        return
    files=[];error=''
    names=a.get('files') or result.get('files') or []
    if a.get('send_files') or a.get('files'):
        if not names:error='没找到本轮明确的附件，先保留任务，等核实文件位置。'
        for name in names:
            try:files.append(await asyncio.to_thread(d.snapshot,i,result['cwd'],name,result['created']-.5))
            except (OSError,ValueError,KeyError,RuntimeError):
                error='未确认本轮附件 '+short(Path(name).name,80)+'，我先暂停交付。';break
    if not self.current(j):return
    if error:
        d.mark(i,'blocked',answer,sid)
        d.queue(i+'/check',f'{owner_title()}，'+j['title']+' 已有回复。'+error,self.priority());return
    with d.transaction():
        d.mark(i,'delivering',answer,sid)
        v=j['version']
        for k,(path,sha,info) in enumerate(files):
            d.queue(f'{i}/{v}/file{k}','[文件] '+Path(path).name,file=path,sha=sha,ticket=i,ver=v)
        summary=short(re.sub(r'\[([^\]]+)\]\([^)]+\)',r'\1',answer),400)
        summary=summary.replace(result.get('cwd','')+'/' if result.get('cwd') else '\x00','')
        header='附件已发到这里啦 🐾' if files else '有结果啦 🐾'
        d.queue(f'{i}/{v}/end',f"{owner_title()}，{j['title']} · {header}\n{summary}",ticket=i,ver=v)
 async def resume(self):
    import workers
    d=self.d
    for j in d.rows("select * from jobs where state in ('queued','running','active')"):
        i=j['id']
        if i in self.jobs:continue
        if j['state']=='queued' or j['kind']=='research':
            self.start(i);continue
        if j['kind']!='harness':continue
        result=await asyncio.to_thread(workers.recover,i)
        if not self.current(j):continue
        if result.get('session_id') and not j['sid']:
            d.mark(i,'running',sid=result['session_id'])
            info=' · Antigravity 原会话已收件 ' if result.get('provider')=='antigravity' else ' 已恢复跟踪，原会话 '
            d.queue(i+'/started',j['title']+info+result['session_id'],j['platform'])
        await self.complete(j,result)
 async def boot(self):
    d=self.d
    await d.reconcile()
    for j in d.rows("select * from jobs where state='executing'"):
        d.mark(j['id'],'needs_review')
        d.queue(j['id']+'/unclear',f'{owner_title()}，重启时这一步的结果待核实，未重复执行。\n'+j['title'])
    for r in d.rows("select * from messages where status in ('received','processing') order by ts"):
        if d.row("select 1 from messages where id=?",str(uuid.uuid5(uuid.NAMESPACE_URL,'xiaoban/reply/'+r['id']+'/0'))):
            d.sql("update messages set status='processed' where id=?",r['id']);continue
        actions=d.rows("select * from actions where ref=? order by ts",r['id'])
        if actions:
            notes=[x['receipt'] or '重启前有一步还待核对，未重复执行。' for x in actions if not x['receipt'].startswith('〔另有回执〕')]
            if notes:self.send_reply(r,'\n'.join(notes))
            d.sql("update messages set status='processed' where id=?",r['id']);continue
        if d.row('select 1 from jobs where ref=?',r['id']):
            d.sql("update messages set status='processed' where id=?",r['id']);continue
        if r['status']=='processing' and d.row("select 1 from audit where kind='mutating' and name=?",r['id']):
            self.send_reply(r,f'{owner_title()}，重启前这步的执行状态待核对，我没重复操作。')
            d.sql("update messages set status='processed' where id=?",r['id']);continue
        d.sql("update messages set status='received' where id=?",r['id'])
        self.spawn(self.answer(r['id']))
    await self.resume()
