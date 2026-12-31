"""Cross-platform OS primitives so XiaoBan runs natively on Windows, macOS, and Linux."""
import os
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path

IS_WIN = os.name == 'nt'


def _windows_python(root, executable):
    # The scheduled task uses the base pythonw.exe and service.py adds the
    # project's site-packages in-process. Child interpreters need the venv itself.
    venv = root / 'venv/Scripts/python.exe'
    if venv.is_file():
        return str(venv)
    sibling = Path(executable).with_name('python.exe')
    return str(sibling) if sibling.is_file() else executable


def python_bin():
    if IS_WIN:
        return _windows_python(Path(__file__).resolve().parents[1], sys.executable)
    return sys.executable


def umask_private():
    if not IS_WIN:
        os.umask(0o077)


def chmod_private(path_or_fd, mode=0o600):
    if IS_WIN:
        return
    if isinstance(path_or_fd, int):
        os.fchmod(path_or_fd, mode)
    else:
        os.chmod(path_or_fd, mode)


def is_owned_by_me(st, *, effective=False):
    if IS_WIN:
        return True
    uid = os.geteuid() if effective else os.getuid()
    return st.st_uid == uid


def is_private_mode(st, mask=0o077):
    if IS_WIN:
        return True
    return not (st.st_mode & mask)


def is_secure_entry(path, *, directory=False, mask=0o077, effective=False, max_size=None):
    p = Path(path)
    if p.is_symlink():
        return False
    st = p.lstat()
    valid = stat.S_ISDIR(st.st_mode) if directory else (stat.S_ISREG(st.st_mode) and st.st_nlink == 1)
    if not valid or not is_owned_by_me(st, effective=effective) or not is_private_mode(st, mask):
        return False
    if not directory and max_size is not None and st.st_size > max_size:
        return False
    return True


def open_nofollow_ro(path):
    p = Path(path)
    if IS_WIN:
        if p.is_symlink():
            raise OSError('symlinks not allowed')
        return open(p, 'rb')
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
    return os.fdopen(os.open(p, flags), 'rb')


def open_lock_file(path):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if IS_WIN:
        if p.is_symlink():
            raise OSError('symlinks not allowed')
        return open(p, 'a+b')
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    return os.fdopen(os.open(p, flags, 0o600), 'w')


def lock_file(handle, *, blocking=True):
    if IS_WIN:
        import msvcrt

        handle.seek(0)
        mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
        msvcrt.locking(handle.fileno(), mode, 1)
    else:
        import fcntl

        flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
        fcntl.flock(handle.fileno(), flags)


def popen_group_kwargs():
    if IS_WIN:
        return {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {'start_new_session': True}


def kill_pid_tree(pid, *, force=True):
    if not pid:
        return
    if IS_WIN:
        try:
            subprocess.run(
                ['taskkill', '/F', '/T', '/PID', str(pid)] if force else ['taskkill', '/T', '/PID', str(pid)],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except Exception:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    else:
        try:
            os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)
        except ProcessLookupError:
            pass


def build_path(*extra):
    parts = list(extra)
    if IS_WIN:
        cur = os.environ.get('PATH', '')
        if cur:
            parts.extend(cur.split(os.pathsep))
    else:
        parts.extend(
            [
                '/opt/homebrew/bin',
                '/usr/local/bin',
                '/usr/bin',
                '/bin',
                '/usr/sbin',
                '/sbin',
                str(Path.home() / '.npm-global/bin'),
                str(Path.home() / '.local/bin'),
            ]
        )
    return os.pathsep.join(dict.fromkeys(p for p in parts if p))


def find_bin(name, extra_dirs=(), fallback=''):
    found = shutil.which(name, path=build_path(*extra_dirs))
    if found:
        return found
    return fallback or name
