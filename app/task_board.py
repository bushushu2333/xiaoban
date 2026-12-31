"""Read and safely update an optional local Markdown task board."""
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from platform_compat import IS_WIN, is_owned_by_me, is_private_mode, lock_file, open_nofollow_ro, python_bin
from privacy import scrub

ROOT = Path(__file__).resolve().parents[1]
STATUS = {
    'progress': '进行中',
    'waiting-user': '等你拍板',
    'blocked': '技术阻塞',
    'waiting-external': '等外部确认',
    'done': '已完成',
}


def board_path():
    env_val = os.environ.get('XIAOBAN_TASK_BOARD_PATH', '').strip()
    if env_val:
        return Path(env_val).expanduser()
    settings = ROOT / 'settings.json'
    if settings.is_file():
        try:
            raw = json.loads(settings.read_text(encoding='utf-8')).get('task_board_path', '').strip()
            if raw:
                return Path(raw).expanduser()
        except (OSError, ValueError):
            pass
    return None


def location():
    board = board_path()
    if not board:
        raise ValueError('未配置本地 Markdown 任务看板路径（可在 settings.json 的 task_board_path 中设置）。')
    if not board.exists() or board.resolve() != board or any(
        p.is_symlink() or not p.exists()
        for p in (board / n for n in ('tasks-data', 'build.py', 'template.html', 'index.html'))
    ):
        raise ValueError('本地任务看板目录不可访问或正本文件不完整，请检查路径与挂载状态。')
    return board


def _owned(path, *, directory=False):
    st = path.lstat()
    valid = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1
    if not valid or not is_owned_by_me(st, effective=True) or not is_private_mode(st, 0o022):
        raise ValueError('看板文件类型、归属或写权限异常，已停止构建。')
    return st


def _build_inputs(root):
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError('看板路径不允许跳转。')
    _owned(root, directory=True)
    _owned(root / 'tasks-data', directory=True)
    for path in (root / 'tasks-data').glob('*.md'):
        _owned(path)
    _owned(root / 'template.html')
    return _owned(root / 'build.py')


_BUILD_POLICY = r"""(version 1)
(deny default)
(allow process-exec sysctl-read file-read*)
(deny file-read-data
  (require-all (require-any (subpath "/Users") (subpath "/Volumes"))
               (require-not (subpath (param "PY"))) (require-not (subpath (param "ROOT")))))
(allow file-write* (literal (param "INDEX")) (literal (param "TMP")))
"""


def _python_options():
    if not IS_WIN:
        return {}
    return {'creationflags': subprocess.CREATE_NO_WINDOW}


def _board_env():
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8', 'TZ': 'Asia/Shanghai'}
    if IS_WIN:
        env['PATH'] = str(Path(python_bin()).parent)
        for name in ('SystemRoot', 'WINDIR', 'TEMP', 'TMP'):
            if os.environ.get(name):
                env[name] = os.environ[name]
    return env


def _build(root, code):
    py_cmd = [
        str(Path(python_bin()).resolve()), '-X', 'utf8',
        '-IBS',
        '-c',
        "import sys; __file__=sys.argv[0]='build.py'; exec(compile(sys.stdin.buffer.read(),__file__,'exec'))",
    ]
    if sys.platform == 'darwin' and Path('/usr/bin/sandbox-exec').exists():
        command = [
            '/usr/bin/sandbox-exec',
            '-D', 'ROOT=' + str(root),
            '-D', 'PY=' + sys.base_prefix,
            '-D', 'INDEX=' + str(root / 'index.html'),
            '-D', 'TMP=' + str(root / 'index.html.tmp'),
            '-p', _BUILD_POLICY,
            *py_cmd,
        ]
    else:
        command = py_cmd
    subprocess.run(
        command,
        cwd=root,
        input=code,
        timeout=30,
        check=True,
        capture_output=True,
        env=_board_env(),
        **_python_options(),
    )


def parse(text):
    head, body = text.split('\n---\n', 1)
    fm = {k: v.strip().strip('"\'') for k, v in re.findall(r'^([a-z_]+):[ \t]*(.*)$', head, re.M)}
    sections = re.split(r'(^#{1,2} [^\n]+\n)', body, flags=re.M)
    return fm, sections


