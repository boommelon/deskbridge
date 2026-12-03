"""`deskbridge pair` / `pcs` / `unpair`: connect a Windows PC to this server.

Before pairing the server cannot reach the PC at all (it sits behind home NAT), so the first step
has to run on the PC: `pair new` prints a one-line PowerShell command that downloads a one-time
pairing script from this server. The script enables OpenSSH on the PC, authorizes this server's key,
sets up the tunnel (TLS mode) and reports the PC's host key back, which `finalize` pins here."""
import base64
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import time

from . import notes, util
from .util import Fail, info

HOSTKEY_RE = re.compile(r'^(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) [A-Za-z0-9+/=]{40,800}$')
PORT_BASE = 2222


def pending_path(token):
    if not re.fullmatch(r'[A-Za-z0-9_-]{16,64}', token or ''):
        return None
    return os.path.join(util.PENDING_DIR, token + '.json')


def read_pending(token):
    path = pending_path(token)
    text = util.read_file(path) if path else ''
    return json.loads(text) if text else None


def write_pending(token, data):
    util.write_file(pending_path(token), json.dumps(data, ensure_ascii=False))


def asset(name):
    with open(os.path.join(util.ASSETS, name), encoding='utf-8') as f:
        return f.read()


def free_port(s, alias):
    if alias in s['pcs'] and s['pcs'][alias].get('remote_port'):
        return s['pcs'][alias]['remote_port']
    used = {pc.get('remote_port') for pc in s['pcs'].values()}
    port = PORT_BASE
    while port in used or util.port_listening(port):
        port += 1
    return port


