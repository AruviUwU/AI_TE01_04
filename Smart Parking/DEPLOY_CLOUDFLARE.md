# Panduan Deploy Publik Gratis dengan Cloudflare Tunnel (`cloudflared`)

Dengan **Cloudflare Quick Tunnel**, backend **FastAPI + MobileNetV3-Small + Dashboard Web** yang berjalan di laptop kamu langsung mendapat URL **HTTPS publik gratis** (`https://xxxxx.trycloudflare.com/dashboard`) tanpa kartu kredit, tanpa batas RAM 512 MB, dan tanpa *cold start*.

Keunggulan tambahan untuk demo hardware:
- Karena FastAPI berada di laptop yang satu jaringan Wi-Fi dengan **ESP32-CAM (`10.146.8.76`)**, dosen dapat membuka `https://xxxxx.trycloudflare.com/dashboard` dari HP mereka (jaringan seluler 4G/5G) lalu menekan tombol **`Ambil Frame ESP32-CAM`** — frame langsung ditarik dari ESP32-CAM yang ditenagai baterai/power bank, diprediksi ~20 ms, disimpan ke **Supabase**, dan tampil live di layar HP dosen.

---

## 1. Install `cloudflared` (Sekali Saja)

Jalankan di PowerShell normal (di luar proxy jika ada):

```powershell
winget install --id Cloudflare.cloudflared -e
```

Atau unduh installer Windows 64-bit (`cloudflared-windows-amd64.msi`) dari [github.com/cloudflare/cloudflared/releases](https://github.com/cloudflare/cloudflared/releases).

---

## 2. Jalankan Server + Tunnel dalam 1 Perintah

Tutup dulu terminal `uvicorn` lama bila masih terbuka (`Ctrl+C`), lalu jalankan:

```powershell
cd "E:\Tugas AI GIT\Smart Parking"
.\start_demo_tunnel.ps1
```

Setelah beberapa detik akan muncul blok seperti ini:

```text
Your quick Tunnel has been created! Visit it at:
https://contoh-acak-demo.trycloudflare.com
```

Alamat publik yang bisa langsung dibuka dari mana saja:
- **Dashboard Web:** `https://<nama-tunnel>.trycloudflare.com/dashboard`
- **Cek Health:** `https://<nama-tunnel>.trycloudflare.com/health`
- **Cek Supabase:** `https://<nama-tunnel>.trycloudflare.com/supabase/check`

---

## 3. Catatan Penting Saat Demo

- **Biarkan terminal tetap terbuka** selama presentasi (URL aktif selama `start_demo_tunnel.ps1` berjalan; jika ditutup dan dibuka lagi, URL `trycloudflare.com` akan mendapat alamat acak baru).
- **ESP32-CAM & ESP32 FreeRTOS:**
  - ESP32-CAM bisa berjalan pakai baterai/power bank di hotspot HP yang sama dengan laptop — tombol **`Ambil Frame ESP32-CAM`** di dashboard publik langsung bekerja tanpa ubah firmware.
  - Jika ingin mode otomatis **PUSH** (`ENABLE_CLOUD_AUTO_PUSH 1`), arahkan `CLOUD_FRAME_ENDPOINT` ke `https://<nama-tunnel>.trycloudflare.com/predict/frame` (dukungan HTTPS `WiFiClientSecure` sudah terpasang di firmware).
  - Untuk **ESP32 FreeRTOS**, cukup arahkan `CLOUD_API_BASE_URL` di `firmware/esp32_freertos/include/comm_config.h` ke IP lokal laptop (`http://<IP-LAPTOP>:8000`, lebih cepat di LAN yang sama) atau ke URL tunnel `https://<nama-tunnel>.trycloudflare.com`.
- **Opsional (URL Permanen Gratis):** Jika kamu memiliki domain sendiri yang diarahkan ke Cloudflare DNS gratis, kamu bisa membuat *Named Tunnel* di [Cloudflare Zero Trust Dashboard](https://one.dash.cloudflare.com/) agar URL tidak berubah-ubah saat restart.
