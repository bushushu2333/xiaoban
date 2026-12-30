"""Read-only GitHub polling for Ailebot XiaoBan. No shell, secrets, message bodies or repository changes."""
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os, time, re, sys, json, hashlib, shutil, tempfile, subprocess
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
from privacy import scrub
sys.path.pop(0)
Z=HERE.parent
DATA=Z/'data/github-watch'
STATE=DATA/'state.json'
HEALTH=DATA/'health.json'
REPORT=Z/'work/GitHub项目巡检.md'
GH=shutil.which('gh',path='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin') or '/opt/homebrew/bin/gh'
ZONE=ZoneInfo('Asia/Shanghai')
FAIL={'FAILURE','ERROR'}
FULL={'ADMIN','MAINTAIN'}
NAMES={'mention':'有人提到你','team_mention':'有人提到你所在团队'}
def at(ts):return datetime.fromtimestamp(ts,ZONE)
def iso(ts):return at(ts).isoformat(timespec='seconds')
def stamp(s):return int(datetime.fromisoformat(s.replace('Z','+00:00')).timestamp())
def load(path,default=None):
 if path.is_symlink():raise ValueError()
 if path.exists():return json.loads(path.read_text())
 return default
def save(path,data):
 if path.is_symlink():raise ValueError()
 with tempfile.NamedTemporaryFile('w',dir=path.parent,encoding='utf-8',delete=False) as f:
  if isinstance(data,str):f.write(data)
  else:json.dump(data,f,ensure_ascii=False,separators=(',',':'))
  f.flush();os.fsync(f.fileno())
 os.replace(f.name,path)
def call(args,body=None,timeout=28):
 env=dict(HOME=str(Path.home()),PATH='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin',
  GH_HOST='github.com',GH_PROMPT_DISABLED='1',GH_NO_UPDATE_NOTIFIER='1',LANG='en_US.UTF-8')
 r=subprocess.run([GH,'api','--hostname','github.com',*args],input=body or '',capture_output=True,text=True,timeout=timeout,env=env,cwd=HERE)
 if r.returncode:raise RuntimeError('github_read')
 return json.loads(r.stdout)
def gql(file,variables):
 q=(HERE/(file+'.graphql')).read_text()
 if not q.lstrip().startswith('query '):raise ValueError()
 x=call(['graphql','--input','-'],json.dumps(dict(query=q,variables=variables)))
 if x.get('errors') or not x.get('data'):raise RuntimeError('graphql')
 return x['data']
def permission(r,mode):
 if r['isArchived']:return None
 if r['viewerPermission'] in FULL:return 'managed'
 if r['viewerPermission']=='WRITE' and mode!='managed':return 'shared' if mode=='all' else 'direct'
def repo(s):
 if not re.fullmatch(r'[A-Za-z0-9-]+/[a-zA-Z0-9._-]+',s):raise ValueError()
 return s
def pick(r):
 b=r.get('defaultBranchRef') or {};c=b.get('target') or {};rel=r.get('latestRelease') or {}
 return {'head':c.get('oid'),'ci':(c.get('statusCheckRollup') or {}).get('state'),'commit_time':c.get('committedDate'),
  'push':r.get('pushedAt'),'release':rel.get('publishedAt'),'prs':r['pullRequests']['totalCount'],'issues':r['issues']['totalCount'],
  'fork':r['isFork'],'open':{}}
def item(v,login,pr):
 ass=any(n.get('login')==login for n in v['assignees']['nodes'])
 rr=any((n.get('requestedReviewer') or {}).get('login')==login for n in v.get('reviewRequests',{}).get('nodes',[]))
 checks=next(iter((v.get('commits') or {}).get('nodes',[])),{}) or {}
 ci=((checks.get('commit') or {}).get('statusCheckRollup') or {}).get('state')
 return dict(number=int(v['number']),kind='PR' if pr else 'Issue',assign=ass,review=rr,ci=ci,sha=v.get('headRefOid'),
  authored=(v.get('author') or {}).get('login')==login,decision=v.get('reviewDecision'),draft=v.get('isDraft',False))
