# Standalone Windows PowerShell smoke test. Does not register any real scheduled task.
$ErrorActionPreference = 'Stop'
$source = Join-Path $PSScriptRoot '..\scripts\windows-native-edge-autostart.ps1'
$fixture = Join-Path ([IO.Path]::GetTempPath()) ("Capstone autostart " + [guid]::NewGuid().ToString('N'))
$global:PresensiAutostartFixture = @{ fakeTask = $null; registeredCount = 0; startCount = 0; removeCount = 0; checks = 0 }
$logFolder = $null

function Test-Check([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw "FAIL: $Message" }
    $global:PresensiAutostartFixture.checks++
}

function Get-ScheduledTask {
    [CmdletBinding()]
    param($TaskName, $TaskPath)
    if ($global:PresensiAutostartFixture.fakeTask -and $global:PresensiAutostartFixture.fakeTask.TaskName -eq $TaskName -and $TaskPath -eq '\') {
        return $global:PresensiAutostartFixture.fakeTask
    }
}
function Register-ScheduledTask {
    param($TaskName, $TaskPath, $Description, $Action, $Trigger, $Principal, $Settings)
    if ($global:PresensiAutostartFixture.fakeTask) { throw 'Unexpected overwrite' }
    $global:PresensiAutostartFixture.registeredCount++
    $current = [Security.Principal.WindowsIdentity]::GetCurrent()
    # Real Task Scheduler normalizes the machine-qualified account to a bare Windows username.
    $Principal.UserId = ($current.Name -split '\\')[-1]
    $current.Dispose()
    $global:PresensiAutostartFixture.fakeTask = [pscustomobject]@{
        TaskName = $TaskName
        TaskPath = $TaskPath
        Description = $Description
        Actions = @($Action)
        Triggers = @($Trigger)
        Principal = $Principal
        Settings = $Settings
        State = 'Ready'
    }
    return $global:PresensiAutostartFixture.fakeTask
}
function Start-ScheduledTask {
    param($TaskName, $TaskPath)
    if (-not (Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath)) { throw 'Wrong task' }
    $global:PresensiAutostartFixture.startCount++
    $global:PresensiAutostartFixture.fakeTask.State = 'Running'
}
function Get-ScheduledTaskInfo {
    param($TaskName, $TaskPath)
    if (-not (Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath)) { throw 'Wrong task' }
    [pscustomobject]@{ LastRunTime = [datetime]::Now; LastTaskResult = 0 }
}
function Unregister-ScheduledTask {
    param($TaskName, $TaskPath, [switch]$Confirm)
    if (-not (Get-ScheduledTask -TaskName $TaskName -TaskPath $TaskPath)) { throw 'Wrong task' }
    $global:PresensiAutostartFixture.removeCount++
    $global:PresensiAutostartFixture.fakeTask = $null
}

