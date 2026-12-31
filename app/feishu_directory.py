"""Resolve Feishu recipients in the owner's *user* CLI namespace, never the PA bot's."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json, re, subprocess
from privacy import scrub
from zz_self_chat import _CLI, _ENV, self_chat_id

_ID = re.compile(r'o[uc]_[a-zA-Z0-9_-]{12,72}')


def _query(*args):
    auth = args[0] == 'auth'
    argv = [_CLI, *args] + ([] if auth else ['--as', 'user', '--format', 'json'])
    try:
        result = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=9, env=_ENV, cwd=Path.home())
        if result.returncode:
            raise PermissionError('飞书用户查询未成功，请核对登录状态、查询权限或收件人是否可见。')
        doc = json.loads(result.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise ValueError('飞书用户查询暂不可用。') from exc
    if not isinstance(doc, dict) or doc.get('identity') != 'user':
        raise PermissionError('无法确认飞书本人身份。')
    if auth:
        return doc
    if doc.get('ok') is not True or not isinstance(doc.get('data'), dict):
        raise PermissionError('未获得有效的飞书用户查询结果。')
    return doc['data']


def _chat(cid):
    return _query('im','chats','get','--params',json.dumps({'chat_id': cid}))


def identity():
    """Internal only. Verify both the current CLI identity and the pinned self-chat."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_chat, self_chat_id())
        doc = _query('auth','status','--json','--verify')
        chat = future.result()
    user = (doc.get('identities') or {}).get('user') or {}
    uid, app = user.get('openId'), doc.get('appId')
    if (doc.get('verified') is not True or user.get('status') != 'ready' or not app
            or not isinstance(uid,str) or not uid.startswith('ou_') or not _ID.fullmatch(uid)
            or (chat.get('chat_mode'),chat.get('owner_id_type'),chat.get('owner_id')) != ('p2p','open_id',uid)):
        raise PermissionError('未能核对飞书登录人与主人固定自聊。')
    return dict(appId=app, openId=uid)


def _label(s):
    return ' '.join(scrub(s or '').split())[:120]


def _item(kind, row):
    group = kind == 'chat'
    rid = row.get('chat_id' if group else 'open_id')
    name = _label(row.get('name' if group else 'localized_name'))
    if (not name or not isinstance(rid,str) or not _ID.fullmatch(rid) or
            not rid.startswith('oc_' if group else 'ou_') or name == rid):
        return None
    if group and (str(row.get('chat_mode')).casefold() not in ('group','topic','default') or row.get('chat_status') != 'normal'):
        return None
    item = dict(recipient=rid, name=name, kind=kind)
    if not group and row.get('department'):
        item['department'] = _label(row['department'])
    if row.get('external' if group else 'is_cross_tenant'):
        item['external'] = True
    return item


def lookup(recipient, *, expected_identity=None):
    """Re-resolve an ID under the owner account, including before deferred delivery."""
    if not isinstance(recipient,str) or not _ID.fullmatch(recipient):
        raise ValueError('请先按姓名或群名查询收件人。')
    owner = identity()
    if expected_identity is not None and owner != expected_identity:
        raise PermissionError('飞书登录应用或账号已变化，请重新确认收件人。')
    if recipient == self_chat_id():
        return dict(recipient=recipient, name='主人飞书自聊', kind='chat')
    if recipient.startswith('oc_'):
        hit = _item('chat', dict(_chat(recipient), chat_id=recipient))
    else:
        users = _query('contact','+search-user','--user-ids',recipient)['users'] or []
        hit = _item('user',users[0]) if len(users) == 1 and users[0].get('open_id') == recipient else None
    if hit is None:
        raise PermissionError('飞书未核实该联系人或可用群聊。')
    return hit


def _search_one(kind, q, limit):
    args = (['contact','+search-user'] if kind == 'user' else
            ['im','+chat-search','--search-types','private,public_joined,external','--disable-search-by-user'])
    data = _query(*args, '--query='+q, '--page-size',str(limit))
    if kind == 'chat' and not data.get('chats') and not data.get('has_more'):
        # A spoken group suffix may not be part of the group's display name.
        short = q.removesuffix('群聊') if q.endswith('群聊') else q.removesuffix('群')
        if len(short.strip()) >= 2 and short != q:
            q = short.strip()
            data = _query(*args, '--query='+q, '--page-size',str(limit))
    rows = data['users' if kind=='user' else 'chats'] or []
    return [item for r in rows if (item := _item(kind,r))], bool(data.get('has_more')), q


def search(query, kind='all', limit=8):
    """Read only. Return no tokens, email, profile text, owner IDs or group message bodies."""
    if not isinstance(query,str) or not 1 <= len(query.strip()) <= 50 or any(ord(x)<32 for x in query):
        raise ValueError('请给出 1 至 50 字的姓名、邮箱或群名。')
    if kind not in ('user','chat','all') or type(limit) is not int or not 1<=limit<=20:
        raise ValueError('类型为 user、chat 或 all，数量为 1 至 20。')
    identity()
    kinds = ('user','chat') if kind=='all' else (kind,)
    with ThreadPoolExecutor(max_workers=len(kinds)) as pool:
        responses = [pool.submit(_search_one,k,query.strip(),limit) for k in kinds]
        results = [future.result() for future in responses]
    # Keep both channels of results visible when a broad search fills the first page.
    from itertools import zip_longest
    hits = [i for pair in zip_longest(*(r[0] for r in results)) for i in pair if i]
    hits.sort(key=lambda i: i['name'].casefold()!=query.strip().casefold())
    more = len(hits)>limit or any(r[1] for r in results)
    report = dict(identity='user', items=hits[:limit],has_more=more,ambiguous=more or len(hits)>1)
    if results[-1][2] != query.strip():
        report['chat_query'] = results[-1][2]
    return report