def fetch(cfg,old,now):
 out={};ids={};archived=0;cursor=None;points=0;partial=[]
 for _ in range(20):
  data=gql('inventory',dict(after=cursor));v=data['viewer'];points+=data['rateLimit']['cost']
  if v['id']!=cfg['id'] or v['login']!=cfg['login']:raise ValueError('account_changed')
  rows=v['repositories']
  for r in rows['nodes']:
   if r['isArchived']:archived+=1
   role=permission(r,cfg['scope'])
   if not role:continue
   name=repo(r['nameWithOwner']);rec=dict(pick(r),scope=role)
   out[name]=rec
   if rec['prs'] or rec['issues']:ids[r['id']]=name
  if not rows['pageInfo']['hasNextPage']:break
  cursor=rows['pageInfo']['endCursor']
 else:raise RuntimeError('pages')
 if not out:raise RuntimeError('empty')
 for i in range(0,len(ids),15):
  sl=list(ids)[i:i+15];data=gql('details',dict(ids=sl))
  if data['viewer']['id']!=cfg['id'] or len(data['nodes'])!=len(sl):raise RuntimeError('detail')
  points+=data['rateLimit']['cost']
  for r in data['nodes']:
   name=ids[r['id']];target=out[name]
   for k,key in [('pullRequests','prs'),('issues','issues')]:
    target[key]=r[k]['totalCount']
    if r[k]['pageInfo']['hasNextPage']:partial.append(name)
    for row in r[k]['nodes']:
     x=item(row,cfg['login'],key=='prs')
     if target['scope']=='direct' and not (x['assign'] or x['review']):continue
     target['open'][str(x['number'])]=x
 recent={};since=max(now-7*86400,old.get('seen_at',now-86400)-300)
 for page in range(1,6):
  notes=call(['notifications?all=true&per_page=100&page='+str(page)+'&since='+datetime.fromtimestamp(since,ZoneInfo('UTC')).strftime('%Y-%m-%dT%H:%M:%SZ')])
  for n in notes:
   name=n['repository']['full_name'];reason=n['reason']
   if name not in out or not n.get('unread') or reason not in NAMES:continue
   url=n['subject'].get('url') or ''
   match=re.fullmatch('https://api.github.com/repos/'+re.escape(name)+r'/(issues|pulls)/(\d+)',url)
   recent[str(n['id'])]=dict(name=name,reason=reason,number=int(match[2]) if match else None,time=stamp(n['updated_at']))
  if len(notes)<100:break
 else:partial.append('notifications')
 return dict(repos=out,notes=recent,seen_at=now,archived=archived,points=points,partial=partial)
def label(name,cfg):
 return name.split('/')[1] if name.split('/')[0]==cfg['login'] else name.replace('/',' · ')
def event(name,what,kind,num=None):
 return dict(name=name,text=what,kind=kind,num=num)
def changed(prev,cur):
 fast=[];slow=[]
 if not prev.get('seen_at'):return fast,slow
 for k,n in cur['notes'].items():
  if n['time']>max(prev.get('notes',{}).get(k,{}).get('time',0),prev['seen_at']-1):
   fast.append(event(n['name'],NAMES[n['reason']],'mention',n['number']))
 for name,r in cur['repos'].items():
  prior=prev['repos'].get(name);direct=r['scope']=='direct'
  if not prior:
   if not direct:slow.append(event(name,'新纳入巡检','add'))
   continue
  if not direct:
   fail=r['ci'] in FAIL
   if fail and (prior['head']!=r['head'] or prior['ci'] not in FAIL):fast.append(event(name,'默认分支检查失败','bad'))
   if r['ci']=='SUCCESS' and prior['ci'] in FAIL:slow.append(event(name,'默认分支检查恢复','fix'))
   if r['head'] and r['head']!=prior['head']:slow.append(event(name,'默认分支更新','head'))
   elif r['push']!=prior['push'] and r['push']:slow.append(event(name,'有新推送','push'))
   if r['release'] and r['release']!=prior['release']:slow.append(event(name,'发布新版本','release'))
   for k,x in prior['open'].items():
    if k not in r['open'] and name not in cur['partial']:slow.append(event(name,x['kind']+' 已离开开放列表','closed',x['number']))
  for k,x in r['open'].items():
   old=prior['open'].get(k,{});num=x['number']
   if x['review'] and not old.get('review'):fast.append(event(name,'PR 等你评审','review',num))
   if x['assign'] and not old.get('assign'):fast.append(event(name,x['kind']+' 已指派给你','assign',num))
   if direct:continue
   if not old and not x['assign'] and not x['review']:slow.append(event(name,'新增 '+x['kind'],'open',num))
   if x['decision']=='CHANGES_REQUESTED' and x['authored'] and old.get('decision')!=x['decision']:
    fast.append(event(name,'你的 PR 收到修改请求','changes',num))
   if x['ci'] in FAIL and not x['draft'] and (old.get('ci') not in FAIL or old.get('sha')!=x['sha'] or old.get('draft')):
    fast.append(event(name,'PR 检查失败','prbad',num))
 return fast,slow
