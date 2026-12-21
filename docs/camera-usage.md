# Kamera dan model lokal

Panduan ini berfokus pada kamera native AI_EDGE. Catatan STB hanya untuk pengembangan di luar capstone. Untuk kamera
HP/laptop pada AI_WEB_CENTRAL, gunakan [panduan Web Central](ai-web-central.md);
browser membuka kamera sendiri dan AI Service memproses inferensi di server.

Untuk pembagian konfigurasi AI_EDGE/STB, pengaturan mana yang dapat diubah,
dan batas dashboard saat ini, lihat [panduan konfigurasi device](architecture/perangkat-dan-konfigurasi.md).

Panduan ini membedakan tiga hal yang sering terlihat sama: kamera di halaman
enrollment browser, kamera untuk pengenalan saat presensi, utility kalibrasi,
dan preview operasional lokal. Edge-agent menyediakan satu preview loopback yang
bisa dibuka dashboard ADMIN/LABORANT pada host AI_EDGE. Live video tidak dikirim
ke dashboard guru/komputer lain.

## Satu kamera satu pemilik (PC lab)

Di PC lab yang sama, hanya agent yang membuka kamera fisik (`OpenCVCamera`).
Browser kiosk dan enrollment mode lab tidak memakai `getUserMedia`. Keduanya
membaca preview MJPEG dari `GET /v1/kiosk-stream` di PC yang sama agar kamera
fisik tidak dibuka oleh dua proses sekaligus. Perangkat operator yang berbeda
bisa memilih kamera browsernya sendiri saat enrollment.

- **Kiosk siswa:** kotak panduan berasal dari observasi agent. Pada layar
  yang dipasangkan ke kamera lokal dengan sesi aktif, mesh 478 titik panduan aktif
  otomatis bila video serta observasi agent segar dan satu wajah cocok dengan
  kotak agent. Browser hanya memakai frame yang sudah tampil, maksimal 4 FPS,
  tanpa menyimpan atau mengirim titik. Operator bisa mematikannya untuk sesi
  itu dengan tombol **Titik panduan wajah**. Kalau syarat belum terpenuhi atau
  model tidak tersedia, ikuti pesan di layar. Kotak tetap tersedia bila
  observasi agent memenuhi syarat.
  Nama singkat pada pemindaian ulang hanya tampil sebentar setelah Core
  mengonfirmasi presensi wajah yang sudah tercatat pada sesi dan kamera yang
  sama. Status **Sudah tercatat** tidak menambah catatan atau mengubah jam hadir.
- **Pendaftaran wajah / Preview kamera staf:** bisa menampilkan mesh sebagai
  panduan visual di browser. Mesh tidak menentukan hasil pendaftaran atau
  presensi. Jika video berjalan tetapi mesh tidak tersedia, cek status model
  dan coba ulang deteksi mesh; jangan instal ulang atau reset database.

## Model YuNet dan SFace

Setup lokal dan installer AI_EDGE mengunduh model ini secara otomatis. Untuk
pemulihan atau provisioning server production, jalankan downloader dari root
repository:

~~~powershell
# Windows PowerShell
py -3 scripts/download_face_models.py
~~~

~~~bash
# Ubuntu
python3 scripts/download_face_models.py
~~~

Model disimpan di `models/weights/`, folder yang diabaikan Git. Script mengambil
file OpenCV Zoo yang versinya dan SHA-256-nya dipatok; ukuran/checksum yang tidak
cocok akan ditolak. File ini tidak masuk Git atau image container; installer menaruhnya pada host model yang sesuai dan Docker membacanya melalui volume read-only.

YuNet dipakai untuk deteksi dan kotak wajah. SFace dipakai untuk embedding dan
pencocokan. File YuNet sesuai adapter OpenCV 4 saat ini. SFace sudah terunduh
untuk local development/evaluation, tetapi jangan deploy sebelum sekolah meninjau
ketidakjelasan provenance/izin pretrained weight yang dicatat di
[models.md](models.md). File model bukan threshold terkalibrasi dan belum
membuktikan akurasi di webcam kelas.

## Preview kamera lokal untuk posisi/pencahayaan

Preview diagnostik membuka webcam langsung melalui OpenCV di komputer tempat
command dijalankan. Ia menampilkan FPS terukur, kotak wajah YuNet, ukuran wajah,
blur, brightness proxy, dan peringatan sederhana. Preview ini tidak membuat
attendance dan tidak menyimpan frame. Tutup dengan `Q` atau `Esc`.

