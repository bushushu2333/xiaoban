#!/usr/bin/env python3
"""Snapshot read-only desktop metadata. Never send a message or act on a session."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
from privacy import scrub
import sqlite3
import time

PATHS = {
    "Codex": (".codex/thread_history_1.sqlite", ".codex/state_5.sqlite"),
    "ZCode": (".zcode/cli/db/db.sqlite", ".zcode/v2/tasks-index.sqlite"),
}
# Poll metadata only. Resolve title and final output once, when a queued alert is due.
CODEX_PARENT = """
 FROM meta.threads t WHERE t.source IN ('vscode','cli','exec')
 AND t.archived = 0 AND t.agent_role IS NULL AND t.attached_thread_parent_id IS NULL
 AND NOT EXISTS (SELECT 1 FROM meta.thread_spawn_edges e WHERE e.child_thread_id=t.id)
"""
ZCODE_PARENT = """
 FROM session s JOIN meta.tasks t ON t.task_id=s.id
 WHERE s.parent_id IS NULL AND s.task_type='interactive'
 AND s.time_archived IS NULL AND s.time_deleted IS NULL
 AND COALESCE(t.archived,0)=0 AND COALESCE(t.deleted,0)=0
 AND COALESCE(t.cli_deleted,0)=0
 AND t.cron_automation_id IS NULL AND t.off_peak_task_id IS NULL
