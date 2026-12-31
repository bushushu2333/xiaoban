"""Model routing across OpenAI-compatible APIs and optional Pi subscription plans."""
import asyncio
import json
import logging
import os
import shutil
import signal
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values
from plan_routes import CONFIG, get_plan, private_read
from platform_compat import IS_WIN, build_path, kill_pid_tree, popen_group_kwargs
from privacy import scrub
from private_config import Stop

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
PATH = build_path()
log = logging.getLogger('brain')

DEFAULT_CONFIG = {
    'assistant_name': '小伴',
    'owner_title': '主人',
    'plans': [],
    'api': [['deepseek', 'https://api.deepseek.com/v1', 'deepseek-chat']],
    'diary': '22:30',
    'morning': '09:00',
    'weixin_summary': False,
    'approval_hours': 6,
    'harness_order': ['zcode','codex','antigravity','openmausbot','claude','opencode'],
    'active_hours': [8, 22],
    'reflect_minutes': 90,
    'timezone': 'Asia/Shanghai',
    'task_board_path': '',
    'glossary': {},
    'blocked_gateways': [],
}


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class Unavailable(Exception):
    pass


class EndTurn(Exception):
    pass


def _env_map():
    env_file = DATA / '.env'
    vals = dotenv_values(env_file, interpolate=False) if env_file.is_file() else {}
    merged = dict(os.environ)
    for k, v in vals.items():
        if v is not None:
            merged[k] = v
    return merged


def direct_key(name, env_key=''):
    env = _env_map()
    candidates = []
    if env_key:
        candidates.append(env_key)
    tag = str(name).upper().replace('-', '_')
    candidates.extend([f'XIAOBAN_{tag}_API_KEY', f'{tag}_API_KEY', f'XIAOBAN_{tag}_KEY'])
    for k in candidates:
        if env.get(k):
            return env[k]
    if name == 'deepseek' and CONFIG.is_file():
        providers = json.loads(private_read(CONFIG))['config']['providerConfigRules']['providerRules']
        return next(r for r in providers if r.get('providerId') == r.get('templateId') == 'deepseek')['config']['access']['apiKey']
    raise KeyError(f'缺少线路 {name} 的 API Key（请在 data/.env 中配置 {tag}_API_KEY）')


def config():
    path = ROOT / 'settings.json'
    if not path.is_file():
        path = ROOT / 'settings.example.json'
    if not path.is_file():
        return dict(DEFAULT_CONFIG)
    data = dict(DEFAULT_CONFIG)
    data.update(json.loads(path.read_text(encoding='utf-8')))
    return data


def check_url(name, url):
    p = urlsplit(str(url or ''))
    if p.scheme != 'https' or not p.hostname or p.username or p.password:
        raise ValueError(f'模型线路 {name} 的地址必须为无凭据 HTTPS URL')
    if p.hostname in ('localhost', '127.0.0.1', '::1'):
        raise ValueError('不支持将回环地址作为远程模型网关')
    blocked = [str(x).lower() for x in config().get('blocked_gateways') or [] if x]
    if any(b in str(url).lower() for b in blocked):
        raise ValueError('线路命中禁用网关列表')


async def api(route, messages, tools=(), deep=False):
    name, url, model = route[0], route[1], route[2]
    env_key = route[3] if len(route) > 3 else ''
    check_url(name, url)
    body = dict(model=model, messages=messages, max_tokens=8192 if deep else 4096)
    if str(model).lower().startswith(('deepseek','glm-')):
        body['thinking'] = dict(type='enabled' if deep else 'disabled')
    if tools:
        body['tools'] = tools
    async with httpx.AsyncClient(timeout=42 if deep else 16, trust_env=False) as client:
        r = await client.post(
            url.rstrip('/') + '/chat/completions',
            json=body,
            headers={'Authorization': 'Bearer ' + direct_key(name, env_key)},
        )
        r.raise_for_status()
        result = r.json()['choices'][0]
        if result.get('finish_reason') == 'length':
            raise Unavailable('length')
        return result['message']


def clean(value):
    text = scrub(str(value or '').strip())
    glossary = config().get('glossary') or {}
    if isinstance(glossary, dict):
        for wrong, right in glossary.items():
            if wrong and isinstance(wrong, str) and isinstance(right, str):
                text = text.replace(wrong, right)
    return text


def _pi_bin():
    if IS_WIN:
        return ''
    found = shutil.which('pi', path=PATH)
    if found:
        return found
    cand = Path.home() / '.npm-global/bin/pi'
    return str(cand) if cand.is_file() else ''


def owner_title():
    return str(config().get('owner_title') or '主人').strip() or '主人'


def assistant_name():
    return str(config().get('assistant_name') or '小伴').strip() or '小伴'


