"""`deskbridge setup`: prepare this server (Claude Code, keys, sshd, the TLS bridge, Tailscale)."""
import hashlib
import os
import re
import secrets
import ssl
import sys
import time

from . import util
from .util import Fail, info

CLAUDE_EXTRA = ('~/.local/bin/claude', '~/.claude/local/claude')
UNIT = '/etc/systemd/system/deskbridge-bridge.service'
SSHD_DROPIN = '/etc/ssh/sshd_config.d/05-deskbridge.conf'


def claude_bin():
    return util.which('claude', CLAUDE_EXTRA)


def ensure_tmux():
    if util.which('tmux'):
        return 'ok'
    if not util.which('apt-get'):
        raise Fail('缺少 tmux（登录 Claude 时用来保持登录界面）。', hint='用系统的包管理器安装 tmux 后重试。')
    info('正在安装 tmux…')
    util.sudo(['apt-get', 'install', '-y', '-q', 'tmux'], timeout=600)
    return 'installed'


def ensure_claude():
    if claude_bin():
        return 'ok'
    info('正在用官方脚本安装 Claude Code…')
    util.run(['bash', '-c', 'curl -fsSL https://claude.ai/install.sh | bash'], timeout=900)
    if not claude_bin():
        raise Fail('Claude Code 安装后仍找不到 claude 命令。', hint='检查 ~/.local/bin 是否在 PATH 里。')
    return 'installed'


def ensure_key():
    if os.path.exists(util.KEY):
        return 'ok'
    os.makedirs(util.SSH_DIR, mode=0o700, exist_ok=True)
    util.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', f'deskbridge@{util.safe_id(util.hostname())}',
              '-f', util.KEY])
    return 'created'


def ensure_ssh_include():
    """Our per-PC host entries live in ~/.ssh/deskbridge.d/; the user's own config gets one Include line on top."""
    path = os.path.join(util.SSH_DIR, 'config')
    line = 'Include ~/.ssh/deskbridge.d/*.conf'
    text = util.read_file(path)
    os.makedirs(util.SSH_INCLUDE_DIR, mode=0o700, exist_ok=True)
    if line in text:
        return 'ok'
    if text:
        util.write_file(path + '.bak-deskbridge', text)
    util.write_file(path, f'{line}\n\n{text}' if text else line + '\n')
    return 'added'


def sshd_effective():
    out = util.sudo(['sshd', '-T']).stdout
    conf = {}
    for raw in out.splitlines():
        key, _, value = raw.partition(' ')
        conf.setdefault(key.lower(), value.strip())
    return conf


def ensure_sshd(tls):
    """Heartbeats so a dead tunnel frees its port within a minute; loopback exempt from sshd's
    per-source penalties (every tunnel connection arrives from 127.0.0.1 via the bridge)."""
    conf = sshd_effective()
    want = []
    if tls:
        try:
            interval = int(conf.get('clientaliveinterval', '0'))
        except ValueError:
            interval = 0
        if not 0 < interval <= 60:
            want += ['ClientAliveInterval 20', 'ClientAliveCountMax 3']
        if conf.get('allowtcpforwarding', 'yes') not in ('yes', 'all', 'remote'):
            want.append('AllowTcpForwarding remote')
        if 'persourcepenalties' in conf and '127.0.0.1' not in conf.get('persourcepenaltyexemptlist', ''):
            want.append('PerSourcePenaltyExemptList 127.0.0.1,::1')
    port = int(conf.get('port', '22'))
    if not want:
        return port, 'ok'
    main = util.sudo(['cat', '/etc/ssh/sshd_config']).stdout
    if not re.search(r'^\s*Include\s+/etc/ssh/sshd_config\.d/\*\.conf', main, re.M):
        raise Fail('sshd_config 没有包含 sshd_config.d 目录，deskbridge 不会改主配置。',
                   hint='手动在 /etc/ssh/sshd_config 加上：' + '；'.join(want))
    body = '# Written by deskbridge.\n' + '\n'.join(want) + '\n'
    util.sudo(['tee', SSHD_DROPIN], input=body)
    if util.sudo(['sshd', '-t'], check=False).returncode != 0:
        util.sudo(['rm', '-f', SSHD_DROPIN])
        raise Fail('写入的 sshd 设置没通过 sshd -t 检查，已撤回。', hint='内容：' + '；'.join(want))
    r = util.sudo(['systemctl', 'reload', 'ssh'], check=False)
    if r.returncode != 0:
        util.sudo(['systemctl', 'reload', 'sshd'])
    return port, 'updated: ' + ', '.join(w.split()[0] for w in want)


def cert_pin(cert_path):
    der = ssl.PEM_cert_to_DER_cert(util.read_file(cert_path))
    return hashlib.sha256(der).hexdigest().upper()


def ensure_cert():
    cert = os.path.join(util.TLS_DIR, 'cert.pem')
    key = os.path.join(util.TLS_DIR, 'key.pem')
    if not (os.path.exists(cert) and os.path.exists(key)):
        os.makedirs(util.TLS_DIR, mode=0o700, exist_ok=True)
        util.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
                  '-nodes', '-days', '3650', '-subj', '/CN=deskbridge', '-keyout', key, '-out', cert])
        os.chmod(key, 0o600)
    return cert_pin(cert)


def detect_public_host():
    r = util.run(['curl', '-fsS', '-4', '--max-time', '6', 'https://api.ipify.org'], check=False)
    ip = r.stdout.strip()
    if r.returncode != 0 or not re.fullmatch(r'[0-9.]{7,15}', ip):
        raise Fail('没能自动查到这台服务器的公网 IP。', hint='加上 --public-host <公网IP或域名> 重试。')
    return ip


def port_owner(port):
    out = util.sudo(['ss', '-ltnpH', f'sport = :{port}'], check=False).stdout
    return out.strip()