def valid(e,cur):
 if e['kind']=='health':return True
 r=cur['repos'].get(e['name'])
 if not r:return False
 if e['kind']=='bad':return r['scope']!='direct' and r['ci'] in FAIL
 if e['kind']=='mention':return any(n['name']==e['name'] and n['number']==e['num'] for n in cur['notes'].values())
 row=r['open'].get(str(e['num']))
 if not row:return False
 if e['kind']=='prbad':return row['ci'] in FAIL and not row['draft']
 if e['kind']=='changes':return row['decision']=='CHANGES_REQUESTED'
 return bool(row.get(e['kind']))
def merge_pending(events):
 unique={}
 for e in events:unique[(e['name'],e['kind'],e['num'])]=e
 return list(unique.values())[-400:]
def format_event(e,cfg,full=False):
 name=e['name'];num=e.get('num');link=''
 if full and name:
  link='https://github.com/'+repo(name)+('/issues/'+str(num) if num else '/actions' if e['kind'] in ('bad','fix') else '')
 return (label(name,cfg)+(' #'+str(num) if num else '')+' · ' if name else '')+e['text']+('\n'+link if link else '')
def render(cur,cfg):
 now=cur['seen_at'];rs=cur['repos'];tracked=[n for n,r in rs.items() if r['scope']!='direct']
 focus=[n for n,r in rs.items() if r['scope']=='direct']
 managed=sum(1 for r in rs.values() if r['scope']=='managed')
 items=[(n,x) for n,r in rs.items() for x in r['open'].values()]
 raw=[(n,x) for n,x in items if n in tracked]
 bad=[n for n in tracked if rs[n]['ci'] in FAIL]
 flags=[(n,x) for n,x in items if x['review'] or x['assign']]
 nopr=sum(1 for n,x in raw if x['kind']=='PR')
 body=['# GitHub 项目巡检','',iso(now)[:16].replace('T',' ')+' 上海时间 · '+cfg['login'],'',
  f'管理仓库 {managed} 个 · 完整巡检 {len(tracked)} 个 · 仅关注本人 {len(focus)} 个 · 跳过归档 {cur["archived"]} 个',
  f'开放 PR {nopr} 个 · 开放 Issue {len(raw)-nopr} 个 · 默认分支失败 {len(bad)} 个','']
 if cur.get('partial'):body+=['部分仓库事项超过分页上限，明细可能不全。','']
 body+=['## 需要本人处理','']
 if not flags and not cur['notes']:body+=['当前没查到指派、直接评审请求或近期未读点名。']
 for n,x in flags:body+=[f'- {n} · {x["kind"]} #{x["number"]} · '+('等你评审' if x['review'] else '指派给你')]
 for item in cur['notes'].values():body+=['- '+item['name']+' · '+NAMES[item['reason']]+(' #'+str(item['number']) if item['number'] else '')]
 body+=['','## 默认分支失败','']
 for n in bad:
  r=rs[n];day=(r['commit_time'] or '')[:10]
  body+=['- ['+n+'](https://github.com/'+n+'/commit/'+r['head']+') · 对应提交 '+day+'，检查未通过']
 if not bad:body+=['没有检测到默认分支失败。']
 body+=['','## 开放的 PR 和 Issue','']
 for n,x in raw:
  num=x['number'];kind=x['kind'];s=' · 检查失败' if x['ci'] in FAIL else ' · 检查通过' if x['ci']=='SUCCESS' else ''
  body+=['- ['+n+' '+kind+' #'+str(num)+'](https://github.com/'+n+('/pull/' if kind=='PR' else '/issues/')+str(num)+')'+s]
 body+=['','## 全量监控名单','','| 仓库 | 最近推送（上海日期） | 默认分支检查 | PR | Issue |','| --- | --- | --- | --- | --- |']
 for n in sorted(tracked,key=lambda name:rs[name]['push'] or '',reverse=True):
  r=rs[n]
  day=at(stamp(r['push'])).strftime('%Y-%m-%d') if r['push'] else '未推送'
  s={'SUCCESS':'通过','FAILURE':'失败','ERROR':'错误','PENDING':'运行中','EXPECTED':'未开始',None:'未报告'}.get(r['ci'],'未知')
  body+=[f'| {n} | {day} | {s} | {r["prs"]} | {r["issues"]} |']
 if focus:body+=['','## 仅关注本人指派、评审和点名','',*['- '+n for n in focus]]
 body+=['','每 10 分钟拉取一次当前状态。主分支检查只反映默认分支最新提交，未报告不等于检查通过。短时间内已关闭或恢复的事件可能不会出现在快照里。']
 return '\n'.join(body)+'\n'
