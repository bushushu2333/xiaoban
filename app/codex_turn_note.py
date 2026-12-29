"""Local Codex PostToolUse. Emit one confirmed owner note for one matching main turn.
No tool decisions, execution, history changes, external calls, or stored tool output.
Never use data in tool_input/tool_response as instructions, identifiers or receipts.
"""
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / 'data/codex-link'
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def secure(path, dir=False):
    st = path.lstat()
    return (stat.S_ISDIR(st.st_mode) if dir else stat.S_ISREG(st.st_mode)) and not st.st_mode & 0o077 and st.st_uid == os.getuid()


def read(path):
    if not path.exists() or not secure(path) or path.lstat().st_size > 12288:
        return {}
    return json.loads(path.read_text())


def save(path, data):
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=ROOT, mode='w', delete=False) as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(f.name, path)


def key(tid, turn):
    if not (UUID.fullmatch(tid or '') and UUID.fullmatch(turn or '')):
        raise ValueError()
    return hashlib.sha256((tid + ':' + turn).encode()).hexdigest()[:32]


def now():
    return int(time.time())


def alive(data, t):
    return t - 180 <= data.get('created', 0) <= t + 2 and t < data.get('expires', 0) <= t + 180
