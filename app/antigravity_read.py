"""Read local Antigravity Brain records. No RPC, cache, database or writes."""
import json
import os
from pathlib import Path
import re
from datetime import datetime
from privacy import scrub
from platform_compat import is_owned_by_me

_UUID = re.compile(r'[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}', re.I)
_DOCS = set('md html pdf pptx docx xlsx odt odp ods csv png jpg jpeg svg webp mov mp4 mp3 wav zip'.split())


def _visible(path):
    # Whitelist only explicit request text and visible planner replies. Generic tool
    # output, thinking, system metadata and serialized calls never enter a result.
    with path.open('rb') as stream:
        if path.stat().st_size > 8*1024**2:
            stream.seek(-8*1024**2,os.SEEK_END)
            stream.readline()
        for line in stream:
            if b'USER_INPUT' not in line and b'PLANNER_RESPONSE' not in line:
                continue
            try:
                row=json.loads(line)
            except ValueError:
                continue
            if not isinstance(row,dict):continue
            key=(row.get('type'),row.get('source'))
            body=row.get('content')
            if not isinstance(body,str) or not body.strip():continue
            if key==('USER_INPUT','USER_EXPLICIT'):
                user=re.search(r'<USER_REQUEST>(.*?)</USER_REQUEST>',body,re.S)
                if user:yield 'user',user[1].strip()
            elif key==('PLANNER_RESPONSE','MODEL') and not row.get('tool_calls') and row.get('status')=='DONE':
                yield 'assistant',body.strip()


def _artifacts(task):
    """Project only metadata from named deliverable files, not raw or hidden workspace files."""
    scratch=task/'scratch'
    folders=[task]
    layer=[scratch] if not scratch.is_symlink() and scratch.is_dir() else []
    for depth in range(3):
        folders.extend(layer)
        if depth==2 or not layer:break
        layer=[f for d in layer for f in d.iterdir()
               if not f.name.startswith('.') and f.name not in ('node_modules','__pycache__','venv')
               and not f.is_symlink() and f.is_dir()][:80]
    found=[]
    for folder in folders:
        for f in folder.iterdir():
            if (f.name.startswith('.') or f.suffix[1:].lower() not in _DOCS or
                    f.is_symlink() or not f.is_file() or scrub(f.name)!=f.name):
                continue
            st=f.stat()
            if st.st_nlink!=1 or not is_owned_by_me(st) or scrub(str(f.relative_to(task)))!=str(f.relative_to(task)):continue
            item=dict(name=scrub(str(f.relative_to(task)))[:200],size_bytes=st.st_size,
                      modified_at=datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec='seconds'))
            found.append((st.st_mtime_ns//1_000_000,item))
    return sorted(found,key=lambda p:-p[0])


def _task(task):
    logs=task/'.system_generated'/'logs'
    timestamps=[]; messages=[]; summaries=[]
    if not logs.parent.is_symlink() and not logs.is_symlink():
        for name in ('transcript_full.jsonl','transcript.jsonl'):
            src=logs/name
            if src.is_symlink() or not src.is_file():continue
            st=src.stat()
            if not is_owned_by_me(st) or st.st_nlink!=1:continue
            timestamps.append(st.st_mtime_ns//1_000_000)
            messages=list(_visible(src))
            if messages:break
    for src in task.glob('*.metadata.json'):
        if src.is_symlink() or not src.is_file():continue
        st=src.stat()
        if not is_owned_by_me(st) or st.st_nlink!=1 or st.st_size>128_000:continue
        try:meta=json.loads(src.read_bytes())
        except ValueError:continue
        if not isinstance(meta,dict) or meta.get('userFacing') is False:continue
        summary=meta.get('summary')
        if isinstance(summary,str) and summary.strip():
            summaries.append(scrub(summary)[:440])
            timestamps.append(st.st_mtime_ns//1_000_000)
    artifacts=_artifacts(task)
    if not messages and not summaries and not artifacts:return
    request=next((body for role,body in messages if role=='user'),'')
    title=request or next(iter(summaries),'') or (messages[-1][1] if messages else artifacts[0][1]['name'])
    title=' '.join(title.split())[:150]
    ts=max(timestamps+[artifacts[0][0] if artifacts else 0])
    # Step status DONE does not establish the status of the whole task.
    data=dict(messages=messages[::-1],artifacts=[r for _,r in artifacts[:40]],summaries=summaries[:3],
              artifact_count=len(artifacts),has_request=bool(request))
    return task.name,str(task),title,ts,'unknown','',False,False,None,data


def rows(home,session_id='',since_ms=0):
    root=home/'.gemini/antigravity/brain'
    if any(d.is_symlink() for d in (root,root.parent,root.parent.parent)):
        raise PermissionError('Antigravity 目录不可验证。')
    for task in root.iterdir():
        if session_id and task.name!=session_id:continue
        if not _UUID.fullmatch(task.name) or task.is_symlink() or not task.is_dir():continue
        try:record=_task(task)
        except FileNotFoundError:continue  # writers may rotate task directories
        if record and record[3]>=since_ms:yield record
