"""Command line. Every command takes --json for agents: one JSON object on stdout,
{"ok": true, ...} or {"ok": false, "error", "hint", "code"}; progress goes to stderr."""
import argparse
import json
import sys

from . import __version__, util
from .util import Fail


def build():
    p = argparse.ArgumentParser(prog='deskbridge', description='在云服务器上一键配好 Claude Code 登录和到你电脑的 SSH 连接。')
    p.add_argument('--version', action='version', version=__version__)
    sub = p.add_subparsers(dest='cmd', metavar='<命令>')

    def cmd(name, help, func):
        sp = sub.add_parser(name, help=help, description=help)
        sp.add_argument('--json', action='store_true', help='输出 JSON（给 AI 代理用）')
        sp.set_defaults(func=func)
        return sp

    from . import doctor, login, pair, setup
    sp = cmd('setup', '准备服务器：安装 Claude Code、生成钥匙、启用连接方式（可重复运行）', setup.cmd_setup)
    sp.add_argument('--link', choices=['tls', 'tailscale', 'both'], default='tls',
                    help='连接电脑的方式：tls=经 443 端口的加密隧道（默认，国内网络可用），tailscale，或 both')
    sp.add_argument('--public-host', help='电脑访问这台服务器用的公网 IP 或域名（默认自动查询）')
    sp.add_argument('--tls-port', type=int, help='TLS 隧道入口端口（默认 443）')
    sp.add_argument('--server-id', help='服务器名称，用在电脑端的目录和计划任务名（默认主机名）')
    sp.add_argument('--no-notes', action='store_true', help='不在 CLAUDE.md / AGENTS.md 里写远程电脑说明')

    sp = cmd('login', '登录 Claude 账号（两步：start 拿链接，finish 交授权码）', None)
    lsub = sp.add_subparsers(dest='action', metavar='<start|finish>')
    ls = lsub.add_parser('start', help='开始登录，输出官方登录链接')
    ls.add_argument('name', help='账号名，自己起，例如 主账号、work')
    ls.add_argument('--email', help='要登录的邮箱：预填到登录页，登录后核对是不是这个号')
    ls.add_argument('--dir', help='Claude 配置目录（默认 ~/.claude，第二个号起 ~/.claude-2…）')
    ls.add_argument('--console', action='store_true', help='用 Anthropic Console（API 计费）而不是订阅')
    ls.add_argument('--force', action='store_true', help='已登录也重新登录（换号）')
    ls.add_argument('--no-share', action='store_true', help='不和默认账号共用对话记录、skills 和 CLAUDE.md')
    ls.add_argument('--json', action='store_true')
    ls.set_defaults(func=login.cmd_login_start)
    lf = lsub.add_parser('finish', help='提交浏览器页面上显示的授权码')
    lf.add_argument('name')
    lf.add_argument('code')
    lf.add_argument('--json', action='store_true')
    lf.set_defaults(func=login.cmd_login_finish)

    cmd('accounts', '列出账号和登录状态', login.cmd_accounts)
    sp = cmd('forget', '从 deskbridge 中移除一个账号记录（不退出登录）', login.cmd_accounts_remove)
    sp.add_argument('name')

    sp = cmd('pair', '配对电脑（new 生成电脑端命令，wait 等待连通）', None)
    psub = sp.add_subparsers(dest='action', metavar='<new|wait>')
    pn = psub.add_parser('new', help='生成电脑上要运行的一次性配对命令')
    pn.add_argument('alias', help='电脑的别名，以后 ssh <别名> 就能连，例如 my-pc')
    pn.add_argument('--link', choices=['tls', 'tailscale'], help='连接方式（默认用 setup 启用的）')
    pn.add_argument('--ttl', type=int, default=15, help='配对命令有效分钟数（默认 15）')
    pn.add_argument('--pair-port', type=int, help='Tailscale 模式下临时配对服务的端口（默认 47123）')
    pn.add_argument('--json', action='store_true')
    pn.set_defaults(func=pair.cmd_pair_new)
    pw = psub.add_parser('wait', help='等待电脑完成配对并验证 SSH 连通')
    pw.add_argument('alias')
    pw.add_argument('--timeout', type=int, default=900, help='最多等多少秒（默认 900）')
    pw.add_argument('--json', action='store_true')
    pw.set_defaults(func=pair.cmd_pair_wait)

    cmd('pcs', '列出已配对的电脑', pair.cmd_pcs)
    sp = cmd('unpair', '取消配对：删除服务器和电脑上的隧道、钥匙和配置', pair.cmd_unpair)
    sp.add_argument('alias')
    sp.add_argument('--local-only', action='store_true', help='只清理服务器这边')
    sp = cmd('doctor', '逐项检查，找出断在哪一环', doctor.cmd_doctor)
    sp.add_argument('alias', nargs='?', help='只检查这台电脑')
    cmd('notes', '刷新写给 AI 代理的远程电脑说明（CLAUDE.md / AGENTS.md）', cmd_notes)

    sp = sub.add_parser('bridge')
    sp.add_argument('--port', type=int)
    sp = sub.add_parser('_pairserver')
    sp.add_argument('token')
    return p


def cmd_notes(args):
    from . import notes
    changed = notes.refresh()
    return {'changed': changed}, ('已更新：' + '、'.join(changed)) if changed else '说明已是最新。'


def main(argv=None):
    p = build()
    args = p.parse_args(argv)
    if args.cmd == 'bridge':
        from . import bridge
        return bridge.run(args.port)
    if args.cmd == '_pairserver':
        from . import pairserver
        return pairserver.serve_tailscale(args.token)
    if not getattr(args, 'func', None):
        if args.cmd in ('login', 'pair'):
            p.parse_args([args.cmd, '--help'])
        p.print_help()
        return 2
    as_json = getattr(args, 'json', False)
    try:
        if args.cmd == 'setup':
            with util.state(write=True) as s:
                if args.no_notes:
                    s['notes'] = False
        data, text = args.func(args)
    except Fail as e:
        if as_json:
            print(json.dumps({'ok': False, 'error': e.msg, 'hint': e.hint, 'code': e.code}, ensure_ascii=False))
        else:
            print(f'deskbridge：{e.msg}', file=sys.stderr)
            if e.hint:
                print(f'→ {e.hint}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    if as_json:
        print(json.dumps({'ok': True, **data}, ensure_ascii=False, indent=2))
    else:
        print(text)
    return 0 if data.get('ok', True) else 1
