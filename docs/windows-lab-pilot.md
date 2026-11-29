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

Ganti origin dan SHA contoh dengan nilai yang disetujui. Pemeriksaan ini melaporkan HTTP, commit, perubahan pada source, dan inventaris kamera tanpa membuka webcam. Hasil lulus bukan bukti kamera bisa mengambil gambar, perangkat Online, installer/rollback bekerja, atau presensi otomatis siap. `-SkipCameraInventory` hanya untuk VM/headless dan berarti kamera belum diperiksa.

## 2. Jalankan dari salinan rilis uji

Dari root checkout yang sudah dipilih dan diverifikasi, jalankan pada **PC atau VM pilot**:

```powershell
& .\scripts\bootstrap-camera-device.ps1 -UseWorkingCopy -BundlePath 'C:\path\device-setup.json'
```

Perintah tersebut memakai bundle untuk konfigurasi dan menjalankan agent secara foreground. Prasyarat Windows mungkin membutuhkan tindakan operator. Ini **bukan** service yang otomatis aktif setelah reboot, bukan installer produksi yang terisolasi dari rilis aktif, dan bukan cara untuk mengganti PC yang sedang dipakai. Jangan memasang ulang saat praktikum berlangsung. Setelah bundle tidak dibutuhkan, tangani sesuai kebijakan retensi rahasia sekolah; berkas unduhan asli tidak otomatis dihapus.

## 3. Verifikasi sebelum sesi

| Pemeriksaan | Siap bila | Jika gagal |
|---|---|---|
| Perangkat | Lab dan UUID benar, agent Online, API dan heartbeat sehat | Cek origin, hak akses, jaringan, dan status token. Jangan tampilkan token. |
| Preview | Dibuka di PC yang sama, kamera RGB benar, gambar bergerak dan segar | Cek agent, port loopback, izin Windows, kamera yang sedang dipakai app lain. Jangan menganggap JPEG lama sebagai live. |
| Pendaftaran | Kelas/siswa benar, wajah cukup besar dan tajam, operator meninjau hasil dan mengonfirmasi secara eksplisit | Jangan lanjut bila target salah; periksa template yang sudah aktif dan cabut dengan alasan tercatat bila diperlukan. Jangan mengulang upload tanpa mengecek hasil pertama. |
| Kiosk | Pilih lab/perangkat yang benar, masuk dengan PIN yang sah, buka layar penuh; fungsi manual terbukti | Tampilkan status benar (menyambung/polling/usang). Kiosk tidak boleh menyatakan hadir sebelum Core API mengonfirmasi. |
| Kamera | Agent adalah satu-satunya pemilik kamera saat mode lab | Browser kiosk/preview membaca stream agent. Jangan membuka alat diagnosis native lain bersamaan. |
| Presensi wajah | Hanya setelah kalibrasi representatif, cek keaslian dan uji kamera→API→kiosk lulus | Gunakan presensi manual yang dicatat operator. Galeri sesi butuh minimal dua identitas berbeda, bukan dua foto orang yang sama. |

## 4. Target dan uji lapangan

Target awal p95, **bukan hasil produksi**: pendaftaran sampai tersimpan ≤12 detik pada kondisi normal tanpa pengambilan ulang; preview frame segar pertama ≤2 detik setelah agent siap; kamera sampai presensi terkonfirmasi di kiosk ≤3 detik pada koneksi sehat. Untuk pendaftaran dua tahap, catat waktu review, waktu operator meninjau, dan waktu confirm secara terpisah; API mengevaluasi frame lagi saat confirm, sehingga target lama harus diukur ulang. Pisahkan juga waktu membuka halaman, baca frame, pengenalan, commit API, dan tampilan kiosk. Jalankan percobaan kamera tanpa viewer, kiosk saja, lalu kiosk + preview. Ulangi saat lampu berbeda, jaringan putus, kamera dicabut, reboot, dan operator berganti.

Jangan melonggarkan cek kualitas, kecocokan, jumlah frame yang sepakat atau keaslian untuk mengejar target. Bila salah mengenali, mencatat dua kali, salah lab, atau menampilkan sukses tanpa catatan server, hentikan otomatis dan pakai manual sambil menyelidiki. Ikuti [protokol pengujian](pengujian.md).

## 5. Backup, pemulihan, dan syarat peluncuran

