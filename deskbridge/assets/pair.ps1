# deskbridge pairing script. Served once by your server for `deskbridge pair new`; run it in an
# elevated Windows PowerShell. It
#   1. installs/starts Windows' built-in OpenSSH Server,
#   2. authorizes your server's SSH key for the current Windows user,
#   3. TLS mode: installs the reverse tunnel (scheduled task as SYSTEM, files in
#      C:\ProgramData\deskbridge\<server>), Tailscale mode: allows sshd from the tailnet,
#   4. reports this PC's SSH host key back so the server can pin it.
& {
$ErrorActionPreference = 'Stop'
$cfg = @'
__DESKBRIDGE_CONFIG__
'@ | ConvertFrom-Json

function Say($m) { Write-Host "[deskbridge] $m" }

function Add-KeyLine($path, $line, $restrictAcl) {
  $created = -not (Test-Path $path)
  if ($created) {
    New-Item -ItemType Directory -Force (Split-Path $path) | Out-Null
    [IO.File]::WriteAllBytes($path, [byte[]]@())
  }
  $bytes = [IO.File]::ReadAllBytes($path)
  if ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
    throw "$path 是 UTF-16 编码（sshd 读不了），请先把它另存为 UTF-8 再运行"
  }
  $text = [Text.Encoding]::UTF8.GetString($bytes)
  $key = ($line -split ' ')[1]
  if (-not $text.Contains($key)) {
    $add = "$line`n"
    if ($bytes.Length -gt 0 -and $bytes[-1] -ne 10) { $add = "`n$add" }
    $b = [Text.Encoding]::ASCII.GetBytes($add)
    $f = [IO.File]::Open($path, 'Append')
    $f.Write($b, 0, $b.Length)
    $f.Close()
  }
  # Only a file we just created gets its permissions set; an existing one keeps its working ACL.
  if ($created -and $restrictAcl) { icacls $path /inheritance:r /grant '*S-1-5-32-544:F' /grant '*S-1-5-18:F' | Out-Null }
}

