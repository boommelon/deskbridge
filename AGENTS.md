# deskbridge：给 AI 代理的使用说明

你在一台装了 deskbridge 的 Linux 服务器上。需要“登录 / 换 Claude 账号”或“连上主人的 Windows 电脑”时，
**直接调用下面的命令，不要手动重做这些步骤**。所有命令都加 `--json`，stdout 只有一个 JSON 对象；
`ok: false` 时按 `hint` 处理，不要原样重试。

## 准备服务器（可重复运行）

```sh
deskbridge setup --json                      # 默认 TLS 隧道；Tailscale 用 --link tailscale
```

- `status: need_tailscale_login`：把 `tailscale.login_url` 发给主人，主人登录后再运行一次同一条命令。
- `code: port_busy`：443 被占用，改用 `--tls-port 8443`，并请主人在云服务器安全组放行该端口。

## 登录或更换 Claude 账号

```sh
deskbridge login start <账号名> --email <邮箱> --json      # 换号加 --force
# → 把返回的 url 发给主人，请主人在自己的浏览器里登录，然后把页面上显示的授权码发回来
deskbridge login finish <账号名> <授权码> --json
deskbridge accounts --json
```

- 绝不索要、接收或使用主人的密码；登录只在主人自己的浏览器里完成。
- 授权码只能用一次、很快过期；`code: login_failed` 时重新 `login start` 拿新链接。
- `code: wrong_account`：浏览器里登录的不是预期邮箱，请主人换账号后 `login start --force`。

## 配对电脑

```sh
deskbridge pair new <别名> --json
# → 把 pc_command 原样发给主人：在电脑上右键开始菜单 →「终端（管理员）」，粘贴整行回车
deskbridge pair wait <别名> --json          # 最多等 15 分钟
```

连通后用 `ssh <别名> "命令"` 操作电脑。Windows 默认 shell 是 cmd；PowerShell 用
`powershell.exe -NoProfile -Command "..."`，复杂脚本用 `-EncodedCommand`（UTF-16LE 后 base64）。

## 连不上时

```sh
deskbridge doctor --json
```

按每项的 `hint` 判断：隧道无监听通常是电脑关机、休眠或断网，告诉主人即可，不要反复重连。

## 不要做

- 不要编辑 `~/.ssh/deskbridge.d/`、`~/.config/deskbridge/` 里的文件，也不要编辑 CLAUDE.md / AGENTS.md 中 deskbridge 标记之间的内容，它们会被重写。
- 未经主人同意不要 `unpair`。
