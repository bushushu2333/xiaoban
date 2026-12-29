"""Owner's agenda. Board status comes only from the mounted Markdown files."""
import contextlib, datetime, os, re, sqlite3, time
from pathlib import Path
from zoneinfo import ZoneInfo
from privacy import scrub

SH=ZoneInfo('Asia/Shanghai')
Z=Path(__file__).resolve().parents[1]
DB=Z/'data/pa.db'

def now():return int(time.time())
def fmt(stamp):return datetime.datetime.fromtimestamp(stamp,SH).strftime('%Y-%m-%d %H:%M')

def when(val):
 if 'T' not in val and ' ' not in val:raise ValueError('缺少时间，请指定小时和分钟。')
 a=datetime.datetime.fromisoformat(val)
 return int((a if a.tzinfo else a.replace(tzinfo=SH)).timestamp())

def weekday_at(due,repeat):
 if repeat=='weekdays':
  while datetime.datetime.fromtimestamp(due,SH).weekday()>4:due+=86400
 return due

def clean(s,n=300):
 t=' '.join(s.split())
 if not t or scrub(t)!=t or len(t)>n:raise ValueError('请提供 1 至 300 字、不含凭据的提醒内容。')
 return t

def label(title,today,created):
 # A dated priority label is valid only on that date. Never modify the original ledger.
 m=re.match(r'^(\d{1,2})月(\d{1,2})日优先\s*·\s*(?=\S)',title)
 if m and created:
  try:
   d=datetime.date(int(fmt(created)[:4]),int(m[1]),int(m[2]))
   if d.isoformat()<today:title=title[m.end():]
  except ValueError:pass
 return scrub(title)

@contextlib.contextmanager
def db(readonly=False):
 target=DB.as_uri()+'?mode=ro' if readonly else DB
 with contextlib.closing(sqlite3.connect(target,uri=readonly,timeout=3)) as c, c:
  c.row_factory=sqlite3.Row
  c.execute('PRAGMA trusted_schema=OFF')
  if readonly:
   c.execute('PRAGMA query_only=ON')
  else:
   c.execute('BEGIN IMMEDIATE')
   c.execute('''CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,title TEXT NOT NULL,due INTEGER,
    repeat TEXT,state TEXT,attempts INTEGER DEFAULT 0,not_before INTEGER DEFAULT 0,
    created INTEGER,delivered INTEGER,channel TEXT,urgent INTEGER NOT NULL DEFAULT 0)''')
   if 'urgent' not in [r[1] for r in c.execute('pragma table_info(tasks)')]:
    c.execute('ALTER TABLE tasks ADD COLUMN urgent INTEGER NOT NULL DEFAULT 0')
  yield c

def row(r):
 return dict(id=r['id'],task=label(r['title'],fmt(now())[:10],r['created']),due=fmt(r['due']) if r['due'] else None,
             repeat=r['repeat'],state=r['state'],last_delivery=fmt(r['delivered']) if r['delivered'] else None,
             channel=r['channel'],urgent=bool(dict(r).get('urgent')))

def listing(limit=16,done=False,query='',key=''):
 if not DB.exists():return []
 with db(readonly=True) as c:
  status="('done','cancelled')" if done else "('open','notified','sending')"
  rows=c.execute(f'SELECT * FROM tasks WHERE state IN {status} ORDER BY due IS NULL,due,created DESC')
  return [row(r) for r in rows if (not key or key==r['id']) and query.casefold() in r['title'].casefold()][:limit]

def _title_id(title):
 # Normalize typography. Never equate different abbreviations by substring.
 import unicodedata
 return ''.join(unicodedata.normalize('NFKC',title).casefold().split()).rstrip('。，！!')

def preserve_codes(title,source):
 # Keep the capitalization and spelling of explicit acronyms, including near
 # matches from an older task which the model may have copied in error.
 tokens=r'(?<![A-Za-z0-9])[A-Z]{3,}(?![A-Za-z0-9])'
 stated=set(re.findall(tokens,source))
 for term in re.findall(tokens,title):
  if term in stated:continue
  near=[x for x in stated if abs(len(x)-len(term))==1 and (x.endswith(term) or term.endswith(x))]
  if len(near)==1:
   title=re.sub(r'(?<![A-Za-z0-9])'+term+r'(?![A-Za-z0-9])',near[0],title)
 return title

def _existing(c,title,repeat,due,window):
 candidates=list(c.execute("""SELECT * FROM tasks WHERE repeat=? AND state IN ('open','notified','sending')
                            AND (due IS ? OR abs(due-?)<=?)""",(repeat,due,due,window)))
 key=_title_id(title)
 for r in candidates:
  if _title_id(r['title'])==key:return r
 # Short, generic follow-up on a named project. Only reuse a unique matching
 # object, never conflate two specific actions or two distinct project codes.
 tag=re.search(r'(?<![a-z0-9])[a-z][a-z0-9-]{2,}',key)
 if not tag:return
 prefix=key[:tag.start()]
 for part in ('请','帮我','继续','抓紧','尽快','推进','搞定','搞完','完成','处理','跟进','把'):
  prefix=prefix.removeprefix(part)
 if prefix:return
 hits=[]
 for r in candidates:
  other=_title_id(r['title'])
  ref=re.search(r'(?<![a-z0-9])[a-z][a-z0-9-]{2,}',other)
  if ref and key[tag.start():]==other[ref.start():]:hits.append(r)
 if len(hits)==1:return hits[0]

