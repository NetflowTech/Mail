# Publishes a backend port through the server's existing Cloudflare Tunnel (the one the
# other cred-desk.com apps use), the same way their deploy scripts do: the PC port (8443),
# or the admin panel (8444, through publish-panel.ps1):
#   1. add the hostname to config.yml above the catch-all line, pointing at
#      https://127.0.0.1:8443 with noTLSVerify (the backend uses its own certificate;
#      PCs see Cloudflare's instead). A dated backup of config.yml is kept next to it.
#   2. check the file with "cloudflared tunnel ingress validate" (restores the backup if it fails),
#   3. create the DNS record:  cloudflared tunnel route dns <tunnel> amail.cred-desk.com
#   4. restart the cloudflared service.
# The admin panel (8444) is refused unless the backend is 1.3.0 or newer and run_server.cmd
# sets AMAIL_ACCESS_TEAM and AMAIL_ACCESS_AUD: older backends saw every tunnel visitor as
# this machine and let them past the office-network check. Use publish-panel.ps1 for it.
# Safe to run again: it does nothing if the hostname is already in config.yml.
# Run as Administrator (install_windows.ps1 calls it with -TunnelHostname).
param(
    [string]$Hostname = "amail.cred-desk.com",
    [int]$Port = 8443
)
$ErrorActionPreference = "Continue"     # cloudflared writes to stderr; check $LASTEXITCODE instead
function Ok($m)   { Write-Host "  [ok] $m" -ForegroundColor Green }
function Warn($m) { Write-Warning $m }
$Panel = ($Port -eq 8444)
if ($Panel) {
    # Never put the panel on the tunnel without the backend's own Access check.
    $backend = (Resolve-Path "$PSScriptRoot\..\..").Path
    $init = Get-Content "$backend\amail_admin\__init__.py" -Raw
    $ver = if ($init -match '__version__\s*=\s*"([0-9.]+)"') { [version]$Matches[1] } else { [version]"0.0" }
    if ($ver -lt [version]"1.3.0") {
        Warn "This backend is $ver. The admin panel may only go on the tunnel from 1.3.0 on."; exit 1
    }
    $runner = Get-Content "$backend\run_server.cmd" -Raw -ErrorAction SilentlyContinue
    if ($runner -notmatch '(?m)^set AMAIL_ACCESS_TEAM=\S' -or $runner -notmatch '(?m)^set AMAIL_ACCESS_AUD=\S') {
        Warn "run_server.cmd doesn't set AMAIL_ACCESS_TEAM and AMAIL_ACCESS_AUD. Run publish-panel.ps1 instead."; exit 1
    }
}
function Manual {
    Write-Host ""
    Write-Host "  To finish by hand, add this to the tunnel's config.yml, above the '- service: http_status:404' line:"
    Write-Host "    - hostname: $Hostname"
    Write-Host "      service: https://127.0.0.1:$Port"
    Write-Host "      originRequest:"
    Write-Host "        noTLSVerify: true"
    Write-Host "  then:  cloudflared.exe tunnel route dns <tunnel name> $Hostname"
    Write-Host "  then:  Restart-Service cloudflared"
}

# 1. The cloudflared service, its exe and (if given) its --config file
$svc = Get-CimInstance Win32_Service | Where-Object { $_.PathName -match "cloudflared" } | Select-Object -First 1
if (-not $svc) { Warn "No cloudflared service found on this server."; Manual; exit 1 }
$cmdline = $svc.PathName
$cfExe = if ($cmdline -match '^\s*"([^"]+)"') { $Matches[1] } else { ($cmdline -split '\s+')[0] }
if ($cmdline -match '--token') {
    Warn "This tunnel is managed from the Cloudflare dashboard (token), so config.yml isn't used."
    Write-Host "  Add it there: Zero Trust -> Networks -> Tunnels -> (tunnel) -> Public hostname ->"
    Write-Host "  Add: subdomain/domain = $Hostname, type HTTPS, URL 127.0.0.1:$Port,"
    Write-Host "  Additional settings -> TLS -> No TLS Verify: on."
    exit 1
}
$candidates = @()
if ($cmdline -match '--config[ =]+"([^"]+)"') { $candidates += $Matches[1] }
elseif ($cmdline -match '--config[ =]+(\S+)') { $candidates += $Matches[1] }
$candidates += @(
    "$env:ProgramData\cloudflared\config.yml\config.yml",
    "$env:ProgramData\cloudflared\config.yml",
    "$env:SystemRoot\System32\config\systemprofile\.cloudflared\config.yml",
    "C:\cloudflared\config.yml",
    (Join-Path (Split-Path $cfExe -Parent) "config.yml"),
    "$env:USERPROFILE\.cloudflared\config.yml"
)
$cfg = $candidates | Where-Object { $_ -and (Test-Path $_ -PathType Leaf) } | Select-Object -First 1
if (-not $cfg) { Warn "Couldn't find the tunnel's config.yml (looked in: $($candidates -join '; '))"; Manual; exit 1 }
Ok "cloudflared service '$($svc.Name)', config $cfg"

