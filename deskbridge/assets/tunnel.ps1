# deskbridge reverse tunnel, run as SYSTEM by the "deskbridge tunnel (<server>)" scheduled task.
# Starts the TLS forwarder (forwarder.cs) on a local port, then keeps one ssh session to the server
# through it that exposes this PC's sshd on the server's 127.0.0.1:<remote_port>. Reconnects forever
# with backoff; each attempt is logged to tunnel.log next to this file.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$c = Get-Content "$dir\config.json" -Raw | ConvertFrom-Json
$ssh = "$env:WINDIR\System32\OpenSSH\ssh.exe"
$log = "$dir\tunnel.log"
$err = "$dir\ssh-last.err"

function Log($m) { Add-Content -Path $log -Value "$(Get-Date -Format s) $m" -Encoding UTF8 }

Add-Type -TypeDefinition ([IO.File]::ReadAllText("$dir\forwarder.cs"))
$local = [DeskbridgeForwarder]::Start($c.host, [int]$c.port, $c.pin, $c.secret)

# One command-line string: Start-Process does not quote array arguments on Windows PowerShell 5.1.
$argLine = @(
  '-N', '-T', '-F', 'none', '-p', $local, '-i', "`"$dir\tunnel_key`"", '-o', 'IdentitiesOnly=yes',
  '-o', "`"UserKnownHostsFile=$dir\known_hosts`"", '-o', 'StrictHostKeyChecking=yes',
  '-o', 'HostKeyAlias=deskbridge-cloud', '-o', 'BatchMode=yes', '-o', 'ExitOnForwardFailure=yes',
  '-o', 'ServerAliveInterval=20', '-o', 'ServerAliveCountMax=3', '-o', 'ConnectTimeout=30',
  '-R', "127.0.0.1:$($c.remote_port):127.0.0.1:$($c.sshd_port)",
  "$($c.cloud_user)@127.0.0.1"
) -join ' '

$delay = 5
while ($true) {
  if ((Test-Path $log) -and (Get-Item $log).Length -gt 1MB) { Move-Item $log "$log.old" -Force }
  Log "start -> $($c.host):$($c.port)"
  $t = Get-Date
  $p = Start-Process -FilePath $ssh -ArgumentList $argLine -NoNewWindow -Wait -PassThru -RedirectStandardError $err
  $mins = [math]::Round(((Get-Date) - $t).TotalMinutes, 1)
  $why = if (Test-Path $err) { ((Get-Content $err -Raw) -replace '\s+', ' ').Trim() } else { '' }
  $tls = [DeskbridgeForwarder]::LastError
  Log "end exit=$($p.ExitCode) after $mins min $why$(if ($tls) { " | tls: $tls" })"
  if ($mins -ge 2) { $delay = 5 } else { $delay = [math]::Min($delay * 2, 60) }
  Start-Sleep -Seconds $delay
}
