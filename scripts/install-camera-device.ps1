param(
    [Parameter(Position = 0)]
    [string]$BundlePath,
    [switch]$LocalDevelopment,
    [ValidateRange(1024, 65535)]
    [int]$LocalApiPort = 8000,
    [ValidateRange(1024, 65535)]
    [int]$LocalWebPort = 5173,
    [switch]$UseCameraDefaults,
    [switch]$CommissionOnly,
    [switch]$ReplaceRevokedDevice,
    [string]$ExpectedOldCoreOrigin
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

if ($UseCameraDefaults -and (-not $LocalDevelopment -or -not $BundlePath)) {
    throw 'UseCameraDefaults requires LocalDevelopment and an explicit BundlePath.'
}

if ([bool]$ExpectedOldCoreOrigin -ne [bool]$ReplaceRevokedDevice) {
    throw 'ReplaceRevokedDevice and ExpectedOldCoreOrigin must be used together.'
}
if ($ReplaceRevokedDevice -and ($UseCameraDefaults -or -not $BundlePath)) {
    throw 'Replacement requires an explicit AI Edge bundle; no unattended mode.'
}
if ($ReplaceRevokedDevice -and (Get-ChildItem Env:PRESENSI_EDGE_* -ErrorAction SilentlyContinue)) {
    throw 'Clear the PRESENSI_EDGE_* environment before replacing the device.'
}
if ($LocalDevelopment) {
    if (Get-ChildItem Env:PRESENSI_EDGE_* -ErrorAction SilentlyContinue) {
        throw 'Do not pass agent environment overrides to the local development installer.'
    }
    Write-Host "Use the local dev dashboard only: http://127.0.0.1:$LocalWebPort"
    Write-Host 'Wait for Vite, replace the initial password, then create a test lab/device.'
    Write-Host "Set the bundle Core API URL to http://127.0.0.1:$LocalApiPort before downloading it."
}
if (-not $BundlePath) {
    $BundlePath = Read-Host 'Path to presensi-device-setup.json'
}
$resolvedBundle = (Resolve-Path -LiteralPath $BundlePath).Path
$bundle = Get-Content -LiteralPath $resolvedBundle -Raw | ConvertFrom-Json
if ($bundle.schema_version -ne 1) {
    throw 'Unsupported device setup bundle version.'
}
if ($bundle.deployment_profile -ne 'AI_EDGE') {
    throw 'This Windows installer supports AI_EDGE only. STB_GATEWAY must be installed on its supported Linux gateway.'
}

if ($LocalDevelopment) {
    $allowedOrigin = "http://127.0.0.1:$LocalApiPort"
    if ([string]$bundle.core_api_url -cne $allowedOrigin) {
        throw "This local development installer requires the local Core origin $allowedOrigin."
    }
}

$typedOldDevice = $null
if ($ReplaceRevokedDevice) {
    $expectedUri = $null
    $newUri = $null
    if (
        -not [Uri]::TryCreate($ExpectedOldCoreOrigin, [UriKind]::Absolute, [ref]$expectedUri) -or
        -not [Uri]::TryCreate([string]$bundle.core_api_url, [UriKind]::Absolute, [ref]$newUri)
    ) {
        throw 'Replacement requires valid Core origins.'
    }
    foreach ($origin in @($expectedUri, $newUri)) {
        $schemeValid = if ($LocalDevelopment) {
            $origin.GetLeftPart([UriPartial]::Authority) -ceq "http://127.0.0.1:$LocalApiPort"
        } else { $origin.Scheme -eq 'https' }
        if (-not $schemeValid -or $origin.UserInfo -or $origin.Query -or
            $origin.Fragment -or $origin.AbsolutePath -ne '/') {
            throw 'ExpectedOldCoreOrigin and bundle API must use approved origins without credentials or paths.'
        }
    }
    if ($expectedUri.GetLeftPart([UriPartial]::Authority) -cne
        $newUri.GetLeftPart([UriPartial]::Authority)) {
        throw 'The replacement bundle is not for the approved Core.'
    }
    $newId = ([Guid]$bundle.device_id).ToString()
    if ([string]$bundle.token -cnotmatch '^[A-Za-z0-9_-]{40,}$') {
        throw 'The replacement bundle credential is invalid.'
    }
    Write-Warning 'Use only after revoking the old dashboard device. To deliver old pending events, stop here and reconcile first.'
    Write-Warning 'Stop the old agent and disable its scheduled task, service or other auto-restart before continuing.'
    Write-Warning 'Continuing archives the old SQLite queue. Pending old events will not upload with the new device.'
    $typedOldDevice = Read-Host 'Type the full old revoked device UUID (leave blank to cancel)'
    if ($typedOldDevice -cnotmatch '^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$' -or
        $typedOldDevice -eq $newId) {
        throw 'Cancelled: the old device UUID must be explicit and different from the new device.'
    }
    $headers = @{ Authorization = "Bearer $($bundle.token)"; 'X-Device-ID' = $newId }
    try {
        $core = $newUri.GetLeftPart([UriPartial]::Authority)
        $params = @{ TimeoutSec = 15; MaximumRedirection = 0 }
        if ((Get-Command Invoke-RestMethod).Parameters.ContainsKey('OperationTimeoutSeconds')) {
            $params.OperationTimeoutSeconds = 15
        }
        $replacementStatus = Invoke-RestMethod -Method Get -Uri "$core/api/v1/devices/$newId/device-status" -Headers $headers @params
        if ($replacementStatus.device_id -ne $newId -or $replacementStatus.deployment_profile -ne 'AI_EDGE') {
            throw 'Unexpected device status.'
        }
    } catch {
        throw 'New credential was not verified with the approved Core. Old state was not archived.'
    } finally {
        $headers = $null
    }
}

$pythonVersion = & py -3 -c 'import sys; print(sys.version_info[0], sys.version_info[1])'
if ($LASTEXITCODE -ne 0) {
    throw 'Python 3.11 or newer is required. Install Python and the Windows py launcher, then retry.'
}
$pythonVersionParts = ([string]$pythonVersion).Trim() -split '\s+'
if ($pythonVersionParts.Count -ne 2) {
    throw 'Could not determine the selected Python version.'
}
$version = [version]::new([int]$pythonVersionParts[0], [int]$pythonVersionParts[1])
if ($version -lt [version]'3.11') {
    throw "Python 3.11 or newer is required. The selected runtime is $pythonVersion."
}

$venvName = if ($LocalDevelopment) { '.venv-edge-local-dev' } else { '.venv-edge-agent' }
$venv = Join-Path $repoRoot $venvName
$venvPython = Join-Path $venv 'Scripts/python.exe'
$venvRecovery = "The $venvName environment is missing a working Python 3.11+ interpreter. Stop the agent, move only $venvName aside, then rerun setup. Leave device config, token, and queue in place."
if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    if ($ReplaceRevokedDevice -or (Test-Path -LiteralPath $venv)) { throw $venvRecovery }
    & py -3 -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the edge-agent Python environment.' }
}
try {
    & $venvPython -c 'import sys; raise SystemExit(sys.version_info < (3, 11))' 2>$null
} catch {
    throw $venvRecovery
}
if ($LASTEXITCODE -ne 0) { throw $venvRecovery }
if (-not $ReplaceRevokedDevice) {
    & $venvPython -m pip install -e (Join-Path $repoRoot 'apps/edge-agent[camera]') -e (Join-Path $repoRoot 'libs/recognition-core[opencv]')
    if ($LASTEXITCODE -ne 0) { throw 'Could not install edge-agent packages.' }
}

