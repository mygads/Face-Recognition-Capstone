# Dokumentasi Presensi Praktikum

Panduan ini adalah titik masuk dokumentasi. Profil utama yang diterima dalam
Capstone adalah AI_EDGE dan AI_WEB_CENTRAL. Panduan STB (AI_CENTRAL)
dipertahankan sebagai referensi pengembangan di luar cakupan penerimaan;
belum divalidasi pada perangkat mitra. Pilih profil deployment dan
kebutuhan Anda. Status hasil uji dan catatan historis dipisahkan dari panduan
yang dipakai untuk instalasi.

## Mulai

| Kebutuhan | Panduan |
| --- | --- |
| Gambaran sistem dan cara mulai | [README utama](../README.md) |
| Menjalankan aplikasi lokal di Windows | [Operator Windows](windows-operator.md) |
| Windows AI Edge tanpa Docker | [Native Edge](windows-native-edge.md) |
| Menyiapkan akun staf | [Akses awal dan akun](first-run-access.md) |
| Deployment server dan PC lab | [Deployment](deployment.md) |
| Kamera browser HP/laptop | [AI Web Central](ai-web-central.md) |

## Operator dan administrator

- [Kamera, enrollment dan perangkat](camera-usage.md)
- [Kiosk native AI Edge](kiosk-realtime.md)
- [Kiosk dan preview identitas Web Central](ai-web-central.md)
- [PC kamera Windows dengan server terpisah](windows-lab-pilot.md)
- [Keamanan, privasi dan kebijakan pengelolaan data](security-and-privacy.md)

## Pengembang

| Komponen | Panduan |
| --- | --- |
| Arsitektur Edge dan Web Central | [Overview](architecture/overview.md) |
| Backend, API dan master data | [Fondasi backend](architecture/fondasi-backend.md) |
| Sesi, presensi dan laporan | [Siklus presensi](architecture/siklus-presensi.md) |
| Pipeline dan inferensi AI | [Arsitektur AI](architecture/ai-inferensi.md) |
| Device registry dan konfigurasi | [Perangkat](architecture/perangkat-dan-konfigurasi.md) |
| AI Service | [README](../apps/ai-service/README.md) |
| Agent PC lab | [README](../apps/edge-agent/README.md) |
| Recognition Core | [README](../libs/recognition-core/README.md) |
| Compose dan infrastruktur | [README](../infra/README.md) |
| Model dan lisensi | [Model](models.md), [lisensi](licenses/) |

## Pengujian dan status

- [Audit capstone dan pengukuran lokal](audit-capstone.md)
- [Status operasional terkini](operations-status.md)
- [Protokol pengujian](pengujian.md)
- [AI Edge release gate](ai-edge-release-gate.md)
- [Test suite](../tests/README.md)
- [Backlog dan riwayat perubahan](backlog.md)

Hasil CI, health check, dan uji lapangan memiliki tujuan berbeda. Jangan
menganggap status proses sehat sebagai hasil validasi akurasi biometrik.

## Akademik dan arsip

- [Sinkronisasi laporan Capstone](capstone-report-sync.md)
- [Dokumen proposal](proposal/README.md)
- [Diagram](diagrams/README.md) dan [pemetaan implementasi](pemetaan-1-1.md)
- [Architecture decision records](adr/)
- [Arsip historis](archive/)

Gunakan arsip untuk menelusuri keputusan dan bukti lama, bukan untuk mengambil
status konfigurasi terbaru. Rujukan utama operasional adalah panduan per profil
dan status operasional di atas.
