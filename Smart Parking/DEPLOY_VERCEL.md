# Panduan Deploy Gratis ke Vercel (FastAPI + ONNX Runtime + Supabase)

Server Cloud AI kini memakai **MobileNetV3-Small versi ONNX (`best.onnx`, 5,81 MB)** yang 100% identik dengan checkpoint PyTorch (`max_prob_abs_diff = 2.4e-7`) tanpa perlu memasang PyTorch di server, sehingga total bundle sangat ringan (~110 MB) dan berjalan mulus di **Vercel Hobby (Gratis, 2 GB RAM, Fluid Compute)**.

---

## Langkah 1: Tambah 1 Tabel State di Supabase (Sekali Saja)

Agar koordinat ROI aktif, telemetri ESP32, dan frame terakhir tetap persisten di lingkungan serverless Vercel, jalankan query ini di **Supabase SQL Editor** (sudah tercatat juga di [sql/supabase_schema.sql](sql/supabase_schema.sql)):

```sql
create table if not exists public.app_runtime_state (
    state_key text primary key,
    payload jsonb not null,
    updated_at timestamptz not null default now()
);

alter table public.app_runtime_state enable row level security;

grant select, insert, update, delete on table public.app_runtime_state to service_role;
```

---

## Langkah 2: Push Repo Terbaru ke GitHub

Pastikan seluruh commit terbaru (termasuk `api/index.py`, `vercel.json`, `requirements.txt`, dan `experiments/task3_mobilenetv3_small_public/best.onnx`) sudah di-push ke GitHub:

```powershell
cd "E:\Tugas AI GIT"
git push origin main
```

---

## Langkah 3: Import & Deploy di Vercel (Gratis Tanpa Kartu Kredit)

1. Login ke [vercel.com](https://vercel.com/) dengan akun GitHub kamu → klik **Add New… → Project**.
2. Pilih repository **`AruviUwU/AI-TE`** → klik **Import**.
3. Pada pengaturan proyek:
   - **Root Directory:** klik **Edit** lalu pilih **`Smart Parking`** *(wajib!)*
   - **Framework Preset:** biarkan **`Other`** (atau otomatis mendeteksi Python/FastAPI).
4. Buka bagian **Environment Variables** dan tambahkan 2 variabel berikut:
   - `SUPABASE_URL` = `https://<kode-proyek>.supabase.co` *(tanpa `/rest/v1/`)*
   - `SUPABASE_SERVICE_ROLE_KEY` = secret key / `service_role` key Supabase kamu
5. Klik **Deploy** dan tunggu ~1–2 menit.

Setelah status **Ready**, aplikasi live permanen kamu aktif di:
- **`https://<nama-proyek>.vercel.app/dashboard`**
- **`https://<nama-proyek>.vercel.app/health`** *(cek `"backend": "onnx"`, `"status": "ok"`)*
- **`https://<nama-proyek>.vercel.app/supabase/check`** *(cek `"connected": true`)*

---

## Langkah 4: Hubungkan ESP32-CAM & Real-Time Scanning ke Vercel

Karena server berada di internet publik (Vercel tidak dapat memanggil IP lokal `10.146.8.76`):

### A. Sinkronkan Kalibrasi ROI Pertama Kali (atau Kapan Saja Kamera Bergeser)
1. Kalibrasi di laptop seperti biasa: `.\.venv\Scripts\python.exe src/calibrate_roi.py --capture --auto` (atau `--grid 1x6` / manual).
2. Kirim ke server Vercel (otomatis tersimpan permanen di Supabase `app_runtime_state`):
   ```powershell
   .\.venv\Scripts\python.exe src/push_rois.py --api https://<nama-proyek>.vercel.app
   ```
   *(Atau langsung unggah 1 foto area parkir melalui tombol **Upload & Auto-Detect ROI** di dashboard Vercel!)*

### B. Real-Time Scan Otomatis dari ESP32-CAM (Pakai Baterai / Power Bank)
Edit [firmware/esp32_cam_arduino/config.h](firmware/esp32_cam_arduino/config.h):
```cpp
#define ENABLE_CLOUD_AUTO_PUSH  1
#define CLOUD_FRAME_ENDPOINT    "https://<nama-proyek>.vercel.app/predict/frame?skip_db_if_unchanged=true"
#define AUTO_PUSH_INTERVAL_MS   2500UL
```
Upload ke ESP32-CAM (dukungan **HTTPS `WiFiClientSecure`** dan **`WiFi.setSleep(false)`** sudah terpasang). Begitu ESP32-CAM dinyalakan pakai power bank di hotspot HP, frame otomatis masuk ke Vercel setiap 2,5 detik! Di dashboard web (`https://<nama-proyek>.vercel.app/dashboard`), aktifkan tombol **`Auto Refresh 2 dtk`** untuk menonton perubahan slot secara real-time.

*(Alternatif bila ESP32-CAM belum di-flash ulang: jalankan relay di laptop `.\.venv\Scripts\python.exe src/live_cam_demo.py --api https://<nama-proyek>.vercel.app --interval 2`.)*

### C. ESP32 Main Board FreeRTOS
Edit [firmware/esp32_freertos/include/comm_config.h](firmware/esp32_freertos/include/comm_config.h):
```cpp
#define CLOUD_API_BASE_URL      "https://<nama-proyek>.vercel.app"
```
ESP32 Main Board otomatis melakukan `GET /observations/latest`, `POST /events/ir`, dan `POST /telemetry/edge` ke Vercel via HTTPS.
