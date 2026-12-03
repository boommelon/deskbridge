"""Keeps a short "your computers" section in the instructions AI agents load on this server
(Claude Code's CLAUDE.md for every account, Codex's AGENTS.md), so they know `ssh <alias>` works
without being told again."""
import os

from . import util

BEGIN = '<!-- deskbridge:begin（自动生成，改动会被覆盖） -->'
END = '<!-- deskbridge:end -->'


def render(s):
    lines = ['## 远程电脑与账号（deskbridge）', '']
    pcs = s.get('pcs', {})
    if pcs:
        for alias, pc in pcs.items():
            how = '经 TLS 反向隧道' if pc['link'] == 'tls' else '经 Tailscale'
            lines.append(f'- `{alias}`：{pc.get("os") or "Windows"}（{pc.get("computer") or "?"}），用户 {pc["user"]}，'
                         f'{how}。用 `ssh {alias} "命令"` 操作，`sftp {alias}` 传文件。')
        lines += [
            '- Windows 远程默认 shell 是 cmd；PowerShell 用 `powershell.exe -NoProfile -Command "..."`，'
            '复杂脚本用 `-EncodedCommand`（UTF-16LE 再 base64）避免引号转义问题。',
            '- 连不上时先运行 `deskbridge doctor`，它会说明断在哪一环（电脑关机/休眠、隧道没运行等），不要反复重连。',
        ]
    else:
        lines.append('- 还没有配对电脑。配对：`deskbridge pair new <别名>`，把输出的命令交给电脑主人在管理员 PowerShell 里运行。')
    accounts = s.get('accounts', {})
    if accounts:
        names = '、'.join(f'{n}（{a.get("email") or "?"}）' for n, a in accounts.items())
        lines.append(f'- 已登录的 Claude 账号：{names}。查看状态 `deskbridge accounts`。')
    lines.append('- 登录或更换 Claude 账号：`deskbridge login start <账号名> --email <邮箱>` 给出官方登录链接，'
                 '主人在自己的浏览器里登录后交回授权码，再运行 `deskbridge login finish <账号名> <授权码>`。'
                 '不要索要或使用账号密码。')
    return '\n'.join(lines)


def targets(s):
    dirs = {os.path.join(util.HOME, '.claude')}
    dirs |= {util.expand(a['dir']) for a in s.get('accounts', {}).values()}
    files = {os.path.realpath(os.path.join(d, 'CLAUDE.md')) for d in dirs if os.path.isdir(d)}
    codex = os.environ.get('CODEX_HOME') or os.path.join(util.HOME, '.codex')
    if os.path.isdir(codex):
        files.add(os.path.realpath(os.path.join(codex, 'AGENTS.md')))
    return sorted(files)


def refresh(remove=False):
    s = util.load_state()
    if s.get('notes') is False and not remove:
        return []
    body = None if remove else render(s)
    changed = []
    for path in targets(s):
        old = util.read_file(path)
        new = util.set_block(old, BEGIN, END, body)
        if new != old:
            util.write_file(path, new, mode=0o644)
            changed.append(util.tilde(path))
    return changed
