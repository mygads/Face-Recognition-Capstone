# Manage one least-privilege, interactive Windows task for this checkout.
[CmdletBinding(SupportsShouldProcess, ConfirmImpact = 'Medium')]
param(
    [Parameter(Mandatory)]
    [ValidateSet('Install', 'Start', 'Stop', 'Status', 'Remove', 'RunTask')]
    [string]$Action,

    [ValidateSet('Native', 'Docker')]
    [string]$Mode = 'Native',

    [switch]$RequireCamera
)

$ErrorActionPreference = 'Stop'
$taskPath = '\'
$repoRoot = (Get-Item -LiteralPath (Join-Path $PSScriptRoot '..')).FullName
$scriptPath = Join-Path $repoRoot 'scripts\windows-native-edge-autostart.ps1'
$runtimeFile = if ($Mode -eq 'Docker') { 'windows-docker-edge.py' } else { 'windows-native-edge.py' }
$runtimePath = Join-Path $repoRoot (Join-Path 'scripts' $runtimeFile)
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$sid = $identity.User.Value
$sha = [Security.Cryptography.SHA256]::Create()
try {
    $keyBytes = [Text.Encoding]::UTF8.GetBytes($sid + [char]10 + $repoRoot.ToUpperInvariant())
    $key = [BitConverter]::ToString($sha.ComputeHash($keyBytes)).Replace('-', '').Substring(0, 20)
} finally {
    $sha.Dispose()
    $identity.Dispose()
}
$taskName = "Presensi-Edge-$Mode-$key"
$description = if ($Mode -eq 'Native') {
    "Capstone native AI Edge startup ($key). Configure with the checkout's own autostart script."
} else { "Capstone Docker AI Edge startup ($key). Configure with the checkout's own autostart script." }
$stateFolder = Join-Path $env:LOCALAPPDATA "PresensiEdge\${Mode}Autostart\$key"
$stdout = Join-Path $stateFolder 'stdout.log'
$stderr = Join-Path $stateFolder 'stderr.log'
$launcherLog = Join-Path $stateFolder 'launcher.log'
# Windows PowerShell 5.1 is used consistently, even if management is invoked from PowerShell 7.
$powerShell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$arguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "{0}" -Action RunTask' -f $scriptPath
if ($Mode -eq 'Docker') { $arguments += " -Mode Docker" }
$cameraArguments = "$arguments -RequireCamera"

function Get-OwnedTask {
    $task = Get-ScheduledTask -TaskName $taskName -TaskPath $taskPath -ErrorAction SilentlyContinue
    if (-not $task) { return }
    $actions = @($task.Actions)
    # Scheduler may return a local username instead of a qualified account or SID.
    $principalSid = [string]$task.Principal.UserId
    if ($principalSid -and $principalSid -ne $sid) {
        try {
            $principalSid = ([Security.Principal.NTAccount]::new($principalSid)).Translate([Security.Principal.SecurityIdentifier]).Value
        } catch [Security.Principal.IdentityNotMappedException] {
            $principalSid = ''
        }
    }
    if ($task.Description -cne $description -or
        $principalSid -ne $sid -or
        $task.Principal.RunLevel -ne 'Limited' -or
        $task.Principal.LogonType -ne 'Interactive' -or
        $actions.Count -ne 1 -or
        $actions[0].Execute -ne $powerShell -or
        $actions[0].WorkingDirectory -ne $repoRoot -or
        $actions[0].Arguments -cnotin @($arguments, $cameraArguments)) {
        throw "Tugas $taskName sudah ada tetapi konfigurasinya berbeda. Tidak ada tugas yang diubah."
    }
    return $task
}

function Get-Launcher {
    if (-not (Test-Path -LiteralPath $runtimePath -PathType Leaf)) {
        throw "Skrip runtime tidak ditemukan: $runtimePath"
    }
    $command = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $command) { throw 'Python Launcher tidak tersedia untuk akun Windows ini. Jalankan instalasi native dahulu.' }
    return $command.Source
}

function Write-LaunchLog([string]$Message) {
    Add-Content -LiteralPath $launcherLog -Value ('{0:o} {1}' -f [DateTimeOffset]::Now, $Message)
}

if ($RequireCamera -and $Action -notin @('Install', 'RunTask')) {
    throw '-RequireCamera hanya untuk Install.'
}