if ($LocalDevelopment) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $key = [BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($repoRoot.ToLowerInvariant()))).Replace('-', '').Substring(0, 16)
    } finally {
        $hash.Dispose()
    }
    $localDevRoot = Join-Path $env:LOCALAPPDATA 'PresensiLocalDev'
    New-Item -ItemType Directory -Path $localDevRoot -Force | Out-Null
    if ((Get-Item -LiteralPath $localDevRoot -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'The local development data root must not be a link.'
    }
    $dataDirectory = Join-Path $localDevRoot $key
} else {
    $dataDirectory = Join-Path $env:LOCALAPPDATA 'Presensi'
}
if ($ReplaceRevokedDevice) {
    $installed = Get-Item -LiteralPath $dataDirectory -Force
    if (-not $installed.PSIsContainer -or ($installed.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Replacement only supports the standard non-linked Windows data directory.'
    }
}
New-Item -ItemType Directory -Path $dataDirectory -Force | Out-Null
if ($LocalDevelopment -and ((Get-Item -LiteralPath $dataDirectory -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    throw 'The local development data directory must not be a link.'
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if (-not $ReplaceRevokedDevice) {
    & icacls.exe $dataDirectory '/inheritance:r' '/grant:r' "${identity}:(OI)(CI)F" 'SYSTEM:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not protect the local Presensi data directory.' }
}

$tokenPath = Join-Path $dataDirectory 'device.token'
$configPath = if ($LocalDevelopment) {
    Join-Path $dataDirectory 'edge-agent.yaml'
} else {
    Join-Path $repoRoot 'apps/edge-agent/config/edge-agent.yaml'
}
$setupHelper = Join-Path $repoRoot 'scripts/apply_device_setup.py'
if (-not $ReplaceRevokedDevice) {
    & $venvPython $setupHelper --config $configPath --token-file $tokenPath --recover-only
    if ($LASTEXITCODE -ne 0) { throw 'Recovery from a previous device setup could not be completed.' }
}
$replaceToken = [bool]$ReplaceRevokedDevice
if (-not $ReplaceRevokedDevice -and (Test-Path -LiteralPath $tokenPath)) {
    if ($UseCameraDefaults) {
        throw 'A token already exists. Unattended setup will not replace it; use the interactive installer.'
    }
    $replace = Read-Host 'A token file exists. Replace it with the token in this setup bundle? [y/N]'
    if ($replace -notin @('y', 'Y', 'yes', 'YES')) {
        throw 'Setup cancelled. The existing token file was left unchanged.'
    }
    $replaceToken = $true
}

$statePath = Join-Path $dataDirectory 'state'
$helperArgs = @(
    $setupHelper,
    '--bundle', $resolvedBundle,
    '--config', $configPath,
    '--token-file', $tokenPath,
    '--state-dir', $statePath
)
if ($replaceToken) { $helperArgs += '--replace-token' }
if ($ReplaceRevokedDevice) {
    $helperArgs += @(
        '--replace-revoked-device', $typedOldDevice,
        '--expected-old-core-origin', $ExpectedOldCoreOrigin,
        '--review-replacement-queue'
    )
}
if ($LocalDevelopment) {
    $helperArgs += @('--local-preview-web-port', [string]$LocalWebPort)
    if ($ReplaceRevokedDevice) { $helperArgs += @('--local-replacement-kind', 'docker') }
}
& $venvPython @helperArgs
if ($LASTEXITCODE -ne 0) { throw 'Could not apply the device setup bundle.' }
if (Test-Path -LiteralPath $tokenPath) {
    & icacls.exe $tokenPath '/inheritance:r' '/grant:r' "${identity}:F" 'SYSTEM:F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not protect the device token file.' }
}

if ($bundle.deployment_profile -eq 'AI_EDGE' -and -not $ReplaceRevokedDevice) {
    Write-Host 'Provisioning checksum-verified YuNet/SFace models for AI_EDGE...'
    Write-Warning 'SFace is provisioned for evaluation; obtain school/institutional license clearance before operational use.'
    & $venvPython (Join-Path $repoRoot 'scripts/download_face_models.py')
    if ($LASTEXITCODE -ne 0) { throw 'Model tidak berhasil diunduh/diverifikasi.' }
}

$agent = Join-Path $venv 'Scripts/presensi-edge-agent.exe'
if ($LocalDevelopment) {
    Write-Host 'New UAT defaults: index 0, DirectShow, 640x480 requested at 30 fps. Existing camera settings are retained.'
    Write-Host 'Camera wizard can select another index; actual negotiated settings must be measured.'
}
if ($UseCameraDefaults) {
    Write-Host 'Skipping camera wizard and discovery; checking only the selected configuration.'
} else {
    Write-Host ''
    Write-Host 'Camera setup: select a detected index, capture resolution, and requested FPS.'
    $configureCamera = Read-Host 'Run the interactive camera setup now? [Y/n]'
    if ($configureCamera -notin @('n', 'N', 'no', 'NO')) {
        & $agent --config $configPath configure-camera
        if ($LASTEXITCODE -ne 0) {
            Write-Warning 'Camera setup did not complete. Check OS camera permission and close other apps using the camera.'
            Write-Host "Run later: `"$agent`" --config `"$configPath`" configure-camera"
        }
    } else {
        Write-Host "Camera setup skipped. Run later: `"$agent`" --config `"$configPath`" configure-camera"
    }

    Write-Host ''
    Write-Host 'Checking camera indexes. Close browser enrollment and camera calibration first.'
    & $agent --config $configPath cameras
    if ($LASTEXITCODE -ne 0) {
        Write-Warning 'Camera discovery did not complete. Check Windows camera permissions and close other camera apps.'
    }
}

Write-Host ''
Write-Host 'Device setup is installed. The setup bundle is a secret; remove it from Downloads after verifying this device.'
Write-Host "Config: $configPath"
Write-Host "Protected token file: $tokenPath"
Write-Host ''
Write-Host 'Checking Core API, model/config readiness, and selected camera.'
Write-Host 'Without calibrated thresholds, AI_EDGE can still run camera, heartbeat, and config sync; recognition stays paused.'
& $agent --config $configPath status
$runtimeStatus = $LASTEXITCODE
if ($runtimeStatus -eq 0) {
    if ($UseCameraDefaults -or $CommissionOnly) {
        Write-Host 'Readiness check passed. Agent not started.'
        Write-Host "Run later: `"$agent`" --config `"$configPath`" run"
        return
    }
    $startNow = Read-Host 'Start camera and heartbeat now? Recognition remains paused until thresholds are calibrated. [Y/n]'
    if ($startNow -notin @('n', 'N', 'no', 'NO')) {
        Write-Host 'Starting agent. Press Ctrl+C to stop this commissioning run.'
        & $agent --config $configPath run
        $runStatus = $LASTEXITCODE
        # 130 and Windows STATUS_CONTROL_C_EXIT represent a console interrupt.
        if ($runStatus -in @(130, -1073741510, 3221225786)) {
            Write-Host 'Commissioning run stopped by operator.'
        } elseif ($runStatus -ne 0) {
            throw "Device setup was saved, but the agent exited with code $runStatus. Check agent output before retrying."
        }
    }
} else {
    Write-Warning 'Resolve API, credential, model, or camera issues shown in the status output before starting the agent.'
    Write-Host "After those issues are fixed: `"$agent`" --config `"$configPath`" run"
    throw "Device setup was saved, but readiness failed with code $runtimeStatus. Fix the reported issues before starting the agent."
}
