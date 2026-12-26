"""Shared HTTP error response, atomic file writing, and sanitized subprocess envs."""
import errno
import os
import pathlib
import select
import tempfile
import time

from flask import jsonify

_SAFE_ENV_KEYS = (
    'PATH', 'HOME', 'LANG', 'LC_ALL', 'LC_CTYPE', 'PYTHONPATH', 'PYTHONUTF8',
    'TZ', 'TMPDIR', 'TEMP', 'TMP', 'USER', 'LOGNAME',
    'SYSTEMROOT', 'COMSPEC', 'PATHEXT', 'WINDIR',
)


def fail(msg, code=400):
    """Return a JSON error response with its HTTP status."""
    return jsonify({'ok': False, 'error': msg}), code


def safe_subproc_env(extra=None):
    """Build a minimal subprocess environment without archivist secrets or tokens."""
    env = {k: os.environ[k] for k in _SAFE_ENV_KEYS if k in os.environ}
    if extra:
        env.update(extra)
    return env


def atomic_write_text(path, text, encoding='utf-8', stage_dir=None):
    """Atomically write text to `path` via temp file + os.replace().

    Preserves honest EACCES errors on read-only existing files (so root-owned
    strays are reported rather than bypassed) and prevents truncated/torn reads
    under concurrent access or crashes. When the parent directory is
    deliberately non-writable (such as root-owned /opt/archivist/ holding
    archivist-owned visits.json or notify-spool.json), falls back to an
    in-place write with flush + fsync on the already-writable file.
    """
    target = pathlib.Path(path)
    exists = target.exists()
    if exists and not os.access(target, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))
    if not exists:
        target.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = pathlib.Path(stage_dir) if stage_dir and pathlib.Path(stage_dir).is_dir() else target.parent
    tmp_path = None
    try:
        try:
            fd, tmp_name = tempfile.mkstemp(prefix='.tar-write-', suffix='.tmp', dir=str(tmp_dir))
        except PermissionError:
            if not (exists and os.access(target, os.W_OK)):
                raise
            with open(target, 'w', encoding=encoding) as fh:
                fh.write(text)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            return
        tmp_path = pathlib.Path(tmp_name)
        with os.fdopen(fd, 'w', encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def read_line_deadline(stream, timeout):
    """Read one newline-terminated UTF-8 line from a pipe stream without
    blocking past `timeout` seconds even on partial lines.

    Returns the decoded line (str), '' on EOF, or raises TimeoutError if the
    deadline expires before a newline arrives. Uses unbuffered os.read() on
    the underlying fd on POSIX (so callers should open the pipe with bufsize=0
    or never mix buffered reads on the same stream)."""
    if os.name != 'posix':
        return stream.readline()
    fd = stream.fileno()
    deadline = time.monotonic() + max(0.05, float(timeout))
    chunks = bytearray()
    poller = select.poll() if hasattr(select, 'poll') else None
    if poller is not None:
        poller.register(fd, select.POLLIN | select.POLLHUP | select.POLLERR)
    while True:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f'timed out reading line after {timeout:.1f}s')
        if poller is not None:
            ready = poller.poll(max(1, int(rem * 1000)))
        else:
            ready, _, _ = select.select([fd], [], [], rem)
        if not ready:
            raise TimeoutError(f'timed out reading line after {timeout:.1f}s')
        chunk = os.read(fd, 4096)
        if not chunk:
            return chunks.decode('utf-8', errors='replace')
        chunks.extend(chunk)
        nl = chunks.find(b'\n')
        if nl != -1:
            return chunks[:nl + 1].decode('utf-8', errors='replace')