Perlu virtual environment terpisah: preview memakai `opencv-python` dengan
jendela desktop, sementara agent/API development memakai OpenCV headless. Jangan
pasang dua varian OpenCV itu dalam virtual environment yang sama.

Windows PowerShell:

```powershell
py -3 -m venv .venv-camera-calibration
.\.venv-camera-calibration\Scripts\Activate.ps1
python -m pip install -e "apps/edge-agent[camera-preview]" -e "libs/recognition-core"
py -3 scripts/download_face_models.py
presensi-camera-calibration --list-cameras --scan-max-index 1
presensi-camera-calibration --yunet-model models/weights/face_detection_yunet_2023mar.onnx --camera-index 0 --duration-seconds 60 --report camera-calibration.json
```

Ubuntu Desktop:

```bash
python3 -m venv .venv-camera-calibration
. .venv-camera-calibration/bin/activate
python -m pip install -e 'apps/edge-agent[camera-preview]' -e 'libs/recognition-core'
python3 scripts/download_face_models.py
presensi-camera-calibration --list-cameras --scan-max-index 1
presensi-camera-calibration --yunet-model models/weights/face_detection_yunet_2023mar.onnx --camera-index 0 --duration-seconds 60 --report camera-calibration.json
```

Pilih index yang dilaporkan `--list-cameras`, lalu ganti `--camera-index` bila
perlu. Tutup service/agent yang sedang memakai kamera sebelum membuka preview.
JSON report hanya berisi agregat dan mode kamera; simpan report di lokasi
privat. Preview pada Ubuntu tanpa desktop/GUI tidak dapat membuka jendelanya.

## Development: enrollment camera di browser