# 2. Add the ingress rule above the catch-all
$text = [System.IO.File]::ReadAllText($cfg)
$tunnel = if ($text -match '(?m)^tunnel:\s*(\S+)') { $Matches[1] } else { $null }
if ($text -match "(?m)^\s*-\s*hostname:\s*$([regex]::Escape($Hostname))\s*$") {
    Ok "$Hostname is already in config.yml"
} else {
    $catchAll = [regex]::Match($text, '(?m)^([ \t]*)-[ \t]*service:[ \t]*http_status:404')
    if (-not $catchAll.Success) { Warn "config.yml has no '- service: http_status:404' catch-all line."; Manual; exit 1 }
    $ind = $catchAll.Groups[1].Value
    $nl = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
    $entry = "$ind- hostname: $Hostname$nl$ind  service: https://127.0.0.1:$Port$nl$ind  originRequest:$nl$ind    noTLSVerify: true$nl"
    $backup = "$cfg.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
    Copy-Item $cfg $backup
    [System.IO.File]::WriteAllText($cfg, $text.Insert($catchAll.Index, $entry))
    $check = & $cfExe tunnel --config $cfg ingress validate 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        Copy-Item $backup $cfg -Force
        Warn "cloudflared rejected the edited config.yml, so it was put back as it was:`n$check"
        Manual; exit 1
    }
    Ok "added $Hostname -> https://127.0.0.1:$Port (backup: $backup)"
}

# 3. DNS record for the hostname
if ($tunnel) {
    $out = & $cfExe tunnel route dns $tunnel $Hostname 2>&1 | Out-String
    if ($LASTEXITCODE -eq 0 -or $out -match "already") { Ok "DNS: $Hostname -> tunnel $tunnel" }
    else {
        Warn "Couldn't create the DNS record automatically:`n$out"
        Write-Host "  Run it yourself (as the account that set up the tunnel):  `"$cfExe`" tunnel route dns $tunnel $Hostname"
        Write-Host "  or in Cloudflare DNS add a proxied CNAME  $($Hostname.Split('.')[0]) -> <tunnel id>.cfargotunnel.com"
    }
} else {
    Warn "No 'tunnel:' line in config.yml; create the DNS record yourself: cloudflared tunnel route dns <tunnel> $Hostname"
}

# 4. Restart the tunnel and check the public address
Restart-Service -Name $svc.Name
Ok "restarted $($svc.Name)"
Start-Sleep -Seconds 10
if ($Panel) {
    # Signed out, Cloudflare Access must answer with its own sign-in page (a redirect to
    # <team>.cloudflareaccess.com), never with the panel.
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $resp = $null
    try {
        $req = [System.Net.HttpWebRequest]::Create("https://$Hostname/login")
        $req.AllowAutoRedirect = $false
        $req.Timeout = 15000
        try { $resp = $req.GetResponse() } catch [System.Net.WebException] { $resp = $_.Exception.Response }
    } catch { }
    if (-not $resp) {
        Warn "https://$Hostname didn't answer yet. New DNS records can take a few minutes; try it in a browser shortly."
    } else {
        $code = [int]$resp.StatusCode
        $loc = "$($resp.Headers['Location'])"
        $resp.Close()
        if ($loc -match 'cloudflareaccess\.com') {
            Ok "https://$Hostname asks for the Cloudflare Access sign-in first"
        } elseif ($code -eq 403) {
            Warn "https://$Hostname answers 403: Cloudflare Access isn't in front of it yet, so the panel refuses everyone from outside. Add the Access application for $Hostname (Zero Trust -> Access -> Applications)."
        } else {
            Warn "https://$Hostname answered $code without the Cloudflare Access sign-in. Check the Access application for $Hostname."
        }
    }
    exit 0
}
try {
    $h = Invoke-RestMethod "https://$Hostname/api/v1/health" -TimeoutSec 15
    Ok "https://$Hostname is live: $($h | ConvertTo-Json -Compress)"
} catch {
    Warn "https://$Hostname didn't answer yet ($($_.Exception.Message)). New DNS records can take a few minutes; try it in a browser shortly."
}
