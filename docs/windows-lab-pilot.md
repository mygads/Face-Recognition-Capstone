# Pilot AI Edge di Windows

Panduan ini untuk **PC lab yang diawasi operator**, dengan Core API sudah disiapkan secara terpisah. Bukan persetujuan produksi, instal massal, atau presensi wajah otomatis. Untuk menjalankan server development di Windows, ikuti [README](../README.md#3-mulai-dari-clone-github); itu berbeda dari memasang agent di PC kamera.

## 1. Sebelum memasang

- Siapkan satu perangkat profil **AI Edge** untuk satu PC dan satu lab. Catat UUID, lab, versi rilis, origin HTTPS Core API, dan akun Windows operator yang akan menjalankannya. Jangan gunakan ulang UUID antar-PC.
- Ambil source dari rilis/commit yang disetujui, verifikasi integritas paket, lalu buka root checkout tersebut. Hindari menjalankan skrip dari branch bergerak atau menyalin token ke perintah, chat, tiket, tangkapan layar, atau log.
- Simpan bundle perangkat dari halaman **Perangkat** sebagai berkas rahasia dengan akses terbatas. Pisahkan folder program dari konfigurasi, token, dan antrean. Cek ulang izin direktori; jangan mengandalkan asumsi bahwa izin yang sudah ada otomatis bersih.
- Rekam kamera/index yang benar, versi model, resolusi aktual, status antrean, dan prosedur manual untuk lab. Jangan memindahkan antrean lama ketika mengganti UUID. Tutup sesi, selesaikan dan rekonsiliasi antrean, lalu pisahkan state per perangkat.
- Default awal untuk pilot: DirectShow **640×480 @ 30 FPS** dan detektor sampai 640 px. Di PC uji, 640×480 tercapai sekitar 29,9 FPS; 720p sekitar 9,8 FPS. Ini hasil satu host, bukan jaminan untuk kamera lab yang berbeda. Pilih kamera RGB, fokus di posisi siswa, cahaya merata dari depan, dan hindari cahaya kuat di belakang.

Setelah membuka root checkout, jalankan pemeriksaan dasar **tanpa menyalakan kamera**:

```powershell
& .\scripts\check-windows-pilot.ps1 -CoreOrigin 'https://presensi.example.sch.id' -WebOrigin 'https://presensi.example.sch.id' -ExpectedCommit '<SHA-40-karakter>'
```

Ganti origin dan SHA contoh dengan nilai yang disetujui. Pemeriksaan ini melaporkan HTTP, commit, kebersihan checkout, dan inventaris kamera tanpa membuka webcam. Core harus menjawab HTTP 200 dengan JSON `status: ok` di `/api/v1/health`; HTTP 200 dari halaman HTML proxy tidak lulus. Cek web hanya membuktikan halaman login terjangkau, bukan bahwa autentikasi berfungsi. Jika `-ExpectedCommit` diberikan, pemeriksaan dasar gagal bila commit tidak cocok, perubahan tracked atau file untracked yang tidak diabaikan masih ada, atau status Git tidak dapat dibaca. Tanpa `-ExpectedCommit`, hasil Git bersifat diagnostik dan tidak memverifikasi rilis. Hasil lulus bukan bukti kamera bisa mengambil gambar, perangkat Online, installer/rollback bekerja, atau presensi otomatis siap. `-SkipCameraInventory` hanya untuk VM/headless dan berarti kamera belum diperiksa.

## 2. Jalankan dari salinan rilis uji

Dari root checkout yang sudah dipilih dan diverifikasi, jalankan pada **PC atau VM pilot**:

```powershell
& .\scripts\bootstrap-camera-device.ps1 -UseWorkingCopy -BundlePath 'C:\path\device-setup.json'
```

Perintah tersebut memakai bundle untuk konfigurasi dan menjalankan agent secara foreground. Prasyarat Windows mungkin membutuhkan tindakan operator. Ini **bukan** service yang otomatis aktif setelah reboot, bukan installer produksi yang terisolasi dari rilis aktif, dan bukan cara untuk mengganti PC yang sedang dipakai. Jangan memasang ulang saat praktikum berlangsung. Setelah bundle tidak dibutuhkan, tangani sesuai kebijakan retensi rahasia sekolah; berkas unduhan asli tidak otomatis dihapus.

Bootstrap memeriksa kredensial ke Core sebelum menulis konfigurasi lokal.
Batas tunggu koneksi (dan jeda tanpa data pada PowerShell yang mendukungnya)
adalah 15 detik secara default, bukan batas total instalasi. Jika gagal,
periksa origin, jaringan dan status token. Untuk uji, opsi
`-CoreProbeTimeoutSeconds` menerima 1–60 detik.

### Verifikasi kepercayaan HTTPS Core

Lulusnya pemeriksaan HTTPS PowerShell atau login Chrome tidak membuktikan
bahwa agent Python/HTTPX mempercayai sertifikat origin Core yang sama.
Lakukan pemeriksaan bootstrap dan jalankan agent dengan akun operator yang
akan dipakai di lab. Jika sekolah memakai CA internal, gunakan browser dan
PowerShell dengan kebijakan kepercayaan sekolah, dan gunakan bundel CA PEM
yang disetujui untuk proses agent via
[`SSL_CERT_FILE`](https://www.python-httpx.org/environment_variables/#ssl_cert_file).
Atur variabel hanya pada proses peluncuran agent (atau lingkungan akun
peluncur yang dibatasi pada proses itu), bukan secara global. Bundel tersebut
**menggantikan**, bukan menambah, file CA bawaan HTTPX; sertakan seluruh root
yang diperlukan untuk endpoint yang dihubungi agent. Pertahankan verifikasi
TLS dan nama host. Jangan memakai opsi yang melewati validasi sertifikat
atau mengganti HTTPS dengan HTTP untuk mengatasi kegagalan.

Periksa heartbeat dari agent dengan hostname Core yang disetujui sebelum
menilai kamera. Bila sambungan TLS gagal, periksa nama host, rantai
sertifikat, dan sumber CA di proses agent. Ini masalah koneksi, bukan
bukti kamera atau model rusak. Bukti aktual tetap memerlukan uji pada
perangkat dan jaringan lab.

## 3. Verifikasi sebelum sesi

| Pemeriksaan | Siap bila | Jika gagal |
|---|---|---|
| Perangkat | Lab dan UUID benar, agent Online, API dan heartbeat sehat | Cek origin, hak akses, jaringan, dan status token. Jangan tampilkan token. |
| Preview | Dibuka di PC yang sama, kamera RGB benar, gambar bergerak dan segar | Cek agent, port loopback, izin Windows, kamera yang sedang dipakai app lain. Jangan menganggap JPEG lama sebagai live. |
| Pendaftaran | Kelas/siswa benar, wajah cukup besar dan tajam, operator meninjau hasil dan mengonfirmasi secara eksplisit | Jangan lanjut bila target salah; periksa template yang sudah aktif dan cabut dengan alasan tercatat bila diperlukan. Jangan mengulang upload tanpa mengecek hasil pertama. |
| Kiosk | Pilih lab/perangkat yang benar, masuk dengan PIN yang sah, buka layar penuh; fungsi manual terbukti | Tampilkan status benar (menyambung/polling/usang). Kiosk tidak boleh menyatakan hadir sebelum Core API mengonfirmasi. |
| Kamera | Agent adalah satu-satunya pemilik kamera saat mode lab | Browser kiosk/preview membaca stream agent. Jangan membuka alat diagnosis native lain bersamaan. |
| Presensi wajah | Hanya setelah kalibrasi representatif, cek keaslian dan uji kamera→API→kiosk lulus | Gunakan presensi manual yang dicatat operator. Galeri sesi butuh minimal dua identitas berbeda, bukan dua foto orang yang sama. |

### Jika antrean lokal penuh

Cek status kapasitas di **Perangkat**. `Usang` berarti laporan kapasitas
terakhir telah melewati batas waktu heartbeat; `Tidak diketahui` berarti belum
ada laporan kapasitas yang kompatibel, misalnya agent lama hanya melaporkan
jumlah event. Jangan anggap kedua status itu berarti antrean tersedia.

Jika kapasitas penuh, log agent menampilkan `event_queue_full`, atau kiosk belum
mendapat konfirmasi dari Core, jangan menyatakan siswa sudah hadir. Event yang gagal
masuk antrean belum tersimpan; percobaan ulang hanya mungkin jika masih ada
frame yang cocok dan sesi masih memenuhi syarat. Catat waktu dan siswa lewat
prosedur manual yang disetujui. Cek daftar siswa di **Sesi Presensi** sebelum
memasukkan koreksi manual. Jika Core tidak dapat diakses, catat sementara dan
cocokkan setelah koneksi pulih agar tidak mencatat dua kali. Jangan hapus
antrean SQLite untuk mempercepat pemulihan.

## 4. Target dan uji lapangan

Target awal p95, **bukan hasil produksi**: pendaftaran sampai tersimpan ≤12 detik pada kondisi normal tanpa pengambilan ulang; preview frame segar pertama ≤2 detik setelah agent siap; kamera sampai presensi terkonfirmasi di kiosk ≤3 detik pada koneksi sehat. Untuk pendaftaran dua tahap, catat waktu review, waktu operator meninjau, dan waktu confirm secara terpisah; API mengevaluasi frame lagi saat confirm, sehingga target lama harus diukur ulang. Pisahkan juga waktu membuka halaman, baca frame, pengenalan, commit API, dan tampilan kiosk. Jalankan percobaan kamera tanpa viewer, kiosk saja, lalu kiosk + preview. Ulangi saat lampu berbeda, jaringan putus, kamera dicabut, reboot, dan operator berganti.

### Verifikasi jalur pembaruan kios melalui proxy

Pada lingkungan uji dengan hostname HTTPS dan reverse proxy yang sama dengan
rencana lab, lihat panel **Network** saat kios aktif. Pastikan
`/api/v1/kiosk-display/stream` (atau `/api/v1/display/stream` untuk mode lab)
memberi tipe `text/event-stream`, dan satu pembaruan uji segera tampil ketika
stream tetap terbuka. Jika pembaruan baru muncul bersama-sama, periksa
apakah proxy menahan aliran atau mengabaikan `X-Accel-Buffering: no`.
Jangan salin header autentikasi, PIN, atau ekspor HAR berisi kredensial.

Ulangi dengan jalur SSE sengaja tidak tersedia **di lab uji terisolasi**.
Pastikan indikator cadangan tampil, polling masih menampilkan data Core,
dan mode langsung kembali ketika SSE pulih. Ukur publikasi→tampilan secara
terpisah dari pengenalan. Pada simulasi loopback (36 pembaruan per jalur,
response delay 80 ms), p95 SSE sekitar 0,10 detik dan polling sekitar
4,81 detik. Angka ini bukan target lab terverifikasi. Pertahankan interval
polling sebelum kapasitas Core diukur dengan jumlah kios yang direncanakan.

Jangan melonggarkan cek kualitas, kecocokan, jumlah frame yang sepakat atau keaslian untuk mengejar target. Bila salah mengenali, mencatat dua kali, salah lab, atau menampilkan sukses tanpa catatan server, hentikan otomatis dan pakai manual sambil menyelidiki. Ikuti [protokol pengujian](pengujian.md).

## 5. Backup, pemulihan, dan syarat peluncuran

- Simpan versi program/vendor model dan konfigurasi yang dipakai. Simpan token dan antrean secara terpisah dengan izin terbatas; tidak dicetak. Backup Core DB dengan enkripsi, masa retensi yang disepakati, serta keyring yang cocok, lalu pulihkan ke DB **terpisah** untuk uji. Jangan hapus volume Docker, antrean, atau data lama hanya demi rollback kode.
- Setup mempertahankan antrean hanya jika UUID, profil, dan origin Core API (skema, host, port) sama. Jika pindah server, selesaikan antrean memakai server dan kredensial lama, lalu arsipkan atau gunakan instalasi terpisah. UUID yang kebetulan sama di DB hasil clone bukan izin memindahkan antrean. Pemeriksaan ini tidak mendeteksi penggantian DB di balik origin yang tetap sama.
- Token lama mungkin tidak berlaku jika sudah dirotasi server. Jangan menganggap memulihkan file lokal menghidupkan token lama. Verifikasi identitas, kesehatan, dan antrean sebelum menyatakan rollback berhasil.
- Sebelum peluncuran, buktikan pada Windows lab bersih: satu alur pasang, ulang pasang, upgrade gagal tanpa merusak versi aktif, rollback dengan event yang masih antre, reboot, akses kamera oleh akun terbatas, dan pemulihan DB/backup. Uji patch kode (apply → reverse) saja tidak membuktikan rollback installer, pemulihan listrik putus, atau failover produksi.
- Gunakan [gerbang rilis AI Edge](ai-edge-release-gate.md) untuk membedakan hasil uji software dari verifikasi pemulihan Windows dan kamera lab. Validasi pendaftaran dua tahap, retensi/backup biometrik, dan liveness di kondisi lab tetap perlu sign-off operasional. Lihat [deployment](deployment.md) dan [panduan kamera](camera-usage.md).

### Pulihkan aktivasi config dan token yang terputus

Hentikan agent dan installer lama terlebih dahulu. Jalankan helper dari versi
kode yang mendukung recovery, dengan path config dan token yang sama persis
seperti sebelumnya:

```powershell
& $venvPython .\scripts\apply_device_setup.py --config $configPath --token-file $tokenPath --recover-only
```

Installer juga menjalankan cek ini sebelum meminta persetujuan untuk
mengganti token. Recovery tanpa bundle mempertahankan dua file baru jika
keduanya sudah lengkap, atau mengembalikan config lama jika token masih lama.
Outbox tidak dibaca atau dipindah. Jika file sudah berbeda dari catatan
aktivasi, recovery berhenti: simpan file dan jurnal untuk diperiksa, jangan
hapus penanda agar agent dipaksa start. Setelah recovery, periksa status,
pairing, dan kredensial; token lama mungkin sudah tidak diterima Core.
Pengujian penghentian proses bukan uji putus listrik dan tidak membalikkan
perubahan versi repo, Python, venv, model, atau rotasi token di server.

### Simpan versi program terpisah (pilot, opsional)

Jangan pakai bootstrap lama untuk uji rollback versi: bootstrap tersebut masih
mengubah checkout/venv lama. Untuk pilot terisolasi, gunakan helper yang
tersimpan di luar slot rilis. Sediakan sebuah clone lokal yang sudah diverifikasi,
config AI_EDGE pilot yang valid (token dan model di luar folder rilis),
dan hentikan seluruh agent lama yang memakai config itu saat beralih.

Launcher perlu PyYAML **sebelum** perintah `stage` membuat venv slot.
Pada mesin baru, buat satu venv alat terpisah dan instal PyYAML melalui
sumber paket yang disetujui (contoh di bawah memakai wheelhouse lokal).
Jalankan semua perintah launcher, termasuk rollback, dengan Python alat
ini; jangan pakai Python global atau Python dari direktori slot.

Siapkan wheelhouse dengan wheel untuk versi/ABI Python dan arsitektur Windows
target (misalnya x64), termasuk PyYAML, NumPy, OpenCV, semua dependensi transitif,
serta dependensi build `pyproject.toml` seperti `setuptools>=69`. Dapatkan dari
sumber dan versi yang disetujui; simpan daftar versi dan checksum untuk pilot.
Gunakan clone Git lokal lengkap, bukan checkout parsial yang perlu mengambil objek.

```powershell
$toolsVenv = 'C:\path\to\release-tools'
$approvedWheelhouse = 'C:\path\to\approved-wheelhouse'
py -3 -m venv $toolsVenv
if ($LASTEXITCODE -ne 0) { throw 'Venv launcher tidak berhasil dibuat.' }
$toolsPython = Join-Path $toolsVenv 'Scripts\python.exe'
$wheelhousePath = (Resolve-Path -LiteralPath $approvedWheelhouse -ErrorAction Stop).ProviderPath
if (-not (Test-Path -LiteralPath $wheelhousePath -PathType Container)) { throw 'Wheelhouse tidak ditemukan.' }
$wheelhouseUri = ([Uri]::new($wheelhousePath, [UriKind]::Absolute)).AbsoluteUri

$releaseRoot = 'C:\path\to\isolated-release-store'
$sharedConfig = 'C:\path\to\pilot-config\edge-agent.yaml'
$approvedCommit = '<40 karakter SHA commit yang disetujui>'
$pipSettings = @{
  PIP_CONFIG_FILE = 'nul'
  PIP_NO_INDEX = '1'
  PIP_FIND_LINKS = $wheelhouseUri
  PIP_NO_CACHE_DIR = '1'
  PIP_DISABLE_PIP_VERSION_CHECK = '1'
}
$priorPip = @{}
foreach ($key in $pipSettings.Keys) {
  $priorPip[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
}
try {
  foreach ($key in $pipSettings.Keys) {
    [Environment]::SetEnvironmentVariable($key, $pipSettings[$key], 'Process')
  }
  & $toolsPython -m pip install 'PyYAML>=6,<7'
  if ($LASTEXITCODE -ne 0) { throw 'Prasyarat launcher tidak berhasil dipasang.' }
  & $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig stage $approvedCommit --source 'C:\path\to\approved-local-clone'
  if ($LASTEXITCODE -ne 0) { throw 'Stage gagal; jangan lanjut ke aktivasi.' }
} finally {
  foreach ($key in $priorPip.Keys) {
    if ($null -eq $priorPip[$key]) {
      Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue
    } else {
      [Environment]::SetEnvironmentVariable($key, $priorPip[$key], 'Process')
    }
  }
}
& $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig activate $approvedCommit
if ($LASTEXITCODE -ne 0) { throw 'Aktivasi gagal; jangan jalankan kandidat ini.' }
& $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig inspect
if ($LASTEXITCODE -ne 0) { throw 'Pointer rilis tidak dapat diperiksa.' }
& $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig run
```

- Setiap slot menyimpan clone pada commit tepat dan venv sendiri, bukan
  instalasi editable. `stage` memasang dependensi Python di slot baru dan
  membuat penanda siap hanya setelah CLI dan impor native NumPy/OpenCV
  dari venv slot baru lulus. Pemeriksaan ini tidak membuka kamera atau memuat
  file model. Pengaturan pip untuk proses di atas diwarisi oleh pip di dalam
  slot, termasuk build isolation, dan dipulihkan setelah `stage`. URI absolut
  menjaga path wheelhouse dengan spasi tetap sebagai satu lokasi.
  Jika wheel kurang, lengkapi dari sumber yang disetujui sebelum mencoba lagi.
  `PIP_NO_INDEX` menonaktifkan pencarian indeks, bukan memblokir URL langsung
  dalam metadata dependensi. Periksa metadata dan tutup akses jaringan keluar
  saat membuktikan staging benar-benar offline di mesin uji, bukan pada host
  aktif. Aktivasi berikutnya tetap memerlukan akses ke Core pilot.
  Instalasi offline lengkap masih harus dibuktikan di Windows target.
  Launcher menolak slot dengan `pyvenv.cfg` yang diarahkan ke lokasi lain
  atau tanpa tepat satu `include-system-site-packages = false`; jangan
  gunakan `--system-site-packages` atau menyambungkan slot ke venv host.
  Jika pemeriksaan ini gagal, siapkan ulang slot dari clone yang disetujui,
  tanpa mengubah slot yang sedang aktif. Pemeriksaan ini bukan verifikasi
  bahwa seluruh paket atau interpreter memiliki provenance yang sama.
- `activate` beralih hanya jika checkout bersih, venv siap, dan konfigurasi
  runtime lolos smoke health **tanpa kamera**. Probe Core memakai
  `/api/v1/health` tanpa token dan membutuhkan HTTP 200 JSON dengan
  `status: ok`, bukan redirect atau halaman web. Ini tidak membuktikan
  koneksi database, kredensial perangkat, daftar sesi/galeri, atau liveness.
- Jika penerimaan Windows gagal, pertahankan presensi manual dan hentikan
  launcher serta agent rilis gagal secara normal. Catat SHA sebelumnya yang
  disetujui dari catatan rilis, lalu pakai interpreter, `--root`, dan `--config`
  yang sama:

  ```powershell
  $expectedPreviousCommit = '<40 karakter SHA rilis sebelumnya yang disetujui>'
  if ($expectedPreviousCommit -cnotmatch '\A[0-9a-f]{40}\z') { throw 'Isi SHA rilis sebelumnya dengan 40 karakter heksadesimal huruf kecil.' }
  $beforeJson = & $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig inspect
  if ($LASTEXITCODE -ne 0) { throw 'Pointer rilis tidak dapat diperiksa sebelum rollback.' }
  $before = $beforeJson | ConvertFrom-Json -ErrorAction Stop
  if ($before.previous -cne $expectedPreviousCommit) { throw 'SHA rilis sebelumnya tidak sesuai; jangan ubah pointer.' }
  & $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig rollback --expected-previous $expectedPreviousCommit
  if ($LASTEXITCODE -ne 0) { throw 'Rollback tidak berhasil; pertahankan presensi manual.' }
  $selectionJson = & $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig inspect
  if ($LASTEXITCODE -ne 0) { throw 'Pointer rilis tidak dapat diperiksa.' }
  $selection = $selectionJson | ConvertFrom-Json -ErrorAction Stop
  if ($selection.active -cne $expectedPreviousCommit) { throw 'SHA rilis aktif tidak sesuai; jangan jalankan agen.' }
  & $toolsPython scripts/manage_edge_release.py --root $releaseRoot --config $sharedConfig run
  if ($LASTEXITCODE -ne 0) { throw 'Agen berhenti dengan error; pertahankan presensi manual.' }
  ```

  `inspect` hanya membaca pilihan versi. `rollback --expected-previous`
  memeriksa kembali SHA yang sama di bawah kunci sebelum memeriksa slot
  atau mengubah pointer. Jalankan langkah ini dengan satu operator; jika
  helper tidak mengenal opsi tersebut, hentikan dan gunakan helper yang
  mendukungnya, jangan ulangi tanpa guard. Keduanya tidak menyalakan agent.
  Saat `run` masih berjalan,
  verifikasi dari perangkat operator lain bahwa Core menerima heartbeat terbaru
  untuk perangkat yang benar, preview menunjukkan kamera yang dipilih, dan
  event sintetis yang sudah mengantre muncul tepat sekali di Core. Jangan lanjut
  ke kiosk jika salah satu pemeriksaan gagal; jangan ulangi `rollback` secara
  otomatis karena slot sebelumnya sekarang menunjuk ke rilis yang baru ditinggalkan.
  `run` memegang kunci
  selama proses launcher hidup. Proses agent sendiri memegang kunci config
  sampai berhenti. Bila launcher mati paksa tetapi agent lama masih hidup,
  aktivasi, rollback, dan start agent kedua akan ditolak. Lepas kunci dengan
  menghentikan agent lama secara normal; jangan menghapus file lock.
  Jangan menjalankan agent langsung di luar launcher ketika berpindah versi.
  Ini bukan supervisor Windows dan tidak otomatis membunuh proses agent.
- Helper tidak menulis config, token, model, atau outbox. `activate`,
  `rollback`, dan `run` menolak `runtime.outbox_path` yang mengarah ke
  dalam release store. Jika ditolak, jangan pindah/hapus SQLite atau sidecar
  ketika agent berjalan; hentikan agent dan cocokkan lokasi state sebelum
  melanjutkan. Gunakan path absolut di luar store agar tidak mengikuti
  checkout, dan gunakan model checksum-terverifikasi
  yang sama pada kedua versi. Rollback program **bukan** rollback schema,
  template, model, token server, atau migrasi DB. Uji kompatibilitas bersama
  terlebih dahulu, terutama bila rilis mengubah format state.
- Jika `stage` putus, slot yang belum siap tetap tidak dapat diaktifkan.
  Periksa lalu arsipkan direktori slot yang tidak lengkap sebelum mencoba
  ulang. Jangan hapus slot aktif atau slot rollback, dan jangan bersihkan
  direktori state/SQLite sebagai bagian dari rollback.

### Pisahkan stack server UAT

Folder Git terpisah saja tidak memisahkan database. Compose memakai nama proyek default `presensi-dev`; dua checkout pada Docker Engine yang sama bisa menunjuk ke stack dan volume Postgres yang sama. Untuk uji server atau rollback gunakan **nama proyek Compose eksplisit**, berkas env UAT sendiri, port yang berbeda dan hanya bind ke loopback. Jangan gunakan `dev.py dev-up` tanpa pemisahan tersebut saat ada stack lain.

Gunakan checkout UAT terpisah. `dev.py` selalu membaca atau menyiapkan `.env` di
root checkout dan tidak memiliki flag `--env-file`. Jangan memvalidasi dengan
berkas env lain lalu memulai stack dengan `dev.py`. Jangan salin rahasia atau data
produksi ke checkout UAT. Gunakan shell baru tanpa override konfigurasi stack lain.

Salin `.env.example` menjadi `.env` di checkout UAT. Isi `POSTGRES_PASSWORD`
dengan nilai acak khusus UAT sebelum validasi Compose; `dev.py` mengisi
`JWT_SECRET`, `PRESENSI_AI_CONFIG_SYNC_TOKEN`, dan `PRESENSI_FACE_TEMPLATE_KEYS`
bila kosong. Jangan gunakan rahasia produksi. Atur
`POSTGRES_PORT=15432`, `API_PORT=18000`, dan `WEB_PORT=15173` (contoh; pastikan
port kosong). Dari root checkout yang sama, jalankan:

```powershell
docker compose -p presensi-uat --profile web-container config --quiet
if ($LASTEXITCODE -ne 0) { throw "Konfigurasi Compose UAT tidak lulus." }
# Sebelum melanjutkan, verifikasi nama proyek, volume, dan mapping port UAT.
py -3 scripts/dev.py dev-up --compose-project presensi-uat --web-container
if ($LASTEXITCODE -ne 0) { throw "Stack UAT belum siap." }
```

Di Bash, ganti `py -3` dengan `python3` dan hentikan bila perintah gagal. `dev-up` menjalankan migrasi,
bootstrap, dan pemeriksaan kesehatan. Jika lulus, buka `http://127.0.0.1:15173`.
Profil `web-container` memakai port web `.env` dan proxy internal
`http://api:8000` pada proyek Compose UAT. Jangan gunakan `--central` untuk UAT
AI Edge. Jika menjalankan Vite di host alih-alih dalam Compose, hilangkan flag
`--web-container`, gunakan `npm --prefix apps/web ci`, lalu jalankan
`npm --prefix apps/web run dev -- --port 15173` dengan variabel proses
`API_PROXY_TARGET=http://127.0.0.1:18000`. Di PowerShell, gunakan `npm.cmd` untuk kedua perintah npm tersebut.
Untuk Vite host, `WEB_PORT` di
`.env` tidak mengubah port dan `start-local.py` tetap memakai port bawaan 5173.

Jika batas tunggu Compose habis pada startup pertama, periksa proyek UAT yang
sama. Ganti `presensi-uat` bila memulai dengan nama proyek lain:

```powershell
docker compose -p presensi-uat --profile web-container ps
docker compose -p presensi-uat --profile web-container logs --tail 50 web
```

Bila database dan API sehat tetapi log web masih menunjukkan `npm ci`, web
belum siap. Periksa kembali sampai status web sehat atau log menunjukkan
kegagalan yang bisa ditangani. Bila memilih Vite host, hentikan hanya layanan web
dengan `docker compose -p presensi-uat --profile web-container stop web`.
Lanjutkan dengan perintah npm dan target proxy di atas tanpa mengulang
`dev-up` atau menghapus volume. Jika database atau API tidak sehat, bereskan
masalah itu sebelum berpindah ke Vite host.

Setelah halaman login terbuka pada port web, cek `/api/v1/health` lewat port
yang sama (HTTP 200, JSON `status: ok`) dan coba masuk dengan akun UAT
sintetis. Status Vite siap saja belum membuktikan proxy atau login berfungsi.

Verifikasi dari UI bahwa penanda data sintetis UAT terlihat dan penanda
stack kontrol tidak terlihat sebelum uji migrasi lanjutan atau pemulihan data.

Untuk berhenti, tekan Ctrl+C jika memakai Vite host, lalu jalankan
`py -3 scripts/dev.py dev-down --compose-project presensi-uat` (atau `python3`).
Pakai nama dan volume yang sama saat restart pilot yang sama. Uji restore ke database
terpisah dan pastikan penanda UAT dan kontrol tetap terjaga; jangan gunakan
`down -v` pada volume yang perlu dipertahankan.

## 6. Kontrak pendaftaran dan upgrade

### Kamera HP untuk pendaftaran

Buka URL aplikasi sekolah yang memakai **HTTPS valid** di Chrome Android,
masuk dengan akun yang berhak mendaftarkan siswa, lalu pilih
**Kamera perangkat ini** dan izinkan kamera situs. URL HTTP pada IP LAN
seperti `http://192.168.x.x:5173` bukan cara mengaktifkan kamera HP.
`localhost` di HP berarti HP itu sendiri, bukan PC lab. Pada origin
non-loopback, kamera perangkat dipilih otomatis dan opsi agent dinonaktifkan.

Browser meminta kamera depan tanpa mikrofon. Tombol ambil gambar baru aktif
setelah frame video tersedia; jika izin ditolak atau kamera terputus, periksa
izin lalu muat ulang preview. MediaPipe di HP memberi panduan visual saja.
Review dan konfirmasi tetap memakai Core API, jadi HP harus bisa menjangkau
server aplikasi dan pengguna harus mengonfirmasi identitas. Tidak perlu
membuka port atau memberi akses ke agent PC lab. Pendaftaran lewat HP tidak
mengubah kamera kiosk yang dipakai untuk presensi harian.

Jika Chrome ditinggalkan (mis. pindah aplikasi atau tab), preview kamera
perangkat berhenti dan tinjauan yang belum dikonfirmasi dibuang. Saat kembali,
periksa identitas lagi sebelum mengambil gambar baru. Jika konfirmasi sudah
dikirim, periksa status siswa, jangan menganggapnya gagal dan jangan
mengirim ulang foto. Ini tidak mengubah preview dari agent PC lab.

Membuka rincian acuan yang sudah aktif tidak menyalakan kamera perangkat.
Jika stream kamera kehilangan gambar saat sedang memotret, proses
dibatalkan; tunggu preview kembali bergerak dan periksa identitas lagi.

Untuk staging sekolah, sajikan build web dan teruskan `/api/` ke Core API
pada **origin HTTPS yang sama** (skema, nama host, dan port yang sama).
Gunakan nama host yang dapat diakses dari Wi-Fi lab dan sertifikat yang
dipercaya HP tanpa melewati peringatan Chrome. Uji dari origin itu dengan
akun dan data uji: halaman login, daftar kelas, preview, review tanpa
simpan, dan konfirmasi eksplisit. Pengujian browser emulasi dan CA uji
sementara tidak menggantikan validasi DNS jaringan, sertifikat, izin
kamera, atau kebijakan perangkat di HP sesungguhnya.

- Pemilih kelas mengambil semua halaman kelas aktif sesuai hak operator. **Sinkron Master** mempertahankan kelas aktif yang masih tersedia dan memuat ulang daftar siswanya. Jika kelas lama sudah tidak tersedia, pilih kelas baru secara eksplisit; layar tidak memindahkan siswa diam-diam. Bila pembacaan gagal, UI menampilkan langkah mencoba kembali, bukan menyatakan kelas kosong. Setelah sinkronisasi, konfirmasi identitas harus diulang sebelum pengambilan gambar.
- Operator memilih siswa dan meninjau hasil tangkapan. Review tidak mengaktifkan acuan. Konfirmasi eksplisit baru dapat mengaktifkan acuan yang lolos. Batal sebelum konfirmasi tidak menyimpan acuan. Setelah konfirmasi, pembatalan acuan yang sudah aktif dilakukan lewat pencabutan beralasan.
- Web memegang tangkapan sementara hanya selama alur berjalan. Untuk mode agent, versi web dan agent harus sama-sama mendukung nomor urut frame. Empat tangkapan harus berasal dari empat nomor urut yang naik dalam sesi preview yang sama. Perbarui agent bila nomor urut tidak tersedia; jangan mengganti tangkapan dengan foto lama. Kamera browser tidak memakai header agent.
- Peringatan kemiripan bersifat umum. Pemeriksaan tetap menilai kandidat yang layak, tetapi nama, NIS, ID, skor, atau daftar kandidat tidak dikirim ke UI. Bukti review berlaku 10 menit. Jika koneksi terputus setelah confirm, gunakan tangkapan dan bukti yang sama selama masih berlaku; API tidak membuat batch kedua. Setelah habis, cek status acuan sebelum mengambil ulang. Jika pengecekan status tersendat, pilih **Kembali ke daftar siswa** untuk membatalkan permintaan baca. Tindakan itu bukan pembatalan penyimpanan awal.
- Jika acuan sudah diaktifkan operator lain, pendaftaran tidak ditimpa. Layar memeriksa status siswa yang sama tanpa memotret atau mengirim ulang. Bila status belum bisa dibaca, gunakan **Periksa status siswa**.
- Jika database tidak dapat memastikan hasil transaksi konfirmasi, API mengembalikan status sementara; gunakan bukti review yang sama untuk memeriksa konfirmasi, bukan mengambil foto baru. Pengiriman ulang yang sah tidak membuat batch baru bila transaksi pertama sudah tercatat.
- Batas waktu browser pada baca status, review, dan konfirmasi mencakup isi respons JSON sampai selesai, bukan hanya header. Jika konfirmasi sudah dikirim tetapi respons terputus atau habis waktu, UI tidak menyatakan sukses atau gagal, dan tidak mengirim ulang otomatis. Pilih **Coba lagi konfirmasi yang sama** selama bukti masih berlaku, atau **Periksa status tanpa kirim ulang** untuk membuang tangkapan sementara dan hanya membaca status siswa yang sama. Membaca status tidak membatalkan transaksi yang sudah dikirim. Jalur SSE kiosk tidak memakai batas waktu ini.
- Pendaftaran dua tahap memakai beberapa permintaan per siswa. Batas standar 10 permintaan pendaftaran per operator dalam jendela 60 detik juga mencakup beberapa bacaan terkait (misalnya daftar status kelas dan template wajah). Jika muncul 429, beri jeda satu menit sebelum mencoba lagi; Core tidak menyediakan header `Retry-After` untuk batas pendaftaran ini. Jangan mengirim ulang bertubi-tubi. Ukur kapasitas antrean siswa di pilot sebelum mengubah batas bersama pengelola.
- Jadwalkan upgrade Core API, frontend, dan agent secara terkoordinasi. Semua replika API harus memakai rahasia penandatangan yang sama sesuai konfigurasi deployment. Klien lama yang hanya melakukan POST sekali tidak boleh mengaktifkan acuan tanpa review dan konfirmasi. Pertahankan fallback manual selama upgrade, uji ulang pendaftaran, preview, kiosk, lalu deployment/rollback dengan antrean. Ini bukan klaim siap produksi.
