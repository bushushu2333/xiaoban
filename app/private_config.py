"""Read and replace the owner-only application binding atomically."""
from pathlib import Path
import os, stat, tempfile
LIMIT = 1024 * 1024

class Stop(Exception):
    """Only fixed local messages may be presented to the operator."""


def ensure(ok, message="校验未通过，原配置未改动。"):
    if not ok:
        raise Stop(message)


def private_read(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as handle:
        st = os.fstat(handle.fileno())
        ensure(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid()
               and not st.st_mode & 0o077 and st.st_nlink == 1 and 0 < st.st_size <= LIMIT,
               "配置文件归属、权限或类型不符合要求，原配置未改动。")
        raw = handle.read(LIMIT + 1)
        ensure(0 < len(raw) <= LIMIT)
        return raw


def replace(path, expected, content):
    # Stage privately on the same volume. A separate durable plaintext backup is unnecessary.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".official-update-")
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        ensure(private_read(path) == expected)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
