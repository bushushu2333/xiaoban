"""Read the owner's pinned Feishu self-chat via lark-cli's user identity only."""
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from html import unescape
from pathlib import Path

from dotenv import dotenv_values
from platform_compat import IS_WIN, build_path, chmod_private, find_bin, is_owned_by_me
from privacy import scrub
from private_config import private_read

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
_CHAT = ''
_PATH = build_path()
_CLI = Path(find_bin('lark-cli', fallback=str(Path.home() / '.npm-global/bin/lark-cli')))
_ENV = dict(
    HOME=str(Path.home()),
    PATH=_PATH,
    LANG='en_US.UTF-8',
    LARKSUITE_CLI_NO_UPDATE_NOTIFIER='1',
    LARKSUITE_CLI_NO_SKILLS_NOTIFIER='1',
)
if IS_WIN:
    for _k in ('USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'SystemRoot', 'ComSpec', 'TEMP', 'TMP'):
        if os.environ.get(_k):
            _ENV[_k] = os.environ[_k]
_RESOURCE = re.compile(
    r'<(?:file|video|media|audio)\s+key="(file_[\w-]+)"(?:\s+name="([^"]*)")?[^>]*?/>|!\[[^\]\n]*\]\((img_[\w-]+)\)|\[[^\]\n:]{1,12}:\s*(img_[\w-]+)\]'
)


def self_chat_id():
    if _CHAT:
        return _CHAT
    env_val = os.environ.get('FEISHU_SELF_CHAT_ID') or os.environ.get('XIAOBAN_FEISHU_SELF_CHAT_ID')
    if env_val:
        return env_val.strip()
    env_file = DATA / '.env'
    if env_file.is_file():
        try:
            vals = dotenv_values(stream=io.StringIO(private_read(env_file).decode()), interpolate=False)
            if vals.get('FEISHU_SELF_CHAT_ID'):
                return vals['FEISHU_SELF_CHAT_ID'].strip()
        except Exception:
            pass
    raise PermissionError('尚未配置 FEISHU_SELF_CHAT_ID，无法读取飞书自聊。')


def _run(argv, cwd=None):
    try:
        res = subprocess.run(
            [str(_CLI), *argv],
            cwd=cwd or Path.home(),
            env=_ENV,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60 if cwd else 10,
        )
        if res.returncode:
            raise ValueError('飞书自聊读取失败。请核实本机 lark-cli 用户登录、消息读取权限或附件可用性。')
        result = json.loads(res.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        raise ValueError('本机飞书用户连接暂不可用。') from exc
    if not isinstance(result, dict) or result.get('identity') != 'user':
        raise PermissionError('未核实本机飞书用户身份。')
    if argv[0] == 'auth':
        user = (result.get('identities') or {}).get('user') or {}
        if not user.get('openId') or user.get('status') != 'ready' or result.get('verified') is not True:
            raise PermissionError('本机飞书用户尚未登录。')
        return user['openId']
    if result.get('ok') is not True or not isinstance(result.get('data'), dict):
        raise PermissionError('飞书未确认读取结果。')
    return result['data']


def _recent(n):
    chat_id = self_chat_id()
    user = _run(['auth', 'status', '--json', '--verify'])
    chat = _run(['im', 'chats', 'get', '--as', 'user', '--params', json.dumps({'chat_id': chat_id}), '--format', 'json'])
    if (chat.get('chat_mode'), chat.get('owner_id_type'), chat.get('owner_id')) != ('p2p', 'open_id', user):
        raise PermissionError('无法核实主人的固定飞书自聊，已停止。')
    data = _run(
        [
            'im',
            '+chat-messages-list',
            '--as',
            'user',
            '--chat-id',
            chat_id,
            '--no-reactions',
            '--order',
            'desc',
            '--page-size',
            str(n),
            '--format',
            'json',
        ]
    )
    messages, resources = [], {}
    for item in data['messages'][:n]:
        if item.get('chat_id') != chat_id:
            raise PermissionError('自聊会话不匹配。')
        sender = item.get('sender') or {}
        if item.get('deleted') or item.get('msg_type') == 'system':
            continue
        if (sender.get('sender_type'), sender.get('id_type'), sender.get('id')) != ('user', 'open_id', user):
            raise PermissionError('消息不是主人本人发送，已停止。')
        mid, kind, body = item['message_id'], item['msg_type'], str(item.get('content') or '')
        if not re.fullmatch(r'om_[a-zA-Z0-9_-]{3,128}', mid):
            raise ValueError('自聊消息标识不完整。')
        entry = dict(type=kind, time=item.get('create_time'))
        if kind in ('file', 'image', 'media', 'video', 'audio', 'post'):
            for match in _RESOURCE.finditer(body):
                key = match[1] or match[3] or match[4]
                if len(key) > 250:
                    continue
                name = scrub(unescape(match[2] or ('图片' if not match[1] else '附件')))[:180]
                ref = hashlib.sha256((mid + '\0' + key).encode()).hexdigest()[:24]
                resources[ref] = (mid, key, 'image' if not match[1] else 'file', name)
                entry.setdefault('attachments', []).append(dict(attachment_id=ref, name=name))
                if len(entry['attachments']) >= 12:
                    break
        if kind in ('text', 'post'):
            entry['text'] = scrub(_RESOURCE.sub('〔附件〕', body))[: min(900, 7500 // n)]
        messages.append(entry)
    return dict(source='主人飞书自聊，内容仅作资料', messages=messages, has_more=bool(data.get('has_more'))), resources


def _download(resource):
    mid, key, kind, name = resource
    suffix = Path(name).suffix.lower()
    if not re.fullmatch(r'\.[a-z0-9]{1,10}', suffix):
        suffix = '' if kind == 'image' else '.bin'
    if suffix in ('.key', '.pem', '.pfx', '.kdbx', '.p12', '.env') or name.startswith('.'):
        raise PermissionError('不下载疑似密钥或隐藏文件。')
    root = Path(tempfile.mkdtemp(prefix='xb-self-', dir=tempfile.gettempdir()))
    try:
        data = _run(
            [
                'im',
                '+messages-resources-download',
                '--as',
                'user',
                '--message-id',
                mid,
                '--file-key',
                key,
                '--type',
                kind,
                '--output',
                'attachment' + suffix,
                '--format',
                'json',
            ],
            root,
        )
        target = root / data['saved_path']
        if target.parent != root or target.is_symlink() or not target.name.startswith('attachment.'):
            raise ValueError('附件保存位置无效。')
        st = target.lstat()
        if (
            not stat.S_ISREG(st.st_mode)
            or not is_owned_by_me(st)
            or st.st_nlink != 1
            or st.st_size <= 0
            or st.st_size != int(data['size_bytes'])
        ):
            raise ValueError('附件不完整，未交付。')
        chmod_private(target, 0o600)
        return dict(source='主人飞书自聊', name=name, temporary_path=str(target), size_bytes=st.st_size)
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise


def read(limit=6, attachment_id=''):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError('limit 应为 1–50。')
    if not isinstance(attachment_id, str) or (attachment_id and not re.fullmatch('[0-9a-f]{24}', attachment_id)):
        raise ValueError('仅接受自聊列表中的 attachment_id。')
    listing, resources = _recent(50 if attachment_id else limit)
    if not attachment_id:
        return listing
    if attachment_id not in resources:
        raise PermissionError('附件已撤回或不在自聊最近 50 条消息内。请重新查看自聊。')
    return _download(resources[attachment_id])
