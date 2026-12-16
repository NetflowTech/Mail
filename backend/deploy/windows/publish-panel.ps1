# Opens the admin panel from anywhere: https://admin.cred-desk.com, behind Cloudflare Access.
#
# First, in Cloudflare (Zero Trust):
#   Access -> Applications -> Add -> Self-hosted: domain admin.cred-desk.com, with a policy
#   that allows only the admins' emails. Open the application and copy its
#   "Application Audience (AUD) Tag". The team name is the part before .cloudflareaccess.com
#   (Settings -> Custom Pages, "Team domain").
#
# Then, on the server, in PowerShell as Administrator:
#   .\publish-panel.ps1 -AccessTeam <team name> -AccessAud <AUD tag>
#
# What it does:
#   1. checks the backend is 1.3.0 or newer (older ones must never be on the tunnel),
#   2. puts AMAIL_ACCESS_TEAM and AMAIL_ACCESS_AUD into run_server.cmd (a dated backup is kept),
#   3. restarts the backend and checks it answers,
#   4. adds the hostname to the tunnel (add-tunnel-route.ps1 -Port 8444), which then checks
#      that Cloudflare asks for the Access sign-in before the panel.
# The office address (https://<server LAN IP>:8444) keeps working as before.
# Safe to run again, e.g. with a new AUD tag.
#
# To take the panel off the internet again: delete the two "set AMAIL_ACCESS_..." lines from
# run_server.cmd and restart the backend (the panel then refuses everyone through the tunnel),
# and remove the hostname from the tunnel's config.yml.
param(
    [string]$Hostname = "admin.cred-desk.com",
    [Parameter(Mandatory = $true)][string]$AccessTeam,
    [Parameter(Mandatory = $true)][string]$AccessAud
)
$ErrorActionPreference = "Continue"
function Ok($m)   { Write-Host "  [ok] $m" -ForegroundColor Green }
function Fail($m) { Write-Warning $m; exit 1 }
$backend = (Resolve-Path "$PSScriptRoot\..\..").Path
$py = "$backend\.venv\Scripts\python.exe"
$runner = "$backend\run_server.cmd"
$data = if ($env:AMAIL_ADMIN_DATA) { $env:AMAIL_ADMIN_DATA } else { "$env:ProgramData\AMailAdmin" }

# These go into a .cmd file: allow only what a team name / AUD tag can contain.
$AccessTeam = $AccessTeam.Trim().ToLower() -replace '^https://', '' -replace '/+$', ''
$AccessAud = ($AccessAud -replace '\s', '')
if ($AccessTeam -notmatch '^[a-z0-9-]+(\.cloudflareaccess\.com)?$') { Fail "That doesn't look like a team name: $AccessTeam" }
if ($AccessAud -notmatch '^[A-Za-z0-9]{16,}(,[A-Za-z0-9]{16,})*$') { Fail "That doesn't look like an AUD tag: $AccessAud" }
if ($Hostname -notmatch '^[A-Za-z0-9.-]+$') { Fail "That doesn't look like a hostname: $Hostname" }

# 1. Version
$init = Get-Content "$backend\amail_admin\__init__.py" -Raw
$ver = if ($init -match '__version__\s*=\s*"([0-9.]+)"') { [version]$Matches[1] } else { [version]"0.0" }
if ($ver -lt [version]"1.3.0") { Fail "This backend is $ver; it needs 1.3.0 or newer. Wait for the auto-update, then run this again." }
Ok "backend $ver"

# 2. run_server.cmd
if (-not (Test-Path $runner)) { Fail "No $runner. Run install_windows.ps1 first." }
$text = [System.IO.File]::ReadAllText($runner)
$backup = "$runner.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
Copy-Item $runner $backup
$text = [regex]::Replace($text, '(?m)^set AMAIL_ACCESS_(TEAM|AUD)=.*\r?\n', '')
$at = [regex]::Match($text, '(?m)^cd /d ')
if (-not $at.Success) { Fail "run_server.cmd has no 'cd /d' line; add these two lines above the python line yourself:`n  set AMAIL_ACCESS_TEAM=$AccessTeam`n  set AMAIL_ACCESS_AUD=$AccessAud" }
$lines = "set AMAIL_ACCESS_TEAM=$AccessTeam`r`nset AMAIL_ACCESS_AUD=$AccessAud`r`n"
[System.IO.File]::WriteAllText($runner, $text.Insert($at.Index, $lines), [System.Text.Encoding]::ASCII)
Ok "run_server.cmd: Cloudflare Access team $AccessTeam (backup: $backup)"

# 3. Restart the backend and wait for it
& "$PSScriptRoot\stop-backend.ps1" | Out-Null
Start-ScheduledTask -TaskName "AMail Admin"
$port = if ($env:AMAIL_DEVICE_PORT) { $env:AMAIL_DEVICE_PORT } else { "8443" }
$check = "import ssl,sys,urllib.request as u; c=ssl.create_default_context(); " +
         "c.check_hostname=False; c.verify_mode=ssl.CERT_NONE; " +
         "sys.exit(0 if u.urlopen('https://127.0.0.1:$port/api/v1/health', context=c, timeout=5).status == 200 else 1)"
$up = $false
for ($i = 0; $i -lt 12; $i++) {
    Start-Sleep -Seconds 5
    & $py -I -c $check *> $null
    if ($LASTEXITCODE -eq 0) { $up = $true; break }
}
if (-not $up) {
    Copy-Item $backup $runner -Force
    & "$PSScriptRoot\stop-backend.ps1" | Out-Null
    Start-ScheduledTask -TaskName "AMail Admin"
    Fail "The backend didn't come back up, so run_server.cmd was put back as it was. See $data\server.log"
}
$log = Get-Content "$data\server.log" -Tail 40 -ErrorAction SilentlyContinue | Out-String
if ($log -notmatch 'through the tunnel: Cloudflare Access') {
    Write-Warning "server.log doesn't show the Access setting yet; check $data\server.log"
}
Ok "backend restarted"

# 4. The tunnel
& "$PSScriptRoot\add-tunnel-route.ps1" -Hostname $Hostname -Port 8444
exit $LASTEXITCODE