def cmd_pair_new(args):
    if not util.ALIAS_RE.match(args.alias):
        raise Fail('别名只能用英文字母、数字、点、横线、下划线，例如 my-pc。')
    if not os.path.exists(util.KEY):
        raise Fail('还没准备服务器。', hint='先运行 deskbridge setup。')
    s = util.load_state()
    link = args.link or ('tls' if s.get('tls') else 'tailscale' if s.get('tailscale') else None)
    if link is None or not s.get(link):
        raise Fail(f'服务器还没启用 {link or "任何"} 连接方式。',
                   hint=f'先运行 deskbridge setup --link {link or "tls"}。')
    token = secrets.token_urlsafe(18)
    expires = int(time.time()) + args.ttl * 60
    pending = {'alias': args.alias, 'link': link, 'expires': expires, 'status': 'waiting'}
    os.makedirs(util.PENDING_DIR, mode=0o700, exist_ok=True)
    if link == 'tls':
        t = s['tls']
        base = f'https://{t["host"]}:{t["port"]}'
        pin = t['pin']
        # The pin check is a tiny C# method: a PowerShell scriptblock callback fails on the threads .NET
        # runs certificate checks on ("no Runspace available").
        command = ("Add-Type 'using System.Net.Security;using System.Security.Cryptography;"
                   "using System.Security.Cryptography.X509Certificates;public class DeskbridgePin{"
                   "public static string P;public static bool V(object s,X509Certificate c,X509Chain h,"
                   "SslPolicyErrors e){return System.BitConverter.ToString(SHA256.Create().ComputeHash("
                   "c.GetRawCertData())).Replace(\"-\",\"\")==P;}}';"
                   f"[DeskbridgePin]::P='{pin}';[Net.ServicePointManager]::SecurityProtocol='Tls12';"
                   "[Net.ServicePointManager]::ServerCertificateValidationCallback=[Delegate]::CreateDelegate("
                   "[Net.Security.RemoteCertificateValidationCallback],[DeskbridgePin].GetMethod('V'));"
                   "$w=New-Object Net.WebClient;$w.Encoding=[Text.Encoding]::UTF8;"
                   f"iex $w.DownloadString('{base}/pair/{token}')")
    else:
        ip = s['tailscale']['ip']
        port = args.pair_port or 47123
        base = f'http://{ip}:{port}'
        pending['bind'] = [ip, port]
        command = (f"$w=New-Object Net.WebClient;$w.Encoding=[Text.Encoding]::UTF8;"
                   f"iex $w.DownloadString('{base}/pair/{token}')")
    pending['base'] = base
    write_pending(token, pending)
    if link == 'tailscale':
        subprocess.Popen([sys.executable, '-m', 'deskbridge', '_pairserver', token],
                         env={**os.environ, 'PYTHONPATH': util.ROOT}, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    minutes = args.ttl
    result = {'status': 'waiting_for_pc', 'alias': args.alias, 'link': link, 'expires_in_min': minutes,
              'pc_command': command,
              'next': f'把 pc_command 交给电脑主人在“管理员身份”的 Windows PowerShell 里粘贴运行，'
                      f'然后运行 deskbridge pair wait {args.alias}'}
    text = (f'在电脑上右键开始菜单 → “终端（管理员）”或“Windows PowerShell（管理员）”，粘贴下面这一整行并回车'
            f'（{minutes} 分钟内有效，只能用一次）：\n\n{command}\n\n'
            f'然后在这里运行：deskbridge pair wait {args.alias}')
    if link == 'tailscale':
        text += '\n（电脑需要已安装 Tailscale，并登录和这台服务器相同的 Tailscale 账号）'
    return result, text


def render_script(token, pending):
    """The pairing script for one PC: assets/pair.ps1 plus a JSON config with everything it needs."""
    s = util.load_state()
    cfg = {
        'token': token, 'alias': pending['alias'], 'link': pending['link'], 'server_id': s['server_id'],
        'cloud_pubkey': ' '.join(util.read_file(util.KEY + '.pub').split()[:2]) + f' deskbridge@{s["server_id"]}',
        'report_url': pending['base'] + '/pair/' + token,
    }
    if pending['link'] == 'tls':
        t = s['tls']
        with util.state() as st:
            port = free_port(st, pending['alias'])
        pending['remote_port'] = port
        write_pending(token, pending)
        cfg['tunnel'] = {'host': t['host'], 'port': t['port'], 'pin': t['pin'], 'secret': t['secret'],
                         'cloud_user': s['user'], 'remote_port': port, 'cloud_hostkey': s['host_key']}
        cfg['files'] = {name: base64.b64encode(asset(name).encode('utf-8')).decode()
                        for name in ('forwarder.cs', 'tunnel.ps1')}
    return asset('pair.ps1').replace('__DESKBRIDGE_CONFIG__', json.dumps(cfg, ensure_ascii=False))


def ssh_entry(alias, pc):
    common = (f'    User {pc["user"]}\n'
              f'    IdentityFile {util.tilde(util.KEY)}\n'
              '    IdentitiesOnly yes\n'
              '    BatchMode yes\n'
              '    StrictHostKeyChecking yes\n'
              f'    UserKnownHostsFile {util.tilde(util.KNOWN_HOSTS)}\n'
              f'    HostKeyAlias deskbridge-{alias}\n'
              '    ConnectTimeout 15\n'
              '    ServerAliveInterval 30\n')
    head = f'# deskbridge: {alias}（{pc["link"]}）。由 deskbridge 生成，手动修改会被覆盖。\n'
    if pc['link'] == 'tls':
        port = pc['remote_port']
        down = (f'deskbridge: {alias} 的隧道没有连上（云机 127.0.0.1:{port} 无监听）：电脑可能关机、休眠、断网，'
                f'或隧道没在运行。运行 deskbridge doctor 查看详情')
        return (head +
                f"Match host {alias} !exec \"timeout 2 bash -c 'echo > /dev/tcp/127.0.0.1/{port}' 2>/dev/null\"\n"
                f"    ProxyCommand sh -c 'echo \"{down}\" >&2; exit 1'\n"
                f'Host {alias}\n    HostName 127.0.0.1\n    Port {port}\n' + common +
                'Host *\n')
    return head + f'Host {alias}\n    HostName {pc["tailscale_ip"]}\n    Port {pc["sshd_port"]}\n' + common + 'Host *\n'


def tunnel_key_line(s, alias, pubkey, port):
    return (f'restrict,port-forwarding,permitlisten="127.0.0.1:{port}",permitopen="127.0.0.1:9",'
            f'command="/bin/false" {pubkey} deskbridge-tunnel:{s["server_id"]}:{alias}')


def finalize(token, report):
    """Called by the pairing endpoint when the PC reports back. Pins the PC's host key, writes the
    ssh alias and (TLS mode) authorizes the PC's tunnel key for exactly one listening port."""
    pending = read_pending(token)
    if not pending or pending['status'] != 'waiting' or pending['expires'] < time.time():
        raise Fail('配对链接无效或已过期。')
    alias, link = pending['alias'], pending['link']
    hostkey = ' '.join(str(report.get('hostkey', '')).split()[:2])
    user = str(report.get('user', ''))
    if not HOSTKEY_RE.match(hostkey):
        raise Fail('电脑上报的主机指纹格式不对。')
    if not re.fullmatch(r'[^\s"\\/:*?<>|@]{1,64}', user):
        raise Fail('电脑上报的用户名不支持。')
    pc = {'link': link, 'user': user, 'hostkey': hostkey,
          'computer': str(report.get('computer', ''))[:64], 'os': str(report.get('os', ''))[:80],
          'sshd_port': int(report.get('sshd_port') or 22), 'paired': int(time.time())}
    with util.state(write=True) as s:
        if link == 'tls':
            pub = ' '.join(str(report.get('tunnel_pubkey', '')).split()[:2])
            if not HOSTKEY_RE.match(pub):
                raise Fail('电脑上报的隧道公钥格式不对。')
            pc['remote_port'] = pending['remote_port']
            ak = os.path.join(util.SSH_DIR, 'authorized_keys')
            line = tunnel_key_line(s, alias, pub, pc['remote_port'])
            util.write_file(ak, util.set_line(util.read_file(ak), f'deskbridge-tunnel:{s["server_id"]}:{alias}', line))
        else:
            ip = str(report.get('tailscale_ip', ''))
            if not re.fullmatch(r'100\.\d{1,3}\.\d{1,3}\.\d{1,3}', ip):
                raise Fail('电脑上报的 Tailscale IP 不对。')
            pc['tailscale_ip'] = ip
        s['pcs'][alias] = pc
    util.write_file(util.KNOWN_HOSTS,
                    util.set_line(util.read_file(util.KNOWN_HOSTS), f'deskbridge-{alias} ', f'deskbridge-{alias} {hostkey}'))
    util.write_file(os.path.join(util.SSH_INCLUDE_DIR, alias + '.conf'), ssh_entry(alias, pc))
    pending['status'] = 'paired'
    write_pending(token, pending)
    notes.refresh()
    return {'ok': True, 'alias': alias, 'remote_port': pc.get('remote_port')}


def ssh_ok(alias, timeout=25):
    r = util.run(['ssh', alias, 'echo deskbridge-ok'], check=False, timeout=timeout + 5)
    return 'deskbridge-ok' in r.stdout, (r.stderr or '').strip()


def cmd_pair_wait(args):
    deadline = time.time() + args.timeout
    pendings = []
    if os.path.isdir(util.PENDING_DIR):
        for name in os.listdir(util.PENDING_DIR):
            p = read_pending(name[:-5])
            if p and p['alias'] == args.alias:
                pendings.append(p)
    if not pendings and args.alias not in util.load_state()['pcs']:
        raise Fail(f'没有 {args.alias} 的配对记录。', hint=f'先运行 deskbridge pair new {args.alias}。')
    info(f'等待电脑完成配对（最多 {args.timeout} 秒）…')
    paired_once = args.alias in util.load_state()['pcs'] and not any(p['status'] == 'waiting' for p in pendings)
    while time.time() < deadline:
        if not paired_once:
            paired_once = any((read_pending(n[:-5]) or {}).get('status') == 'paired'
                              and (read_pending(n[:-5]) or {}).get('alias') == args.alias
                              for n in os.listdir(util.PENDING_DIR))
        if paired_once:
            ok, err = ssh_ok(args.alias)
            if ok:
                pc = util.load_state()['pcs'][args.alias]
                cleanup_pending()
                return ({'status': 'connected', 'alias': args.alias, **{k: pc[k] for k in ('user', 'link', 'computer')}},
                        f'已连上 {args.alias}（{pc.get("computer")}，用户 {pc["user"]}）。现在可以直接用：ssh {args.alias} "命令"')
        time.sleep(3)
    if paired_once:
        raise Fail(f'电脑已上报配对信息，但 ssh {args.alias} 仍连不上。', hint='运行 deskbridge doctor 查看断在哪。',
                   code='connect_failed')
    raise Fail('等待超时，电脑还没有完成配对。',
               hint='确认命令是在“管理员” PowerShell 里运行的，并看电脑上的输出；过期了就重新 pair new。', code='timeout')


def cleanup_pending():
    if not os.path.isdir(util.PENDING_DIR):
        return
    for name in os.listdir(util.PENDING_DIR):
        p = read_pending(name[:-5])
        if not p or p['status'] != 'waiting' or p['expires'] < time.time() - 3600:
            os.unlink(os.path.join(util.PENDING_DIR, name))


def cmd_pcs(args):
    pcs = util.load_state()['pcs']
    rows = []
    for alias, pc in pcs.items():
        online = util.port_listening(pc['remote_port']) if pc['link'] == 'tls' else None
        rows.append({'alias': alias, **pc, 'tunnel_up': online})
    if not rows:
        return {'pcs': []}, '还没有配对电脑。运行 deskbridge pair new <别名>。'
    lines = []
    for r in rows:
        state = {True: '隧道在线', False: '隧道离线', None: 'Tailscale'}[r['tunnel_up']]
        lines.append(f'  {r["alias"]:<14} {r["user"]:<12} {r.get("computer", ""):<18} {state}')
    return {'pcs': rows}, '\n'.join(lines)


UNINSTALL_PS = r"""
$ErrorActionPreference = 'Continue'
$id = '__ID__'; $key = '__KEY__'
$dir = "$env:ProgramData\deskbridge\$id"
foreach ($f in "$env:ProgramData\ssh\administrators_authorized_keys", "$env:USERPROFILE\.ssh\authorized_keys") {
  if (Test-Path $f) {
    $lines = [IO.File]::ReadAllLines($f) | Where-Object { $_ -notlike "*$key*" }
    [IO.File]::WriteAllText($f, (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding $false))
  }
}
Remove-NetFirewallRule -Name 'deskbridge-sshd' -ErrorAction SilentlyContinue
$task = "deskbridge tunnel ($id)"
if (Get-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue) {
  # Removing the tunnel from inside a session that may run over it: hand off to a one-shot SYSTEM task.
  $cmd = "Unregister-ScheduledTask -TaskName '$task' -Confirm:`$false; Get-CimInstance Win32_Process -Filter `"Name='ssh.exe'`" | Where-Object { `$_.CommandLine -like '*deskbridge\$id\*' } | ForEach-Object { Stop-Process -Id `$_.ProcessId -Force }; Remove-Item '$dir' -Recurse -Force; Unregister-ScheduledTask -TaskName 'deskbridge cleanup' -Confirm:`$false"
  $a = New-ScheduledTaskAction -Execute "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe" -Argument ('-NoProfile -EncodedCommand ' + [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd)))
  Register-ScheduledTask -TaskName 'deskbridge cleanup' -Action $a -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
  Start-ScheduledTask -TaskName 'deskbridge cleanup'
}
'deskbridge removed'
"""


def uninstall_script(s):
    key = util.read_file(util.KEY + '.pub').split()[1] if os.path.exists(util.KEY + '.pub') else 'none'
    return UNINSTALL_PS.replace('__ID__', s['server_id']).replace('__KEY__', key)


def encoded(ps):
    return base64.b64encode(ps.encode('utf-16-le')).decode()


def cmd_unpair(args):
    s = util.load_state()
    if args.alias not in s['pcs']:
        raise Fail(f'没有叫 {args.alias} 的电脑。')
    remote = 'skipped'
    if not args.local_only:
        ok, _ = ssh_ok(args.alias)
        if ok:
            r = util.run(['ssh', args.alias, f'powershell.exe -NoProfile -EncodedCommand {encoded(uninstall_script(s))}'],
                         check=False, timeout=60)
            remote = 'removed' if 'deskbridge removed' in r.stdout else 'failed: ' + (r.stderr or r.stdout)[-300:]
        else:
            remote = 'offline'
    with util.state(write=True) as st:
        st['pcs'].pop(args.alias, None)
    ak = os.path.join(util.SSH_DIR, 'authorized_keys')
    util.write_file(ak, util.set_line(util.read_file(ak), f'deskbridge-tunnel:{s["server_id"]}:{args.alias}', None))
    util.write_file(util.KNOWN_HOSTS, util.set_line(util.read_file(util.KNOWN_HOSTS), f'deskbridge-{args.alias} ', None))
    conf = os.path.join(util.SSH_INCLUDE_DIR, args.alias + '.conf')
    if os.path.exists(conf):
        os.unlink(conf)
    notes.refresh()
    text = f'已在服务器上移除 {args.alias}。'
    if remote == 'removed':
        text += '电脑上的隧道、计划任务和授权钥匙也已清除。'
    elif remote != 'skipped':
        text += ('\n电脑端没清理（' + remote + '）。电脑开机后在管理员 PowerShell 运行：\n'
                 f'powershell -NoProfile -EncodedCommand {encoded(uninstall_script(s))}')
    return {'removed': args.alias, 'pc_cleanup': remote}, text
