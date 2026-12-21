# Panduan Deploy Gratis ke Hugging Face Spaces (Docker SDK)

Hugging Face Spaces menyediakan **16 GB RAM & 2 vCPU gratis tanpa kartu kredit**, sehingga **FastAPI + PyTorch (`MobileNetV3-Small`) + OpenCV + Dashboard Web** berjalan stabil tanpa error *Out of Memory*.

---

## Langkah 1: Bangun Paket Deploy Ramping (~6 MB)

Agar kamu tidak perlu mengunggah 112 MB checkpoint eksperimen lain (`ResNet18`, `DenseNet121`, dll.), jalankan skrip pembuat paket berikut:

```powershell
cd "E:\Tugas AI GIT\Smart Parking"
.\.venv\Scripts\python.exe src/prepare_hf_bundle.py --include-rois
```

*(Hilangkan `--include-rois` jika belum ingin menyertakan `data/rois.json` lokal sekarang.)*

Output siap pakai akan muncul di folder `dist/hf_space/` (hanya ~6 MB, berisi `Dockerfile`, `README.md` dengan header YAML HF Spaces, `requirements-deploy.txt`, `src/`, `web/dashboard.html`, dan checkpoint `MobileNetV3-Small` saja).

---

## Langkah 2: Buat Space Baru di Hugging Face

1. Login atau daftar gratis di [huggingface.co](https://huggingface.co/).
2. Klik **New Space** (`https://huggingface.co/new-space`):
   - **Space name:** mis. `smart-parking`
   - **License:** `mit` (atau bebas)
   - **Select the Space SDK:** pilih **`Docker`** → template **`Blank`**
   - **Space hardware:** **`CPU basic · 2 vCPU · 16 GB · FREE`**
   - **Visibility:** **`Public`** *(agar dosen & ESP32 bisa mengakses langsung tanpa token header)*
3. Klik **Create Space**.

---

## Langkah 3: Unggah Isi `dist/hf_space/` ke Space

Kamu bisa memilih salah satu dari dua cara:

### Cara A — Lewat Git (Paling Rapi)
1. Siapkan Access Token Hugging Face dengan izin **Write** di *Settings → Access Tokens*.
2. Jalankan di PowerShell normal:
   ```powershell
   cd "E:\Tugas AI GIT\Smart Parking\dist\hf_space"
   git init
   git branch -M main
   git lfs install
   git lfs track "*.pt"
   git add .
   git commit -m "Deploy Smart Parking Hybrid AI"
   git remote add origin https://huggingface.co/spaces/<USERNAME>/<SPACE_NAME>
   git push -u origin main --force
   ```

### Cara B — Upload Langsung di Browser (Tanpa Git LFS CLI)
1. Buka tab **Files** di halaman Space kamu → klik **Contribute / Add file → Upload files**.
2. Drag seluruh isi folder `dist/hf_space/` ke kotak upload (termasuk `README.md`, `Dockerfile`, `requirements-deploy.txt`, `config.json`, serta subfolder `src/`, `web/`, `data/`, `experiments/`).
3. Klik **Commit changes to main**.

Hugging Face akan otomatis mem-build Docker image (~3–5 menit di build pertama). Saat status berubah menjadi **Running**, URL publik kamu aktif di:
- **`https://<USERNAME>-<SPACE_NAME>.hf.space/dashboard`**

---

## Langkah 4: Pasang Secrets Supabase (Wajib)

1. Di halaman Space kamu, buka tab **Settings → Variables and secrets**.
2. Tambahkan **2 New secret**:
   - `SUPABASE_URL` = `https://<kode-proyek>.supabase.co` *(tanpa `/rest/v1/`)*
   - `SUPABASE_SERVICE_ROLE_KEY` = secret key / `service_role` key Supabase kamu
3. *(Opsional tapi sangat disarankan)* Tambahkan **1 New variable**:
   - `SMARTPARKING_ROIS_JSON` = tempel seluruh isi file `data/rois.json` hasil kalibrasi terakhir (agar koordinat ROI tetap tersimpan walau Space tertidur & restart).
4. Space akan restart otomatis. Verifikasi dengan membuka:
   - `https://<USERNAME>-<SPACE_NAME>.hf.space/health`
   - `https://<USERNAME>-<SPACE_NAME>.hf.space/supabase/check` → pastikan `"connected": true`!

---

## Langkah 5: Hubungkan Hardware (ESP32-CAM & ESP32 FreeRTOS) ke Cloud

Karena server kini berada di internet publik (tidak bisa menembak IP lokal `10.146.8.76`), arahkan perangkat untuk **mengirim data ke cloud (PUSH)** melalui hotspot HP kamu:

### A. Update Kalibrasi ROI Kapan Saja Tanpa Rebuild
Jika posisi kamera berubah di lokasi demo:
1. Kalibrasi lokal seperti biasa: `.\.venv\Scripts\python.exe src/calibrate_roi.py --capture`
2. Kirim `data/rois.json` terbaru ke server cloud dalam 1 detik:
   ```powershell
   .\.venv\Scripts\python.exe src/push_rois.py --api https://<USERNAME>-<SPACE_NAME>.hf.space
   ```

### B. ESP32-CAM (Mode Baterai / Power Bank Mandiri)
Di [firmware/esp32_cam_arduino/config.h](firmware/esp32_cam_arduino/config.h):
```cpp
#define ENABLE_CLOUD_AUTO_PUSH  1
#define CLOUD_FRAME_ENDPOINT    "https://<USERNAME>-<SPACE_NAME>.hf.space/predict/frame"
#define AUTO_PUSH_INTERVAL_MS   4000UL
```
Upload sekali lagi ke ESP32-CAM. Firmware sudah mendukung **HTTPS (`WiFiClientSecure`)**, sehingga saat ESP32-CAM menyala pakai power bank dan tersambung ke hotspot HP, frame otomatis terkirim ke Hugging Face Spaces → diprediksi → masuk Supabase → tampil live di dashboard!

*(Alternatif bila tetap ingin mode `ENABLE_CLOUD_AUTO_PUSH 0` sambil menampilkan overlay di laptop: jalankan `.\.venv\Scripts\python.exe src/live_cam_demo.py --api https://<USERNAME>-<SPACE_NAME>.hf.space`.)*

### C. ESP32 Main Board FreeRTOS
Di [firmware/esp32_freertos/include/comm_config.h](firmware/esp32_freertos/include/comm_config.h):
```cpp
#define CLOUD_API_BASE_URL      "https://<USERNAME>-<SPACE_NAME>.hf.space"
```
Firmware sudah mendukung HTTPS otomatis untuk `GET /observations/latest`, `POST /events/ir`, dan `POST /telemetry/edge`.

---

## Tips Saat Hari Demo
- Space gratis tertidur setelah ~48 jam tidak diakses. **Buka `https://<USERNAME>-<SPACE_NAME>.hf.space/dashboard` sekitar 2 menit sebelum presentasi** agar container aktif dan siap merespons cepat.
- Jangan lupa **jangan pernah menaruh `SUPABASE_SERVICE_ROLE_KEY` di firmware ESP32** — cukup simpan di Hugging Face Space Secrets.
