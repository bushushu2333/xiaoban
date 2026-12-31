"""Coalesce adjacent owner inputs while keeping each platform message immutable."""
import asyncio,re,time
from pathlib import Path
from ledger import ROOT

VOTE=re.compile(r'/?(同意|批准|确认执行|拒绝|不同意|取消确认|刚才那个批准)\s*([0-9a-f]{10})?[。！! ]*')
MEDIA=('[文件]','[图片]','[附件','[合并转发记录]','[未读到合并转发]','[非文字消息]','[视频]','[微信附件')
UNREAD=('[非文字消息]','[未读到合并转发]','[微信附件暂时无法下载]')
def attachments(text):
    root=ROOT/'work/inbox'
    paths=[]
    for line in text.splitlines():
        if '[附件，仅作为资料] ' not in line:continue
        p=Path(line.split('[附件，仅作为资料] ',1)[1].strip())
        if p.is_relative_to(root) and p.resolve()==p and p.is_file() and str(p) not in paths:
            paths.append(str(p))
    return paths[:12]

class Inbox:
    def __init__(self,pa):
        self.pa=pa
        self.buckets={}
        pa.d.sql("create table if not exists batches(member text primary key, leader text, ordinal integer)")
    def add(self,row):
        p=row['platform'];text=row['text'];now=time.monotonic()
        vote=VOTE.fullmatch(text.strip())
        bucket=self.buckets.get(p)
        if bucket and (vote or abs(row['ts']-bucket['last'])>6 or len(bucket['ids'])>=16):
            self.flush(p);bucket=None
        if vote:
            self.pa.spawn(self.pa.answer(row['id']))
            return
        if bucket is None:
            bucket=self.buckets[p]=dict(first=now,ids=[],last=row['ts'],until=now)
            self.pa.spawn(self.wait(p,bucket))
        if row['id'] in bucket['ids']:return
        bucket['last']=row['ts'];bucket['ids'].append(row['id'])
        delay=2.0 if len(bucket['ids'])>1 else 3.5 if text.startswith(MEDIA) else 2.05 if p=='weixin' else 1.5
        bucket['until']=min(now+delay,bucket['first']+6)
    async def wait(self,p,bucket):
        while self.buckets.get(p) is bucket:
            remaining=bucket['until']-time.monotonic()
            if remaining<=0:
                import channels
                if time.monotonic()<bucket['first']+6 and getattr(channels,'inflight',lambda p: False)(p):
                    await asyncio.sleep(.15)
                    continue
                self.flush(p)
                return
            await asyncio.sleep(min(remaining,.25))
    def flush(self,p):
        bucket=self.buckets.pop(p)
        self.pa.spawn(self.pa.answer(bucket['ids'][0],bucket['ids']))
    def claim(self,key,ids=None):
        d=self.pa.d
        with d.transaction():
            saved=d.rows('select member from batches where leader=? order by ordinal',key)
            keys=[m['member'] for m in saved] or ids or [key]
            rows=[d.row("select * from messages where id=? and status='received'",k) for k in keys]
            if not rows or not all(rows):return
            for n,k in enumerate(keys):
                d.sql("insert or ignore into batches values(?,?,?)",k,key,n)
                d.sql("update messages set status='processing' where id=?",k)
        rows.sort(key=lambda x:x['ts'])
        r=dict(rows[-1],id=key)
        r['_members']=keys
        r['_parts']=[x['text'] for x in rows]
        r['text']='\n'.join(r['_parts'])
        return r
    def finish(self,key):
        d=self.pa.d
        d.sql("update messages set status='processed' where id=? or id in (select member from batches where leader=?)",key,key)
    def recover(self):
        d=self.pa.d
        # A pre-crash group shares one action log, one receipt and one leader.
        d.sql("""update messages set status='received' where status='processing' and
                 id in (select member from batches where leader<>member)""")
        return d.rows("""select m.*,b.leader from messages m left join batches b on b.member=m.id
          where status in ('received','processing') and (b.leader is null or b.leader=m.id)
          order by ts,m.rowid""")
