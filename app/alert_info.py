"""Small, scrubbed envelopes shared by native hooks, the timer and follow-up jobs."""
import hashlib
import json
from pathlib import Path
import re
import shlex
import sqlite3

import watch
from privacy import scrub

WAIT = {'waiting_approval', 'waiting_input', 'question_requested'}
COOLDOWN = 300
_APPS = {'codex':'Codex', 'zcode':'ZCode', 'claude':'Claude Code', 'claude code':'Claude Code'}


def _key(app, *parts):
    if not all(isinstance(p,str) and p for p in parts):
        return ''
    encoded=json.dumps([_APPS[app.lower()], *parts]).encode()
    return hashlib.sha256(encoded).hexdigest()[:32]


def session_key(app, sid):
    return _key(app, sid)


def _brief(value, size=52):
    if not isinstance(value,str):
        return ''
    value=value[:1000]
    if scrub(value)!=value or re.search(r'(?i)://|@[\w.-]+\.|(?:密钥|密码|私钥|口令|验证码)|(?:token|cookie|secret|passwd|api[ _-]?key)\s*[:=]',value):
        return ''
    return watch.phrase(value,size,result=True)


def topic(value):
    if not isinstance(value,str):
        return ''
    value=re.sub(r'(?<=\w)/(?=[\u3400-\u9fff])','、',value.strip()[:380])
    value=re.sub(r'^(?:任务|标题|主题)\s*[:：]\s*','',value)
    title=watch.phrase(value,40)
    if title.endswith('…'):
        main=title.split('，')[0]
        if len(main)>=17:return main
    return title


def failure(db, app, sid, turn):
    """Read only the failed turn. Never attach an unrelated final output."""
    if app=='Codex':
        error,=db.execute('SELECT error_json FROM thread_turns WHERE thread_id=? AND turn_id=?',(sid,turn)).fetchone()
        data=json.loads(error or '{}') or {}
        text=data.get('message') or ''
        if isinstance(text,str) and text.startswith('{'):
            try:
                obj=json.loads(text)
                err=obj.get('error') or {}
                text=str(obj.get('status',''))+' '+str((err.get('message') if isinstance(err,dict) else '') or obj.get('detail') or '')
            except (ValueError,AttributeError):
                text=''
    else:
        text,=db.execute("""SELECT coalesce((SELECT m.data->>'$.error.data.message' FROM message m
          WHERE m.session_id=u.session_id AND m.data->>'$.parentID'=u.user_message_id AND m.data->>'$.error' IS NOT NULL
          ORDER BY m.time_created DESC LIMIT 1),u.error_type,'') FROM turn_usage u WHERE u.session_id=? AND u.turn_id=?""",(sid,turn)).fetchone()
    if not isinstance(text,str):
        return ''
    for pattern,hint in (
            (r'系统检测到输入或生成内容|内容安全|content.filter','模型内容安全检查未通过'),
            (r'compact task','远端上下文压缩失败'),
            (r'stream disconnected','接收模型回复时连接中断'),
            (r'\b404\b|model is not supported','请求的服务或模型不可用'),
            (r'safety systems','服务安全检查未通过'),
            (r'at capacity|server error','上游模型服务繁忙或异常'),
            (r'authentication failed','模型服务认证失败'),
            (r'5\s*小时使用上限','模型五小时额度已用完'),
            (r'weekly .*limit|7\s*天使用上限','模型周额度已用完'),(r'429|too many requests|rate limit','模型请求被限流'),
            (r'\b40[13]\b|unauthori[sz]ed|forbidden','模型服务拒绝访问'),
            (r'\b400\b|invalid.request|provider rejected','模型服务拒绝了本轮请求'),
            (r'context.length|context.window','上下文超限'),(r'timeout|timed out','等待服务响应超时'),
            (r'no space left','磁盘空间不足'),(r'permission denied','文件或命令权限不足'),
            (r'\b50[0234]\b|service unavailable','上游服务暂不可用')):
        if re.search(pattern,text,re.I):
            return hint
    return _brief(text,64) if text!='unknown_error' else ''
