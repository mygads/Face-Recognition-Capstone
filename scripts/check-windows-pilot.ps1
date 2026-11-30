[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$CoreOrigin,
    [string]$WebOrigin,
    [ValidatePattern('^[0-9a-fA-F]{40}$')]
    [string]$ExpectedCommit,
    [switch]$SkipCameraInventory
)

$ErrorActionPreference = 'Stop'

function Resolve-PilotOrigin([string]$value) {
    $parsed = $null
    if (-not [Uri]::TryCreate($value, [UriKind]::Absolute, [ref]$parsed)) {
        throw 'Origin tidak valid.'
    }
    if ($parsed.Scheme -notin @('https', 'http') -or
        ($parsed.Scheme -eq 'http' -and -not $parsed.IsLoopback) -or
        $parsed.UserInfo -or $parsed.Query -or $parsed.Fragment -or
        $parsed.AbsolutePath -ne '/') {
        throw 'Gunakan origin HTTPS, atau HTTP loopback, tanpa path, query, atau credential.'
    }
    return $parsed.GetLeftPart([UriPartial]::Authority)
}

function Get-PilotResponse([string]$url) {
    $timeout = @{ TimeoutSec = 5 }
    if ((Get-Command Invoke-WebRequest).Parameters.ContainsKey('OperationTimeoutSeconds')) {
        $timeout.OperationTimeoutSeconds = 5
    }
    try {
        return Invoke-WebRequest -Uri $url -UseBasicParsing -MaximumRedirection 0 @timeout
    } catch {
        return $null
    }
}

function Test-CoreHealth($response) {
    if ($null -eq $response -or $response.StatusCode -ne 200) { return $false }
    $contentType = [string](@($response.Headers['Content-Type'])[0])
    if (($contentType.Split(';')[0]).Trim() -ne 'application/json') { return $false }
    $content = $response.Content
    if ($content -is [byte[]]) { $content = [Text.Encoding]::UTF8.GetString($content) }
    if ($content -isnot [string] -or -not $content.TrimStart().StartsWith('{')) {
        return $false
    }
    try {
        $health = ConvertFrom-Json -InputObject $content -ErrorAction Stop
        return ($health -is [pscustomobject] -and $health.status -is [string] -and $health.status -ceq 'ok')
    } catch {
        return $false
    }
}

$core = Resolve-PilotOrigin $CoreOrigin
$web = if ($WebOrigin) { Resolve-PilotOrigin $WebOrigin } else { $null }
$repo = Split-Path $PSScriptRoot -Parent
$commit = $null
$trackedChanges = $null
$untrackedFiles = $null
$checkoutClean = $null
if (Get-Command git -ErrorAction SilentlyContinue) {
    $revision = & git -C $repo rev-parse HEAD 2>$null
    if ($LASTEXITCODE -eq 0) {
        $commit = [string]$revision
        $pending = @(& git -C $repo status --porcelain=v1 --untracked-files=all 2>$null)
        if ($LASTEXITCODE -eq 0) {
            $untrackedFiles = @($pending | Where-Object { $_.StartsWith('?? ') }).Count
            $trackedChanges = $pending.Count - $untrackedFiles
            $checkoutClean = ($pending.Count -eq 0)
        }
    }
}
$matchesCommit = if ($ExpectedCommit) { $commit -ceq $ExpectedCommit.ToLowerInvariant() } else { $null }
$cameraState = if ($SkipCameraInventory) { 'ditunda' } else { 'tidak-dapat-diperiksa' }
$cameraCount = $null
if (-not $SkipCameraInventory -and (Get-Command Get-PnpDevice -ErrorAction SilentlyContinue)) {
    try {
        $cameras = @(Get-PnpDevice -PresentOnly -Class Camera,Image -ErrorAction Stop |
            Where-Object { $_.Status -eq 'OK' })
        $cameraCount = $cameras.Count
        $cameraState = if ($cameraCount -gt 0) { 'terdeteksi' } else { 'tidak-terdeteksi' }
    } catch {
        $cameraState = 'tidak-dapat-diperiksa'
    }
}
$coreResponse = Get-PilotResponse "$core/api/v1/health"
$coreHttp200 = $null -ne $coreResponse -and $coreResponse.StatusCode -eq 200
$coreOk = Test-CoreHealth $coreResponse
$webOk = if ($web) {
    $webResponse = Get-PilotResponse "$web/auth/login"
    $null -ne $webResponse -and $webResponse.StatusCode -eq 200
} else { $null }
$revisionReady = (-not $ExpectedCommit) -or ($matchesCommit -eq $true -and $checkoutClean -eq $true)
$ready = $coreOk -and ($null -eq $webOk -or $webOk) -and $revisionReady -and
    ($cameraState -in @('terdeteksi', 'ditunda'))
[ordered]@{
    pemeriksaan = 'pra-pilot, tanpa menyalakan kamera'
    core_http_200 = $coreHttp200
    core_health_ok = $coreOk
    web_http_200 = $webOk
    commit = $commit
    cocok_commit_diharapkan = $matchesCommit
    perubahan_tracked = $trackedChanges
    berkas_untracked = $untrackedFiles
    checkout_bersih = $checkoutClean
    inventaris_kamera = $cameraState
    kamera_terdeteksi_ok = $cameraCount
    cek_dasar_lulus = $ready
    presensi_otomatis_terverifikasi = $false
} | ConvertTo-Json
if (-not $ready) { exit 1 }