try {
  $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
  if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw '需要管理员权限：右键开始菜单 → 「终端（管理员）」，再粘贴这条命令'
  }
  $user = $env:USERNAME
  Say "开始配对：这台电脑将以别名 $($cfg.alias) 连到服务器 $($cfg.server_id)（连接方式 $($cfg.link)）"

  # 1. OpenSSH Server
  $svc = Get-Service sshd -ErrorAction SilentlyContinue
  if (-not $svc) {
    Say '正在安装 Windows 自带的 OpenSSH 服务器（可能要几分钟）…'
    $cap = Get-WindowsCapability -Online | Where-Object Name -like 'OpenSSH.Server*' | Select-Object -First 1
    Add-WindowsCapability -Online -Name $cap.Name | Out-Null
    $svc = Get-Service sshd
  }
  Set-Service sshd -StartupType Automatic
  if ((Get-Service sshd).Status -ne 'Running') { Start-Service sshd }
  $sshDir = "$env:ProgramData\ssh"
  for ($i = 0; $i -lt 20 -and -not (Test-Path "$sshDir\ssh_host_ed25519_key.pub"); $i++) { Start-Sleep -Milliseconds 500 }
  $conf = @(Get-Content "$sshDir\sshd_config" -ErrorAction SilentlyContinue)
  $port = 22
  foreach ($l in $conf) { if ($l -match '^\s*Port\s+(\d+)') { $port = [int]$Matches[1]; break } }
  $hostkey = ((Get-Content "$sshDir\ssh_host_ed25519_key.pub" -Raw).Trim() -split '\s+')[0..1] -join ' '
  Say "OpenSSH 服务器在运行（端口 $port）"

  # 2. Authorize the server's key. Admin accounts use administrators_authorized_keys (sshd default).
  if ($conf -match '^\s*Match\s+Group\s+administrators') {
    Add-KeyLine "$sshDir\administrators_authorized_keys" $cfg.cloud_pubkey $true
  } else {
    Add-KeyLine "$env:USERPROFILE\.ssh\authorized_keys" $cfg.cloud_pubkey $false
  }
  Say "已授权服务器的钥匙登录用户 $user"

  $report = @{ token = $cfg.token; user = $user; computer = $env:COMPUTERNAME; sshd_port = $port; hostkey = $hostkey
               os = (Get-CimInstance Win32_OperatingSystem).Caption }

  if ($cfg.link -eq 'tailscale') {
    $ts = "$env:ProgramFiles\Tailscale\tailscale.exe"
    if (-not (Test-Path $ts)) { throw '没有安装 Tailscale：到 https://tailscale.com/download 安装，登录和服务器相同的账号后再运行' }
    $ip = (& $ts ip -4 2>$null | Select-Object -First 1)
    if (-not $ip) { throw 'Tailscale 没有登录：在任务栏 Tailscale 图标里登录和服务器相同的账号后再运行' }
    if (-not (Get-NetFirewallRule -Name 'deskbridge-sshd' -ErrorAction SilentlyContinue)) {
      New-NetFirewallRule -Name 'deskbridge-sshd' -DisplayName 'deskbridge: OpenSSH from Tailscale' -Direction Inbound `
        -Protocol TCP -LocalPort $port -RemoteAddress '100.64.0.0/10' -Action Allow | Out-Null
    }
    $report.tailscale_ip = "$ip".Trim()
    Say "Tailscale 地址 $($report.tailscale_ip)，已放行来自 Tailscale 的 SSH"
  } else {
    # 3. TLS reverse tunnel, owned by SYSTEM and Administrators only.
    $t = $cfg.tunnel
    $dir = "$env:ProgramData\deskbridge\$($cfg.server_id)"
    New-Item -ItemType Directory -Force $dir | Out-Null
    icacls $dir /inheritance:r /grant '*S-1-5-32-544:(OI)(CI)F' /grant '*S-1-5-18:(OI)(CI)F' | Out-Null
    foreach ($name in $cfg.files.PSObject.Properties.Name) {
      [IO.File]::WriteAllBytes("$dir\$name", [Convert]::FromBase64String($cfg.files.$name))
    }
    $json = @{ host = $t.host; port = $t.port; pin = $t.pin; secret = $t.secret; cloud_user = $t.cloud_user
               remote_port = $t.remote_port; sshd_port = $port } | ConvertTo-Json
    [IO.File]::WriteAllText("$dir\config.json", $json, (New-Object Text.UTF8Encoding $false))
    [IO.File]::WriteAllText("$dir\known_hosts", "deskbridge-cloud $($t.cloud_hostkey)`n", (New-Object Text.UTF8Encoding $false))
    if (-not (Test-Path "$dir\tunnel_key")) {
      $kg = Start-Process "$env:WINDIR\System32\OpenSSH\ssh-keygen.exe" -NoNewWindow -Wait -PassThru `
        -ArgumentList "-q -t ed25519 -N `"`" -C deskbridge-tunnel -f `"$dir\tunnel_key`""
      if ($kg.ExitCode -ne 0) { throw '生成隧道钥匙失败' }
    }
    # ssh (running as SYSTEM) ignores a private key owned by someone else: hand it to SYSTEM and keep
    # only the permissions inherited from the folder (SYSTEM + Administrators).
    icacls "$dir\tunnel_key" /reset | Out-Null
    icacls "$dir\tunnel_key" /setowner '*S-1-5-18' | Out-Null
    $report.tunnel_pubkey = ((Get-Content "$dir\tunnel_key.pub" -Raw).Trim() -split '\s+')[0..1] -join ' '
    $task = "deskbridge tunnel ($($cfg.server_id))"
    $ps = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
    $action = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$dir\tunnel.ps1`""
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
      -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $task -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) `
      -Settings $settings -Principal $principal -Force | Out-Null
    Say "隧道已安装为开机自启的计划任务「$task」"
  }

  # 4. Report back; the server pins the host key and writes `ssh <alias>`.
  $w = New-Object Net.WebClient
  $w.Encoding = [Text.Encoding]::UTF8
  $w.Headers['Content-Type'] = 'application/json'
  $resp = $w.UploadString($cfg.report_url, 'POST', ($report | ConvertTo-Json -Compress)) | ConvertFrom-Json
  if (-not $resp.ok) { throw "服务器拒绝了配对：$($resp.error)" }

  if ($cfg.link -eq 'tls') {
    Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" | Where-Object { $_.CommandLine -like "*deskbridge\$($cfg.server_id)\*" } |
      ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-ScheduledTask -TaskName $task
    Say '隧道已启动'
  }
  Write-Host "[deskbridge] 配对完成。服务器上现在可以用 ssh $($cfg.alias) 连到这台电脑。" -ForegroundColor Green
} catch {
  Write-Host "[deskbridge] 配对失败：$($_.Exception.Message)" -ForegroundColor Red
} finally {
  [Net.ServicePointManager]::ServerCertificateValidationCallback = $null
}
}
