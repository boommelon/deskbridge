"""Shared helpers: paths, the state file, subprocess calls, managed text blocks."""
import contextlib
import fcntl
import getpass
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import tempfile

HOME = os.path.expanduser('~')
STATE_DIR = os.environ.get('DESKBRIDGE_HOME') or os.path.join(HOME, '.config', 'deskbridge')
STATE_FILE = os.path.join(STATE_DIR, 'state.json')
PENDING_DIR = os.path.join(STATE_DIR, 'pending')
TLS_DIR = os.path.join(STATE_DIR, 'tls')
KNOWN_HOSTS = os.path.join(STATE_DIR, 'known_hosts')
SSH_DIR = os.path.join(HOME, '.ssh')
SSH_INCLUDE_DIR = os.path.join(SSH_DIR, 'deskbridge.d')
KEY = os.path.join(SSH_DIR, 'deskbridge_ed25519')
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets')
ALIAS_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$')


class Fail(Exception):
    """A user-facing error: `msg` says what went wrong, `hint` what to do next."""

    def __init__(self, msg, hint=None, code='error'):
        super().__init__(msg)
        self.msg = msg
        self.hint = hint
        self.code = code


def info(msg):
    """Progress line. Always stderr, so `--json` output on stdout stays clean."""
    print(msg, file=sys.stderr, flush=True)


def run(cmd, check=True, input=None, timeout=60, env=None):
    try:
        r = subprocess.run(cmd, input=input, capture_output=True, text=True, errors='replace', timeout=timeout,
                           env=env)
    except FileNotFoundError:
        raise Fail(f'找不到命令：{cmd[0]}')
    except subprocess.TimeoutExpired:
        raise Fail(f'命令超时（{timeout} 秒）：{shlex.join(cmd)}')
    if check and r.returncode != 0:
        out = (r.stderr or r.stdout).strip()[-2000:]
        raise Fail(f'命令失败：{shlex.join(cmd)}\n{out}')
    return r


def sudo(cmd, **kw):
    if os.geteuid() == 0:
        return run(cmd, **kw)
    r = run(['sudo', '-n', *cmd], check=False, **{k: v for k, v in kw.items() if k != 'check'})
    if r.returncode != 0 and 'password' in (r.stderr or '').lower():
        raise Fail('这一步需要 sudo，但当前用户不能免密 sudo。',
                   hint='用 root 运行，或给当前用户配置 NOPASSWD sudo 后重试。', code='need_sudo')
    if kw.get('check', True) and r.returncode != 0:
        raise Fail(f'命令失败：sudo {shlex.join(cmd)}\n{(r.stderr or r.stdout).strip()[-2000:]}')
    return r


def which(name, extra=()):
    from shutil import which as _which
    found = _which(name)
    if found:
        return found
    for path in extra:
        path = os.path.expanduser(path)
        if os.access(path, os.X_OK):
            return path
    return None


def tilde(path):
    return '~' + path[len(HOME):] if path == HOME or path.startswith(HOME + '/') else path


def expand(path):
    return os.path.abspath(os.path.expanduser(path))


def user():
    return getpass.getuser()


def hostname():
    return socket.gethostname()


def safe_id(text):
    """Server id used in Windows paths and task names: ASCII letters, digits, '-', '_'."""
    return re.sub(r'[^A-Za-z0-9_-]+', '-', text).strip('-')[:40] or 'server'


def write_file(path, text, mode=0o600):
    """Atomic write: the old file stays intact if anything fails halfway."""
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix='.deskbridge-')
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def read_file(path, default=''):
    try:
        with open(path) as f:
            return f.read()
    except FileNotFoundError:
        return default


# ---------- state ----------

def _load():
    try:
        with open(STATE_FILE) as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    data.setdefault('version', 1)
    data.setdefault('accounts', {})
    data.setdefault('pcs', {})
    return data


@contextlib.contextmanager
def state(write=False):
    """Load state.json under a lock (shared by the CLI and the bridge service); save on exit if `write`."""
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    with open(os.path.join(STATE_DIR, '.lock'), 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        data = _load()
        yield data
        if write:
            write_file(STATE_FILE, json.dumps(data, ensure_ascii=False, indent=2) + '\n')


def load_state():
    with state() as s:
        return s


# ---------- managed blocks in files we share with the user ----------

def set_block(text, begin, end, body):
    """Replace (or append, or with body=None remove) the region between `begin` and `end` lines."""
    pattern = re.compile(r'\n?' + re.escape(begin) + r'.*?' + re.escape(end) + r'\n?', re.S)
    text = pattern.sub('\n', text).rstrip('\n')
    if body is not None:
        text = (text + '\n\n' if text else '') + f'{begin}\n{body.rstrip()}\n{end}'
    return text + '\n' if text else ''


def set_line(text, marker, line):
    """Replace the line containing `marker` with `line` (append if missing, remove if line is None)."""
    lines = [l for l in text.splitlines() if marker not in l]
    if line is not None:
        lines.append(line)
    return '\n'.join(lines) + '\n' if lines else ''


def port_listening(port, host='127.0.0.1'):
    with socket.socket() as s:
        s.settimeout(1.5)
        return s.connect_ex((host, port)) == 0
