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

function Test-LoopbackOrHttps([string]$url) {
    try {
        $result = Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5 -MaximumRedirection 0
        return ($result.StatusCode -eq 200)
    } catch {
        return $false
    }
}

$core = Resolve-PilotOrigin $CoreOrigin
$web = if ($WebOrigin) { Resolve-PilotOrigin $WebOrigin } else { $null }
$repo = Split-Path $PSScriptRoot -Parent
$commit = $null
$trackedChanges = $null
if (Get-Command git -ErrorAction SilentlyContinue) {
    $revision = & git -C $repo rev-parse HEAD 2>$null
    if ($LASTEXITCODE -eq 0) {
        $commit = [string]$revision
        $pending = @(& git -C $repo status --porcelain --untracked-files=no)
        if ($LASTEXITCODE -eq 0) { $trackedChanges = $pending.Count }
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
$coreOk = Test-LoopbackOrHttps "$core/api/v1/health"
$webOk = if ($web) { Test-LoopbackOrHttps "$web/auth/login" } else { $null }
$ready = $coreOk -and ($null -eq $webOk -or $webOk) -and
    ($null -eq $matchesCommit -or $matchesCommit) -and
    ($cameraState -in @('terdeteksi', 'ditunda'))
[ordered]@{
    pemeriksaan = 'pra-pilot, tanpa menyalakan kamera'
    core_http_200 = $coreOk
    web_http_200 = $webOk
    commit = $commit
    cocok_commit_diharapkan = $matchesCommit
    perubahan_tracked = $trackedChanges
    inventaris_kamera = $cameraState
    kamera_terdeteksi_ok = $cameraCount
    cek_dasar_lulus = $ready
    presensi_otomatis_terverifikasi = $false
} | ConvertTo-Json
if (-not $ready) { exit 1 }
