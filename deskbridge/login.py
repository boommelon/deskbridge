"""`deskbridge login` / `accounts`: sign Claude Code accounts in through the official
`claude auth login` flow. The owner opens the printed link in their own browser, signs in there,
and hands back the code the page shows. deskbridge never sees a password and never reads or copies
the credentials Claude Code stores."""
import hashlib
import json
import os
import re
import shlex
import time

from . import util
from .setup import claude_bin, ensure_tmux
from .util import Fail, info

DEFAULT_DIR = os.path.join(util.HOME, '.claude')
SHARED = ('projects', 'skills', 'CLAUDE.md')  # chats resume by session id, so accounts share history
EXIT_MARK = '__DESKBRIDGE_EXIT__'


# ---------- tmux: keeps the interactive login prompt alive between two CLI calls ----------

def tmux_start(session, command):
    util.run(['tmux', 'kill-session', '-t', session], check=False)
    util.run(['tmux', 'new-session', '-d', '-s', session, '-x', '2000', '-y', '50', command])


def tmux_capture(session):
    r = util.run(['tmux', 'capture-pane', '-p', '-J', '-t', session, '-S', '-300'], check=False)
    return r.stdout if r.returncode == 0 else ''


def tmux_alive(session):
    return util.run(['tmux', 'has-session', '-t', session], check=False).returncode == 0


def session_name(name):
    return 'deskbridge-login-' + hashlib.sha1(name.encode()).hexdigest()[:8]


# ---------- accounts ----------

def claude_env(config_dir):
    env = dict(os.environ)
    env.pop('CLAUDE_CONFIG_DIR', None)
    if os.path.realpath(config_dir) != os.path.realpath(DEFAULT_DIR):
        env['CLAUDE_CONFIG_DIR'] = config_dir
    return env


def auth_status(config_dir):
    exe = claude_bin()
    if not exe:
        return {'loggedIn': False, 'error': 'claude 未安装'}
    r = util.run([exe, 'auth', 'status', '--json'], check=False, timeout=30, env=claude_env(config_dir))
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {'loggedIn': False, 'error': (r.stderr or r.stdout).strip()[-300:]}


def pick_dir(name, given, accounts):
    if given:
        return util.expand(given)
    if name in accounts:
        return util.expand(accounts[name]['dir'])
    used = {os.path.realpath(util.expand(a['dir'])) for a in accounts.values()}
    if os.path.realpath(DEFAULT_DIR) not in used and not auth_status(DEFAULT_DIR).get('loggedIn'):
        return DEFAULT_DIR
    n = 2
    while os.path.realpath(os.path.join(util.HOME, f'.claude-{n}')) in used or \
            os.path.exists(os.path.join(util.HOME, f'.claude-{n}', '.credentials.json')):
        n += 1
    return os.path.join(util.HOME, f'.claude-{n}')


def share_history(config_dir):
    """Symlink projects/skills/CLAUDE.md to the default account's, so every account sees the same
    chats, memory and instructions. Existing real content is never moved or deleted."""
    if os.path.realpath(config_dir) == os.path.realpath(DEFAULT_DIR):
        return []
    notes = []
    os.makedirs(config_dir, mode=0o700, exist_ok=True)
    for item in SHARED:
        src, dst = os.path.join(DEFAULT_DIR, item), os.path.join(config_dir, item)
        if os.path.islink(dst):
            continue
        if os.path.exists(dst):
            notes.append(f'{util.tilde(dst)} 已存在，没有改成共享')
            continue
        if item != 'CLAUDE.md':
            os.makedirs(src, exist_ok=True)
        elif not os.path.exists(src):
            continue
        os.symlink(src, dst)
    return notes


def cmd_login_start(args):
    ensure_tmux()
    exe = claude_bin()
    if not exe:
        raise Fail('还没安装 Claude Code。', hint='先运行 deskbridge setup。')
    accounts = util.load_state()['accounts']
    config_dir = pick_dir(args.name, args.dir, accounts)
    status = auth_status(config_dir)
    if status.get('loggedIn') and not args.force:
        if not args.email or status.get('email', '').lower() == args.email.lower():
            save_account(args.name, config_dir, status)
            return ({'status': 'already_logged_in', 'name': args.name, 'dir': util.tilde(config_dir),
                     'email': status.get('email')},
                    f'{args.name} 已登录（{status.get("email")}，目录 {util.tilde(config_dir)}），不需要重新登录。'
                    '\n要换成别的号，加 --force。')
    notes = share_history(config_dir) if not args.no_share else []
    os.makedirs(config_dir, mode=0o700, exist_ok=True)
    cmd = [exe, 'auth', 'login']
    if args.email:
        cmd += ['--email', args.email]
    if args.console:
        cmd.append('--console')
    env_prefix = 'env -u CLAUDE_CONFIG_DIR'
    if os.path.realpath(config_dir) != os.path.realpath(DEFAULT_DIR):
        env_prefix += ' CLAUDE_CONFIG_DIR=' + shlex.quote(config_dir)
    session = session_name(args.name)
    tmux_start(session, f'{env_prefix} BROWSER=true {shlex.join(cmd)}; echo "{EXIT_MARK} $?"; sleep 1800')
    url = None
    for _ in range(60):
        screen = tmux_capture(session)
        m = re.search(r'https://\S*oauth/authorize\?\S+', screen)
        if m:
            url = m.group(0)
            break
        if EXIT_MARK in screen:
            raise Fail('claude auth login 提前退出了：\n' + screen.strip()[-800:])
        time.sleep(0.5)
    if not url:
        raise Fail('等了 30 秒没看到登录链接。', hint=f'用 tmux attach -t {session} 查看登录界面。')
    pending = {'name': args.name, 'dir': config_dir, 'email': args.email, 'started': int(time.time())}
    util.write_file(os.path.join(util.STATE_DIR, f'login-{session}.json'), json.dumps(pending))
    result = {'status': 'waiting_for_code', 'name': args.name, 'dir': util.tilde(config_dir), 'url': url,
              'notes': notes,
              'next': f'在浏览器打开 url 登录 Claude，把页面显示的授权码交给：deskbridge login finish {shlex.quote(args.name)} <授权码>'}
    text = (f'请在浏览器打开下面的链接登录 Claude（{args.email or "你的账号"}）：\n\n{url}\n\n'
            f'登录后页面会显示一段授权码，然后运行：\n  deskbridge login finish {shlex.quote(args.name)} <授权码>')
    if notes:
        text += '\n注意：' + '；'.join(notes)
    return result, text