def ensure_bridge(port):
    owner = port_owner(port)
    ours = util.run(['systemctl', 'is-active', 'deskbridge-bridge'], check=False).stdout.strip() == 'active'
    if owner and not (ours and 'python' in owner):
        name = re.search(r'users:\(\("([^"]+)"', owner)
        raise Fail(f'端口 {port} 已被 {name.group(1) if name else "其他程序"} 占用。',
                   hint=f'换一个端口，例如 --tls-port 8443，并在云服务器防火墙/安全组放行它（TCP）。',
                   code='port_busy')
    env = f'Environment=PYTHONPATH={util.ROOT}\n'
    if os.environ.get('DESKBRIDGE_HOME'):
        env += f'Environment=DESKBRIDGE_HOME={util.STATE_DIR}\n'
    unit = f"""[Unit]
Description=deskbridge TLS bridge (PC reverse tunnels and pairing)
After=network-online.target
Wants=network-online.target

[Service]
User={util.user()}
{env}ExecStart={sys.executable} -m deskbridge bridge
AmbientCapabilities=CAP_NET_BIND_SERVICE
NoNewPrivileges=yes
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""
    old = util.sudo(['cat', UNIT], check=False).stdout
    if old != unit:
        util.sudo(['tee', UNIT], input=unit)
        util.sudo(['systemctl', 'daemon-reload'])
        util.sudo(['systemctl', 'enable', 'deskbridge-bridge'])
        util.sudo(['systemctl', 'restart', 'deskbridge-bridge'])
    else:
        util.sudo(['systemctl', 'enable', '--now', 'deskbridge-bridge'])
    for _ in range(20):
        if util.port_listening(port, '0.0.0.0'):
            return 'running'
        time.sleep(0.5)
    log = util.sudo(['journalctl', '-u', 'deskbridge-bridge', '-n', '15', '--no-pager'], check=False).stdout
    raise Fail(f'deskbridge-bridge 服务没有在端口 {port} 上启动。\n{log[-1500:]}')


def tailscale_ip():
    if not util.which('tailscale'):
        return None
    r = util.run(['tailscale', 'ip', '-4'], check=False)
    ip = r.stdout.strip().splitlines()
    return ip[0] if r.returncode == 0 and ip else None


def ensure_tailscale():
    """Returns (ip, None) when ready, or (None, login_url) when the owner must sign in once."""
    if not util.which('tailscale'):
        info('正在用官方脚本安装 Tailscale…')
        util.sudo(['bash', '-c', 'curl -fsSL https://tailscale.com/install.sh | sh'], timeout=900)
    ip = tailscale_ip()
    if ip:
        return ip, None
    from .login import tmux_capture, tmux_start
    session = 'deskbridge-tailscale'
    tmux_start(session, 'sudo -n tailscale up; sleep 900')
    for _ in range(40):
        m = re.search(r'https://login\.tailscale\.com/\S+', tmux_capture(session))
        if m:
            return None, m.group(0)
        ip = tailscale_ip()
        if ip:
            return ip, None
        time.sleep(0.5)
    raise Fail('tailscale up 没有给出登录链接。', hint='运行 sudo tailscale up 查看原因。')


def cmd_setup(args):
    links = {'tls': ['tls'], 'tailscale': ['tailscale'], 'both': ['tls', 'tailscale']}[args.link]
    steps = {'tmux': ensure_tmux(), 'claude': ensure_claude(), 'key': ensure_key(),
             'ssh_config': ensure_ssh_include()}
    sshd_port, steps['sshd'] = ensure_sshd('tls' in links)
    result = {'steps': steps, 'server_id': None}
    with util.state(write=True) as s:
        s.setdefault('server_id', util.safe_id(args.server_id or util.hostname()))
        s['user'] = util.user()
        s['sshd_port'] = sshd_port
        s['host_key'] = ' '.join(util.read_file('/etc/ssh/ssh_host_ed25519_key.pub').split()[:2])
        result['server_id'] = s['server_id']
    if 'tls' in links:
        prev = util.load_state().get('tls', {})
        host = args.public_host or prev.get('host') or detect_public_host()
        port = args.tls_port or prev.get('port') or 443
        pin = ensure_cert()
        with util.state(write=True) as s:
            s['tls'] = {'host': host, 'port': port, 'pin': pin,
                        'secret': prev.get('secret') or secrets.token_urlsafe(24)}
        steps['bridge'] = ensure_bridge(port)
        result['tls'] = {'host': host, 'port': port}
    if 'tailscale' in links:
        ip, url = ensure_tailscale()
        if url:
            result['tailscale'] = {'login_url': url}
            result['next'] = '在浏览器打开 login_url 登录 Tailscale，然后重新运行同一条 deskbridge setup 命令。'
            result['status'] = 'need_tailscale_login'
            return result, f'需要先登录 Tailscale：打开 {url}\n登录后重新运行同一条 setup 命令。'
        with util.state(write=True) as s:
            s['tailscale'] = {'ip': ip}
        result['tailscale'] = {'ip': ip}
    result['status'] = 'ok'
    result['next'] = 'deskbridge login start <账号名> --email <邮箱>；deskbridge pair new <电脑别名>'
    lines = [f'  {k}: {v}' for k, v in steps.items()]
    if 'tls' in result:
        lines.append(f'  TLS 隧道入口: {result["tls"]["host"]}:{result["tls"]["port"]}'
                     f'（云服务器安全组需放行 TCP {result["tls"]["port"]}）')
    if 'tailscale' in result:
        lines.append(f'  Tailscale IP: {result["tailscale"]["ip"]}')
    return result, '服务器准备完成：\n' + '\n'.join(lines) + '\n下一步：' + result['next']