try {
    $scripts = Join-Path $fixture 'scripts'
    $null = New-Item -ItemType Directory -Path $scripts
    $management = Join-Path $scripts 'windows-native-edge-autostart.ps1'
    Copy-Item -LiteralPath $source -Destination $management
    $runtime = Join-Path $scripts 'windows-native-edge.py'
    # This fixture checks the real Windows py invocation and captures nothing about the user.
    @'
import sys

args = sys.argv[1:]
if len(args) < 3 or args[1] != "--owner" or not args[2].startswith("Presensi-Edge-Native-"):
    raise SystemExit(43)
if args[0] == "start" and args[3:] != ["--require-camera"]:
    raise SystemExit(44)
print("FIXTURE", " ".join(args), flush=True)
if args[0] == "start":
    print("FIXTURE STDERR", file=sys.stderr, flush=True)
'@ | Set-Content -LiteralPath $runtime -Encoding ASCII

    & $management -Action Install -RequireCamera -WhatIf
    Test-Check ($global:PresensiAutostartFixture.registeredCount -eq 0) 'Install WhatIf registered a task'
    & $management -Action Install -RequireCamera
    & $management -Action Install -RequireCamera
    Test-Check ($global:PresensiAutostartFixture.registeredCount -eq 1) 'Install is idempotent'
    Test-Check ($global:PresensiAutostartFixture.fakeTask.Principal.RunLevel -eq 'Limited') 'No elevated principal'
    Test-Check ($global:PresensiAutostartFixture.fakeTask.Principal.LogonType -eq 'Interactive') 'Interactive logon'
    Test-Check ($global:PresensiAutostartFixture.fakeTask.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger') 'AtLogOn trigger'
    Test-Check ($global:PresensiAutostartFixture.fakeTask.Settings.MultipleInstances -eq 'IgnoreNew') 'Ignore overlapping runs'
    Test-Check ($global:PresensiAutostartFixture.fakeTask.Settings.ExecutionTimeLimit -eq 'PT0S') 'No execution timeout'
    Test-Check ($global:PresensiAutostartFixture.fakeTask.Actions[0].WorkingDirectory -eq $fixture) 'Pinned checkout'
    Test-Check ($global:PresensiAutostartFixture.fakeTask.Actions[0].Arguments.Contains("-File ""$management""")) 'Quoted path with spaces'
    $different = $false
    try { & $management -Action Install } catch { $different = $_.Exception.Message -match 'Opsi kamera' }
    Test-Check $different 'Conflicting camera mode not overwritten'
    $ready = & $management -Action Status
    $logFolder = $ready.Logs
    Test-Check ($ready.SchedulerState -eq 'Ready' -and $ready.RequireCamera) 'Report task and camera mode'

    $idleStop = & $management -Action Stop
    Test-Check ($idleStop -match 'Proses manual tidak disentuh') 'Idle task Stop does not target manual runtime'
    & $management -Action Start
    & $management -Action Start
    Test-Check ($global:PresensiAutostartFixture.startCount -eq 1) 'Duplicate start is not scheduled'
    $removedWhileRunning = $false
    try { & $management -Action Remove } catch { $removedWhileRunning = $_.Exception.Message -match 'masih berjalan' }
    Test-Check ($removedWhileRunning -and $global:PresensiAutostartFixture.removeCount -eq 0) 'Refuse to remove while running'
    $liveStatus = & $management -Action Status
    Test-Check (($liveStatus | Out-String) -match 'FIXTURE status --owner Presensi-Edge-Native-') 'Live status checks correct owner'
    $liveStop = & $management -Action Stop
    Test-Check (($liveStop | Out-String) -match 'FIXTURE stop --owner Presensi-Edge-Native-') 'Stop targets task-owned runtime'

    & $management -Action RunTask -RequireCamera
    Test-Check ($LASTEXITCODE -eq 0) 'Managed execution exit code'
    $logged = Get-Content -LiteralPath (Join-Path $logFolder 'stdout.log') -Raw
    Test-Check ($logged -match 'FIXTURE start --owner Presensi-Edge-Native-[0-9A-F]{20} --require-camera') 'Managed command and real stdout path'
    Test-Check ((Get-Content -LiteralPath (Join-Path $logFolder 'stderr.log') -Raw) -match 'FIXTURE STDERR') 'Separate stderr log'
    & $management -Action RunTask -RequireCamera
    Test-Check ((Get-Content -LiteralPath (Join-Path $logFolder 'stdout.log.previous') -Raw) -ceq $logged) 'Previous log rotated'

    $global:PresensiAutostartFixture.fakeTask.State = 'Ready'
    & $management -Action Remove -WhatIf
    Test-Check ($global:PresensiAutostartFixture.removeCount -eq 0) 'Remove WhatIf unregistered a task'
    $originalDescription = $global:PresensiAutostartFixture.fakeTask.Description
    $global:PresensiAutostartFixture.fakeTask.Description = 'Unrelated task'
    $foreignRejected = $false
    try { & $management -Action Remove } catch { $foreignRejected = $_.Exception.Message -match 'konfigurasinya berbeda' }
    Test-Check ($foreignRejected -and $global:PresensiAutostartFixture.removeCount -eq 0) 'Foreign colliding task is not modified'
    $global:PresensiAutostartFixture.fakeTask.Description = $originalDescription
    & $management -Action Remove
    Test-Check ($global:PresensiAutostartFixture.removeCount -eq 1 -and -not $global:PresensiAutostartFixture.fakeTask) 'Remove unregisters exactly the owned task'
    Test-Check (Test-Path -LiteralPath (Join-Path $logFolder 'stdout.log')) 'Remove leaves logs intact'
    Write-Output "PASS: $($global:PresensiAutostartFixture.checks) checks, no persistent task registration."
} finally {
    Remove-Variable -Name PresensiAutostartFixture -Scope Global
    if (Test-Path -LiteralPath $fixture -PathType Container) {
        Remove-Item -LiteralPath $fixture -Recurse -Force
    }
    if ($logFolder -and $logFolder -match '\\PresensiEdge\\NativeAutostart\\[0-9A-F]{20}$' -and
        (Test-Path -LiteralPath $logFolder -PathType Container)) {
        Remove-Item -LiteralPath $logFolder -Recurse -Force
    }
}