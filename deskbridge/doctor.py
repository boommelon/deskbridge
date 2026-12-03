"""`deskbridge doctor`: check every link of the chain and say which one is broken."""
import os

from . import util
from .login import auth_status
from .pair import ssh_ok
from .setup import claude_bin, tailscale_ip


def check(rows, name, ok, detail, hint=None):
    rows.append({'check': name, 'ok': ok, 'detail': detail, **({'hint': hint} if hint and not ok else {})})


def cmd_doctor(args):
    s = util.load_state()
    rows = []
    exe = claude_bin()
    ver = util.run([exe, '--version'], check=False).stdout.strip() if exe else ''
    check(rows, 'Claude Code', bool(exe), ver or '未安装', 'deskbridge setup')
    check(rows, '连接电脑用的钥匙', os.path.exists(util.KEY), util.tilde(util.KEY), 'deskbridge setup')
    for name, a in s['accounts'].items():
        if args.alias:
            break
        st = auth_status(util.expand(a['dir']))
        check(rows, f'账号 {name}', bool(st.get('loggedIn')), st.get('email') or st.get('error') or '未登录',
              f'deskbridge login start {name}')
    if s.get('tls'):
        t = s['tls']
        active = util.run(['systemctl', 'is-active', 'deskbridge-bridge'], check=False).stdout.strip()
        check(rows, 'TLS 隧道入口服务', active == 'active', f'deskbridge-bridge {active}，端口 {t["port"]}',
              'sudo systemctl restart deskbridge-bridge；sudo journalctl -u deskbridge-bridge -n 50')
    if s.get('tailscale'):
        ip = tailscale_ip()
        check(rows, '本机 Tailscale', bool(ip), ip or '未连接', 'sudo tailscale up')
    for alias, pc in s['pcs'].items():
        if args.alias and alias != args.alias:
            continue
        if pc['link'] == 'tls':
            up = util.port_listening(pc['remote_port'])
            check(rows, f'{alias} 隧道', up, f'127.0.0.1:{pc["remote_port"]} {"有" if up else "无"}监听',
                  '电脑关机/休眠/断网，或电脑上的“deskbridge tunnel”计划任务没在运行；'
                  f'电脑日志：C:\\ProgramData\\deskbridge\\{s["server_id"]}\\tunnel.log；'
                  '服务器日志：sudo journalctl -u deskbridge-bridge -n 50')
            if not up:
                continue
        ok, err = ssh_ok(alias, timeout=20)
        check(rows, f'{alias} SSH', ok, 'ssh 正常' if ok else (err.splitlines() or ['失败'])[-1][:200],
              '主机指纹变了说明电脑重装过 sshd，重新 pair new；Permission denied 说明电脑上的授权钥匙被删了')
    all_ok = all(r['ok'] for r in rows)
    lines = [f'  {"✓" if r["ok"] else "✗"} {r["check"]}：{r["detail"]}' + (f'\n      → {r["hint"]}' if 'hint' in r else '')
             for r in rows]
    return {'ok': all_ok, 'checks': rows}, '\n'.join(lines) + ('\n全部正常。' if all_ok else '')
