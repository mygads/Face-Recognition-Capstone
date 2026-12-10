# Local development infrastructure

`docker-compose.yml` menyediakan PostgreSQL dan FastAPI Core API. Central AI service berjalan lewat profil `central` atau `web-central`; web dapat dijalankan native untuk HMR atau memakai profile `web-container`. Kamera dan edge-agent native tidak masuk ke Compose. Web Central membuka
kamera dari browser.

Copy `.env.example` menjadi `.env`, lalu jalankan `python scripts/dev.py dev-up`. Task runner juga menyediakan `dev-down` dan `test`. Data PostgreSQL disimpan pada named volume `postgres-data`; `dev-down` tidak menghapus volume.

Image Compose hanya untuk development. API healthcheck hanya memeriksa endpoint proses `/health`; verifikasi PostgreSQL dan jalankan migration secara terpisah sebelum memakai API.

Untuk deployment production, pilih overlay sesuai profil, image API non-root,
migrator, dan reverse proxy yang dijelaskan di [docs/deployment.md](../docs/deployment.md#3-runbook-ai_edge-server--pc-lab). Untuk Web Central lihat [panduan khusus](../docs/ai-web-central.md). Jangan
menjalankan Compose development di server produksi.