Di Windows 11 buka **Settings → Privacy & security → Camera**, aktifkan
**Camera access** dan **Let desktop apps access your camera**. Di Windows 10,
buka **Settings → Privacy → Camera** dan izinkan akses desktop. Setelah itu,
izinkan kamera untuk `127.0.0.1` pada prompt browser. [Panduan Microsoft untuk
izin kamera Windows](https://support.microsoft.com/en-us/windows/privacy/manage-app-permissions-for-a-camera-in-windows)
menjelaskan pengaturan desktop app untuk Windows 10/11.

1. Start API/database dengan `py -3 scripts/dev.py dev-up` (Ubuntu:
   `python3 scripts/dev.py dev-up`), lalu Vite dengan
   `npm ci --prefix apps/web` dan `npm --prefix apps/web run dev`.
2. Atur `.env` agar API container dapat membaca model dari mount read-only:

   ```dotenv
   PRESENSI_AI_MODELS_DIR=./models/weights
   PRESENSI_ENROLLMENT_YUNET_MODEL_PATH=/models/face_detection_yunet_2023mar.onnx
   PRESENSI_ENROLLMENT_SFACE_MODEL_PATH=/models/face_recognition_sface_2021dec.onnx
   PRESENSI_ENROLLMENT_MODEL_VERSION=opencv-zoo-sface-2021dec
   ```

3. Jalankan `py -3 scripts/dev.py dev-up` lagi agar konfigurasi Compose dibaca.
   Model dipakai backend saat enrollment; browser tidak mengunduh ONNX.
4. Buka `http://127.0.0.1:5173`, masuk sebagai ADMIN/LABORANT, lalu buka
   **Pendaftaran siswa**. Pilih kelas dan siswa yang akan didaftarkan,
   lalu gunakan **Kamera perangkat ini**. Browser meminta izin saat
   preview kamera mulai, sebelum pengambilan gambar.
5. Pastikan preview bergerak dan cocok dengan siswa yang dipilih, lalu
   centang konfirmasi identitas. Setelah countdown, UI menangkap empat
   frame untuk **review** oleh Core API. Review belum mengaktifkan acuan.
   Periksa hasilnya, lalu pilih **Simpan dan aktifkan acuan** hanya jika
   identitas dan hasilnya benar.

Preview enrollment memakai kamera perangkat yang menjalankan browser. Jika
web dibuka dari laptop operator, kamera yang dipakai adalah kamera laptop
operator, bukan webcam PC server yang jauh. Browser memerlukan izin kamera.
`localhost` dan `127.0.0.1` tersedia sebagai secure context untuk
development; alamat LAN HTTP biasa umumnya tidak. Production harus memakai
HTTPS agar `getUserMedia` tersedia dan izin browser dapat diberikan. Untuk
Chrome Android lewat HTTPS jaringan sekolah tanpa memakai kamera agent,
ikuti [Kamera HP untuk pendaftaran](windows-lab-pilot.md#kamera-hp-untuk-pendaftaran).

Kamera browser dan native edge-agent bisa berebut perangkat UVC yang sama.
Selesaikan/tinggalkan enrollment dan hentikan salah satu pemakai kamera sebelum
menjalankan yang lain.

## Development/deployment: kamera attendance native

Untuk AI_EDGE, webcam dicolok ke PC edge dan dibuka oleh native `edge-agent`,
bukan Docker Compose. Gunakan contoh config, set model path lokal, API URL,
device UUID/token, dan nilai threshold hasil kalibrasi:

```yaml
mode: AI_EDGE
camera:
  index: 0
  backend: auto # Windows: dshow atau msmf; Ubuntu: v4l2
models:
  yunet_path: ../../../models/weights/face_detection_yunet_2023mar.onnx
  sface_path: ../../../models/weights/face_recognition_sface_2021dec.onnx
  version: opencv-zoo-sface-2021dec
recognition:
  min_top1_similarity: null # wajib diisi setelah kalibrasi lokal
  min_top1_top2_margin: null # wajib diisi setelah kalibrasi lokal
```

Install extra kamera dan core ke virtual environment edge-agent:

```powershell
python -m pip install -e "apps/edge-agent[camera]" -e "libs/recognition-core[opencv]"
python -m presensi_edge_agent --config apps/edge-agent/config/edge-agent.yaml cameras
python -m presensi_edge_agent --config apps/edge-agent/config/edge-agent.yaml status
python -m presensi_edge_agent --config apps/edge-agent/config/edge-agent.yaml run
```

`cameras` enumerasi index; `status` mengecek koneksi API, config, dan kamera;
`run` mulai capture dan inference tanpa jendela kalibrasi GUI. Ubuntu memakai perintah
`python3 -m ...` yang sama dan backend `v4l2`. Device harus terdaftar dan
credential tersimpan di file yang ACL/permission-nya dibatasi. Jangan isi nilai
threshold tebakan: agent dapat berjalan dalam status `waiting_for_calibration`
tanpa threshold, tetapi inference/keputusan presensi tetap dijeda.

Saat `AI_EDGE`, agent menyalakan preview dashboard lokal pada
`http://127.0.0.1:8765` (juga menerima `localhost`) dengan bind loopback saja.
Dashboard Vite pada host yang sama menggunakan satu stream/frame yang sudah
dimiliki agent; ia tidak membuka device webcam kedua. Masuk sebagai
ADMIN/LABORANT, lalu pilih **Preview kamera** dari sidebar. Menu tersedia saat
ada perangkat AI_EDGE aktif. Gambar di-resize
hingga lebar 640 px, dikirim sebagai JPEG sementara, dan tidak disimpan ke file.
Jika dashboard development berjalan pada origin/port lain, tambahkan origin
localhost yang persis pada `preview.allowed_origins`; jangan gunakan wildcard
atau bind address `0.0.0.0`.

**Preview kamera** adalah mode tes, bukan kiosk presensi. Mode tes aktif hanya
setelah agent mengonfirmasi bahwa kamera yang sama tidak akan membuat
presensi baru selama preview terbuka. Perbarui dashboard dan agent bersama;
agent versi lama tidak dapat menjamin mode ini. Tutup preview sebelum
melanjutkan presensi di perangkat tersebut. Catatan lama atau antrean yang
sudah terbentuk sebelum tes tetap diproses seperti biasa.

Panel menampilkan video, kotak dan titik panduan, resolusi, FPS, serta
ukuran, ketajaman, dan pencahayaan wajah. Halaman tidak menampilkan nama
siswa, skor kecocokan identitas, atau hasil absensi. **Perangkat** tetap
menampilkan heartbeat terakhir dan tautan untuk menguji ulang kamera.

Kualitas frame dan sampling pengenalan dapat diatur dari **AI & kamera**. Resolusi,
index webcam, dan FPS target tetap diatur di komputer kamera menggunakan wizard
`presensi-edge-agent --config apps/edge-agent/config/edge-agent.yaml configure-camera`.
FPS capture aktual pada UI dihitung dari frame yang benar-benar dibaca agent;
angka FPS driver dan nilai target ditampilkan terpisah. Untuk STB_GATEWAY, status
kualitas hanya memakai filter cahaya/ketajaman ringan. Saat tidak ada sesi, STB
mengambil satu frame per detik untuk pemeriksaan koneksi dan kualitas, lalu
mengikuti sampling burst yang dikonfigurasi saat sesi aktif.

### Mengatasi preview patah-patah saat development

Jangan mengandalkan angka FPS yang dilaporkan driver saja. Baca `camera_read_fps`
di ringkasan agent untuk FPS capture yang benar-benar tercapai; `actual_fps` pada
log pembukaan kamera adalah nilai yang dilaporkan driver. Preview menggunakan
latest-frame consumer supaya inference yang lebih lambat tidak menahan capture.
Dashboard dan kiosk memakai stream kamera yang sama dengan target sampai 30 FPS;
angka aktual tetap dibatasi capture webcam dan kecepatan encoding JPEG.

Untuk uji awal di Windows, pakai adegan netral tanpa orang dan mulai dari
640×480, target 30 FPS. Catat backend, resolusi, dan FOURCC aktual. Jangan
anggap permintaan MJPG, autofocus, atau target FPS pasti diterima driver.
Jalankan agent rilis uji dari PowerShell yang sama dengan
`$env:PRESENSI_EDGE_PERFORMANCE_LOGS = '1'`, lalu tunggu jendela log
`edge_performance_window` sekitar 10 detik. Bandingkan `camera_read_fps`,
`preview_fps`, p95 durasi baca/enkode, dan latensi keputusan secara terpisah.
Setelah selesai, hentikan agent uji lalu hapus pengaturan proses dengan
`Remove-Item Env:PRESENSI_EDGE_PERFORMANCE_LOGS -ErrorAction SilentlyContinue`.
Catat keadaan sebelum uji dan pulihkan konfigurasi pilot jika perlu; angka
tanpa orang hanya mengukur capture/preview, bukan akurasi pengenalan.

Pada sesi pengukuran laptop development ini, kamera UVC index 0 menghasilkan
sekitar 8,5 FPS pada 1280×720 dan 24,9 FPS pada 640×480 ketika hanya mengukur
capture. Dengan agent aktif pada 640×480, hasilnya sekitar 29,6 FPS capture dan
17,8 FPS frame encode preview. Kecepatan encode menjadi batas aktual preview
pada pengukuran tersebut, sehingga menaikkan target browser saja tidak menjamin
30 FPS. Angka ini spesifik pada laptop/kamera tersebut dan bukan jaminan hardware lain.

Pada UAT 19 November 2026 di PC ini, driver melaporkan 30 FPS tetapi pembacaan
aktual sekitar 9,5 FPS (p50/p95 waktu baca 95/112 ms). Uji capture terpisah,
dengan MJPEG maupun format bawaan, juga sekitar 9 FPS; encoding preview hanya
sekitar 1,9 ms p50. Pada kondisi uji ini batasnya ada di frame yang dikirim
kamera/driver, bukan loop preview. Pencahayaan atau mode webcam dapat mengubah
hasil; jangan memaksa exposure lebih cepat tanpa memastikan wajah tetap cukup terang.

Untuk development, coba 640×480 terlebih dahulu bila preview tersendat. Pastikan
oval wajah tetap hijau dan wajah pada jarak terjauh masih memenuhi ukuran minimum
80 px. Tambahkan cahaya lembut dari depan wajah dan hindari jendela/lampu terang
di belakang siswa. Jika wajah menjadi terlalu kecil pada 640×480, gunakan mode
resolusi lebih tinggi atau ubah posisi/FOV kamera. Jangan menurunkan threshold
identitas hanya untuk menutupi blur atau deteksi yang gagal.

Satu sesi praktikum biasanya hanya memproses roster satu kelas, sekitar 30–50
siswa, bukan seluruh 900 siswa. Pada benchmark lokal dengan data sintetis,
masing-masing siswa memiliki empat embedding 128 dimensi. Setelah lima warm-up,
kami mengukur 30 pencocokan per ukuran roster. Waktu cosine matcher
vectorized pada laptop ini adalah p50/p95 1,4/4,1 ms untuk 30 siswa dan
4,2/6,6 ms untuk 50 siswa. Matcher Python sebelumnya memerlukan 6,5/8,4 ms
dan 11,2/17,0 ms pada ukuran yang sama.

Pengukuran 900 identitas sintetis tetap berguna sebagai stress-test: vectorisasi
menurunkan waktu matcher dari p50 208 ms / p95 328 ms menjadi p50 38 ms / p95
43 ms. Ukuran 900 bukan beban normal satu sesi kelas. Semua angka di atas hanya
mencakup cosine matching pada vector sintetis; tidak mencakup kamera, model
inference, jaringan, atau akurasi wajah nyata. Identifikasi operasional tetap
perlu diuji dengan roster aktif dan kondisi kamera sebenarnya.

Preview staf tetap dapat dipakai untuk memeriksa posisi dan pencahayaan
meskipun pengenalan belum dikalibrasi. Untuk presensi di kiosk, API tetap
memvalidasi hasil pengenalan yang memakai template dan ambang yang sesuai,
lalu menetapkan status presensi final.

### Ganti webcam atau ganti perangkat

- **Webcam berbeda, PC dan perangkat di dashboard tetap sama.** Hentikan agent,
  pasang webcam, jalankan `configure-camera` dengan konfigurasi yang sama, lalu
  nyalakan agent dan cek preview. Jangan hapus perangkat, ganti token, atau
  reset antrean.
- **Perangkat baru pada PC yang sama.** Jika absensi lama perlu dikirim,
  selesaikan sinkronisasi lewat perangkat lama **sebelum** mencabut aksesnya.
  Bila sudah dicabut, koordinasikan rekonsiliasi dengan admin; jangan salin
  SQLite lama ke perangkat baru.
- **Ganti perangkat tanpa mengirim antrean lama.** Setelah admin mencabut
  perangkat lama, unduh paket perangkat pengganti. Hentikan agent lama dan
  nonaktifkan jadwal/service yang bisa menyalakannya lagi. Jalankan dari
  checkout instalasi yang lama dengan PowerShell:

  ```powershell
  & .\scripts\install-camera-device.ps1 `
    -BundlePath 'C:\path\presensi-device-setup.json' `
    -ReplaceRevokedDevice `
    -ExpectedOldCoreOrigin 'https://presensi.example.sch.id'
  ```

  Ketik UUID perangkat lama saat diminta. Skrip memverifikasi perangkat baru
  ke Core HTTPS yang sama, lalu menampilkan jumlah antrean tertunda dan gagal
  dari salinan sementara bila dapat diverifikasi. Tekan Enter untuk batal
  dan rekonsiliasi dulu. Ketik `ARCHIVE` untuk melanjutkan, atau
  `ARCHIVE ANYWAY` jika hitungan tidak tersedia dan admin memutuskan tetap
  mengarsipkan. Skrip memindahkan SQLite, sidecar, dan cache pengaturan
  perangkat lama. Absensi yang sudah tersimpan di Core tidak
  diubah. Antrean yang diarsipkan **tidak terkirim** lewat perangkat baru.
  Simpan arsip sebagai data sensitif sesuai kebijakan sekolah, jangan
  menyalin isinya ke antrean baru. Untuk instalasi dengan lokasi data yang
  tidak standar atau jika skrip berhenti karena file lain ditemukan, jangan
  paksa reset; minta admin memeriksa dulu.

Installer camera-device kini menawarkan wizard index kamera, resolusi, dan FPS
requested sebelum pemeriksaan status. Jika dilewati, jalankan wizard lagi dari
venv agent:

```powershell
.\.venv-edge-agent\Scripts\presensi-edge-agent.exe --config apps/edge-agent/config/edge-agent.yaml configure-camera
```

```bash
.venv-edge-agent/bin/presensi-edge-agent --config apps/edge-agent/config/stb-gateway.yaml configure-camera
```

Wizard membuka kamera dan menunjukkan resolusi aktual dari frame serta FPS
driver/pengukuran singkat. OpenCV menggunakan index, sebab label kamera tidak
seragam lintas backend. FPS/resolusi adalah request ke driver dan dapat
bernegosiasi; verifikasi kembali lewat `status` dan **Preview kamera** pada host
AI_EDGE fisik. Untuk STB, capture aktual di atas 1280×720 ditolak.

Pada STB_GATEWAY, kamera tetap dibuka native oleh edge-agent tetapi inference
berjalan di AI service pusat. Letakkan YuNet/SFace di host AI server dan set
path Compose berikut; jangan salin model ke STB untuk attendance:

```dotenv
PRESENSI_AI_MODELS_DIR=./models/weights
PRESENSI_AI_YUNET_MODEL_PATH=/models/face_detection_yunet_2023mar.onnx
PRESENSI_AI_SFACE_MODEL_PATH=/models/face_recognition_sface_2021dec.onnx
PRESENSI_AI_MODEL_VERSION=opencv-zoo-sface-2021dec
```

Jalankan development central stack dengan:

```sh
python scripts/start-local.py --central
```

Untuk production, lihat runbook [AI_EDGE](deployment.md#3-runbook-ai_edge-server--pc-lab)
atau [AI_CENTRAL + STB](deployment.md#4-runbook-ai_central--stb_gateway) untuk provisioning
credential, service systemd, dan upgrade.

Pada Ubuntu AI_EDGE untuk uji satu PC, installer dapat memasang agent sebagai
systemd user service dan mengaktifkannya kembali setelah reboot. Service ini
berjalan di akun desktop agar setup webcam tetap sederhana. Untuk produksi,
gunakan service systemd dedicated-account yang hardened pada deployment
runbook. Preview lokal tetap hanya bind ke loopback dan membutuhkan otorisasi
operator; preview tidak tersedia melalui jaringan. Jalankan utility calibration
secara manual pada sesi desktop lokal sebelum menyalakan service; hentikan
service terlebih dahulu bila ia sedang memegang webcam. Pada STB gateway, gunakan
capture hemat CPU dari contoh `STB_GATEWAY`; STB tidak memuat SFace/YuNet untuk
inference. Preview diagnostik tetap alat lokal, bukan stream jaringan.

Menu **AI & kamera** di dashboard mengelola kualitas enrollment, kualitas frame,
sampling, jumlah frame yang perlu sepakat, threshold terkalibrasi untuk AI_EDGE
atau AI Central, dan burst/filter STB. Perubahan disimpan sebagai revision dan
agent/service menariknya otomatis, tanpa restart. Threshold hanya boleh diisi
dari laporan kalibrasi lokal; halaman readiness juga memperlihatkan revision
yang diterapkan. Kamera fisik, index, resolusi/FPS, model file/version, liveness,
URL, dan credential tetap dikelola pada host; jalankan ulang wizard kamera
langsung di host saat perangkat perlu diubah.

## Batas fungsi saat ini

- Halaman enrollment memiliki browser preview; dashboard attendance hanya
  menampilkan jumlah/status dan event yang sudah disaring, bukan foto/video.
- Preview calibration lokal memakai YuNet; SFace tidak dibutuhkan untuk kotak
  wajah atau pemeriksaan pencahayaan.
- Model saja belum mengaktifkan attendance. Diperlukan active session, snapshot
  roster, template terenkripsi dengan model/version yang cocok, device credential,
  nilai threshold hasil kalibrasi, dan edge-agent/AI-service yang terhubung.
- Persetujuan model dan batas lisensi dijelaskan di [Model](models.md).
  Liveness contoh pada profil native dapat nonaktif; AI_WEB_CENTRAL wajib
  menggunakan liveness. Ikuti kebijakan sesi/fallback yang disetujui.
- Gunakan relawan dewasa yang setuju untuk uji kamera; jangan menyimpan atau
  mengirim foto siswa sebagai bukti kalibrasi.

## Pilot Windows dan batas hasil ukur

Ikuti [runbook pilot Windows](windows-lab-pilot.md) untuk memilih kamera fisik, posisi/cahaya, preview dan alur operator. Di PC uji, 640×480 mencapai sekitar 29,9 FPS dan 720p sekitar 9,8 FPS. p95 96,1 ms mengukur deteksi/align/embedding pada satu setup, bukan waktu pencatatan presensi. Ulangi pengukuran di PC lab sebelum mengganti preset.

Lihat [audit antrean AI Edge](ai-edge-queue-audit.md) untuk perbandingan ukuran
detektor, batas saat wajah tertutup, dan matriks uji zona satu orang.

## Kiosk realtime

Untuk arsitektur kiosk (video lokal browser, push SSE, tanpa roster),
lihat [kiosk-realtime.md](kiosk-realtime.md).