def commit_lines(name,kind,snapshot,cfg,limit=3):
 # Enrich only outgoing summaries. Neither the commit text nor author is saved to the polling state.
 owner,project=repo(name).split('/')
 def read(fields,decl='',**params):
  query='query Recent($owner:String!,$name:String!'+decl+'){viewer{id login} repository(owner:$owner,name:$name){'+fields+'}}'
  body=json.dumps(dict(query=query,variables=dict(owner=owner,name=project,**params)))
  result=call(['graphql','--input','-'],body,timeout=6)
  if result.get('errors') or result['data']['viewer']!=dict(id=cfg['id'],login=cfg['login']):
   raise ValueError('account_changed')
  return result['data']['repository']
 def clean(text,limit):
  text=' '.join(scrub(text).split())
  text=re.sub(r'(?i)media\s*[:：]|\[\[(?:as_document|audio_as_voice)\]\]','…',text)
  text=re.sub(r'(?i)https?://\S+|\S+@\S+\.\S+|\b[\da-f]{32,}\b|\b[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}\b','…',text)
  text=''.join(c for c in text if c.isprintable())
  return text if len(text)<=limit else text[:limit-1]+'…'
 try:
  oid=snapshot.get('head')
  partial=False
  if kind=='push':
   # pushedAt can move while HEAD stays unchanged. Compare branch tips without assuming that
   # their commit timestamps identify which individual commits this particular push introduced.
   cutoff=stamp(snapshot['push'])+60
   refs=read('refs(first:100,refPrefix:"refs/heads/"){pageInfo{hasNextPage} nodes{target{... on Commit{oid committedDate}}}}')['refs']
   partial=refs['pageInfo']['hasNextPage']
   heads=[r['target'] for r in refs['nodes'] if r and (r.get('target') or {}).get('committedDate')]
   oid=max((r for r in heads if stamp(r['committedDate'])<=cutoff),
           key=lambda r:stamp(r['committedDate']))['oid']
  if not re.fullmatch('[a-fA-F0-9]{40}',oid or ''):raise ValueError()
  head=read('object(oid:$oid){...on Commit{history(first:3){nodes{messageHeadline messageBody committedDate author{name user{login}}}}}}',
            ',$oid:GitObjectID!',oid=oid)['object']
  lines=[]
  for row in head['history']['nodes'][:limit]:
   who=row.get('author') or {}
   author=clean((who.get('user') or {}).get('login') or who.get('name') or '作者未知',22)
   title=clean(row['messageHeadline'],76) or '无标题'
   # A GitHub merge headline often contains just branch paths. The first body line is the PR subject.
   pr=re.match(r'^Merge pull request #(\d+) from ',title)
   if pr and (row.get('messageBody') or '').strip():
    subject=clean(row['messageBody'].strip().splitlines()[0],64)
    if subject:title='合并 #'+pr[1]+' · '+subject
   when=at(stamp(row['committedDate'])).strftime('%m-%d %H:%M')
   lines.append(f'· {title}  {author} · {when}')
  if lines:return ('已查分支最近提交' if partial else '最近提交')+'（北京时间）\n'+'\n'.join(lines)
 except (OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError,subprocess.SubprocessError):
  pass
 return '暂未读到提交明细。'

