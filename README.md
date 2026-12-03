# deskbridge

**在云服务器上一条条命令配好：Claude Code 登录 + 到你自己 Windows 电脑的 SSH 连接。**

很多人把 Claude Code（或 Codex）放在一台常开的云服务器上，再让它远程操作家里或宿舍的电脑。
但这套环境每次都要重新折腾：装 CLI、登录账号、开 OpenSSH、生成钥匙、打隧道、固定主机指纹、写 `~/.ssh/config`……
步骤多、容易错，AI 代理也记不住。deskbridge 把它做成几条**可重复运行**的命令：

```sh
deskbridge setup                                   # 准备服务器（装 Claude Code、钥匙、隧道入口）
deskbridge login start 主账号 --email you@example.com   # 给出官方登录链接
deskbridge login finish 主账号 <浏览器页面上的授权码>
deskbridge pair new my-pc                          # 给出一行 PowerShell，在电脑上用管理员身份运行
deskbridge pair wait my-pc                         # 等电脑连上
ssh my-pc "whoami"                                 # 之后就能直接用了
```

- **零依赖**：服务器端只用 Python 3.8+ 标准库；电脑端只用 Windows 自带的 OpenSSH 和 PowerShell，不下载任何 exe。
- **给 AI 代理用**：每条命令都支持 `--json`，不需要交互；仓库自带 [AGENTS.md](AGENTS.md)，Codex / Claude Code 读完就会用。
- **两种连接方式**：TLS 隧道（默认，不需要额外账号，适合国内网络）或 Tailscale。
- **不碰密码**：Claude 登录走官方 `claude auth login`，你在自己的浏览器里登录，deskbridge 只负责把授权码交回去。

## 它做了什么

```
云服务器                                              你的 Windows 电脑
──────────                                            ─────────────────
deskbridge setup
  ├ 安装 Claude Code（官方脚本）、tmux
  ├ 生成连接电脑用的钥匙 ~/.ssh/deskbridge_ed25519
  └ TLS 模式：启动 deskbridge-bridge 服务（443 端口）
deskbridge pair new my-pc ──── 一行 PowerShell ────▶  （管理员）粘贴运行
                                                      ├ 启用 Windows 自带的 OpenSSH 服务器
                                                      ├ 授权服务器的钥匙
                                                      ├ TLS 模式：安装开机自启的隧道（计划任务，SYSTEM）
                         ◀──── 上报主机指纹 ───────── └ 上报本机 SSH 主机指纹
  ├ 固定主机指纹（StrictHostKeyChecking yes）
  ├ 写 ~/.ssh/deskbridge.d/my-pc.conf
  └ 在 CLAUDE.md / AGENTS.md 里写上“用 ssh my-pc 操作这台电脑”
deskbridge pair wait my-pc → ssh my-pc 连通
```

为什么第一步必须在电脑上做：配对之前服务器根本找不到你的电脑（它在家庭网络的 NAT 后面），
只能由电脑主动连一次。之后服务器就能单方面操作了。

## 两种连接方式

