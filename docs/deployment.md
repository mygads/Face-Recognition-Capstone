# Deployment: dari Clone sampai Production

Satu file ini menggantikan folder `docs/deployment/` lama. Otoritas kontrol
keamanan: [security-and-privacy](security-and-privacy.md). Jangan expose stack
development ke Internet. Jangan nyatakan siap operasi sebelum acceptance
checklist lolos; hardware yang belum tersedia = **MANUAL HARDWARE TEST
REQUIRED**. Ganti semua hostname/IP/commit contoh sebelum menjalankan perintah.

## 0. Pilihan instalasi capstone

> Bagian 4 dan semua instruksi STB di dokumen ini hanya referensi pengembangan
> AI_CENTRAL. Profil ini belum final, belum diuji di perangkat mitra dan
> tidak digunakan untuk capstone.

| Deployment | Sisi kamera | Sisi server | Mulai dari |
| --- | --- | --- | --- |
| AI_EDGE + VPS | Satu native AI_EDGE agent + YuNet/SFace per PC lab; Ubuntu target dokumentasi | Ubuntu VPS: PostgreSQL + Core API (Compose production), Vue statis di Nginx/TLS | Bagian 3 |
| AI_WEB_CENTRAL | Browser HTTPS dengan operator terautentikasi, tanpa agent/token native | Core + PostgreSQL + AI privat | [AI Web Central](ai-web-central.md) |
| Satu komputer (dev) | Native edge-agent akses webcam lokal | PostgreSQL/Core API Compose lokal; Vite native; AI service opsional | Bagian 2 |
| Satu host Ubuntu (demo/deploy terbatas) | Native systemd AI_EDGE di host yang sama | Compose production + Nginx + Vue build lokal | Bagian 2 lalu 3 |

Ubuntu Linux adalah target dokumentasi untuk PC edge, semua server, dan STB
(Armbian minimal/server baseline; CasaOS opsional, bukan runtime teruji).
Windows hanya untuk development lokal dan demo supervised — repo tidak
menyediakan installer/service Windows production yang hardened. Pengembangan
dan deployment adalah mode operasi berbeda (hot reload + secret lokal vs rilis
terpin + secret terlindungi + migrasi + backup). Cloudflare Tunnel/domain
bukan pengganti autentikasi FastAPI atau RBAC (lihat Lampiran).

## 1. Konfigurasi kanonis (7 langkah)

1. Clone repo, pasang prasyarat host (Git, Docker + Compose, Python 3.11+,
   Node/npm sesuai `apps/web/package.json`; Windows perlu Docker Desktop +
   WSL2 dan izin kamera desktop; Ubuntu perlu akses device kamera/V4L2).
2. Untuk capstone pilih AI_EDGE atau AI_WEB_CENTRAL.
   Gunakan `--profile edge|central|web-central` pada launcher development.
   Web Central memakai kamera browser dan AI privat, tanpa agent native.
3. Jalankan startup lokal (buat `.env` + secret acak, migrasi, seed role,
   bootstrap admin, install dependency web, Vite) — detail di Bagian 2.
4. Login `admin@local.test` / `1234abcd` (atau `PRESENSI_BOOTSTRAP_PASSWORD`),
   ganti password (min 12 karakter). Buat lab, kelas, siswa, akun staf,
   jadwal (lihat [fondasi backend](architecture/fondasi-backend.md)).
5. Untuk Edge/STB, daftarkan perangkat dan pasang bundle di host kamera
   ([panduan](architecture/perangkat-dan-konfigurasi.md)). Untuk Web Central,
   gunakan browser HTTPS dan PIN lab atau operator berwenang; tidak perlu
   registrasi device native ([panduan](ai-web-central.md)).
6. Terbitkan threshold Top-1 + margin dari laporan kalibrasi lokal di
   **AI & kamera** (tanpa ini recognition degraded/nonaktif; jangan pakai
   nilai tebakan). Selesaikan school approval (tujuan, notice/dasar hukum
   minor, akses, retensi, fallback manual, koreksi, insiden).
7. Jalankan acceptance checklist (Bagian 3/4) sebelum sesi siswa nyata, termasuk UAT live [scripts/live-uat.py](../scripts/live-uat.py) bila memakai stack live.

Matriks siapa-mengatur-apa:

| Pengaturan | Dashboard web | Installer/CLI | File/env operator |
| --- | --- | --- | --- |
| User, role, master data, jadwal/sesi | Ya | — | — |
| Device UUID/profile/lab + kredensial | Ya (token tampil sekali) | Validasi + ambil profile dari API | Token di file terlindungi host kamera |
| URL Core API / AI Central | Default bundle saja | Installer menanyakan origin | YAML lokal / env; bisa diubah pasca-provisioning lalu restart agent |
| Kamera index, resolusi, FPS | Tidak (browser tak bisa enum kamera remote) | Wizard installer + `configure-camera` | YAML lokal host kamera |
| Model YuNet/SFace | Tidak ada tombol download | Otomatis saat startup dev + installer AI_EDGE | Provisioning server via downloader checksum-pinned; bukan saat boot service |
| Threshold Top-1/margin | Ya, wajib referensi laporan kalibrasi | Tidak | Kosong = degraded; jangan tebak |
| Quality/sampling/temporal/burst | Ya, per device / AI Central | Tidak | Pull otomatis 15 detik, tanpa restart |
| Secret, TLS, firewall, backup, domain | Tidak | Tidak | Operator server mengikuti runbook |

