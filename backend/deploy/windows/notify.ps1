# Deploy alerts through Photon (photon.codes): one text on WhatsApp and one on iMessage.
#
# Dot-source it from a deploy script, guarded so a missing or broken copy never stops a deploy:
#   if (Test-Path "$PSScriptRoot\notify.ps1") { try { . "$PSScriptRoot\notify.ps1" } catch { } }
#   if (-not (Get-Command Send-DeployAlert -ErrorAction SilentlyContinue)) { function Send-DeployAlert([string]$text) { } }
# then:
#   Send-DeployAlert "[App] Updated abc1234 -> def5678 on ${env:COMPUTERNAME}"
#
# Settings are machine environment variables, written once by setup-photon.ps1:
#   PHOTON_API_KEY             API key with project:read and project:write
#   PHOTON_PROJECT_ID          Photon project
#   PHOTON_WHATSAPP_SPACE_ID   \ the WhatsApp chat with you on Photon's shared line
#   PHOTON_WHATSAPP_SENDER_ID  /
#   PHOTON_IMESSAGE_SPACE_ID   \ the iMessage chat with you on Photon's shared line
#   PHOTON_IMESSAGE_SENDER_ID  /
# A channel whose two IDs are not both set is skipped. Optional: PHOTON_ALERT_LOG (log file,
# default %ProgramData%\PhotonAlerts\notify.log) and PHOTON_API_BASE (only for tests).
#
# Send-DeployAlert never throws, writes nothing to the pipeline or the console, keeps the caller's
# $LASTEXITCODE, and gives each request 10 seconds with at most one retry under the same
# Idempotency-Key. Failures and missing settings go to the log with the HTTP status and Photon's
# error code; the API key is never logged. Written for Windows PowerShell 5.1: keep it ASCII-only.

function Get-PhotonAlertSetting([string]$name) {
    $value = $null
    try { $value = [Environment]::GetEnvironmentVariable($name, 'Machine') } catch { }
    if (-not $value) { try { $value = [Environment]::GetEnvironmentVariable($name, 'Process') } catch { } }
    if ($value) { return $value.Trim() }
    return ''
}