def save_account(name, config_dir, status):
    with util.state(write=True) as s:
        s['accounts'][name] = {'dir': util.tilde(config_dir), 'email': status.get('email'),
                               'plan': status.get('subscriptionType'), 'updated': int(time.time())}
    from .notes import refresh
    refresh()


def cmd_login_finish(args):
    session = session_name(args.name)
    meta_path = os.path.join(util.STATE_DIR, f'login-{session}.json')
    meta = util.read_file(meta_path)
    if not meta or not tmux_alive(session):
        raise Fail('没有正在等待授权码的登录。', hint=f'先运行 deskbridge login start {args.name}。', code='no_login')
    meta = json.loads(meta)
    code = args.code.strip()
    if not code or len(code) > 512 or any(c.isspace() for c in code):
        raise Fail('授权码格式不对（应是一段不含空格的字符）。')
    util.run(['tmux', 'send-keys', '-t', session, '-l', code])
    util.run(['tmux', 'send-keys', '-t', session, 'Enter'])
    screen = ''
    for _ in range(180):
        screen = tmux_capture(session)
        if EXIT_MARK in screen:
            break
        time.sleep(0.5)
    m = re.search(EXIT_MARK + r' (\d+)', screen)
    after = screen.split('Paste code here if prompted >')[-1]
    tail = '\n'.join(l for l in after.splitlines() if l.strip() and EXIT_MARK not in l)
    tail = re.sub(r'https://\S+', '<链接>', tail).strip()[-600:]
    if not m:
        raise Fail('提交授权码后 90 秒还没有结果。', hint=f'用 tmux attach -t {session} 查看。')
    util.run(['tmux', 'kill-session', '-t', session], check=False)
    os.unlink(meta_path)
    if m.group(1) != '0':
        raise Fail('登录失败：\n' + tail, hint='授权码只能用一次且很快过期；重新 login start 拿新链接。',
                   code='login_failed')
    config_dir = meta['dir']
    status = auth_status(config_dir)
    if not status.get('loggedIn'):
        raise Fail('claude 报告登录完成，但 auth status 显示未登录。', code='login_failed')
    want = (meta.get('email') or '').lower()
    if want and status.get('email', '').lower() != want:
        raise Fail(f'登录的是 {status.get("email")}，不是预期的 {meta["email"]}。没有记录这个账号。',
                   hint=f'在浏览器里换到正确的账号后，重新 login start {args.name} --force。',
                   code='wrong_account')
    save_account(args.name, config_dir, status)
    result = {'status': 'logged_in', 'name': args.name, 'dir': util.tilde(config_dir),
              'email': status.get('email'), 'plan': status.get('subscriptionType')}
    env = '' if os.path.realpath(config_dir) == os.path.realpath(DEFAULT_DIR) else \
        f'CLAUDE_CONFIG_DIR={util.tilde(config_dir)} '
    return result, (f'登录成功：{args.name} = {status.get("email")}（{status.get("subscriptionType") or "?"}）\n'
                    f'用这个账号运行：{env}claude')


def cmd_accounts(args):
    accounts = util.load_state()['accounts']
    rows = []
    for name, a in accounts.items():
        st = auth_status(util.expand(a['dir']))
        rows.append({'name': name, 'dir': a['dir'], 'email': st.get('email') or a.get('email'),
                     'logged_in': bool(st.get('loggedIn')), 'plan': st.get('subscriptionType')})
    mambabot = ','.join(f'{r["name"]}|{r["dir"]}' for r in rows)
    if not rows:
        return {'accounts': []}, '还没有记录任何账号。运行 deskbridge login start <账号名> --email <邮箱>。'
    lines = [f'  {"✓" if r["logged_in"] else "✗"} {r["name"]:<12} {r["email"] or "-":<32} {r["dir"]}' for r in rows]
    return ({'accounts': rows, 'mambabot_env': f'AW_CLAUDE_ACCOUNTS="{mambabot}"'},
            '\n'.join(lines) + f'\n\nMambaBot 用：AW_CLAUDE_ACCOUNTS="{mambabot}"')


def cmd_accounts_remove(args):
    with util.state(write=True) as s:
        if args.name not in s['accounts']:
            raise Fail(f'没有叫 {args.name} 的账号。')
        a = s['accounts'].pop(args.name)
    from .notes import refresh
    refresh()
    return ({'removed': args.name, 'dir': a['dir']},
            f'已从 deskbridge 中移除 {args.name}。登录信息仍在 {a["dir"]}，要彻底退出运行 '
            f'CLAUDE_CONFIG_DIR={a["dir"]} claude auth logout。')