def _edit(c,a):
 verb=a.get('action','list')
 key=str(a.get('id') or '')
 if verb not in ('add','done','cancel','reschedule'):raise ValueError('未知的待办操作。')
 if 'urgent' in a and type(a['urgent']) is not bool:raise ValueError('urgent 必须是布尔值。')
 existing=None
 if verb!='add':
  existing=c.execute("SELECT * FROM tasks WHERE id=? AND state IN ('open','notified')",(key,)).fetchone()
  if not existing:return {'error':'未找到活动待办，先查列表核对。'}
 if verb in ('add','reschedule'):
  delta=a.get('delay_minutes')
  if delta is not None:
   if a.get('at') or type(delta)!=int or not 1<=delta<=10080:return {'error':'相对时间仅填 1 至 10080 的整数分钟数。'}
   due=now()+delta*60
  else:due=when(a['at']) if a.get('at') else None
  repeat=a.get('repeat') or (existing['repeat'] if existing else 'once')
  urgent=a.get('urgent',existing['urgent'] if existing else False)
  if repeat not in ('once','daily','weekdays','weekly'):raise ValueError('未知的重复周期。')
  if due is None and (repeat!='once' or verb=='reschedule' or urgent):raise ValueError('请指定到期时间。')
  if due is not None and not now()-30<=due<=now()+86400*3660:return {'error':'时间已过或超范围。当前北京时间 '+fmt(now())}
  due=weekday_at(due,repeat)
 if verb=='add':
  title=clean(a.get('task',''))
  match=_existing(c,title,repeat,due,28 if delta else 0)
  if match:return {'duplicate':True,**row(match)}
  key=os.urandom(4).hex()
  c.execute('INSERT INTO tasks(id,title,due,repeat,state,created,urgent) VALUES (?,?,?,?,?,?,?)',(key,title,due,repeat,'open',now(),urgent))
 elif verb=='reschedule':
  c.execute("UPDATE tasks SET due=?,repeat=?,urgent=?,state='open',attempts=0,not_before=0,delivered=NULL,channel=NULL WHERE id=?",(due,repeat,urgent,key))
 else:
  c.execute('UPDATE tasks SET state=? WHERE id=?',('done' if verb=='done' else 'cancelled',key))
 return row(c.execute('SELECT * FROM tasks WHERE id=?',(key,)).fetchone())

def edit(a):
 with db() as c:return _edit(c,a)

def edit_many(items,ref='',connection=None):
 """Commit all items and their source references together or none of them."""
 if not items or len(items)>40:raise ValueError('请提供 1 至 40 项任务。')
 if connection is None:
  with db() as c:return edit_many(items,ref,c)
 c=connection
 results=[]
 for a in items:
  result=_edit(c,a)
  if 'error' in result:raise ValueError(result['error'])
  if ref and not result.get('duplicate'):
   import json
   c.execute('insert or replace into state values(?,?,?)',('task_source/'+result['id'],json.dumps(dict(ref=ref,ts=now())),now()))
  results.append(result)
 return results

def receipt(changes):
 """Present the final state once, including when a turn corrected its own time."""
 by_id={}
 for action,item in changes:
  initial=by_id.get(item['id'],(action,))[0]
  if initial=='add' and action=='reschedule':action='add'
  by_id[item['id']]=(action,item)
 groups={}
 for verb,item in by_id.values():
  line=item['task']+(' · '+item['due'] if item.get('due') else '')+('（已有）' if item.get('duplicate') else '')
  groups.setdefault(verb,[]).append(line)
 labels={'add':'已记下','reschedule':'已改时间','cancel':'已取消','done':'已完成'}
 return '\n'.join(labels[v]+(' · '+lines[0] if len(lines)==1 else f' {len(lines)} 件 🐾\n'+'\n'.join(f'{n}. {t}' for n,t in enumerate(lines,1))) for v,lines in groups.items())

def take():
 if not DB.exists():return
 with db(readonly=True) as c:
  if not c.execute("SELECT 1 FROM tasks WHERE state IN ('open','sending') AND due<=? AND not_before<=? LIMIT 1",(now(),now())).fetchone():return
 with db() as c:
  t=now()
  while True:
   r=c.execute("SELECT * FROM tasks WHERE state IN ('open','sending') AND due<=? AND not_before<=? ORDER BY due LIMIT 1",(t,t)).fetchone()
   if not r:return
   if r['repeat']!='weekdays' or datetime.datetime.fromtimestamp(t,SH).weekday()<5:break
   due=r['due']+86400*((t-r['due'])//86400)
   due=weekday_at(due,'weekdays')
   if due<=t:due=weekday_at(due+86400,'weekdays')
   c.execute("UPDATE tasks SET due=?,state='open',attempts=0,not_before=0 WHERE id=?",(due,r['id']))
  c.execute("UPDATE tasks SET state='sending',not_before=?,attempts=attempts+1 WHERE id=?",(t+180,r['id']))
  return dict(r)
def finish(r,channel):
 t=now()
 with db() as c:
  if not channel:
   c.execute("UPDATE tasks SET state='open',not_before=? WHERE id=? AND state='sending'",(t+min(1800,60*2**min(5,r['attempts'])),r['id']));return
  due=r['due'];state='notified'
  if r['repeat']!='once':
   state='open'
   while due<=t or (r['repeat']=='weekdays' and datetime.datetime.fromtimestamp(due,SH).weekday()>4):
    due+=86400*(7 if r['repeat']=='weekly' else 1)
  c.execute("UPDATE tasks SET state=?,due=?,delivered=?,channel=?,attempts=0,not_before=0 WHERE id=? AND state='sending'",(state,due,t,channel,r['id']))
