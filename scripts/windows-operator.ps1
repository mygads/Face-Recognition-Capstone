[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $root
if (-not (Get-Command py.exe -ErrorAction SilentlyContinue)) {
    throw 'Pasang Python 3.11+ dengan py launcher. Lihat README.md.'
}
Write-Host ''
Write-Host '=== PRESENSI LAB - PILIH PROFIL INSTALASI ==='
Write-Host '1. AI Edge (kamera dan inferensi lokal)'
Write-Host '2. AI Central (STB Gateway, Docker lokal)'
Write-Host '3. AI Web Central (kamera browser, Docker lokal)'
Write-Host '0. Keluar'
$profileChoice = Read-Host 'Pilih profil (1/2/3)'
if ($profileChoice -notin @('1','2','3')) { return }
if ($profileChoice -in @('2','3')) {
    $centralProfile = if ($profileChoice -eq '2') { 'central' } else { 'web-central' }
    $centralRuntime = Join-Path $PSScriptRoot 'windows-central-docker.py'
    Write-Host "Profil $centralProfile - Docker Desktop lokal, bukan server produksi."
    Write-Host '1. Setup pertama dan nyalakan'
    Write-Host '2. Nyalakan'
    Write-Host '3. Matikan (data dipertahankan)'
    Write-Host '4. Cek status'
    Write-Host '5. Restart'
    Write-Host '6. Aktifkan autostart Docker'
    Write-Host '7. Nonaktifkan autostart Docker'
    Write-Host '0. Keluar'
    $centralMenu = Read-Host 'Pilih menu'
    $actions = @{ '1'='setup'; '2'='start'; '3'='stop'; '4'='status'; '5'='restart'; '6'='autostart-on'; '7'='autostart-off' }
    if ($centralMenu -notin $actions.Keys) { return }
    & py -3 $centralRuntime $actions[$centralMenu] --profile $centralProfile
    exit $LASTEXITCODE
}
Write-Host '=== PRESENSI LAB - AI EDGE WINDOWS ==='

Write-Host '1. Tanpa Docker (PostgreSQL portable/lokal)'
Write-Host '2. Dengan Docker Desktop'
$selection = Read-Host 'Pilih mode (1/2)'
if ($selection -notin @('1','2')) { return }
$mode = if ($selection -eq '1') { 'Native' } else { 'Docker' }
$runtimeName = if ($mode -eq 'Native') { 'windows-native-edge.py' } else { 'windows-docker-edge.py' }
$runtime = Join-Path $PSScriptRoot $runtimeName
$scheduler = Join-Path $PSScriptRoot 'windows-native-edge-autostart.ps1'
Write-Host ''
Write-Host "Mode: $mode (lokal/loopback; bukan server produksi)"
Write-Host '1. Setup pertama dan nyalakan'
Write-Host '2. Nyalakan manual'
Write-Host '3. Matikan manual'
Write-Host '4. Cek status manual'
Write-Host '5. Nyalakan tanpa kamera (untuk pairing/penggantian)'
Write-Host '6. Pasangkan kamera'
Write-Host '7. Ganti perangkat yang sudah dicabut (arsip antrean)'
Write-Host '8. Pasang autostart setelah login'
Write-Host '9. Nyalakan melalui autostart'
Write-Host '10. Matikan melalui autostart'
Write-Host '11. Cek status autostart'
Write-Host '12. Hapus autostart (setelah berhenti)'
Write-Host '13. Restart manual'
Write-Host '0. Keluar'
$choice = Read-Host 'Pilih menu'
switch ($choice) {
    '1' {
        if ($mode -eq 'Native') { & py -3 $runtime setup --auto-postgres }
        else { & py -3 $runtime setup }
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & py -3 $runtime start
    }
    '2' { & py -3 $runtime start }
    '3' { & py -3 $runtime stop }
    '4' { & py -3 $runtime status }
    '5' { & py -3 $runtime start --without-camera }
    { $_ -in @('6','7') } {
        $bundle = (Read-Host 'Path file bundle perangkat (rahasia)').Trim('"')
        if (-not (Test-Path -LiteralPath $bundle -PathType Leaf)) { throw 'Bundle tidak ditemukan.' }
        if ($choice -eq '7') {
            Write-Warning 'Pastikan perangkat lama sudah dicabut di dashboard. Antrean lama tidak akan terkirim melalui perangkat baru.'
            if ($mode -eq 'Native') {
                $old = Read-Host 'Ketik UUID lengkap perangkat lama'
                if ($old -notmatch '^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$') { throw 'UUID tidak valid.' }
                & py -3 $runtime camera-setup --bundle $bundle --replace-revoked-device $old
            } else { & py -3 $runtime camera-setup --bundle $bundle --replace-revoked-device }
        } else { & py -3 $runtime camera-setup --bundle $bundle }
    }
    '8' {
        $required = (Read-Host 'Wajibkan kamera siap saat autostart? [y/N]') -in @('y','Y')
        & $scheduler -Mode $mode -Action Install -RequireCamera:$required
    }
    '9' { & $scheduler -Mode $mode -Action Start }
    '10' { & $scheduler -Mode $mode -Action Stop }
    '11' { & $scheduler -Mode $mode -Action Status }
    '12' { & $scheduler -Mode $mode -Action Remove }
    '13' {
        & py -3 $runtime stop
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        & py -3 $runtime start
    }
    '0' { return }
    default { throw 'Pilihan tidak dikenal.' }
}
if ($LASTEXITCODE) { exit $LASTEXITCODE }