- Simpan versi program/vendor model dan konfigurasi yang dipakai. Simpan token dan antrean secara terpisah dengan izin terbatas; tidak dicetak. Backup Core DB dengan enkripsi, masa retensi yang disepakati, serta keyring yang cocok, lalu pulihkan ke DB **terpisah** untuk uji. Jangan hapus volume Docker, antrean, atau data lama hanya demi rollback kode.
- Token lama mungkin tidak berlaku jika sudah dirotasi server. Jangan menganggap memulihkan file lokal menghidupkan token lama. Verifikasi identitas, kesehatan, dan antrean sebelum menyatakan rollback berhasil.
- Sebelum peluncuran, buktikan pada Windows lab bersih: satu alur pasang, ulang pasang, upgrade gagal tanpa merusak versi aktif, rollback dengan event yang masih antre, reboot, akses kamera oleh akun terbatas, dan pemulihan DB/backup. Uji patch kode (apply → reverse) saja tidak membuktikan rollback installer, pemulihan listrik putus, atau failover produksi.
- Validasi pendaftaran dua tahap, retensi/backup biometrik, dan liveness di kondisi lab tetap perlu sign-off operasional. Lihat [deployment](deployment.md) dan [panduan kamera](camera-usage.md).

### Pisahkan stack server UAT

Folder Git terpisah saja tidak memisahkan database. Compose memakai nama proyek default `presensi-dev`; dua checkout pada Docker Engine yang sama bisa menunjuk ke stack dan volume Postgres yang sama. Untuk uji server atau rollback gunakan **nama proyek Compose eksplisit**, berkas env UAT sendiri, port yang berbeda dan hanya bind ke loopback. Jangan gunakan `dev.py dev-up` tanpa pemisahan tersebut saat ada stack lain.

Sebelum start/migrate, cek konfigurasi dengan `docker compose --env-file <env-uat> -p <nama-uat> config --quiet`, lalu verifikasi nama volume dan port aktual. Peluncur development bisa memakai `--compose-project <nama-uat>` untuk memilih proyek, tetapi flag itu tidak otomatis membuat port atau folder `.env` dan model berbeda. Untuk dua stack di satu mesin, atur port Postgres, Core API, dan web/proxy Vite secara eksplisit. Gunakan satu penanda data uji yang berbeda dari kontrol, uji restore ke database baru, lalu pastikan kedua penanda terjaga sebelum dan sesudah pemulihan. Pakai nama proyek dan volume yang sama saat restart pilot yang sama; jangan memakai `down -v` pada volume yang perlu dipertahankan.

## 6. Kontrak pendaftaran dan upgrade

- Operator memilih siswa dan meninjau hasil tangkapan. Review tidak mengaktifkan acuan. Konfirmasi eksplisit baru dapat mengaktifkan acuan yang lolos. Batal sebelum konfirmasi tidak menyimpan acuan. Setelah konfirmasi, pembatalan acuan yang sudah aktif dilakukan lewat pencabutan beralasan.
- Web memegang tangkapan sementara hanya selama alur berjalan. Untuk mode agent, versi web dan agent harus sama-sama mendukung nomor urut frame. Empat tangkapan harus berasal dari empat nomor urut yang naik dalam sesi preview yang sama. Perbarui agent bila nomor urut tidak tersedia; jangan mengganti tangkapan dengan foto lama. Kamera browser tidak memakai header agent.
- Peringatan kemiripan bersifat umum. Pemeriksaan tetap menilai kandidat yang layak, tetapi nama, NIS, ID, skor, atau daftar kandidat tidak dikirim ke UI. Bukti review berlaku 10 menit. Jika koneksi terputus setelah confirm, gunakan tangkapan dan bukti yang sama selama masih berlaku; API tidak membuat batch kedua. Setelah habis, cek status acuan sebelum mengambil ulang.
- Pendaftaran dua tahap memakai beberapa permintaan per siswa. Batas standar 10 permintaan enrollment per operator per menit juga mencakup bacaan terkait. Bila menerima 429, berhenti dan tunggu sesuai `Retry-After`; jangan mengirim ulang bertubi-tubi. Ukur kapasitas antrean siswa di pilot sebelum mengubah batas bersama pengelola.
- Jadwalkan upgrade Core API, frontend, dan agent secara terkoordinasi. Semua replika API harus memakai rahasia penandatangan yang sama sesuai konfigurasi deployment. Klien lama yang hanya melakukan POST sekali tidak boleh mengaktifkan acuan tanpa review dan konfirmasi. Pertahankan fallback manual selama upgrade, uji ulang pendaftaran, preview, kiosk, lalu deployment/rollback dengan antrean. Ini bukan klaim siap produksi.