async def _plan_direct_api(plan, system, text, tool, deep=False, schemas=None):
    url = plan.get('openai_url') or plan['base_url']
    msgs = [dict(role='system', content=system), dict(role='user', content=text)]
    headers = {'Authorization': 'Bearer ' + plan['api_key']}
    async with httpx.AsyncClient(timeout=90 if deep else 45, trust_env=False) as client:
        for _ in range(16 if deep else 12):
            body = dict(model=plan['model'], messages=msgs, max_tokens=8192 if deep else 4096)
            if 'bigmodel.cn' in url:
                body['thinking'] = dict(type='enabled' if deep else 'disabled')
            if schemas:
                body['tools'] = schemas
            r = await client.post(url.rstrip('/') + '/chat/completions', json=body, headers=headers)
            if r.status_code == 429:
                raise Unavailable('429')
            r.raise_for_status()
            choice = r.json()['choices'][0]
            msg = choice['message']
            if choice.get('finish_reason') == 'length' and not (msg.get('content') or msg.get('tool_calls')):
                raise Unavailable('length')
            if not msg.get('tool_calls') or not tool:
                if not msg.get('content'):
                    raise Unavailable()
                return clean(msg['content'])
            msgs.append(msg)
            for x in msg['tool_calls']:
                f = x['function']
                raw_args = f.get('arguments') or '{}'
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                result = await tool(f['name'], parsed)
                msgs.append(dict(role='tool', content=result, tool_call_id=x['id']))
    raise Unavailable()


