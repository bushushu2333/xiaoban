"""Interactive Feishu bot binding wizard: auto-discovers bot info, owner open_id, and DM chat_id."""
import getpass
import json
import os
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from platform_compat import chmod_private, umask_private

umask_private()
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
FS = 'https://open.feishu.cn/open-apis'


def _req(method, path, **kw):
    with requests.Session() as s:
        s.trust_env = False
        r = s.request(method, FS + path, timeout=(6, 15), **kw)
        r.raise_for_status()
        data = r.json()
        if data.get('code') != 0:
            raise RuntimeError(f"飞书接口返回错误 code={data.get('code')}: {data.get('msg')}")
        return data


def _update_env(env_path, updates):
    lines = env_path.read_text(encoding='utf-8').splitlines() if env_path.exists() else []
    seen = set()
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith('#') and '=' in line:
            key = line.split('=', 1)[0].strip()
            if key in updates:
                out.append(f'{key}={updates[key]}')
                seen.add(key)
                continue
        out.append(line)
    for key, val in updates.items():
        if key not in seen:
            out.append(f'{key}={val}')
    env_path.write_text('\n'.join(out) + '\n', encoding='utf-8')
    chmod_private(env_path, 0o600)


def _discover_dm(headers):
    """Find the owner's P2P DM chat and user open_id from recent bot chats/messages."""
    chats = _req('GET', '/im/v1/chats', headers=headers, params={'page_size': 50}).get('data', {}).get('items') or []
    for chat in chats:
        cid = chat.get('chat_id')
        if not cid:
            continue
        msgs = (
            _req(
                'GET',
                '/im/v1/messages',
                headers=headers,
                params={'container_id_type': 'chat', 'container_id': cid, 'sort_type': 'ByCreateTimeDesc', 'page_size': 10},
            )
            .get('data', {})
            .get('items')
            or []
        )
        for m in msgs:
            sender = m.get('sender') or {}
            if sender.get('sender_type') == 'user' and str(sender.get('id', '')).startswith('ou_'):
                info = _req('GET', f'/im/v1/chats/{cid}', headers=headers).get('data') or {}
                if info.get('chat_mode') == 'p2p':
                    return cid, sender['id']
    return '', ''


def main():
    import manage

    manage.init_workspace()
    default_app = os.environ.get('FEISHU_APP_ID', '')
    if len(sys.argv) > 1 and sys.argv[1].startswith('cli_'):
        default_app = sys.argv[1]
    prompt = f'请输入飞书 App ID [{default_app}]: ' if default_app else '请输入飞书 App ID (cli_...): '
    app_id = input(prompt).strip() or default_app
    if not app_id.startswith('cli_'):
        raise SystemExit('App ID 应以 cli_ 开头。')
    secret = getpass.getpass('请输入飞书 App Secret（输入时隐藏）: ').strip()
    if not secret:
        raise SystemExit('App Secret 不能为空。')

    tok = _req('POST', '/auth/v3/tenant_access_token/internal', json={'app_id': app_id, 'app_secret': secret})
    headers = {'Authorization': 'Bearer ' + tok['tenant_access_token']}
    bot_res = _req('GET', '/bot/v3/info', headers=headers)
    bot = bot_res.get('bot') or (bot_res.get('data') or {}).get('bot') or {}
    bot_name = bot.get('app_name') or bot.get('bot_name') or '小伴'
    bot_open_id = bot.get('open_id') or ''
    if not bot_open_id.startswith('ou_'):
        raise SystemExit('未获取到机器人 open_id，请确认飞书应用已开启「机器人」能力并发布版本。')
    print(f'已验证飞书机器人: {bot_name} ({bot_open_id})')

    print(f'\n现在请在飞书里找到机器人「{bot_name}」，给它发一句「在吗」……')
    print('（正在等待检测你的私聊会话，最多等待 120 秒）')
    dm_chat_id = user_open_id = ''
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            dm_chat_id, user_open_id = _discover_dm(headers)
            if dm_chat_id and user_open_id:
                break
        except Exception:
            pass
        time.sleep(2)

    if not (dm_chat_id and user_open_id):
        print('未能自动检测到私聊记录（可能缺少 im:message.p2p_msg:readonly / im:chat:read 权限，或还没给机器人发消息）。')
        user_open_id = input('可手动输入你的 user open_id (ou_...): ').strip()
        dm_chat_id = input('可手动输入与机器人的私聊 chat_id (oc_...): ').strip()
        if not (user_open_id.startswith('ou_') and dm_chat_id.startswith('oc_')):
            raise SystemExit('未完成私聊 ID 绑定，请补齐应用权限后重试。')

    _update_env(
        DATA / '.env',
        {
            'FEISHU_DOMAIN': 'feishu',
            'FEISHU_APP_ID': app_id,
            'FEISHU_APP_SECRET': secret,
            'FEISHU_BOT_NAME': bot_name,
            'FEISHU_BOT_OPEN_ID': bot_open_id,
            'FEISHU_DM_CHAT_ID': dm_chat_id,
            'FEISHU_HOME_CHANNEL': user_open_id,
            'FEISHU_ALLOWED_USERS': user_open_id,
            'FEISHU_ALLOW_ALL_USERS': 'false',
            'FEISHU_GROUP_POLICY': 'disabled',
        },
    )
    pin = {
        'app': app_id,
        'name': bot_name,
        'bot': bot_open_id,
        'user': user_open_id,
        'dm': dm_chat_id,
        'aliases': [user_open_id],
    }
    pin_path = DATA / 'feishu.pin'
    pin_path.write_text(json.dumps(pin, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    chmod_private(pin_path, 0o600)
    print(f'\n绑定成功！已写入 {DATA / ".env"} 与 {pin_path}。')

    ans = input('是否立即安装并后台启动服务？[Y/n]: ').strip().lower()
    if ans in ('', 'y', 'yes'):
        manage.install_service()


if __name__ == '__main__':
    main()
