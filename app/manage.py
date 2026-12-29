"""Cross-platform installation, foreground runner, and status inspection for Ailebot XiaoBan."""
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

os.umask(0o077)
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data'
LOGS = ROOT / 'logs'
WORK = ROOT / 'work'
LABEL = 'ai.ailebot.xiaoban'


def _python_bin():
    venv_py = ROOT / 'venv/bin/python'
    return str(venv_py) if venv_py.exists() else sys.executable


def _env_path():
    parts = [
        '/opt/homebrew/bin',
        '/usr/local/bin',
        '/usr/bin',
        '/bin',
        '/usr/sbin',
        '/sbin',
        str(Path.home() / '.npm-global/bin'),
        str(Path.home() / '.local/bin'),
    ]
    return ':'.join(dict.fromkeys(parts))


def init_workspace():
    for folder in (DATA, LOGS, WORK, WORK / 'diary', WORK / 'antigravity', DATA / 'runs'):
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    settings = ROOT / 'settings.json'
    if not settings.exists() and (ROOT / 'settings.example.json').exists():
        shutil.copy2(ROOT / 'settings.example.json', settings)
        settings.chmod(0o600)
        print(f'已生成配置模板: {settings}')
    env_file = DATA / '.env'
    if not env_file.exists() and (ROOT / '.env.example').exists():
        shutil.copy2(ROOT / '.env.example', env_file)
        env_file.chmod(0o600)
        print(f'已生成环境变量模板: {env_file}')
    pin_file = DATA / 'feishu.pin'
    if not pin_file.exists():
        sample = {
            'app': 'cli_your_app_id',
            'name': '小伴',
            'bot': 'ou_your_bot_open_id',
            'user': 'ou_your_user_open_id',
            'dm': 'oc_your_dm_chat_id',
            'aliases': ['ou_your_user_open_id'],
        }
        pin_file.write_text(json.dumps(sample, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        pin_file.chmod(0o600)
        print(f'已生成飞书身份绑定模板: {pin_file}')
    print('初始化完成。请编辑 settings.json、data/.env 与 data/feishu.pin 后运行: python app/manage.py run')


def _mac_ctl(*args, check=False):
    return subprocess.run(['/bin/launchctl', *args], capture_output=True, check=check).returncode


def _mac_plist_path():
    return Path.home() / 'Library/LaunchAgents' / f'{LABEL}.plist'


def _write_mac_plist():
    path = _mac_plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    spec = dict(
        Label=LABEL,
        WorkingDirectory=str(WORK),
        Umask=0o077,
        RunAtLoad=True,
        KeepAlive=True,
        ThrottleInterval=10,
        ProcessType='Interactive',
        EnvironmentVariables=dict(
            HOME=str(Path.home()),
            LANG='zh_CN.UTF-8',
            TZ='Asia/Shanghai',
            PATH=_env_path(),
        ),
        StandardOutPath='/dev/null',
        StandardErrorPath=str(LOGS / 'launch.err'),
        ProgramArguments=[_python_bin(), '-IB', str(ROOT / 'app/service.py')],
    )
    path.write_bytes(plistlib.dumps(spec))
    return path


def _linux_unit_path():
    return Path.home() / '.config/systemd/user/xiaoban.service'


def _write_linux_unit():
    path = _linux_unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    unit = f"""[Unit]
Description=Ailebot XiaoBan Personal Assistant
After=network-online.target

[Service]
Type=simple
WorkingDirectory={WORK}
UMask=0077
Environment=HOME={Path.home()}
Environment=LANG=zh_CN.UTF-8
Environment=PATH={_env_path()}
ExecStart={_python_bin()} -IB {ROOT / 'app/service.py'}
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
"""
    path.write_text(unit, encoding='utf-8')
    return path


def install_service():
    init_workspace()
    if sys.platform == 'darwin':
        gui = f'gui/{os.getuid()}'
        _mac_ctl('bootout', f'{gui}/{LABEL}')
        plist = _write_mac_plist()
        _mac_ctl('bootstrap', gui, str(plist), check=True)
        print(f'已安装并启动 macOS LaunchAgent: {plist}')
    elif sys.platform.startswith('linux'):
        unit = _write_linux_unit()
        if shutil.which('systemctl'):
            subprocess.run(['systemctl', '--user', 'daemon-reload'], check=False)
            subprocess.run(['systemctl', '--user', 'enable', '--now', 'xiaoban.service'], check=False)
        print(f'已写入 systemd 用户服务: {unit}')
    else:
        raise SystemExit('当前系统请直接使用前台运行模式: python app/manage.py run')


def uninstall_service():
    if sys.platform == 'darwin':
        gui = f'gui/{os.getuid()}'
        _mac_ctl('bootout', f'{gui}/{LABEL}')
        _mac_plist_path().unlink(missing_ok=True)
        print('已卸载 macOS LaunchAgent。')
    elif sys.platform.startswith('linux'):
        if shutil.which('systemctl'):
            subprocess.run(['systemctl', '--user', 'disable', '--now', 'xiaoban.service'], check=False)
        _linux_unit_path().unlink(missing_ok=True)
        print('已卸载 systemd 用户服务。')
    else:
        print('当前系统未安装系统守护服务。')


def _service_loaded():
    if sys.platform == 'darwin':
        return _mac_ctl('print', f'gui/{os.getuid()}/{LABEL}') == 0
    if sys.platform.startswith('linux') and shutil.which('systemctl'):
        r = subprocess.run(['systemctl', '--user', 'is-active', 'xiaoban.service'], capture_output=True)
        return r.returncode == 0
    return False


def status():
    sys.path.insert(0, str(ROOT / 'app'))
    from ledger import Ledger
    import agy_client

    DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
    d = Ledger()
    checkpoint = d.get('feishu_caught_through')
    print('后台服务已加载:', _service_loaded())
    print('飞书:', d.get('feishu'), '最近补收检查:', f'{round(time.time() - checkpoint)} 秒前' if checkpoint else '未完成')
    print('微信:', d.get('weixin'), 'Antigravity 派单:', '已连接' if agy_client.ready() else '未连接')
    print('看板:', str(d.get('world', {}).get('看板', '未配置或待读取'))[:48])
    print('异常:', d.rows("select key,value from state where key like 'error/%' and value<>'null'"))
    print('消息:', d.rows('select platform,status,count(*) n from messages group by 1,2'))
    print('跟踪:', d.rows('select kind,state,count(*) n from jobs group by 1,2'))


def run_foreground(preflight=False):
    init_workspace()
    cmd = [_python_bin(), '-IB', str(ROOT / 'app/service.py')] + (['--preflight'] if preflight else [])
    raise SystemExit(subprocess.call(cmd, cwd=WORK))


if __name__ == '__main__':
    op = sys.argv[1] if len(sys.argv) > 1 else 'status'
    if op == 'init':
        init_workspace()
    elif op == 'run':
        run_foreground(False)
    elif op == 'preflight':
        run_foreground(True)
    elif op == 'install-service':
        install_service()
    elif op == 'uninstall-service':
        uninstall_service()
    elif op == 'status':
        status()
    else:
        raise SystemExit('用法: manage.py init | run | preflight | status | install-service | uninstall-service')
