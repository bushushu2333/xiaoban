"""Codex steer only. Native live RPC first, otherwise the installed same-turn hook."""
import json
import os
from pathlib import Path
import secrets
import tempfile
import time

import codex_turn_note as note
from platform_compat import IS_WIN, is_owned_by_me, is_private_mode, lock_file, open_lock_file

CONTROL = Path.home()/'.codex/app-server-control/app-server-control.sock'
ROOT = note.ROOT


def endpoint():
    if IS_WIN or not CONTROL.exists():
        return None
    if not note.secure(CONTROL.parent,True) or not is_owned_by_me(CONTROL.lstat()):
        raise PermissionError('控制目录归属异常。')
    target=CONTROL.resolve(strict=True)
    if not (target.is_socket() and is_owned_by_me(target.stat()) and
            is_private_mode(target.stat(), 0o077) and note.secure(target.parent,True)):
        raise PermissionError('控制端点未通过本机身份核验。')
    uid = os.getuid()
    if target.parent not in (CONTROL.parent.resolve(),Path(tempfile.gettempdir())/f'codex-daemon-{uid}',Path('/private/tmp')/f'codex-daemon-{uid}'):
        raise PermissionError('未知的套接字来源。')
    return target

def _live(sid, turn, message):
    from websockets.sync.client import unix_connect
    with unix_connect(str(endpoint()),uri='ws://localhost/rpc',proxy=None,
                      open_timeout=2,close_timeout=1,max_size=8*1024*1024) as ws:
        def call(method, **params):
            uid = secrets.token_hex(8)
            ws.send(json.dumps(dict(id=uid,method=method,params=params)))
            until = time.monotonic()+6
            while time.monotonic() < until:
                event = json.loads(ws.recv(timeout=max(.05, until-time.monotonic())))
                if event.get('id')==uid and 'method' not in event:
                    return event['result']
            raise TimeoutError()
        call('initialize',clientInfo=dict(name='xiaoban',version='2.0'))
        ws.send(json.dumps(dict(method='initialized')))
        cursor = None
        while True:
            page = call('thread/loaded/list',limit=100,cursor=cursor)
            if sid in page['data']:
                break
            cursor = page.get('nextCursor')
            if not cursor:
                return None
        response = call('turn/steer',threadId=sid,expectedTurnId=turn,input=[dict(type='text',text=message)])
        return response['turnId']


def delivery(sid,turn='',nonce='',expires=0):
    if not note.UUID.fullmatch(sid):
        return None
    info = (dict(turn_id=turn,nonce=nonce,expires=expires) if nonce else note.read(ROOT/('last-'+sid+'.json')))
    if not info or len(str(info.get('nonce','')))!=24 or any(x not in '0123456789abcdef' for x in str(info.get('nonce',''))):
        return None
    turn = info['turn_id']
    proof = note.read(ROOT/('noted-'+info['nonce']+'.json'))
    status = proof.get('state') if proof.get('key')==note.key(sid,turn) else None
    if not status:
        status = 'expired' if info['expires']<=time.time() else 'pending'
    hint = dict(pending='待原轮下一次本机工具返回，尚未递出，最长三分钟。',
                emitted='原轮钩子已输出补充，未证明模型已执行。',
                claimed='钩子已取走，尚无递交回执，勿重发。',
                expired='已过有效期，无递交回执，不会转入下一轮。')
    return dict(ok=status=='emitted',state=status,session_id=sid,turn_id=turn,
                expires=info['expires'],detail=hint[status])


def steer(sid, turn, message, source,nonce=''):
    if source not in ('feishu','weixin') or not message.strip() or len(message)>1200:
        return dict(ok=False,error='限本人私聊，原轮补充 1–1200 字。')
    if any(not ch.isprintable() and ch not in '\n\t' for ch in message):
        return dict(ok=False,error='消息含不支持的控制字符。')
    key = note.key(sid,turn)
    if endpoint():
        try:
            receipt = _live(sid,turn,message)
            if receipt == turn:
                return dict(ok=True,state='steered',session_id=sid,turn_id=turn)
            if receipt:
                raise ValueError('wrong turn')
        except Exception:
            return dict(ok=False,state='unknown',error='未取得匹配的原轮回执，不会改走别的途径重发。')
    if not note.secure(ROOT,True):
        return dict(ok=False,error='缺少可信的本机投递目录。')
    with open_lock_file(ROOT/'turn-note.lock') as lock:
        lock_file(lock, blocking=True)
        now = note.now()
        path = ROOT/('pending-'+key+'.json')
        if note.alive(note.read(path),now):
            return dict(ok=False,error='该轮已有待取消息，未重复投递。')
        nonce = nonce or secrets.token_hex(12)
        if len(nonce)!=24 or any(x not in '0123456789abcdef' for x in nonce):raise ValueError()
        note.save(path,dict(tid=sid,turn=turn,source=source,text=message,nonce=nonce,created=now,expires=now+180))
        note.save(ROOT/('last-'+sid+'.json'),dict(turn_id=turn,nonce=nonce,expires=now+180))
        note.save(ROOT/'active-note.flag',{})
    return delivery(sid,turn,nonce,now+180)


def withdraw(sid,turn,nonce):
    # The shared hooks directory belongs to the trusted, already-installed
    # native Codex callback. Withdraw only our exact unconsumed envelope.
    if not nonce or not note.secure(ROOT,True):return False
    with open_lock_file(ROOT/'turn-note.lock') as lock:
        lock_file(lock, blocking=True)
        path=ROOT/('pending-'+note.key(sid,turn)+'.json')
        if note.read(path).get('nonce')!=nonce:return False
        path.unlink()
        return True