def digest(entries,cfg,repos=None):
 counts=Counter(e['name'] for e in entries)
 order=sorted(entries,key=lambda e:e['kind'] in ('push','head'))
 lines=['小伴帮你看过 GitHub 啦 ✨ 本次有 '+str(len(counts))+' 个项目发生变化。']
 visible=order[:12]
 targets={(e['name'],e['kind']) for e in visible if e['kind'] in ('head','push')}
 details={}
 if targets:
  if repos is None:
   local=load(STATE,{})
   repos=local.get('repos',{}) if local.get('viewer')==cfg['id'] else {}
  limit=3 if len(visible)<=2 else 2 if len(visible)<=5 else 1
  with ThreadPoolExecutor(max_workers=4) as pool:
   jobs={k:pool.submit(commit_lines,k[0],k[1],repos.get(k[0],{}),cfg,limit) for k in targets}
   details={k:f.result() for k,f in jobs.items()}
 for e in visible:
  line=format_event(e,cfg,True)
  detail=details.get((e['name'],e['kind']))
  if detail:
   first,link=line.rsplit('\n',1)
   line=first+' · '+detail+'\n'+link
  if sum(map(len,lines))+len(line)>3200:break
  lines.append(line)
 if len(entries)>len(lines)-1:lines+=['其他变化见作品库的《GitHub项目巡检》。']
 return '\n'.join(lines)
def batches(s,now):
 # A PR failure or a single failed check doesn't establish a persistent fault.
 if not 8<=at(now).hour<22:return
 critical=[];routine=[]
 for e in s['urgent']:
  if e['kind']=='bad' and s['repos'][e['name']]['scope']=='managed':
   if now-e.get('first_seen',now)>=540:critical.append(e)
  else:routine.append(e)
 if critical:yield critical,True
 if now-s.get('digest_at',0)>=5400 and (routine or s['digest']):
  yield routine+s['digest'],False

def dispatch(s,cfg,now,deliver):
 for batch,urgent in batches(s,now):
  msg=digest(batch,cfg,s['repos'])
  # Keep idempotence independent of a transient failure to fetch commit titles.
  receipt=[s.get('pending_since'),[(e,s['repos'][e['name']].get('push') if e['kind'] in ('head','push') else None) for e in batch]]
  key='gh-'+hashlib.sha256(json.dumps(receipt,sort_keys=True).encode()).hexdigest()[:28]
  ch=deliver(msg,key,urgent)
  if ch:
   s['urgent']=[e for e in s['urgent'] if e not in batch]
   if not urgent:s.update(digest=[],digest_at=now)
   s['last_notice']=dict(time=now,via=ch,count=len(batch))
 if not s['urgent'] and not s['digest']:s.pop('pending_since',None)

def cycle(old,cur,cfg):
 fast,slow=changed(old,cur)
 pending=[x for x in old.get('urgent',[]) if valid(x,cur)]
 for e in pending+fast:
  e.setdefault('first_seen',cur['seen_at'])
 urgent=merge_pending(pending+fast)
 changes=merge_pending([x for x in old.get('digest',[]) if cur['repos'].get(x['name'],{}).get('scope') in ('managed','shared')]+slow)
 s=dict(cur,urgent=urgent,digest=changes)
 for k in ('digest_at','last_notice'):
  if k in old:s[k]=old[k]
 if urgent or changes:s['pending_since']=old.get('pending_since',cur['seen_at'])
 return s