switch ($Action) {
    'Install' {
        $task = Get-OwnedTask
        $expected = if ($RequireCamera) { $cameraArguments } else { $arguments }
        if ($task) {
            if ($task.Actions[0].Arguments -cne $expected) {
                throw 'Opsi kamera tugas ini berbeda. Hentikan dan hapus tugas lama sebelum memasang ulang.'
            }
            Write-Output "Autostart sudah terpasang: $taskName"
            break
        }
        if ($PSCmdlet.ShouldProcess($taskName, 'Daftarkan autostart saat login untuk akun ini')) {
            $null = Get-Launcher
            $taskAction = New-ScheduledTaskAction -Execute $powerShell -Argument $expected -WorkingDirectory $repoRoot
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid
            $principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
            $settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
            $null = Register-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Description $description -Action $taskAction -Trigger $trigger -Principal $principal -Settings $settings
            Write-Output "Autostart terpasang: $taskName. Mulai sekarang dengan -Action Start, atau login ulang."
        }
    }
    'Start' {
        $task = Get-OwnedTask
        if (-not $task) { throw 'Autostart belum dipasang. Gunakan -Action Install dahulu.' }
        if ($task.State -in @('Running', 'Queued')) {
            Write-Output "Tugas sudah berjalan atau antre: $taskName. Cek -Action Status."
            break
        }
        if ($task.State -ne 'Ready') { throw "Tugas tidak siap dijalankan: $($task.State)" }
        if ($PSCmdlet.ShouldProcess($taskName, 'Mulai tugas')) {
            Start-ScheduledTask -TaskName $taskName -TaskPath $taskPath
            Write-Output 'Permintaan mulai dikirim. Gunakan -Action Status untuk mengecek kesiapan aplikasi.'
        }
    }
    'Stop' {
        $task = Get-OwnedTask
        if (-not $task) { throw 'Autostart belum dipasang.' }
        if ($task.State -eq 'Queued') { throw 'Tugas masih antre. Coba lagi setelah proses aplikasi mulai.' }
        if ($task.State -ne 'Running') {
            Write-Output "Tugas terjadwal tidak sedang berjalan ($($task.State)). Proses manual tidak disentuh."
            break
        }
        if ($PSCmdlet.ShouldProcess($taskName, 'Minta aplikasi terjadwal berhenti dengan aman')) {
            $python = Get-Launcher
            & $python -3 $runtimePath stop --owner $taskName
            if ($LASTEXITCODE -ne 0) { throw 'Aplikasi belum menerima permintaan berhenti. Cek Status dan log, lalu coba lagi.' }
            Write-Output 'Permintaan berhenti diterima. Tunggu sampai tugas tidak lagi Running. Autostart tetap aktif untuk login berikutnya.'
        }
    }
    'Status' {
        $task = Get-OwnedTask
        if (-not $task) {
            Write-Output 'Autostart belum dipasang untuk akun dan checkout ini.'
            break
        }
        $info = Get-ScheduledTaskInfo -TaskName $taskName -TaskPath $taskPath
        [pscustomobject]@{
            TaskName = $taskName
            SchedulerState = $task.State
            RequireCamera = ($task.Actions[0].Arguments -ceq $cameraArguments)
            LastRunTime = $info.LastRunTime
            LastTaskResult = $info.LastTaskResult
            Logs = $stateFolder
        }
        if ($task.State -eq 'Running') {
            $python = Get-Launcher
            & $python -3 $runtimePath status --owner $taskName
            if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        }
    }
    'Remove' {
        $task = Get-OwnedTask
        if (-not $task) { Write-Output 'Tidak ada tugas autostart yang perlu dihapus.'; break }
        if ($task.State -in @('Running', 'Queued')) {
            throw 'Tugas masih berjalan atau antre. Gunakan -Action Stop, lalu tunggu sampai selesai.'
        }
        if ($PSCmdlet.ShouldProcess($taskName, 'Hapus pendaftaran autostart saja')) {
            Unregister-ScheduledTask -TaskName $taskName -TaskPath $taskPath -Confirm:$false
            Write-Output 'Autostart dihapus. Database, konfigurasi dan log tidak dihapus.'
        }
    }
    'RunTask' {
        # Internal Task Scheduler action; always use the configured foreground runtime and the same user.
        $task = Get-OwnedTask
        if (-not $task -or $task.State -ne 'Running' -or
            ($task.Actions[0].Arguments -ceq $cameraArguments) -ne $RequireCamera.IsPresent) {
            throw 'RunTask hanya untuk aksi Task Scheduler yang terpasang dan sedang berjalan.'
        }
        if (-not $PSCmdlet.ShouldProcess($taskName, 'Jalankan runtime dan simpan log')) { break }

        $null = New-Item -ItemType Directory -Path $stateFolder -Force
        # Prevent a manually invoked RunTask or scheduling race from reopening active log files.
        $guard = [IO.File]::Open((Join-Path $stateFolder 'run.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
        try {
            foreach ($log in @($stdout, $stderr, $launcherLog)) {
                if (Test-Path -LiteralPath $log -PathType Leaf) {
                    Move-Item -LiteralPath $log -Destination "$log.previous" -Force
                }
            }
            Write-LaunchLog "Memulai runtime AI Edge ($Mode)."
            $python = Get-Launcher
            $pythonArguments = @('-3', '-u', ('"{0}"' -f $runtimePath), 'start', '--owner', $taskName)
            if ($RequireCamera) { $pythonArguments += '--require-camera' }
            $process = Start-Process -FilePath $python -ArgumentList $pythonArguments -WorkingDirectory $repoRoot -WindowStyle Hidden -RedirectStandardOutput $stdout -RedirectStandardError $stderr -Wait -PassThru
            Write-LaunchLog "Runtime berhenti (kode $($process.ExitCode))."
            exit $process.ExitCode
        } catch {
            # Keep the underlying exception out of logs; operator may inspect sanitized runtime logs.
            Write-LaunchLog 'Launcher gagal. Cek instalasi, izin akun, dan log stdout/stderr.'
            throw
        } finally {
            $guard.Dispose()
        }
    }
}