"""Read-only first-party transcripts. Separate keyword evidence from current activity."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import json
import os
import sqlite3
import time
import zlib

from privacy import scrub
import watch

HOME = Path.home()
NAMES = {'codex': 'Codex', 'zcode': 'ZCode', 'claude': 'Claude Code', 'antigravity':'Antigravity'}
CATALOG = {
    'codex': """
    SELECT t.id,t.cwd,coalesce(nullif(t.name,''),t.title),coalesce(t.updated_at_ms,t.updated_at*1000),
           u.status,u.turn_id,t.archived,t.is_pinned,u.completed_at*1000,t.rollout_path
    FROM meta.threads t LEFT JOIN thread_turns u ON t.id=u.thread_id AND u.turn_id=(
        SELECT turn_id FROM thread_turns WHERE thread_id=t.id ORDER BY rollout_ordinal DESC LIMIT 1)
    WHERE t.source IN ('exec','cli','vscode') AND t.agent_role IS NULL
          AND (t.attached_thread_parent_id IS NULL OR t.thread_source='user')""",
    'zcode': """
    SELECT s.id,coalesce(nullif(t.root_path,''),nullif(s.owner_project_path,''),t.workspace_path,s.directory),
           coalesce(t.title,s.title),max(s.time_updated,coalesce(t.updated_at,0),coalesce(m.time_updated,0)),
           CASE WHEN t.task_status='running' OR m.time_created>u.completed_at OR m.time_updated>u.completed_at
                       OR (u.turn_id IS NULL AND json_extract(m.data,'$.role')='user')
                       OR (u.turn_id IS NOT NULL AND u.completed_at IS NULL)
                  THEN 'running' ELSE coalesce(s.last_outcome,u.status,t.task_status) END,
           coalesce(u.turn_id,m.id),(s.time_archived IS NOT NULL OR coalesce(t.archived,0)),
           t.pinned,u.completed_at,m.id
    FROM session s LEFT JOIN meta.tasks t ON t.task_id=s.id
    LEFT JOIN message m ON m.id=(SELECT id FROM message WHERE session_id=s.id
                                  ORDER BY sequence DESC,time_created DESC,id DESC LIMIT 1)
    LEFT JOIN turn_usage u ON u.session_id=s.id AND u.turn_id=(
        SELECT turn_id FROM turn_usage WHERE session_id=s.id ORDER BY started_at DESC LIMIT 1)
    WHERE s.parent_id IS NULL AND s.time_deleted IS NULL AND coalesce(t.deleted,0)=0
          AND coalesce(t.cli_deleted,0)=0 AND s.task_type='interactive'"""
}


def _lines(path):
    with path.open('rb') as f:
        for line in f:
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    yield obj
            except (ValueError, UnicodeError):
                continue  # a live writer can still be appending the last record


def _text(parts):
    return parts if isinstance(parts, str) else '\n'.join(
        p.get('text', '') for p in parts or [] if isinstance(p, dict) and p.get('type') == 'text')


def _claude(since_ms=0):
    root = HOME / '.claude'
    active = {}
    for path in (root / 'sessions').glob('*.json'):
        try:
            e = json.loads(path.read_bytes())
            os.kill(int(e['pid']), 0)
            active[e['sessionId']] = e.get('status') or 'active'
        except (ValueError, KeyError, OSError):
            continue
    for path in (root / 'projects').glob('*/*.jsonl'):
        if path.is_symlink() or (since_ms and path.stat().st_mtime*1000<since_ms):
            continue
        title = cwd = turn = state = ''
        messages = []
        for e in _lines(path):
            if e.get('isSidechain') or e.get('sessionId') != path.stem:
                continue
            title = e.get('customTitle') or e.get('aiTitle') or title
            if e.get('type') not in ('assistant', 'user') or e.get('isMeta'):
                continue
            cwd = e.get('cwd') or cwd
            msg = e.get('message') or {}
            text = _text(msg.get('content'))
            if text.strip():
                title = title or text
                turn = e.get('turnPromptId') or e.get('promptId') or e.get('uuid')
                messages.append((e['type'], text))
                state = 'completed' if msg.get('stop_reason') == 'end_turn' else 'unknown'
        if messages:
            ts = path.stat().st_mtime_ns // 1_000_000
            yield (path.stem, cwd, title, ts, active.get(path.stem, state), turn,
                   False, False, ts, messages[::-1])


def _row(provider, fields):
    sid, cwd, title, ts, status, turn, archived, pinned, ended, extra = fields
    if provider=='zcode':
        if status=='running':
            turn, ended = extra, None
    if status in ('running','inProgress') and time.time()*1000 - ts > 3_600_000:
        status = 'unverified'
    return dict(provider=provider, session_id=sid, cwd=cwd or '', title=scrub(title or '')[:150],
                status=status or 'unknown', turn_id=turn or '', archived=bool(archived),
                updated_at=datetime.fromtimestamp(ts / 1000).astimezone().isoformat(timespec='seconds'),
                _ts=ts, _ended=ended, _pinned=pinned, _extra=extra)


def _rows(provider='', session_id='', *, since_ms=0):
    if provider and provider not in NAMES:
        raise ValueError('provider 应为 codex、zcode、claude 或 antigravity')
    rows, errors = [], []
    for key in ([provider] if provider else NAMES):
        try:
            if key == 'antigravity':
                from antigravity_read import rows as brain_rows
                records = brain_rows(HOME,session_id,since_ms)
            elif key == 'claude':
                records = _claude(since_ms)
            else:
                with watch.source(HOME, NAMES[key]) as db:
                    records = db.execute(CATALOG[key]).fetchall()
            rows.extend(_row(key, r) for r in records if not session_id or r[0] == session_id)
        except (sqlite3.Error, OSError, ValueError) as exc:
            errors.append(f'{NAMES[key]} 读取失败（{type(exc).__name__}）')
    return sorted(rows, key=lambda r: -r['_ts']), errors


def read_only(provider):
    if provider!='antigravity':return False
    import agy_client
    return not agy_client.ready()

def _public(row):
    fields = {k: v for k, v in row.items() if not k.startswith('_')}
    fields['cwd'] = scrub(fields['cwd'])
    if row['provider']=='antigravity':
        info=row['_extra']
        fields.update(read_only=read_only('antigravity'),source='Antigravity Brain；cwd 是资料目录，状态未知',
                      has_user_request=info['has_request'],artifact_count=info['artifact_count'])
    return fields


def _scope(rows, days, exclude_id):
    cutoff = time.time()*1000 - int(days)*86400000 if int(days)>0 else 0
    return [r for r in rows if r['_ts'] >= cutoff and r['session_id']!=exclude_id]


def list_sessions(provider='', limit=8, offset=0, days=0, exclude_id=''):
    rows, errors = _rows(provider)
    rows = [r for r in _scope(rows,days,exclude_id) if not r['archived']]
    offset, limit = max(0,int(offset)), max(1,min(50,int(limit)))
    return dict(sessions=[_public(r) for r in rows[offset:offset+limit]],
                has_more=len(rows)>offset+limit, errors=errors)


def _messages(db, r):
    sid = r['session_id']
    if r['provider'] == 'antigravity':
        yield from r['_extra']['messages']
    elif r['provider'] == 'claude':
        yield from r['_extra']
    elif r['provider'] == 'zcode':
        sql = """SELECT json_extract(m.data,'$.role'),json_extract(p.data,'$.text')
                 FROM message m JOIN part p ON m.id=p.message_id
                 WHERE m.session_id=? AND p.session_id=m.session_id
                   AND json_extract(p.data,'$.type')='text'
                   AND NOT coalesce(json_extract(p.data,'$.synthetic'),0)
                   AND NOT coalesce(json_extract(p.data,'$.ignored'),0)
                 ORDER BY m.sequence DESC,m.time_created DESC,p.sequence DESC,p.time_created DESC"""
        for role, text in db.execute(sql, (sid,)):
            if role in ('user','assistant') and text:
                yield role, text
    else:
        sql = """SELECT item_json FROM thread_items WHERE thread_id=?
                 AND item_type IN ('userMessage','agentMessage') ORDER BY rollout_ordinal DESC"""
        found = False
        for raw, in db.execute(sql, (sid,)):
            msg = json.loads(raw)
            if msg.get('delivery') or msg.get('moderation'):
                continue
            user = msg['type'] == 'userMessage'
            text = _text(msg.get('content')) if user else msg.get('text')
            if text:
                found = True
                yield ('user' if user else 'assistant'), text
        if not found and r['_extra']:
            path = Path(r['_extra']).resolve()
            roots = (HOME / '.codex' / d for d in ('sessions', 'archived_sessions'))
            if path.is_file() and sid in path.name and any(path.is_relative_to(p.resolve()) for p in roots):
                items = []
                for e in _lines(path):
                    data = e.get('payload') or {}
                    role = {'user_message':'user','agent_message':'assistant'}.get(data.get('type'))
                    if e.get('type') == 'event_msg' and role and data.get('message'):
                        items.append((role, data['message']))
                yield from reversed(items)


# Per-process only. No cache of raw credentials, tool output, reasoning or active turns.
_INDEX = {}


def _visible(db, row, by_id):
    if by_id or row['provider']=='claude' or row['status'] not in ('completed','error','failed','interrupted'):
        return _messages(db, row)
    key = (row['provider'],row['session_id'])
    version = (row['_ts'],row['turn_id'])
    cached = _INDEX.get(key)
    if cached and cached[0]==version and time.monotonic()-cached[1] < 1200:
        return json.loads(zlib.decompress(cached[2]))
    messages = [(role,scrub(text)) for role,text in _messages(db,row)]
    if len(_INDEX) >= 1200:
        _INDEX.clear()
    _INDEX[key] = (version,time.monotonic(),zlib.compress(json.dumps(messages,ensure_ascii=False).encode(),1))
    return messages


def _artifact_hit(row,terms):
    if row['provider']!='antigravity':return None
    extra=row['_extra']
    for field,items in [('summary',extra['summaries']),('artifact',[a['name'] for a in extra['artifacts']])]:
        for text in items:
            if any(t in text.casefold() for t in terms):
                return dict(role=field,text=text[:200])


def _candidate(r, messages, terms):
    # Relevance is based on provenance and time, never inferred from a topic dictionary.
    first = next((t for role,t in reversed(messages) if role=='user'),'')
    evidence = next((key for key,value in [('title',r['title']),('path',r['cwd']),('first_request',first[:300])]
                     if any(term in value.casefold() for term in terms)), 'message_only')
    hit, strength = None, 0
    for role, text in messages:
        folded = text.casefold()
        matches = [j for t in terms if (j:=folded.find(t)) >= 0]
        if not matches:
            continue
        rank = len(matches)*3 + int(role=='user') + int(role=='user' and text==first)
        if rank > strength:
            strength = rank
            start = max(0,min(matches)-50)
            hit = dict(role=role,text=('…' if start else '')+scrub(text)[start:start+130])
    if r['provider']=='antigravity' and not r['_extra']['has_request']:
        # Agent-only side tasks have no verified user title. Do not promote a paraphrase to a primary hit.
        evidence='message_only'
    if evidence=='message_only' and (match:=_artifact_hit(r,terms)):
        evidence,hit=match['role'],match
    if hit is None and evidence=='message_only':
        return None
    age = max(0,int((time.time()*1000-r['_ts'])//86400000))
    score = (dict(title=9,path=8,first_request=7,summary=7,artifact=7,message_only=1)[evidence] +
             min(3,strength//3) + 6/(1+age/7) - 2*int(r['archived']))
    fields = dict(provider=r['provider'],session_id=r['session_id'],title=r['title'][:68],
                  project=scrub(Path(r['cwd']).name)[:60],status=r['status'],archived=r['archived'],
                  updated_at=r['updated_at'],age_days=age,evidence=evidence,
                  match=hit or dict(role=evidence,text=scrub(r['title'] if evidence=='title' else r['cwd'])[:130]))
    if r['provider']=='antigravity':
        fields.update(project='Antigravity Brain',read_only=read_only('antigravity'),has_user_request=r['_extra']['has_request'])
    return score, r['_ts'], fields


def _search(provider, rows, terms, offset, limit, by_id):
    from contextlib import nullcontext
    hits, errors = [], []
    try:
        with (nullcontext() if provider in ('claude','antigravity') else watch.source(HOME, NAMES[provider])) as db:
            deadline = time.monotonic() + 24
            if db:
                db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            for r in rows:
                if not by_id:
                    if hit := _candidate(r,list(_visible(db,r,False)),terms):
                        hits.append(hit)
                    continue
                messages, latest = [], ''
                for role, text in _messages(db,r):
                    if not text.strip():
                        continue
                    if role=='assistant' and not latest:
                        latest = scrub(text)[:220]
                    safe = scrub(text)
                    if terms:
                        folded = safe.casefold()
                        pos = min((j for t in terms if (j:=folded.find(t))>=0),default=-1)
                        if pos<0:
                            continue
                        start = max(0,pos-100)
                        messages.append(dict(role=role,text=('…' if start else '')+safe[start:start+1100]))
                    else:
                        chunks = [safe[i:i+2400] for i in range(0,len(safe),2400)]
                        for i, part in reversed(list(enumerate(chunks,1))):
                            messages.append(dict(role=role,text=part,**({'part':f'{i}/{len(chunks)}'} if len(chunks)>1 else {})))
                            if len(messages)>offset+limit:
                                break
                    if len(messages)>offset+limit:
                        break
                if terms and not messages and not _artifact_hit(r,terms):
                    continue
                out = _public(r)
                if latest and not terms:
                    out['latest_output'] = latest
                if provider == 'antigravity':
                    artifacts=r['_extra']['artifacts']
                    if terms:
                        artifacts=sorted(artifacts,key=lambda a:not any(t in a['name'].casefold() for t in terms))
                    out.update(summaries=r['_extra']['summaries'],artifacts=artifacts[:10])
                if provider == 'codex':
                    from codex_transport import delivery
                    last = db.execute('''SELECT item_json FROM thread_items WHERE thread_id=? AND turn_id=?
                                        AND item_type='commandExecution' ORDER BY rollout_ordinal DESC LIMIT 1''',
                                      (r['session_id'],r['turn_id'])).fetchone()
                    if last:
                        tool = json.loads(last[0])
                        out['latest_command'] = dict(status=tool.get('status'),exit_code=tool.get('exitCode'))
                    if receipt := delivery(r['session_id']):
                        out['delivery'] = receipt
                page, size = [], 0
                for item in messages[offset:offset+limit]:
                    size += len(item['text'])
                    if size > 6000: break
                    page.append(item)
                out.update(messages=page[::-1],has_more=len(messages)>offset+len(page),next_offset=offset+len(page))
                hits.append((1,r['_ts'],out))
    except (OSError, sqlite3.Error, ValueError) as exc:
        errors.append(f'{NAMES[provider]} 检索不完整（{type(exc).__name__}）')
    return hits, errors


def read(session_id='', query='', provider='', limit=4, offset=0, days=0, exclude_id='', mode='fulltext'):
    """Use | between alternative keywords. ID reads return visible messages oldest first."""
    terms = [s.strip().casefold() for s in query.split('|') if s.strip()][:12]
    if not (session_id or terms):
        raise ValueError('请给出会话 ID 或检索词')
    limit, offset = max(1, min(24, int(limit))), max(0,int(offset))
    rows, errors = _rows(provider, session_id)
    rows = _scope(rows,days,exclude_id)
    examined=len(rows)
    # Search metadata first. Avoid loading hundreds of transcripts for a direct
    # title hit. A missing term or no direct hit still falls back to body search.
    metadata=False
    if mode=='task' and not session_id:
        titles=[r for r in rows if any(t in (r['title']+' '+r['cwd']).casefold() for t in terms)]
        if titles and all(any(t in (r['title']+' '+r['cwd']).casefold() for r in titles) for t in terms):
            # AGY conversations often switch topics. Their visible bodies are already loaded.
            rows=titles+[r for r in rows if r['provider']=='antigravity' and r not in titles]
            metadata=any(r['provider']!='antigravity' for r in rows)
    hits = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(_search, key, [r for r in rows if r['provider']==key],
                            terms, offset, limit, bool(session_id)) for key in {r['provider'] for r in rows}]
        for job in jobs:
            found, issues = job.result()
            hits += found
            errors += issues
    ordered = [o for _,_,o in sorted(hits, key=lambda x:x[:2], reverse=True)]
    if session_id:
        return dict(sessions=ordered,errors=errors)
    mentions=sum(o['evidence']=='message_only' for o in ordered)
    indirect=False
    if mode=='task':
        direct=[o for o in ordered if o['evidence']!='message_only']
        indirect=not direct and bool(mentions)
        if indirect:ordered=ordered[:3]
        else:
            cutoff=max((x['updated_at'] for x in direct),default='')
            extra=[x for x in ordered if x['evidence']=='message_only' and x['provider']=='antigravity' and x['updated_at']>cutoff]
            ordered=sorted(direct+extra[:3],key=lambda x:x['updated_at'],reverse=True) if extra else direct
    result=dict(sessions=ordered[offset:offset+limit], errors=errors, has_more=len(ordered)>offset+limit,
                scope=dict(days=days or 'all', examined=examined, matches=len(ordered), mentions_only=None if metadata else mentions,
                           source='标题或目录命中，未遍历其他会话正文' if metadata else '全文',
                           providers=[provider] if provider else list(NAMES)))
    if mode=='task' and any(x['evidence']=='message_only' for x in result['sessions']):
        result['note']='标题可能过时，请核对较新的正文命中、会话日期和原话。多个分支相似时不要直接投递。'
    if indirect:
        result['evidence']='message_only'
        result['note']='正文候选，可能中途换过话题。结合原话判断，按 ID 核对前后文与最新输出。仅转述时请追问线索。'
    elif mode=='task' and not ordered:
        result['evidence']='当前范围内标题、目录、首条请求和正文均未命中。请说明范围并询问一个线索。'
    return result