function Write-PhotonAlertLog([string]$message) {
    try {
        $path = Get-PhotonAlertSetting 'PHOTON_ALERT_LOG'
        if (-not $path) {
            $base = $env:ProgramData
            if (-not $base) { $base = [IO.Path]::GetTempPath() }
            $path = [IO.Path]::Combine($base, 'PhotonAlerts', 'notify.log')
        }
        $key = Get-PhotonAlertSetting 'PHOTON_API_KEY'
        if ($key.Length -ge 4) { $message = $message.Replace($key, '***') }
        $dir = [IO.Path]::GetDirectoryName($path)
        if ($dir -and -not [IO.Directory]::Exists($dir)) { [void][IO.Directory]::CreateDirectory($dir) }
        if ([IO.File]::Exists($path) -and (New-Object IO.FileInfo $path).Length -gt 1MB) {
            [IO.File]::Copy($path, "$path.old", $true)
            [IO.File]::Delete($path)
        }
        $line = '[{0}] {1}{2}' -f [DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss'), $message, [Environment]::NewLine
        [IO.File]::AppendAllText($path, $line, (New-Object Text.UTF8Encoding $false))
    } catch { }
}

# Reads a.b.c from parsed JSON; $null when any part is missing (safe under Set-StrictMode).
function Get-PhotonAlertField($object, [string]$path) {
    foreach ($part in $path.Split('.')) {
        if ($null -eq $object -or $null -eq $object.PSObject) { return $null }
        $prop = $object.PSObject.Properties[$part]
        if (-not $prop) { return $null }
        $object = $prop.Value
    }
    return $object
}

# One POST. Returns @{ Status; Body; Error; RetryAfter }; Status 0 means no HTTP answer.
function Invoke-PhotonAlertRequest([string]$uri, [string]$apiKey, [string]$idempotencyKey, [byte[]]$body) {
    $result = @{ Status = 0; Body = ''; Error = ''; RetryAfter = 0 }
    $response = $null
    try {
        $request = [Net.WebRequest]::Create($uri)
        $request.Method = 'POST'
        $request.Timeout = 10000
        $request.ReadWriteTimeout = 10000
        $request.ContentType = 'application/json; charset=utf-8'
        $request.Accept = 'application/json'
        $request.UserAgent = 'deploy-alerts-powershell/1.0'
        $request.Headers.Add('Authorization', "Bearer $apiKey")
        $request.Headers.Add('Photon-Version', '2026-07-01')
        $request.Headers.Add('Idempotency-Key', $idempotencyKey)
        $request.ContentLength = $body.Length
        $stream = $request.GetRequestStream()
        try { $stream.Write($body, 0, $body.Length) } finally { $stream.Close() }
        $response = $request.GetResponse()
    } catch {
        $ex = $_.Exception
        while ($ex -and -not ($ex -is [Net.WebException]) -and $ex.InnerException) { $ex = $ex.InnerException }
        if ($ex -is [Net.WebException] -and $ex.Response) { $response = $ex.Response }
        elseif ($ex -is [Net.WebException]) { $result.Error = "$($ex.Status): $($ex.Message)" }
        else { $result.Error = $ex.Message }
    }
    if ($response) {
        try {
            $result.Status = [int]$response.StatusCode
            $retryAfter = 0
            if ([int]::TryParse([string]$response.Headers['Retry-After'], [ref]$retryAfter)) { $result.RetryAfter = $retryAfter }
            $reader = New-Object IO.StreamReader($response.GetResponseStream(), [Text.Encoding]::UTF8)
            try { $result.Body = $reader.ReadToEnd() } finally { $reader.Close() }
        } catch {
            if (-not $result.Error) { $result.Error = $_.Exception.Message }
        } finally {
            try { $response.Close() } catch { }
        }
    }
    return $result
}

function Send-PhotonAlertChannel([string]$channel, [string]$baseUrl, [string]$projectId, [string]$apiKey,
                                 [string]$spaceId, [string]$senderId, [string]$text, $clock) {
    $payload = @{ spaceId = $spaceId; senderId = $senderId; content = @{ type = 'text'; format = 'plain'; text = $text } }
    $bytes = (New-Object Text.UTF8Encoding $false).GetBytes((ConvertTo-Json $payload -Depth 5 -Compress))
    $uri = '{0}/v1/projects/{1}/messages' -f $baseUrl, [uri]::EscapeDataString($projectId)
    $idempotencyKey = [guid]::NewGuid().ToString()
    for ($attempt = 1; $attempt -le 2; $attempt++) {
        $r = Invoke-PhotonAlertRequest $uri $apiKey $idempotencyKey $bytes
        $json = $null
        if ($r.Body) { try { $json = ConvertFrom-Json $r.Body } catch { } }
        if ($r.Status -ge 200 -and $r.Status -lt 300) {
            if ((Get-PhotonAlertField $json 'status') -eq 'failed') {
                $failure = Get-PhotonAlertField $json 'failure.code'
                Write-PhotonAlertLog ("{0}: alert not sent: HTTP {1} but the message status is failed ({2}) message={3}" -f $channel, $r.Status, $failure, (Get-PhotonAlertField $json 'id'))
                return $false
            }
            return $true
        }
        $code = Get-PhotonAlertField $json 'code'
        $retryable = ($r.Status -eq 0) -or ($r.Status -eq 408) -or ($r.Status -eq 429) -or ($r.Status -ge 500) -or
                     ($r.Status -eq 409 -and $code -eq 'IDEMPOTENCY_REQUEST_IN_PROGRESS')
        $what = if ($r.Status -eq 0) { "no answer ($($r.Error))" } else { "HTTP $($r.Status) $code" }
        $requestId = Get-PhotonAlertField $json 'requestId'
        if ($requestId) { $what += " requestId=$requestId" }
        # Retry once, and only while the whole alert has used less than 20 seconds.
        if ($attempt -eq 1 -and $retryable -and $clock.Elapsed.TotalSeconds -lt 20) {
            Write-PhotonAlertLog "${channel}: first attempt failed, retrying once: $what"
            $wait = [Math]::Min([Math]::Max($r.RetryAfter, 2), 5)
            Start-Sleep -Seconds $wait
            continue
        }
        Write-PhotonAlertLog "${channel}: alert not sent: $what"
        return $false
    }
    return $false
}

function Send-DeployAlert([string]$text) {
    $savedExitCode = $global:LASTEXITCODE
    try {
        $ErrorActionPreference = 'Stop'
        if (-not $text) { return }
        if ($text.Length -gt 1000) { $text = $text.Substring(0, 1000) + '...' }
        $short = if ($text.Length -gt 200) { $text.Substring(0, 200) + '...' } else { $text }
        $apiKey = Get-PhotonAlertSetting 'PHOTON_API_KEY'
        $projectId = Get-PhotonAlertSetting 'PHOTON_PROJECT_ID'
        if (-not $apiKey -or -not $projectId) {
            Write-PhotonAlertLog "alert not sent: PHOTON_API_KEY or PHOTON_PROJECT_ID is not set (run setup-photon.ps1): $short"
            return
        }
        $baseUrl = Get-PhotonAlertSetting 'PHOTON_API_BASE'
        if (-not $baseUrl) { $baseUrl = 'https://api.photon.codes' }
        $baseUrl = $baseUrl.TrimEnd('/')
        try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch { }
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $configured = 0
        foreach ($channel in @('whatsapp', 'imessage')) {
            $upper = $channel.ToUpperInvariant()
            $spaceId = Get-PhotonAlertSetting "PHOTON_${upper}_SPACE_ID"
            $senderId = Get-PhotonAlertSetting "PHOTON_${upper}_SENDER_ID"
            if (-not $spaceId -or -not $senderId) {
                Write-PhotonAlertLog "${channel}: skipped, PHOTON_${upper}_SPACE_ID or PHOTON_${upper}_SENDER_ID is not set"
                continue
            }
            $configured++
            try {
                $null = Send-PhotonAlertChannel $channel $baseUrl $projectId $apiKey $spaceId $senderId $text $clock
            } catch {
                Write-PhotonAlertLog "${channel}: alert not sent: $($_.Exception.Message)"
            }
        }
        if ($configured -eq 0) { Write-PhotonAlertLog "alert not sent: no channel is set up (run setup-photon.ps1): $short" }
    } catch {
        Write-PhotonAlertLog "alert not sent: $($_.Exception.Message)"
    } finally {
        $global:LASTEXITCODE = $savedExitCode
    }
}