async def pi(name, system, text, tool, deep=False, schemas=None):
    plan = get_plan(name)
    if schemas is None:
        from assistant import SCHEMAS as schemas
    pi_exe = _pi_bin()
    if not pi_exe:
        return await _plan_direct_api(plan, system, text, tool, deep, schemas)
    tz = config().get('timezone', 'Asia/Shanghai')
    env = dict(
        HOME=str(Path.home()),
        PATH=PATH,
        LANG='zh_CN.UTF-8',
        TZ=tz,
        PI_CODING_AGENT_DIR=str(DATA / 'pi'),
        ZZ_PLAN=plan['api_key'],
        XIAOBAN_PLAN=plan['api_key'],
    )
    argv = [
        pi_exe,
        '-p',
        '--offline',
        '--no-session',
        '-ne',
        '-nc',
        '-ns',
        '-np',
        '--no-mcp',
        '--no-approve',
        '--mode',
        'json',
        '--provider',
        'kimi' if name == 'kimi' else 'bigmodel',
        '--model',
        plan['model'],
        '--thinking',
        'high' if deep else 'low',
        '--system-prompt',
        system,
    ]
    left = right = wr = None
    if schemas:
        left, right = socket.socketpair()
        env.update(ZZ_SCHEMAS_JSON=dump(schemas), ZZ_PIPE=str(right.fileno()))
        argv.extend(['--no-builtin-tools', '-e', str(ROOT / 'app/tools.ts')])
    else:
        argv.append('--no-tools')
    try:
        p = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            cwd=DATA / 'pi',
            stdin=-1,
            stdout=-1,
            stderr=asyncio.subprocess.DEVNULL,
            pass_fds=(right.fileno(),) if right else (),
            start_new_session=True,
            limit=2**22,
        )
    except BaseException:
        if left:
            left.close()
        raise
    finally:
        if right:
            right.close()
    idle = 45 if deep else 30
    loop = asyncio.get_running_loop()
    watchdog = asyncio.timeout(idle)
    using_tool = False

    def progress():
        if not watchdog.expired():
            watchdog.reschedule(None if using_tool else loop.time() + idle)

    async def bridge():
        nonlocal using_tool
        while line := await rd.readline():
            item = json.loads(line)
            using_tool = True
            progress()
            try:
                result = await tool(item['name'], item['args'])
            finally:
                using_tool = False
                progress()
            wr.write((dump(dict(id=item['id'], content=result)) + '\n').encode())
            await wr.drain()

    async def collect():
        final = ''
        async for line in p.stdout:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get('type') in ('message_update', 'message_end', 'tool_execution_end'):
                progress()
            if ev.get('type') == 'message_end':
                m = ev['message']
                if m.get('role') == 'assistant':
                    if m.get('stopReason') in ('error', 'aborted', 'length'):
                        info = str(m.get('errorMessage', '')).lower()
                        raise Unavailable('429' if any(k in info for k in ('429', '限流', 'rate limit', 'quota')) else 'unavailable')
                    if m.get('stopReason') == 'stop':
                        final = ''.join(x.get('text', '') for x in m['content'] if x['type'] == 'text')
        if await p.wait() or not final.strip():
            raise Unavailable()
        return clean(final)

    tasks = []
    try:
        async with watchdog:
            if left:
                rd, wr = await asyncio.open_connection(sock=left, limit=2**20)
            p.stdin.write(text.encode())
            await p.stdin.drain()
            p.stdin.close()
            if not left:
                return await collect()
            reader, executor = tasks = [asyncio.create_task(collect()), asyncio.create_task(bridge())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if executor in done and executor.exception():
                raise executor.exception()
            return await reader
    finally:
        if p.returncode is None:
            kill_pid_tree(p.pid, force=True)
        for t in tasks:
            t.cancel()
        if wr:
            wr.close()
        elif left:
            left.close()
        await asyncio.gather(*tasks, p.wait(), return_exceptions=True)


def route_pool(cfg, interactive):
    if interactive:
        return [*cfg.get('plans', []), *cfg.get('api', [])]
    # Subscription-backed background plans first; never mix interactive-only plans on a timer.
    plans = [name for name in cfg.get('plans', []) if name == 'bigmodel-api' or str(name).startswith('bigmodel-api-')]
    if plans:
        return plans
    # When no subscription plans are configured, allow explicit background_api if provided.
    return list(cfg.get('background_api', []))


class Brain:
    def __init__(self, audit=lambda *a: None):
        self.blocked = {}
        self.audit = audit
        self.background = asyncio.Lock()
        self.foreground = 0
        self.idle = asyncio.Event()
        self.idle.set()

    async def routes(self, run, interactive=True, can_retry=None):
        for route in route_pool(config(), interactive):
            key = route if isinstance(route, str) else route[2]
            if not interactive:
                await self.idle.wait()
            if self.blocked.get(key, 0) > time.time():
                continue
            started = time.monotonic()
            error = ''
            try:
                return await run(route)
            except (EndTurn, asyncio.CancelledError) as ex:
                error = type(ex).__name__
                raise
            except (
                TimeoutError,
                Unavailable,
                Stop,
                httpx.HTTPError,
                OSError,
                StopIteration,
                ValueError,
                IndexError,
                KeyError,
                RuntimeError,
                TypeError,
            ) as ex:
                error = type(ex).__name__
                if isinstance(ex, httpx.HTTPStatusError):
                    error = str(ex.response.status_code)
                if isinstance(ex, Unavailable) and str(ex) == '429':
                    error = '429'
                if error in ('429', '401', '403'):
                    self.blocked[key] = time.time() + 300
                log.warning('本次线路未完成 %s %s', key, error)
                if can_retry is not None and not can_retry():
                    raise Unavailable('本轮已执行操作，停止跨线路重放。') from ex
            finally:
                self.audit(key if interactive else 'background/' + key, round(time.monotonic() - started, 2), error)
        raise Unavailable('暂时没有可用线路' if interactive else '后台线路暂不可用，等待下次调度。')

    async def once(self, system, text, deep=False):
        async def run(route):
            async with asyncio.timeout(120 if deep else 75):
                if isinstance(route, str):
                    return await pi(route, system, text, None, deep, [])
                msg = await api(route, [dict(role='system', content=system), dict(role='user', content=text)], (), deep)
                if not msg.get('content'):
                    raise Unavailable()
                return clean(msg['content'])

        async with self.background:
            return await self.routes(run, interactive=False)

    async def chat(self, system, text, schemas, tool, deep=False, *, can_retry=None):
        evidence = []
        pending = False

        async def invoke(name, args):
            nonlocal pending
            pending = True
            res = await tool(name, args)
            evidence.append([name, res[:2400]])
            pending = False
            return res

        async def run(route):
            prompt = text
            if evidence:
                prompt += '\n本轮工具回执，继续遗漏步骤，不要重复已完成的操作\n' + dump(evidence)[-8000:]
            if isinstance(route, str):
                return await pi(route, system, prompt, invoke, deep, schemas)
            msgs = [dict(role='system', content=system), dict(role='user', content=prompt)]
            for _ in range(16 if deep else 12):
                msg = await api(route, msgs, schemas, deep)
                if not msg.get('tool_calls'):
                    if not msg.get('content'):
                        raise Unavailable()
                    return clean(msg['content'])
                msgs.append(msg)
                for x in msg['tool_calls']:
                    f = x['function']
                    result = await invoke(f['name'], json.loads(f['arguments']))
                    msgs.append(dict(role='tool', content=result, tool_call_id=x['id']))
            raise Unavailable()

        self.foreground += 1
        self.idle.clear()
        try:
            return await self.routes(run, can_retry=lambda: not pending and (can_retry() if can_retry else not evidence))
        finally:
            self.foreground -= 1
            if self.foreground == 0:
                self.idle.set()