"""
ZDIR = "COALESCE(NULLIF(t.root_path,''),NULLIF(s.owner_project_path,''),t.workspace_path,s.directory)"
QUERIES = {
    "Codex": """
      SELECT u.thread_id,u.turn_id,people.cwd,u.status,u.completed_at*1000,people.source
      FROM thread_turns u JOIN (SELECT t.id,t.cwd,t.source """ + CODEX_PARENT + """) people
      ON u.thread_id=people.id
      WHERE u.completed_at BETWEEN ? AND ? AND u.status IN ('completed','failed')
      AND u.first_user_item_id IS NOT NULL
      AND (u.status='failed' OR u.final_agent_item_id IS NOT NULL)
      AND (u.status='failed' OR NOT EXISTS (SELECT 1 FROM thread_turns v WHERE v.thread_id=u.thread_id
                       AND v.rollout_ordinal>u.rollout_ordinal))
      ORDER BY u.completed_at DESC LIMIT 128""",
    "ZCode": """
      SELECT u.session_id,u.turn_id,people.cwd,u.status,u.completed_at
      FROM turn_usage u JOIN (SELECT s.id,t.task_status,s.last_outcome,"""+ZDIR+""" AS cwd
       """+ZCODE_PARENT+""") people ON u.session_id=people.id
      WHERE u.completed_at BETWEEN ? AND ? AND u.status IN ('completed','error')
      AND u.status=people.task_status AND u.status=people.last_outcome
      AND NOT EXISTS (SELECT 1 FROM turn_usage v WHERE v.session_id=u.session_id
                      AND v.started_at > u.started_at)
      ORDER BY u.completed_at DESC LIMIT 128"""
}
def uri(p):
    if not p.is_file():
        raise FileNotFoundError()
    # Without sidecars SQLite may try to create them. Only use immutable for a
    # non-WAL snapshot, never ignore a live WAL.
    wal = Path(str(p)+"-wal")
    if wal.exists() and not Path(str(p)+"-shm").is_file():
        raise sqlite3.OperationalError("missing WAL sidecar")
    return p.as_uri()+"?mode=ro"+("" if wal.exists() else "&immutable=1")

@contextmanager
def source(home, app):
    db, meta = [uri(home / p) for p in PATHS[app]]
    conn = sqlite3.connect(db, uri=True, timeout=0.2)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("ATTACH DATABASE ? AS meta", (meta,))
        deadline = time.monotonic()+1.5
        conn.set_progress_handler(lambda: int(time.monotonic()>deadline), 10000)
        yield conn
    finally:
        conn.close()

# Resolve only event IDs that are about to be shown. Neither transcript snippets nor
# session identifiers are stored in the timer's queue. Works for pre-upgrade events.
_MACHINE = re.compile(
    r'(?i)(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{1,12}|(?<![a-z0-9])[0-9a-f]{8,}(?![a-z0-9])'
    r'|(?:[a-z0-9_.-]+-)?(?:users|volumes|home|private|var|opt|tmp|gemini-antigravity)-[a-z0-9_.-]+'
    r'|(?:ses|msg|thread|turn|task|call)_[a-z0-9_-]{8,}|[a-z0-9_-]{35,}|^\d+-[0-9a-f]{4,}$)')
_RESULT = re.compile(r'已|完成|修复|通过|释放|腾出|失败')
_PATH = re.compile(r'(?:https?://|(?:~|[A-Za-z]:)?/)[^\s，。；、！？）)\]]+')
_PROTECTED = re.compile(r'(?i)(?:〔[^〕]*隐藏〕|\b(?:bearer|authorization|password|secret|api[_-]?key)\b|(?:密钥|口令|密码|验证码)\s*[:：=]|\b(?:\d{1,3}\.){3}\d{1,3}\b|\b\d{11}\b)')


def phrase(raw, size=60, *, result=False):
    """One short public-facing excerpt. Skip paths, code, IDs and credentials."""
    value=scrub(str(raw or '')[:2000])
    value=re.sub(r'```.*?(?:```|\Z)','',value,flags=re.S)
    value=re.sub(r'\[([^\]]+)\]\([^)]+\)',r'\1',value)
    for line in value.splitlines():
        if _PROTECTED.search(line) or (result and _MACHINE.search(line)):
            continue
        if line.lstrip().startswith(('|','<','{','#!','$ ','# ','##')) or (result and line.rstrip().endswith((':','：'))):
            continue
        line=' '.join(_MACHINE.sub(' ',_PATH.sub(' ',line)).split())
        line=line.replace('**','').replace('`','').strip(' #*-·>，：:、;；')
        line=re.sub(r'^(?:\d+[.)、]\s+|主人[，、]\s*)','',line)
        if not re.search(r'[\u3400-\u9fffA-Za-z]{2}',line):
            continue
        parts=re.split(r'(?<=[。！？!?])|(?<=\.)\s+',line,maxsplit=2)
        first=parts[0]
        if len(parts)>1 and len(first)<12:
            first+=parts[1]
        elif result and len(parts)>1 and not _RESULT.search(first) and _RESULT.search(parts[1]):
            first=parts[1].strip()
        first=first.strip().rstrip('。.!！')
        if first.casefold() in ('','test output','ok','done','完成','已完成','成功','搞定了','好的','好嘞','untitled','新任务','新对话','本地项目'):
            continue
        return first if len(first)<=size else first[:size-1].rstrip()+'…'
    return ''


def _codex(db,sid,turn):
    title,ask,answer=db.execute("""SELECT coalesce(nullif(t.name,''),t.title),u.first_user_item_id,u.final_agent_item_id
        FROM thread_turns u JOIN meta.threads t ON u.thread_id=t.id WHERE u.thread_id=? AND u.turn_id=?""",(sid,turn)).fetchone()
    text={}
    for key,kind,raw in db.execute("""SELECT item_id,item_type,item_json FROM thread_items
         WHERE thread_id=? AND turn_id=? AND item_id IN (?,?)""",(sid,turn,ask,answer)):
        item=json.loads(raw)
        if item.get('delivery') or item.get('moderation'):continue
        if key==ask and kind=='userMessage':
            text[key]=' '.join(x.get('text','') for x in item.get('content',[]) if isinstance(x,dict) and x.get('type')=='text')
        if key==answer and kind=='agentMessage':
            text[key]=item.get('text')
    return title,text.get(ask),text.get(answer)


def _zcode(db,sid,turn):
    title,mid,start,end=db.execute("""SELECT coalesce(nullif(t.title,''),s.title),u.user_message_id,u.started_at,u.completed_at
      FROM turn_usage u JOIN session s ON s.id=u.session_id LEFT JOIN meta.tasks t ON s.id=t.task_id
      WHERE u.session_id=? AND u.turn_id=?""",(sid,turn)).fetchone()
    base="""SELECT substr(p.data ->> '$.text',1,2000) FROM message m
      JOIN part p ON p.message_id=m.id AND p.session_id=m.session_id
      WHERE m.session_id=? AND p.data ->> '$.type'='text'
      AND NOT coalesce(p.data ->> '$.synthetic',0) AND NOT coalesce(p.data ->> '$.ignored',0) """
    question=db.execute(base+"""AND m.id=? AND m.data ->> '$.role'='user'
        ORDER BY p.sequence LIMIT 1""",(sid,mid)).fetchone()
    answer=db.execute(base+"""AND m.time_created BETWEEN ? AND ? AND m.data ->> '$.parentID'=?
        AND m.data ->> '$.role'='assistant' AND m.data ->> '$.finish'='stop'
        ORDER BY m.time_created DESC,m.sequence DESC,p.sequence DESC LIMIT 1""",(sid,start,end,mid)).fetchone()
    return title,question and question[0],answer and answer[0]


def _claude(home,lower,upper,*,lookup=False):
    """A touched transcript is not a completion. Require a dated main-thread end_turn."""
    root=home/'.claude/projects'
    for path in root.glob('*/*.jsonl'):
        if path.is_symlink() or path.parent.is_symlink():continue
        try:
            size=path.stat()
            if size.st_mtime*1000<lower:continue
            with path.open('rb') as f:
                f.seek(max(0,size.st_size-512*1024))
                lines=f.read(512*1024).splitlines()
        except OSError:
            continue
        title=ask=''
        results=[]
        for raw in lines:
            try:e=json.loads(raw)
            except ValueError:continue
            if not isinstance(e,dict) or e.get('sessionId')!=path.stem or e.get('isSidechain') or e.get('isMeta'):continue
            title=e.get('customTitle') or e.get('aiTitle') or title
            msg=e.get('message') or {}
            if not isinstance(msg,dict):continue
            parts=msg.get('content')
            if not isinstance(parts,(list,str)):continue
            text=parts if isinstance(parts,str) else ' '.join(x['text'] for x in parts if isinstance(x,dict) and x.get('type')=='text' and isinstance(x.get('text'),str))
            if e.get('type')=='user' and text:
                ask=text
                if not lookup:results.clear()
            elif e.get('type')=='assistant' and msg.get('stop_reason')=='end_turn' and text and e.get('uuid'):
                try:ts=round(datetime.fromisoformat(e['timestamp'].replace('Z','+00:00')).timestamp()*1000)
                except (KeyError,TypeError,ValueError):continue
                if not lookup:results.clear()
                if lower<=ts<=upper:results.append((e,ts,text,ask))
        for e,ts,result,ask in results:
            event=record('Claude Code',path.stem,e['uuid'],e.get('cwd'),'turn_completed',ts,home)
            # An expired, unnamed SDK scratch run has no follow-up project. Also retire any queued receipt.
            cwd=e.get('cwd') or ''
            if (not title and e.get('entrypoint')=='sdk-cli'
                    and cwd.startswith(('/private/tmp/','/tmp/','/private/var/folders/'))
                    and not Path(cwd).exists()):
                if lookup:yield event,path.stem,('','','')
                continue
            yield event,path.stem,(title,ask,result)


def project(raw, home):
    if not raw or not os.path.isabs(raw):
        return "本地项目"
    p = Path(raw)
    name = p.name
    if (p in (home, home/"Documents", home/"Downloads", home/"Desktop")
        or _MACHINE.search(name) or name.startswith(".") or len(name)>55 or not name.isprintable() or scrub(name)!=name):
        return "本地项目"
    return name.strip() or "本地项目"

def _key(app,session,key,status):
    return hashlib.sha256(json.dumps([app,session,key,status]).encode()).hexdigest()[:32]

def record(app, session, key, path, status, ts, home):
    return dict(id=_key(app, session, key, status),assistant=app,session_id=session,turn_id=key,
                project=project(path,home),status=status,ts=ts/1000)
def completed(home, app, lower, upper, exec_since=0):
    unit = 1000 if app=="Codex" else 1
    with source(home,app) as conn:
        rows = conn.execute(QUERIES[app], ((lower+unit-1)//unit, upper//unit)).fetchall()
        pinned=set()
        if rows:
            table,ident,flag=(("threads","id","is_pinned") if app=="Codex" else ("tasks","task_id","pinned"))
            if flag in {r[1] for r in conn.execute(f"PRAGMA meta.table_info({table})")}:
                pinned={r[0] for r in conn.execute(f"SELECT {ident} FROM meta.{table} WHERE {flag}=1")}
    for session, turn, cwd, outcome, ts, *source_name in reversed(rows):
        if source_name==["exec"] and ts<exec_since:
            continue
        event=record(app, session, turn, cwd, "turn_completed" if outcome=="completed" else "turn_failed", ts, home)
        # A later pin toggle cannot give an already queued turn a second ID.
        if outcome=="completed" and session in pinned:
            event["status"]="key_result"
        yield event
