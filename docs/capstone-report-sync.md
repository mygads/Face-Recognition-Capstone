# Sinkronisasi laporan Capstone V4.1 dengan implementasi

Audit 5 Desember 2026. Sumber akademik: laporan akhir Team JosJis V4.1 (PDF)
dan pedoman Capstone Design & Project. Sumber implementasi: AGENTS.md,
docs/architecture/overview.md, docs/ai-web-central.md, ADR-004, kode aplikasi
dan hasil pengujian terpisah. Dokumen ini merupakan usulan revisi, bukan
pengganti laporan final dan bukan bukti persetujuan mitra.

## Bagian yang perlu diselaraskan

| Bagian V4.1 (halaman cetak) | Temuan | Revisi yang diperlukan |
| --- | --- | --- |
| II.1.2 (11–12), II.2.4 (13) | Hanya dua profil | Tambah AI_WEB_CENTRAL, tetap jelaskan AI_EDGE sebagai profil utama awal |
| III.2 butir 3 (19) | Dua skema pemrosesan | Tiga profil eksklusif, satu Core API sebagai otoritas pencatatan |
| III.2 butir 4–8 (19–20) | Batasan belum mencakup kamera browser | Tambah lease operator, HTTPS, persetujuan, liveness wajib untuk Web Central, fallback manual dan uji tiap profil |
| III.3.3 dan Tabel III.5 (25–28) | Target penerimaan sudah ditentukan | Pertahankan target; pisahkan hasil per profil, perangkat, kondisi, dan sumber data |
| IV.2.2, Gambar IV.3 dan Tabel IV.5 (38–40) | Diagram dan komponen dua profil | Tambah jalur browser ke Core dan AI Service privat; jangan gambarkan browser menulis presensi langsung |
| IV.2.4/IV.2.5 (41–55) | Diagram interaksi/struktur data perlu diperiksa | Cocokkan dengan lease, receipt, roster revision, dan migration aktual; hanya ubah diagram yang terdampak |
| IV.3.2 dan IV.4 (57–66) | Uraian serta tabel skenario belum mewakili profil ketiga | Tambahkan alur operator, retry busy, receipt idempotent, penolakan akses dan bukti aktual |
| V (67) | Masih petunjuk template | Isi biaya/manfaat yang dapat ditelusuri, alternatif profil, dan roadmap yang mempunyai dependensi |
| VI (68) | Masih petunjuk template | Isi UAT dan evaluasi efektivitas hanya berdasarkan pelaksanaan nyata |
| VII (69) | Masih petunjuk template | Jawab tiga tujuan pengembangan dengan hasil aktual dan keterbatasan |

Kata pengantar masih kosong pada PDF V4.1. Periksa abstrak, daftar isi,
daftar gambar/tabel dan lampiran pada naskah sumber sebelum ekspor akhir.
File DOCX V4.1 belum ditemukan di folder proyek Windows; DOCX V3.3
bukan sumber yang aman untuk menimpa V4.1.

## Draf pengganti penjelasan arsitektur

Prototipe menyediakan tiga profil instalasi yang digunakan secara eksklusif,
yaitu AI_EDGE, AI_CENTRAL dan AI_WEB_CENTRAL. Pada AI_EDGE, komputer
laboratorium mengambil citra kamera dan menjalankan recognition-core secara
lokal, lalu mengirim peristiwa pengenalan ke Core API. Pada AI_CENTRAL,
perangkat STB mengambil rangkaian tangkapan kamera dan mengirimnya ke
layanan AI pusat; hasil pengenalan diteruskan oleh gateway ke Core API.
Pada AI_WEB_CENTRAL, operator yang telah masuk ke aplikasi menggunakan
kamera browser melalui HTTPS, memperoleh izin penggunaan kamera berjangka
pendek dan mengirim rangkaian tangkapan ke Core API. Core API meneruskan
permintaan inferensi ke layanan AI privat. Ketiga profil menggunakan
recognition-core dan aturan pencatatan yang sama. Core API memeriksa
kewenangan, konteks sesi, daftar peserta, hasil pengenalan dan duplikasi
sebelum menetapkan catatan kehadiran. Pengujian Web Central masih berupa
pilot dengan persetujuan biometrik dinonaktifkan sampai kalibrasi,
persetujuan, liveness, dan penerimaan lapangan terpenuhi.

## Matriks evaluasi berdasarkan Tabel III.5

| Kriteria dalam laporan | Target | Bukti yang diperlukan |
| --- | --- | --- |
| Fungsi inti | 100% lulus | Skenario yang dipetakan ke kebutuhan, aktual vs ekspektasi |
| UAT | 10/10 | Pelaksanaan dengan pengguna/mitra, peran, tanggal, versi, hasil dan umpan balik |
| Identitas terdaftar | ≥90% benar, 0 salah identitas pada masing-masing tahap | Probe berizin dengan ground truth, pembilang dan penyebut |
| Wajah tanpa acuan | 0 penerimaan keliru | Uji terpisah dengan peserta di luar galeri |
| Percobaan foto | 0 diterima, min. 12 percobaan per tahap | Uji terawasi, konfigurasi liveness dan hasil pencatatan |
| Waktu pemrosesan | Median ≤3 detik pada perangkat uji | Waktu dari mulai pemrosesan sampai commit, jumlah berhasil/gagal; p95 sebagai tambahan |
| Rekap/EWS | 100% sesuai | Pembanding, uji ambang, koreksi, sesi batal |
| Hak akses/audit | 0 tindakan tanpa izin berhasil | Uji negatif, log pelaku/waktu/alasan untuk penyesuaian |

Jangan menyamakan unit test, UAT browser sintetis, smoke HTTPS, simulasi
beban, dan validasi fisik. Jangan menyebut benchmark sintetis sebagai
akurasi siswa. Jangan menetapkan nilai manfaat atau biaya tanpa dasar.
Untuk BoK, jelaskan kontribusi Data dan Development yang sudah
dikerjakan; bahas Technology (infrastruktur, komputasi aman) sebagai
domain tambahan bila sesuai persetujuan pembimbing dan bukti rancangan,
bukan mengubah topik atau mencantumkan kompetensi yang tidak dikerjakan.

## Rekomendasi teknis

* Pertahankan binary HTTPS sebagai baseline Web Central. Ukur latensi
  capture, upload, admission, decode, inference, commit, dan receipt.
  WebSocket diuji jika overhead berulang terbukti signifikan; WebRTC
  dipertimbangkan jika streaming adaptif diperlukan dan kompleksitas
  signaling/TURN, privasi dan operasi dapat dibenarkan. Bandingkan dengan
  input dan kondisi jaringan sama, bukan hasil benchmark yang berbeda.
* Dua worker merupakan baseline pilot 4 CPU/6 GiB. Tiga worker merupakan
  kandidat untuk konkurensi tinggi, bukan konfigurasi final; evaluasi
  CPU/memori, fairness, busy rate, p50/p95 dan kualitas keputusan.
* AI Central lama belum mendukung preview lintas kelas. Jangan mengubah
  gateway menjadi pemilik galeri biometrik seluruh sekolah; rancangan
  harus memakai otorisasi operator + device, cakupan akses laboratorium,
  expiry singkat, inference privat, tanpa event presensi, dan uji revokasi.
* Prioritaskan validasi akses, fallback manual, kalibrasi lokal berizin,
  pengujian perangkat fisik, restore/rollback dan sign-off mitra.