Ganti URL pasca-provisioning: AI_EDGE edit `api.base_url` atau
`PRESENSI_EDGE_API_BASE_URL`; STB edit `api.base_url` + `central_ai.base_url`;
AI Central pakai `PRESENSI_AI_CORE_API_BASE_URL`. Restart agent/recreate
service setelah berubah.

Dua kamera yang berbeda: (1) **enrollment** — browser operator meminta izin
kamera, kirim capture sementara untuk diproses API; (2) **presensi** — webcam
di PC edge/STB dibuka native edge-agent. Preview AI_EDGE hanya di browser
pada host yang sama (`127.0.0.1:8765`); STB_GATEWAY tanpa preview web lokal.

## 2. Satu host: development dan deployment terbatas

Layout dev satu komputer (AI_EDGE): PostgreSQL Docker, Core API Docker,
Vue Vite native (HMR), edge-agent + webcam native, AI service opsional
(profile `central`). Jangan jalankan enrollment dan edge capture bersamaan
bila driver webcam eksklusif.

```powershell
# Windows
py -3 scripts/start-local.py --edge --compose-project presensi-local-dev
# Ubuntu
python3 scripts/start-local.py --edge --compose-project presensi-local-dev
```

Gunakan direktori clone baru dan port yang tidak sedang dipakai. Perintah ini
menunggu Core dan PostgreSQL sehat sebelum memulai Vite. Jika gagal, cek status
proyek Compose yang ditampilkan, jangan hapus volume. Jalankan ulang perintah
yang sama dari clone yang sama. Update lokal `.env` diterapkan dengan mengganti
file secara utuh setelah salinan baru selesai ditulis, bukan menimpa isinya
langsung. Jangan jalankan dua setup atau edit `.env` bersamaan di clone itu.
Untuk berhenti, ikuti
[perintah dengan nama proyek yang sama](../README.md#mulai-dari-clone-github).

Ganti profil: `--profile edge` / `--profile central` / `--profile web-central`. Lewati/ambil model
menyusul: `--skip-model-download` / `--download-models` (~39 MB,
checksum-verified ke `models/weights/`, diabaikan Git). SFace tetap evaluasi
sampai sekolah meninjau izin. API/DB dev hanya bind loopback; remote kamera
butuh server LAN/reverse proxy deployment.

Kalibrasi kamera memakai venv TERPISAH (preview desktop OpenCV vs headless
agent — jangan campur dua varian OpenCV satu venv):

```bash
python3 -m venv .venv-camera-calibration
. .venv-camera-calibration/bin/activate
python -m pip install -e 'apps/edge-agent[camera-preview]' -e 'libs/recognition-core'
presensi-camera-calibration --list-cameras --scan-max-index 1
```

Untuk backend enrollment, container API membaca model via mount read-only:

```dotenv
PRESENSI_AI_MODELS_DIR=./models/weights
PRESENSI_ENROLLMENT_YUNET_MODEL_PATH=/models/face_detection_yunet_2023mar.onnx
PRESENSI_ENROLLMENT_SFACE_MODEL_PATH=/models/face_recognition_sface_2021dec.onnx
PRESENSI_ENROLLMENT_MODEL_VERSION=opencv-zoo-sface-2021dec
```

Recreate API setelah ubah Compose env: `docker compose up -d --no-deps
--force-recreate api`. Simulasi STB di laptop (STB_GATEWAY + AI_CENTRAL satu
host) hanya simulasi jaringan — bukan uji performa ARM64, driver Armbian,
latency LAN, atau termal STB. Windows single-host hanya development/demo
supervised, bukan paket production unattended.

Readiness gate sebelum presensi nyata: model YuNet/SFace versi sama
enrollment+inference (checksum), threshold terkalibrasi lokal (FMR/FNMR,
prioritas false-accept rendah), satu device + kredensial unik per kamera,
uji sesi tutup/putus/retry/reboot, approval sekolah, tandai hardware yang
belum diuji sebagai MANUAL HARDWARE TEST REQUIRED.

## 3. Runbook AI_EDGE (server + PC lab)

Compose root = development; production memakai
`infra/deployment/compose.ai-edge.yml` (DB, API, migrator; tanpa mapping port
DB; API hanya loopback). Migrator memakai kredensial DB owner; API berjalan
sebagai role aplikasi terpisah (tanpa hak schema). Semua contoh di bawah dari
`/opt/presensi/server` dengan helper:

```bash
cd /opt/presensi/server
dc() {
  sudo docker compose --env-file .env.ai-edge \
    --project-directory "$PWD" \
    -f infra/deployment/compose.ai-edge.yml "$@"
}
```

Proteksi env: salin `infra/deployment/ai-edge.env.example` →
`.env.ai-edge` (`root:root`, `0600`); isi `PRESENSI_RELEASE_TAG` (revisi
terreview), `PRESENSI_MODELS_DIR` absolut, `POSTGRES_IMAGE` digest yang
disetujui, username dan password DB owner berbeda dari role API,
`JWT_SECRET` ≥32 byte acak,
keyring `PRESENSI_FACE_TEMPLATE_KEYS` + active key ID. Simpan di secret
manager sekolah; backup DB tanpa keyring tak bisa memulihkan template.
Init database baru menolak username atau password DB yang sama. Script init
tidak dijalankan lagi untuk volume lama; cek login/role API dan izin schema
secara terpisah sebelum upgrade, jangan hapus volume untuk mengulang init.

Model: dari root rilis, jalankan downloader dengan akun yang boleh menulis
direktori model yang disetujui. Cocokkan path dengan `PRESENSI_MODELS_DIR`:

```bash
python3 scripts/download_face_models.py --directory /srv/presensi/models
python3 scripts/download_face_models.py --directory /srv/presensi/models --check
```

`--check` memverifikasi ukuran dan SHA-256 kedua model terhadap nilai yang
dipatok di rilis, tanpa mengunduh atau menulis file. Jangan lanjut jika
salah satu model hilang atau tidak cocok. Pastikan akun API dapat membaca
file pada mount read-only. Versi SFace YAML edge harus sama dengan
`PRESENSI_ENROLLMENT_MODEL_VERSION` API di semua PC lab. Threshold kosong =
agent waiting, tanpa recognition.

```bash
dc config --quiet && dc build api && dc up -d db
dc --profile ops run --rm migrate
dc run --rm api python -m presensi_api.db.seed_roles
dc run --rm -it api python -m presensi_api.auth.create_user \
  --email admin@example.edu --full-name "School Administrator" --role ADMIN
dc up -d api
curl --fail --show-error http://127.0.0.1:8000/health
sudo ss -lntp | grep -E ':(5432|8000|443)\b'  # 5432 tidak boleh ada; API loopback
```

Nginx (satu varian contoh): Vue build versioned (`npm ci && npm run build` →
`/var/www/presensi/releases/<sha>` + symlink `current`), `map` WebSocket,
log `presensi_safe` (`$uri`, bukan `$request`; tanpa body/Authorization),
`client_max_body_size 17m`, deny `/docs|/redoc|/openapi.json` di semua vhost
publik, proxy hanya `/api/` + `/health`:

```nginx
location /api/ {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $connection_upgrade;
    proxy_read_timeout 3600s;
    proxy_send_timeout 60s;
}
location ~ ^/(docs|redoc|openapi\.json) { return 404; }
```

Registrasi: di `/app/devices` buat satu device `edge_pc`/AI_EDGE per lab
(jangan share UUID); **Kredensial → Buat token pertama**; simpan langsung ke
token file PC itu (bukan shell/tiket/log); renewal otomatis bila file writable
service account.

systemd per PC lab: akun `presensi-edge` + grup `video`; software
root-owned; model read-only untuk service; hanya token/outbox writable.
Install venv rilis-lokal, salin `edge-agent-ai-edge.example.yaml` →
`/etc/presensi-edge-agent/edge-agent.yaml`, env UUID, token via prompt
tersembunyi, unit `presensi-edge-agent-ai-edge.service` → enable --now;
cek `active (running)` + device Online di dashboard. Windows hanya demo
supervised (service wrapper sekolah, akun non-admin, ACL `C:\ProgramData\Presensi`).

Backup GPG harian (contoh GNU/Linux; jadwalkan, alert bila gagal, dan
drill restore terisolasi minimal tiap kuartal). Simpan passphrase backup
dan seluruh keyring template, termasuk kunci historis, secara terpisah di
secret manager sekolah. Catat referensi versi rahasia (bukan nilainya),
SHA kode, revisi Alembic, dan jumlah template aktif yang diketahui dari
snapshot yang sama. Jangan menjalankan perintah ini dengan shell tracing.

Untuk backup terjadwal maupun restore, jalankan sebagai akun operator
khusus dengan direktori GPG (`GNUPGHOME`) yang hanya bisa diakses akun
itu. Secret manager harus menyediakan satu baris passphrase backup pada
file reguler sementara (bukan symlink) milik akun job, tanpa CRLF, mode `0600` atau `0400`. Tempatkan file dalam direktori terkendali akun job
atau secret manager; pembaruan file harus atomik, bukan menulis isinya
saat proses berjalan. Atur `PRESENSI_BACKUP_PASSPHRASE_FILE` ke **path absolut** file tersebut, bukan
isi passphrase. Jangan simpan nilainya dalam command line, environment,
log, atau repo. GPG membaca credential melalui file descriptor terpisah
sehingga dump tetap masuk lewat stdin, tidak membuka prompt, dan tidak
memakai passphrase dari cache. Gagal mengakses credential, runtime GPG
atau database harus menghasilkan exit nonzero yang ditangkap scheduler.
Sediakan autentikasi PostgreSQL noninteraktif yang disetujui untuk akun dump
di container dan akun restore pada instans uji. Kredensial ini terpisah dari
passphrase GPG. Opsi `--no-password` menolak koneksi yang membutuhkan
prompt; jika autentikasi gagal, perbaiki kredensial, jangan hapus opsi itu.
Gunakan `pg_restore` yang kompatibel dengan versi `pg_dump` pada container.

```bash
(
  set -euo pipefail
  umask 077
  STAMP=$(date -u +%Y%m%dT%H%M%SZ)
  BACKUP_DIR=${BACKUP_DIR:-/srv/backups/presensi}
  backup_gpg="$PWD/scripts/core_backup_gpg.py"  # jalankan dari root rilis
  install -d -m 0700 "$BACKUP_DIR"
  staged=$(mktemp -d "$BACKUP_DIR/.presensi-partial.XXXXXXXX")
  trap 'rm -rf -- "$staged"' EXIT
  dc exec -T db sh -ec \
    'pg_dump --no-password --format=custom --no-owner --no-privileges --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' \
    | python3 "$backup_gpg" encrypt "$staged/presensi.dump.gpg"
  # pg_restore --list hanya membaca TOC; tetap konsumsi seluruh stream agar
  # GPG memeriksa sampai akhir dan tidak dihentikan oleh broken pipe.
  python3 "$backup_gpg" decrypt "$staged/presensi.dump.gpg" \
    | { pg_restore --list >/dev/null && cat >/dev/null; }
  (cd "$staged"; sha256sum presensi.dump.gpg > SHA256SUMS)
  # Publikasikan dump dan checksum bersama setelah semua pemeriksaan lulus.
  mv -T -- "$staged" "$BACKUP_DIR/presensi-$STAMP"
)
```

TOC, checksum, dan pemeriksaan GPG bukan bukti bahwa data bisa dipulihkan.
Untuk drill, salin arsip ke lingkungan uji, buat **instans PostgreSQL
terpisah** dengan database uji baru dan kosong dari `template0`, lalu set
`PGHOST`, `PGPORT`, `PGUSER`, dan `RESTORE_DATABASE` hanya untuk instans itu.
`psql` mengecek target yang sama sebelum restore dan menolak skema kustom,
objek dalam schema public, extension tambahan, event trigger, publikasi,
atau large object yang sudah ada. Jangan gunakan koneksi aplikasi aktif,
`pg_restore --clean`, atau membuka database uji untuk sesi lain di antara
cek dan restore. Pemeriksaan ini bukan pengganti isolasi instans. Contoh:

```bash
(
  set -euo pipefail
  : "${PGHOST:?host uji wajib}" "${PGPORT:?port uji wajib}" \
    "${PGUSER:?akun uji wajib}" "${RESTORE_DATABASE:?nama DB uji wajib}"
  # Nama DB sederhana, bukan DSN yang bisa mengganti host/port uji.
  [[ $RESTORE_DATABASE =~ ^presensi_restore_[a-z0-9_]{1,40}$ ]]
  backup_gpg="$PWD/scripts/core_backup_gpg.py"  # jalankan dari root rilis
  restore_check="$PWD/scripts/check_restore_target.sql"
  cd /path/to/verified/backup-directory
  sha256sum --check SHA256SUMS
  python3 "$backup_gpg" decrypt presensi.dump.gpg >/dev/null
  target_ready=$(
    psql -X -qAt --no-password --set=ON_ERROR_STOP=1 \
      --host="$PGHOST" --port="$PGPORT" --username="$PGUSER" \
      --dbname="$RESTORE_DATABASE" --set=expected_database="$RESTORE_DATABASE" \
      --file="$restore_check"
  )
  if [[ "$target_ready" != t ]]; then
    echo 'Restore dibatalkan: sediakan database uji baru dari template0.' >&2
    exit 2
  fi
  python3 "$backup_gpg" decrypt presensi.dump.gpg \
    | pg_restore --no-password --single-transaction --exit-on-error --no-owner --no-privileges \
        --host="$PGHOST" --port="$PGPORT" --username="$PGUSER" \
        --dbname="$RESTORE_DATABASE"
)
```

Restore dengan `--no-owner --no-privileges` tidak membawa hak akses
aplikasi dari sumber. Pada **instans uji**, siapkan role aplikasi terbatas
dan grant sesuai model pemisahan owner/migrator dari deployment; jangan
memberi role aplikasi hak CREATE pada schema public. Set koneksi menggunakan
**login role aplikasi uji itu sendiri**, bukan akun yang melakukan restore
atau `SET ROLE` dari akun owner. Ambil keyring dari secret manager **hanya**
untuk hasil restore uji, lalu gunakan kode pada revisi yang tercatat:

```bash
python -m presensi_api.verify_restore \
  --expected-db "$RESTORE_DATABASE" --expected-revision "$BACKUP_REVISION" \
  --expected-active-templates "$BACKUP_ACTIVE_TEMPLATES" \
  --expected-app-role "$RESTORE_APP_ROLE"
```

Verifier membaca database dengan transaksi read-only dan tidak menampilkan
identitas, kunci atau embedding. Lulus berarti nama DB, revisi, jumlah dan
dekripsi seluruh template aktif cocok. Dengan `--expected-app-role`, ia juga
memastikan login dan role efektif cocok serta role itu tidak dapat CREATE
di schema public. Jangan hilangkan opsi ini untuk sign-off restore
aplikasi; tanpa opsi, hasilnya hanya pemeriksaan isi backup. Nama DB bukan
bukti host terisolasi. Uji hak tulis aplikasi lewat login dan alur presensi
sintetis, serta konfirmasi DB sumber dan data kontrol tidak berubah.
Catat durasi, hasil dan batas pemulihan. Jumlah nol hanya sah jika snapshot
yang diverifikasi memang kosong.

Restore produksi adalah perubahan terpisah: memerlukan persetujuan dua
operator dan rilis/keyring yang cocok. Upgrade: backup dulu, checkout rilis
terreview, rebuild, jalankan migrator, lalu verifikasi sesi. Jangan anggap
rollback kode saja membalikkan migrasi DB.

### Pilot Windows untuk PC kamera AI Edge

Gunakan [runbook Windows](windows-lab-pilot.md) untuk preflight, commissioning, backup, rollback dan syarat perangkat lab. Jangan menjalankan skrip Windows dari branch bergerak pada instalasi aktif atau menganggap Windows boot otomatis tanpa uji akun dan kamera. Mekanisme rollback versi Windows dan migrasi server adalah dua pemeriksaan terpisah.

### Acceptance live (server + API + web nyata, kedua profile)

Jalankan UAT reprodusibel `scripts/live-uat.py` (bootstrap→ganti
sandi, guru, relasi kelas–lab, siswa/membership, jadwal, buka sesi,
device+kredensial+heartbeat, event matched→`attendance_recorded`, idempoten
event-UUID, dashboard, GZip on-the-wire, tutup sesi) plus Playwright
`apps/web/e2e/attendance-live-parity.spec.ts` (paritas API+web nyata).
Stack live: docker postgres:16, `alembic upgrade head` single-head, seed
roles+admin. Prosedur dan status: [pengujian](pengujian.md#uat-live-postgres--api--web-nyata-p2-2-terbukti)
dan [backlog](backlog.md) baris P2-2.

## 4. Runbook AI_CENTRAL + STB_GATEWAY

**Konsep pengembangan di luar capstone. Belum divalidasi pada STB mitra.**

Topologi contoh (RFC1918, sesuaikan): server `192.168.40.10` (reservasi IP);
`attendance.example.edu` + `ai.attendance.example.edu` DNS internal ke server;
STB `192.168.40.21/22` (reservasi MAC). STB butuh DNS, NTP, HTTPS ke dua
hostname. Jangan buka 5432/8000/8001 ke LAN/Internet; SSH hanya jaringan
admin. Port 443 via Nginx; `ai.*` allowlist VLAN STB.

Server: checkout rilis terreview ke `/opt/presensi/server`; provision model
(downloader checksum-pinned; catat nama/versi/sumber/checksum/tanggal);
env `.env.ai-central` (`0600`): password DB berbeda, JWT ≥32 byte, keyring
AES, `PRESENSI_AI_CORE_API_BASE_URL` HTTPS valid, `PRESENSI_AI_CONFIG_SYNC_TOKEN`
acak ≥32 char di Core API + AI Central (bukan bundle device),
`PRESENSI_AI_DEVICE_TOKENS` dikosongkan (validasi via Core API). Compose
production = base AI_EDGE + overlay AI Central; AI single-worker (cache
gallery, temporal state, limiter, metrics in-memory). Threshold Top-1/margin
dari dashboard + laporan kalibrasi; liveness contoh tetap nonaktif.

vhost `ai.*` (satu varian contoh): allowlist VLAN STB + `deny all`; `/metrics`
hanya monitoring allowlist; deny docs/openapi; burst hanya POST/DELETE:

```nginx
server {
    listen 443 ssl;
    server_name ai.attendance.example.edu;
    client_max_body_size 22m;
    allow 192.168.40.0/24; deny all;
    location = /metrics {
        allow 192.168.10.15; deny all;
        proxy_pass http://127.0.0.1:8001/metrics;
    }
    location ~ ^/(docs|redoc|openapi\.json) { deny all; }
    location ~ ^/api/v1/recognition/sessions/[0-9a-fA-F-]+/(bursts|cache)$ {
        limit_except POST DELETE { deny all; }
        proxy_pass http://127.0.0.1:8001;
        proxy_read_timeout 30s;
        proxy_send_timeout 30s;
    }
    location / { return 404; }
}
```

STB: per board daftar device `camera_gateway`/STB_GATEWAY + lab di
`/app/devices`; unduh bundle `presensi-device-<uuid>-setup.json` via USB/SCP;
bootstrap membaca bundle tanpa mengetik URL/token:

```bash
DEVICE_UUID='<device-uuid>'
export PRESENSI_DEVICE_SETUP_BUNDLE="$HOME/Downloads/presensi-device-${DEVICE_UUID}-setup.json"
curl -fsSL https://raw.githubusercontent.com/mygads/Face-Recognition-Capstone/main/scripts/bootstrap-camera-device.sh | bash
```

Flash Armbian: image ARM64 cocok board (verifikasi upstream), password awal
diganti, update OS, `timedatectl set-timezone Asia/Jakarta` + NTP, reservasi
DHCP per MAC, DNS internal, TLS valid (tanpa `curl -k`). Uji webcam 100 frame
tanpa menyimpan:

```bash
v4l2-ctl --list-devices
sudo v4l2-ctl --device=/dev/video0 --list-formats-ext
sudo v4l2-ctl --device=/dev/video0 \
  --set-fmt-video=width=640,height=360,pixelformat=MJPG \
  --stream-mmap=3 --stream-count=100 --stream-to=/dev/null
```

Unit `presensi-stb-gateway.service`: rilis di
`/opt/presensi-edge-agent/releases/<id>` (rollback = ganti symlink), akun
`presensi-edge` + grup `video`, venv `--system-site-packages`, config
`/etc/presensi-edge-agent/stb-gateway.yaml` (0640), env UUID saja (0600),
token via stdin tersembunyi (owner service, 0600, writable untuk renewal),
`cameras` → `systemd-analyze verify` → `enable --now`. Log wajib bebas
frame/embedding/password/token.

Ganti STB tanpa clone identitas: hentikan service lama, tunggu outbox
terkirim, tinjau dead-letter; nonaktifkan device lama; flash baru; reservasi
DHCP ke MAC baru; daftar UUID + token baru (jangan salin token/env/outbox);
acceptance ulang. Outbox lama terikat `device_id` lama — sinkronkan dengan
UUID/credential lama bila perlu pemulihan, lalu nonaktifkan.

Acceptance (isi per board/kamera/lab; sesi uji + data sintetis/relawan
dewasa; tanpa foto di form): fresh-install (image cocok, password diganti,
DNS/NTP/TLS valid, 5432/8000/8001 tak terjangkau dari STB, 100 frame lolos,
UUID/lab/profile cocok, token 0600, unit active, dashboard Online ≤60 dtk,
alur camera→STB→AI→API tanpa duplikat, tanpa frame/embedding di disk/log; UAT live + parity spec wajib lolos, lihat Acceptance live di atas);
reboot (IP reserved + NTP, service otomatis, heartbeat ≤60 dtk, outbox utuh,
sesi aktif ditemukan, satu transaksi uji tanpa duplikat); reconnect (agent
hidup saat gagal, cache valid dipakai sampai expiry lalu fail-closed, event
valid terkirim FIFO dengan `event_id` sama, sesi uji baru lolos). Backup/
restore server mengikuti pola Bagian 3 (dump GPG + keyring terpisah).

## Lampiran: tuning kinerja, CPU, dan akurasi

Aturan umum: deteksi (YuNet) adalah biaya CPU terbesar; embedding/matching
kecil untuk roster satu kelas. Jangan naikkan resolusi/FPS untuk mengejar
akurasi — wajah < `min_face_pixels` (default 80 px) tetap ditolak walau
kamera 1080p.

- **AI_EDGE di PC lemah**: default `recognition.detection_max_width: 640`
  (env `PRESENSI_EDGE_DETECTION_MAX_WIDTH`). YuNet berjalan pada salinan
  kecil (±9x lebih ringan pada 1920→640) dan kotak dipetakan kembali;
  quality/align/embed tetap memakai frame penuh sehingga jalur acceptance
  tidak berubah. Wajib konfirmasi ulang via laporan kalibrasi lokal sebelum
  produksi (recall wajah jauh bisa turun). Set 0 hanya untuk diagnostik
  resolusi penuh.
- **Resolusi/FPS kamera**: AI_EDGE default 640x480@30fps; batas ukuran AI_EDGE
  adalah 1280x720. FPS aktual bergantung pada mode webcam dan encoding.
  STB_GATEWAY tetap dibatasi 1280x720@15fps; contoh bawaannya 640x360@10fps
  (contoh bawaan) karena deteksi terpusat.
- **Burst STB**: `burst_frame_count` 3–5, `minimum_burst_interval_seconds` ≥5,
  `periodic_burst_seconds` 30 sebagai jaring pengaman; `jpeg_quality` 70
  default, naikkan hanya bila wajah jauh sering `frame_blurry`.
- **Polling galeri**: agent mengirim `known_generated_at`; server menjawab
  `304` tanpa roster bila tidak ada perubahan (cek log edge
  `session_cache_not_modified`). Versi galeri hanya maju saat sesi/roster/
  template berubah, jadi polling 3 detik tidak membebani DB saat idle.
- **Kalibrasi threshold** (wajib per lab, bukan salin angka): kumpulkan
  pasangan wajah relawan/sintetis lalu jalankan evaluasi CLI
  (`recognition_core.evaluation.evaluate_pairs` via `cli.py`) untuk memilih
  `min_top1_similarity` + `min_top1_top2_margin` dari kurva FAR/FRR target
  (mulai: FAR ≤1% pada data lab). Catat referensi laporan di
  `calibration_reference` sebelum mengisi threshold produksi.
- **Kualitas enrollment menentukan akurasi**: tolak registrasi buram/gelap
  (gate `min_face_pixels`/`min_laplacian_variance`/rentang brightness sudah
  aktif di enrollment); 2–3 template per siswa dari sudut berbeda menaikkan
  recall jauh lebih besar daripada menurunkan threshold.
- **Rate limit API**: sliding-window per principal dengan sweep global
  amortized tiap 128 request (prune per-key tiap request O(1)) — heartbeat
  rutin tetap murah. Login dilindungi ganda sebelum verifikasi argon2:
  `PRESENSI_AUTH_LOGIN_EMAIL_ATTEMPTS_PER_MINUTE` (default 10, per akun)
  + `PRESENSI_AUTH_LOGIN_IP_ATTEMPTS_PER_MINUTE` (default 120, per IP
  socket — tak memakai `X-Forwarded-For` agar tak bisa di-spoof; bila di
  belakang reverse proxy, pasang juga limit di proxy). Pelanggaran balas
  429 + `Retry-After: 60` tanpa menulis baris audit.
- **Timeout browser**: semua request UI dibatasi 30 dtk
  (`apiTimeout.milliseconds`, selaras statement timeout server) agar kabel
  lepas/AP macet tak menggantung spinner; unduhan ekspor memakai pagu
  120 dtk karena file semester bisa bermegabyte.
- **Responsif ala KAI (banyak lab + guru polling bersamaan)**:
  `GZipMiddleware` mengompresi respons JSON >1 KiB (galeri 277 KiB → 16 KiB
  diukur live); pool koneksi DB bisa disetel via `PRESENSI_DB_POOL_SIZE`
  (default 5), `PRESENSI_DB_MAX_OVERFLOW` (10), `PRESENSI_DB_POOL_TIMEOUT`
  (30 dtk), `PRESENSI_DB_POOL_RECYCLE` (1800 dtk) — naikkan pool di server
  central (mis. 20 untuk puluhan lab), biarkan kecil di PC lab; indeks
  komposit `(session_id, status)` di `attendance_records` melayani ringkasan
  dashboard tiap polling; route frontend di-split per halaman (lazy import)
  agar first-paint ringan. Dashboard sesi memakai WS per sesi yang dibuka
  (bukan broadcast); WS otomatis diputus saat tab disembunyikan dan disambung
  lagi saat terlihat — puluhan tab guru yang lupa ditutup tak lagi membebani
  DB. Tick WS 2 dtk bisa disetel via
  `PRESENSI_SESSION_DASHBOARD_POLL_SECONDS` (jepit 0,25–30; warisan tanpa prefix
  tetap dibaca). Polling Devices (15 dtk) dan AI Setup (30 dtk) juga dilewati saat tab
  hidden (`shouldPausePolling`).
- **Default aman sementara**: tombol "Pakai default aman" di AI Setup mengisi
  threshold ketat (0.65/0.20) + referensi `DEFAULT-AMAN-SEMENTARA` agar
  instalasi langsung jalan end-to-end (wajah meragukan → ulangi/manual).
  Banner mengingatkan kalibrasi lokal wajib sebelum produksi (P0-5) —
  default ini BUKAN hasil kalibrasi. Angka terbitan SFace 0.363 (LFW,
  Szarvas et al.) hanya titik awal literatur — validasi kami justru memilih
  0.65 yang lebih ketat agar fail-closed; jangan turunkan tanpa kurva FAR/FRR
  lab sendiri.
- **PgBouncer (opsional, skala puluhan lab)**: jalankan PgBouncer
  `transaction pooling` di depan Postgres, lalu set
  `PRESENSI_DB_POOL_DISABLED=1` (app memakai NullPool — tanpa double-pooling)
  + `PRESENSI_DB_STATEMENT_TIMEOUT_MS=30000` (satu laporan lambat tak boleh
  menahan worker; 0 = nonaktif untuk migrasi lama manual). Tanpa PgBouncer,
  biarkan pool app aktif (default 5/10) + `pool_pre_ping`. Statement timeout
  hanya untuk PostgreSQL via `options`; SQLite dev diabaikan.
- **Ukuran input YuNet**: detector tahan di resolusi kecil — untuk jarak
  check-in (±1–3 m) cukup frame ~128–320 px sisi panjang di sisi deteksi
  (`detection_max_width` default 640; 0 = hanya diagnostik). Jangan naikkan
  resolusi demi "akurasi": wajah kecil di lorong lebih terbantu oleh
  enrollment 2–3 sudut + pencahayaan daripada frame 1080p yang hanya
  menaikkan CPU.
- **Outbox**: `max_retry_seconds` 60 (backoff cap) + `max_outbox_events`
  50000. Pengiriman event AI Edge/STB mempertahankan FIFO. Untuk HTTP
  429/503, jadwal retry tersimpan di SQLite mengikuti nilai `Retry-After`
  yang valid (detik atau HTTP-date) bila lebih lama dari backoff lokal.
  Jeda terapan tidak melebihi `max_retry_seconds`. Petunjuk yang rusak atau
  kedaluwarsa tidak mengubah backoff. Pantau `dead_letter_events`; respons
  yang tidak bisa dikonfirmasi perlu direkonsiliasi dengan Core, bukan
  langsung dianggap gagal tercatat. Dead-letter dibatasi
  `runtime.max_dead_letter_events` (default 5000; env
  `PRESENSI_EDGE_MAX_DEAD_LETTER_EVENTS`) — baris terminal tertua dipangkas
  ketika batas terlampaui, termasuk saat agent dibuka ulang dengan batas lebih kecil;
  event pending tidak ikut dipangkas.
  Operasi `purge_dead_letter()` tetap
  tersedia untuk bersih-bersih manual pasca-diagnostik.
- **Konsensus temporal (anti macet-diam)**: tiap burst STB memakai track
  id baru sehingga konsensus harus tercapai dalam SATU burst —
  `ceil(PRESENSI_AI_MAX_FRAMES / PRESENSI_AI_SAMPLE_EVERY_N_FRAMES)` wajib
  menutupi `PRESENSI_AI_MINIMUM_AGREEING_FRAMES` (default 5/1 → 5 ≥ 3).
  Kombinasi tak-tercapai ditolak saat startup AI service. Di sisi edge
  (track kontinu), `ceil(track_ttl_seconds × fps / sample_every_n_frames)`
  wajib menutupi `minimum_agreeing_frames` (contoh yaml 3 dtk × 30 fps / 6
  ≈ 15 ≥ 3); startup dan managed-config menolak kebijakan yang membuat
  semua track macet di "collecting" tanpa kehadiran tercatat.
- **Burst STB anti-spam & anti-hilang**: gateway menekan event duplikat
  orang yang diam di depan kamera (match yang sama dalam 120 dtk tidak
  di-enqueue ulang; kehadiran pertama tetap mengalir idempoten via outbox)
  sehingga tabel event tak dibanjiri `attendance_already_recorded`.
  Sebaliknya satu kegagalan transient (mis. 503 slot inferensi sibuk) di-retry
  sekali ~1 dtk kemudian dengan track id yang sama — burst walk-through yang
  hanya lewat sekali tidak hilang begitu saja. Dua gagal beruntun tetap drop
  (fail-fast) agar capture tak macet.
- **Export hemat DB**: guard 413 export kini memakai satu query ber-batas
  (`LIMIT 50.001`) sehingga rentang raksasa berhenti dini, bukan COUNT(*)
  penuh + SELECT penuh. Batas 50.000 baris tak berubah.
- **Retensi/validasi event**: sweep retensi berjalan tiap
  `PRESENSI_RETENTION_SWEEP_HOURS` (default 24; 0 = jadwal nonaktif, CLI
  manual tetap bisa); event dengan `occurred_at` lebih dari
  `PRESENSI_EVENT_FUTURE_SKEW_SECONDS` (default 300) ke masa depan ditolak
  422 agar jam perangkat yang ngaco tidak mencemari presensi; dashboard
  menandai device `warning` jika agent melaporkan antrean penuh, jumlah tertunda
  ≥ `PRESENSI_DEVICE_QUEUE_WARNING_DEPTH` (default 50), atau ada dead-letter.
  Laporan kapasitas penuh/tersedia dianggap usang setelah melewati
  `PRESENSI_DEVICE_HEARTBEAT_TIMEOUT_SECONDS`. Status tidak diketahui berarti
  agent belum mengirim laporan kapasitas yang kompatibel, misalnya karena
  versinya lama dan hanya mengirim jumlah event. Keduanya bukan bukti bahwa
  antrean masih tersedia.
- **Upgrade laporan kapasitas**: migrasikan database dan upgrade seluruh
  replika Core lebih dulu sebelum memperbarui agent. Jangan mencampur versi
  Core lama dan baru di belakang alamat yang sama. Agent baru tetap mengirim
  jumlah event ke Core lama, tanpa status kapasitas. Saat rollback Core,
  satu heartbeat bisa ditolak jika agent baru masih memakai format yang
  sebelumnya diakui; heartbeat terjadwal berikutnya kembali ke format lama.
- **Operating point YuNet**: `PRESENSI_AI_YUNET_SCORE_THRESHOLD` (default 0.9)
  + `PRESENSI_AI_YUNET_NMS_THRESHOLD` (default 0.3) diteruskan ke container
  AI Central via compose overlay; ubah hanya dari laporan kalibrasi lokal
  (skor rendah menaikkan recall tapi juga false-positive dan beban CPU).

## Lampiran: Cloudflare Tunnel (opsional)

Hanya untuk akses browser operator tanpa buka inbound router; device memakai
DNS internal/VPN + TLS (agent tidak mendukung Access service token). Named
Tunnel → origin Nginx loopback (bukan port Vite/API/AI/Postgres); tambah
aplikasi Access self-hosted (Allow grup staf + MFA bila ada; hindari Bypass);
Nginx tetap same-origin Vue + `/api/`. Aktifkan dan verifikasi pembatasan Access
sebelum menerbitkan hostname uji.

[Quick Tunnel dengan autentikasi email](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)
hanya untuk demo browser sintetis sementara; fitur ini membutuhkan
[`cloudflared` 2026.9.2 atau lebih baru](https://github.com/cloudflare/workers-sdk/blob/main/packages/workers-utils/CHANGELOG.md#0451).
Jika versi terlalu lama, opsi `--allowed-mail` ditolak, atau pengunjung
tanpa izin masih bisa mencapai aplikasi, hentikan uji. Jangan membuka tunnel
tanpa pembatasan akses sebagai pengganti. Quick Tunnel tidak mendukung SSE
atau klien noninteraktif pada alur autentikasi email, jadi bukan pengganti
Named Tunnel untuk uji kiosk atau jalur internal agent.

Verifikasi: tanpa sesi Access, aplikasi tidak bisa dibuka. Setelah lolos Access,
login aplikasi tetap diwajibkan. Agent mencapai DNS internal tanpa halaman login HTML;
5432/8000/8001/Vite/SSH/OpenAPI/metrik tak terjangkau Internet; rotasi token
tunnel bila bocor (jangan ke Git/log/tiket).