def section(parts, name):
    hits = [i + 1 for i in range(1, len(parts), 2) if parts[i].lstrip('# ').startswith(name)]
    if len(hits) != 1:
        raise ValueError('档案小节缺失或重复，请核对' + name)
    return hits[0]


def records(root):
    for path in sorted((root / 'tasks-data').glob('*.md')):
        if path.name == 'servers.md' or path.name.startswith('.'):
            continue
        if path.is_symlink():
            raise ValueError('看板含链接档案，请先核对。')
        fm, parts = parse(path.read_text(encoding='utf-8'))
        if fm['id'] != path.stem or fm['status'] not in STATUS:
            raise ValueError('档案 ID 或状态异常。')
        row = {k: scrub(fm.get(k, '')) for k in ('id', 'title', 'status', 'status_label', 'brief', 'date', 'updated', 'parent')}
        row['priority'] = int(fm['priority'])
        for key, label in [('blocker', '当前卡点'), ('next', '下一步')]:
            row[key] = scrub(parts[section(parts, label)].strip().removeprefix('- '))[:450]
        yield row


def read(query='', key='', limit=20):
    """Only read the configured live board. Never report stale state as current."""
    data = _read_live()
    if 'error' in data:
        return data
    rows = data['items']
    active = {r['id'] for r in rows if not r['parent'] and r['status'] != 'done'}
    counts = {s: sum(r['id'] in active and r['status'] == s for r in rows) for s in STATUS}
    if not query and not key:
        rows = [r for r in rows if (r['parent'] or r['id']) in active and r['status'] != 'done']
    rows = [
        r for r in rows
        if (not key or key == r['id']) and query.casefold() in ' '.join(map(str, r.values())).casefold()
    ]
    rows.sort(key=lambda r: (r['status'] == 'done', r['status'] != 'waiting-user', r['priority'], bool(r['parent'])))
    date = datetime.fromtimestamp(data['as_of'], ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M')
    board = board_path()
    source = str((board / 'tasks-data') if board else 'tasks-data')
    return dict(
        source=source,
        as_of=date,
        live=True,
        active_roots=len(active),
        root_counts=counts,
        matches=len(rows),
        items=rows[:limit],
    )


def _read_live():
    """Run in a subprocess so a sleeping volume or slow mount never blocks the event loop."""
    env = _board_env()
    if os.environ.get('XIAOBAN_TASK_BOARD_PATH'):
        env['XIAOBAN_TASK_BOARD_PATH'] = os.environ['XIAOBAN_TASK_BOARD_PATH']
    worker = subprocess.Popen(
        [python_bin(), '-X', 'utf8', '-IB', str(Path(__file__).resolve())],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=env,
        **_python_options(),
        text=True,
        encoding='utf-8',
    )
    try:
        raw, _ = worker.communicate(timeout=5)
        return json.loads(raw)
    except (subprocess.TimeoutExpired, ValueError):
        worker.kill()
        try:
            worker.wait(timeout=0.3)
        except subprocess.TimeoutExpired:
            pass
        return {'error': '未读到本地任务看板正本，请检查路径配置与磁盘访问权限。定时待办仍可用。'}
    finally:
        worker.stdout.close()


def _read():
    try:
        rows = list(records(location()))
        if not rows:
            raise ValueError('empty board')
        return dict(items=rows, as_of=int(time.time()))
    except (KeyError, OSError, ValueError) as exc:
        return {'error': str(exc) or '看板正本读取失败，请核对路径、档案格式和权限。'}


def render(old, a, today):
    def field(name):
        value = a.get(name)
        if (
            not isinstance(value, str)
            or not value.strip()
            or len(value) > 1000
            or any(c in value for c in ('\n', '\r', '<', '>', '{{', '\x00'))
            or scrub(value) != value
        ):
            raise ValueError('请提供不含凭据或标签的单行 ' + name)
        return value.strip()

    status = field('status')
    if status not in STATUS:
        raise ValueError('未知的看板状态。')
    if not old:
        priority = a.get('priority')
        if type(priority) is not int or priority not in (0, 1, 2):
            raise ValueError('新建任务需要指定优先级 0、1 或 2。')
        old = (
            f"---\nid: {a['id']}\ntitle: {field('task')}\npriority: {priority}\n---\n"
            '\n# 概要\n\n## 当前卡点\n\n## 下一步\n\n## 事件日志（追加式，勿改旧条目）\n\n## 策略与决策\n'
        )
    fm, parts = parse(old)
    if fm['id'] != a['id']:
        raise ValueError('看板档案 ID 不匹配。')
    head = old.split('\n---\n', 1)[0].splitlines()
    fields = dict(
        status=status,
        status_label=field('status_label') if a.get('status_label') else STATUS[status],
        brief=field('brief'),
        updated=today,
    )
    head = [line for line in head if line.partition(':')[0] not in fields]
    head.extend(f'{k}: {v}' for k, v in fields.items())
    blocker = field('blocker')
    if status == 'waiting-user' and not blocker.startswith('【等拍板】'):
        raise ValueError('请用【等拍板】开头写清需要主人决定的事。')
    for name, value in (('概要', fields['brief']), ('当前卡点', blocker), ('下一步', field('next'))):
        parts[section(parts, name)] = '- ' + value + '\n\n'
    idx = section(parts, '事件日志')
    parts[idx] += ('' if parts[idx].endswith('\n') else '\n') + f"- {today} {field('event')}\n\n"
    return '\n'.join(head) + '\n---\n' + ''.join(parts)


def atomic(path, content):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(path)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def write(a, today, root=None):
    """Versioned, reversible edits. Rebuild and verify the local view, never deploy."""
    root = root or location()
    key = a.get('id', '')
    if not re.fullmatch('[a-z0-9][a-z0-9-]{0,79}', key) or key == 'servers':
        raise ValueError('请指定普通任务的准确 ID。')
    path = root / 'tasks-data' / (key + '.md')
    index = root / 'index.html'
    if any(p.is_symlink() for p in (path, index, root / 'index.html.tmp', root / '.sync-backups')):
        raise ValueError('看板文件不能是软链接。')
    expected = _build_inputs(root)
    if index.exists():
        _owned(index)
    if (root / '.sync-backups').exists():
        _owned(root / '.sync-backups', directory=True)
    with open_nofollow_ro(root / 'build.py') as generator:
        lock_file(generator, blocking=False)
        if not os.path.samestat(expected, os.fstat(generator.fileno())):
            raise ValueError('构建文件发生变化，请重新核对。')
        code = generator.read()
        if (a['action'] == 'create') == path.exists():
            raise ValueError('新建需要未使用的 ID，更新需要已存在的 ID。')
        original = path.read_bytes() if path.exists() else None
        updated = render(original.decode() if original is not None else '', a, today).encode()
        if original is not None:
            folder = root / '.sync-backups'
            folder.mkdir(exist_ok=True)
            atomic(folder / f'{key}-before-pa-{today}-{hashlib.sha256(original).hexdigest()[:12]}.md', original)
        if (path.read_bytes() if path.exists() else None) != original or (root / 'index.html.tmp').exists():
            raise ValueError('看板正在更新，请重新读取后再操作。')
        atomic(path, updated)
        try:
            _build(root, code)
        except (OSError, subprocess.SubprocessError):
            if path.read_bytes() != updated:
                raise ValueError('生成失败且档案已被其他程序修改，请核对。')
            if original is None:
                path.unlink()
            else:
                atomic(path, original)
            raise ValueError('看板生成失败，已撤回本次档案修改。')
        html = index.read_text(encoding='utf-8')
        payload = html.partition('<script id="task-data" type="application/json">')[2].partition('</script>')[0]
        rows = json.loads(payload)
        shown = [x for r in rows for x in [r, *r['subtasks']] if x['id'] == key]
        parent = parse(updated.decode())[0].get('parent')
        visible = any(r['id'] == parent for r in rows) if parent else a['status'] != 'done'
        if len(shown) != int(visible) or (shown and shown[0]['brief'] != a['brief'].strip()):
            raise ValueError('档案已写，但刷新后的展示与预期不符，请检查。')
        return {'id': key, 'status': a['status'], 'source': str(path), 'index': str(index), 'active_roots': len(rows)}


if __name__ == '__main__':
    print(json.dumps(_read()))
