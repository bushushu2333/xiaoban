"""One-scan Feishu PersonalAgent binding via lark_oapi.register_app (RFC 8628).

No manual developer console setup or App Secret copying required:
scan once in Feishu -> provisions PersonalAgent + Long Connection -> writes data/.env & data/feishu.pin -> starts service.
"""
import argparse
import json
import sys
from pathlib import Path

import lark_oapi as lark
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


def _complete_binding(app_id, app_secret, user_open_id, owner_title='主人', fallback_name='小伴', autostart=True):
    import manage

    tok = _req('POST', '/auth/v3/tenant_access_token/internal', json={'app_id': app_id, 'app_secret': app_secret})
    headers = {'Authorization': 'Bearer ' + tok['tenant_access_token']}
    bot_res = _req('GET', '/bot/v3/info', headers=headers)
    bot = bot_res.get('bot') or (bot_res.get('data') or {}).get('bot') or {}
    bot_name = bot.get('app_name') or bot.get('bot_name') or fallback_name
    bot_open_id = bot.get('open_id') or ''
    if not bot_open_id.startswith('ou_'):
        raise RuntimeError('未获取到机器人 open_id')
    if not user_open_id or not user_open_id.startswith('ou_'):
        raise RuntimeError('未获取到扫码用户的 open_id')

    # Send greeting directly to owner open_id; response returns the exact P2P dm_chat_id.
    greeting = f'{owner_title}好呀，{bot_name}已经一键绑定上线啦！以后有事直接在这里发我就行 ✨'
    sent = _req(
        'POST',
        '/im/v1/messages',
        params={'receive_id_type': 'open_id'},
        headers=headers,
        json={
            'receive_id': user_open_id,
            'msg_type': 'text',
            'content': json.dumps({'text': greeting}, ensure_ascii=False),
        },
    )['data']
    dm_chat_id = sent.get('chat_id') or ''
    if not dm_chat_id.startswith('oc_'):
        raise RuntimeError('未获取到私聊 chat_id')

    _update_env(
        DATA / '.env',
        {
            'FEISHU_DOMAIN': 'feishu',
            'FEISHU_APP_ID': app_id,
            'FEISHU_APP_SECRET': app_secret,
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
    print(f'BOUND_OK app_id={app_id} bot_name={bot_name} bot_open_id={bot_open_id} user_open_id={user_open_id} dm_chat_id={dm_chat_id}', flush=True)

    if autostart:
        manage.install_service()


def main(argv=None):
    import manage

    manage.init_workspace()
    parser = argparse.ArgumentParser(description='飞书一键扫码绑定个人助理（PersonalAgent）')
    parser.add_argument('--name', default='小伴', help='预设机器人名称')
    parser.add_argument('--desc', default='个人 AI 伴侣与 Coding Agent 调度官（爱乐伴小伴智能体）', help='预设简介')
    parser.add_argument('--owner', default='主人', help='对主人的称呼')
    parser.add_argument('--app-id', default='', help='可选：绑定已有应用 ID')
    parser.add_argument('--no-autostart', action='store_true', help='仅写入配置，不自动安装启动后台服务')
    args = parser.parse_args(argv)

    def on_qr(info):
        print(f"QR_URL={info['url']}", flush=True)
        print(f"请用飞书扫码或打开上方链接完成一键创建与绑定（有效期约 {info.get('expire_in', 600)} 秒）...", flush=True)

    def on_status(info):
        st = info.get('status')
        if st and st != 'polling':
            print(f'STATUS={st}', flush=True)

    addons = {
        'preset': True,
        'scopes': {'tenant': ['im:message.reactions:write_only', 'im:message.reactions:read']},
        'events': {'items': {'tenant': ['im.message.receive_v1']}},
    }
    res = lark.register_app(
        on_qr_code=on_qr,
        on_status_change=on_status,
        source='xiaoban',
        app_preset={'name': args.name, 'desc': args.desc},
        addons=addons,
        create_only=not bool(args.app_id),
        app_id=args.app_id or None,
    )
    user_open_id = (res.get('user_info') or {}).get('open_id') or ''
    _complete_binding(
        res['client_id'],
        res['client_secret'],
        user_open_id,
        owner_title=args.owner,
        fallback_name=args.name,
        autostart=not args.no_autostart,
    )


if __name__ == '__main__':
    main()