| | TLS 隧道（`--link tls`，默认） | Tailscale（`--link tailscale`） |
|---|---|---|
| 原理 | 电脑主动把反向 SSH 包在 TLS 里连到服务器的 443 端口 | 两边加入同一个 Tailscale 网络，服务器直连电脑的 sshd |
| 需要 | 服务器有公网 IP，安全组放行该端口 | 两边都装 Tailscale 并登录同一账号 |
| 国内网络 | 看起来就是普通 HTTPS 流量；部分移动网络会卡住出境的 22 端口 SSH，TLS 不受影响 | 取决于 Tailscale 的连通情况 |
| 电脑上留下 | `C:\ProgramData\deskbridge\<服务器名>\` + 计划任务 `deskbridge tunnel (<服务器名>)` | 一条只允许 Tailscale 网段的防火墙规则 |

TLS 模式用自签名证书，电脑端固定证书的 SHA-256，所以**不需要域名**。服务器的 443 端口已经被 nginx 等占用时，
用 `deskbridge setup --tls-port 8443`，并在云服务器的安全组/防火墙放行这个 TCP 端口。

## 安装

```sh
curl -fsSL https://raw.githubusercontent.com/boommelon/deskbridge/main/install.sh | sh
```

或者 `git clone` 后把 `bin/deskbridge` 链接到 PATH 里。需要：Linux 服务器（目前在 Ubuntu 26.04 上测试过）、Python 3.8+、
免密 sudo（`setup` 要装软件、写 systemd 服务和 sshd 设置）。

## 命令

| 命令 | 作用 |
|---|---|
| `setup [--link tls\|tailscale\|both] [--tls-port N] [--public-host IP]` | 准备服务器。可重复运行，已完成的步骤会跳过 |
| `login start <账号名> [--email E] [--dir D] [--force]` | 开始登录，输出官方登录链接。第二个号起默认用 `~/.claude-2`… 并和默认账号共用对话记录、skills、CLAUDE.md |
| `login finish <账号名> <授权码>` | 提交授权码，并核对登录的邮箱是不是 `--email` 指定的那个 |
| `accounts` | 列出账号和登录状态（附带 MambaBot 用的 `AW_CLAUDE_ACCOUNTS`） |
| `pair new <别名> [--link ...]` | 生成电脑端的一次性配对命令（默认 15 分钟有效，只能用一次） |
| `pair wait <别名>` | 等电脑配对完成并验证 `ssh <别名>` 连通 |
| `pcs` | 列出已配对的电脑和隧道状态 |
| `doctor [别名]` | 逐项检查，告诉你断在哪一环、该看哪个日志 |
| `unpair <别名>` | 取消配对：清理服务器和电脑两边（电脑离线时给出电脑端清理命令） |

所有命令加 `--json` 都只在 stdout 输出一个 JSON 对象：成功是 `{"ok": true, ...}`，失败是 `{"ok": false, "error", "hint", "code"}`。

## 安全设计

- **服务器 → 电脑**：专用钥匙 `~/.ssh/deskbridge_ed25519`，主机指纹在配对时由电脑上报并固定，之后指纹变化会直接拒绝连接。
- **电脑 → 服务器（TLS 模式）**：电脑有自己的隧道钥匙，在服务器的 `authorized_keys` 里被限制为
  `restrict,port-forwarding,permitlisten="127.0.0.1:<端口>",command="/bin/false"`，只能开那一个本机端口，不能登录 shell。
- **TLS 入口**：证书固定 + 隧道密钥；没有密钥的连接直接断开，配对接口只认一次性、会过期的令牌。
- **Claude 账号**：只调用官方 `claude auth login`；deskbridge 不接触密码，不读取、不复制 Claude 保存的凭据。
- **你自己的配置**：只在 `~/.ssh/config` 顶部加一行 `Include`（原文件备份为 `config.bak-deskbridge`），
  CLAUDE.md / AGENTS.md 里只维护带标记的一段；sshd 只在需要时加 `/etc/ssh/sshd_config.d/05-deskbridge.conf`，
  写入前用 `sshd -t` 检查，不通过就撤回。电脑上已有的 `administrators_authorized_keys` 只追加一行，不改权限。

## 排错

先运行 `deskbridge doctor`。常见情况：

- **隧道离线**：电脑关机/休眠/断网，或计划任务没在运行。电脑端日志 `C:\ProgramData\deskbridge\<服务器名>\tunnel.log`
  记录了每次连接的开始、结束和原因；服务器端 `sudo journalctl -u deskbridge-bridge`。
- **配对命令下载失败**：多半是安全组没放行 TLS 端口。电脑上开着代理软件时，连接可能被代理接走后失败。
- **主机指纹不匹配**：电脑重装过 OpenSSH，重新 `pair new` 即可。

## 限制

- 电脑端目前只支持 Windows 10/11（需要管理员权限运行一次配对命令）。macOS / Linux 电脑可以直接用 Tailscale + 自己配置的 sshd。
- Windows 用户名含中文等非 ASCII 字符的情况还没测试过。
- 早期版本。已在一台 Windows 11 电脑上实测：TLS 模式配对、`ssh` 连通、`doctor`、`unpair` 双向清理。还没实测：公网直连 TLS 入口（测试时经已有隧道转发）、全新服务器上的 `setup`（安装 systemd 服务、Claude Code、Tailscale）、电脑端的 Tailscale 模式、`login finish` 成功的完整流程。遇到问题欢迎提 issue。

## 账号与条款

deskbridge 只是帮你调用官方工具。请只登录你本人的账号，遵守 Anthropic 的
[使用条款](https://www.anthropic.com/legal/consumer-terms)：不要共享账号、不要用订阅替别人提供服务，
账号被封后不要换号绕过。

---

## English

deskbridge sets up, on a Linux server, the two things you need to let Claude Code (or Codex) running there work on
your own Windows PC: a Claude Code login and an SSH connection to the PC. `setup` installs Claude Code and keys;
`login start/finish` drives the official `claude auth login` (you sign in in your own browser and hand back the code);
`pair new` prints a one-line PowerShell command to run once on the PC (as administrator), which enables the built-in
OpenSSH server, authorizes the server's key, installs a TLS-wrapped reverse tunnel (or uses Tailscale) and reports the
PC's host key so the server can pin it. Every command takes `--json` for agents; see [AGENTS.md](AGENTS.md).
Standard library only on the server, built-in OpenSSH + PowerShell on the PC. MIT licensed.
