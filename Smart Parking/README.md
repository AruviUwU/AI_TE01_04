# Smart Parking System — Hybrid AI (Cloud + Edge)

Sistem pemantauan okupansi slot parkir berbasis **Hybrid AI** yang memisahkan:
- **Cloud AI (`PyTorch` + `FastAPI`):** Klasifikasi citra slot parkir (`EMPTY` / `OCCUPIED`) dari kamera ESP32-CAM.
- **Edge AI (`Scikit-learn` Decision Tree → `C/C++` di ESP32 FreeRTOS):** Validasi keputusan lokal menggunakan prediksi Cloud AI, skor *confidence*, umur observasi, status sebelumnya, dan event sensor IR jalur masuk/keluar.
- **Sensor IR + STM32 Blue Pill:** Mendeteksi kendaraan melewati jalur masuk/keluar (`ENTRY` / `EXIT`), debounce lokal, dan mengirim event NDJSON via UART ke ESP32 Main Board.
- **Supabase PostgreSQL:** Menyimpan riwayat observasi kamera, prediksi per slot, dan log event IR melalui backend server (tanpa menanam *service role key* di firmware).

Sistem **tidak menggunakan OCR atau pengenalan plat nomor**, dan **sensor IR tidak diperlakukan sebagai sensor okupansi langsung per slot**. Lihat rancangan lengkap di [PLAN.md](PLAN.md) dan laporan hasil di [LAPORAN_PROGRESS.md](LAPORAN_PROGRESS.md).

---

## Struktur Proyek

```text
Smart Parking/
├── config.json                  # Konfigurasi kamera, daftar slot (A01–A06), dan path
├── requirements.txt             # Dependensi produksi ringan Vercel (FastAPI + ONNX Runtime)
├── requirements-train.txt       # Dependensi lengkap training PyTorch/timm/scikit-learn lokal
├── vercel.json                  # Konfigurasi Vercel Fluid Compute (Python FastAPI)
├── api/index.py                 # Entrypoint ASGI FastAPI untuk Vercel
├── DEPLOY_VERCEL.md             # Panduan deploy gratis permanen ke Vercel Hobby
├── DEPLOY_CLOUDFLARE.md         # Alternatif demo lokal publik via Cloudflare Tunnel
├── start_demo_tunnel.ps1        # Skrip 1-klik: jalankan FastAPI + Cloudflare HTTPS Tunnel
├── Dockerfile                   # Container produksi (FastAPI + PyTorch CPU + Dashboard)
├── requirements-deploy.txt      # Dependensi headless ringan untuk container deploy
├── sql/
│   └── supabase_schema.sql      # Skema tabel PostgreSQL Supabase (3 tabel utama)
├── src/
│   ├── collect.py               # Akuisisi frame HTTP dari ESP32-CAM + label manual
│   ├── auto_roi.py              # Auto-detect garis marka slot parkir & pembagian grid cepat
│   ├── calibrate_roi.py         # Kalibrasi ROI (manual / --auto / --grid) -> data/rois.json
│   ├── extract_rois.py          # Ekstraksi crop 224x224 per slot
│   ├── import_public.py         # Importer dataset publik (CNRPark-EXT / PKLot)
│   ├── split_dataset.py         # Split 70/20/10 per sesi/grup (anti data leakage)
│   ├── split_hybrid.py          # Split gabungan publik + prototipe (transfer / finetune)
│   ├── check_dataset.py         # Audit kelas, duplikat MD5, kecerahan, & kolase sampel
│   ├── train_baseline.py        # Training 5 arsitektur Cloud AI (PyTorch)
│   ├── compare_models.py        # Perbandingan metrik, latency, ukuran, & grafik 5 model
│   ├── cloud_inference.py       # Engine inferensi checkpoint PyTorch (crop & full frame)
│   ├── api_server.py            # Server FastAPI Cloud AI (/health, /predict/*, /events/ir)
│   ├── supabase_store.py        # Klien REST Supabase PostgreSQL + riwayat & cek koneksi
│   ├── verify_live_api.py       # Skrip verifikasi end-to-end live FastAPI + Supabase
│   ├── live_cam_demo.py         # Live viewer OpenCV (ESP32-CAM -> FastAPI -> Supabase)
│   ├── log_edge_dataset.py      # Helper logger dataset Edge AI Phase 6 (CSV ground truth)
│   ├── ir_processor.py          # Debounce (2s) & sliding window (30s) event IR
│   ├── edge_common.py           # Skema fitur, encoding, & EdgeConfig
│   ├── edge_runtime.py          # Runtime validator Edge AI Python (mirror C/C++)
│   ├── train_edge_tree.py       # Training DecisionTreeClassifier Edge AI
│   └── export_edge_cpp.py       # Ekspor Decision Tree ke header C/C++ ESP32
├── web/
│   └── dashboard.html           # Dashboard web monitoring realtime (GET / atau /dashboard)
├── firmware/
│   ├── README.md                # Wiring pinout, protokol UART, & panduan PlatformIO
│   ├── common/uart_protocol.h   # Protokol NDJSON & IrWindowTracker (STM32/ESP32/Host)
│   ├── esp32_edge_ai/           # Header C/C++ Edge AI (edge_decision_tree.h)
│   ├── stm32_ir_node/           # Firmware STM32 Blue Pill (IR sensor + UART1 + gate)
│   ├── esp32_cam/               # Firmware ESP32-CAM (PlatformIO)
│   ├── esp32_cam_arduino/       # Firmware ESP32-CAM siap buka di Arduino IDE
│   ├── esp32_freertos/          # Firmware ESP32 Main Board (7 task FreeRTOS + Edge AI)
│   └── tests/                   # Uji unit C++ native (g++) untuk firmware
├── experiments/                 # Checkpoint best.pt & metrik 5 model Cloud AI
├── data/
│   ├── edge_ai_template.csv     # Header skema dataset Edge AI
│   └── reports/                 # Grafik evaluasi, kolase dataset, & demo frame TULT
└── tests/
    ├── test_cloud_api.py        # Unit test FastAPI Cloud AI
    └── test_edge_pipeline.py    # Unit test 10 skenario Edge AI & kesetaraan C/C++
```

---

## 1. Setup Environment Python

Disarankan menggunakan **Python 3.13** dan virtual environment `.venv` khusus proyek ini:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install --upgrade pip
# Untuk menjalankan Cloud AI Server & ONNX Runtime saja (sama dengan Vercel):
pip install -r requirements.txt
# Untuk training 5 model PyTorch & Edge AI Decision Tree di PC lokal:
pip install -r requirements-train.txt
```

> Untuk training dengan GPU NVIDIA, pasang `torch` dan `torchvision` versi CUDA dari [pytorch.org](https://pytorch.org/get-started/locally/).

---

## 2. Aktivasi Supabase & Menjalankan Cloud AI API

1. Buka **Supabase SQL Editor** di project Supabase kamu, lalu jalankan seluruh isi [sql/supabase_schema.sql](sql/supabase_schema.sql) untuk membuat tabel `camera_observations`, `slot_observations`, dan `ir_events`.
2. Salin `.env.example` menjadi `.env` di folder root `Smart Parking/`, lalu isi kredensial backend:

   ```powershell
   Copy-Item .env.example .env
   ```

   Edit `.env`:
   ```dotenv
   SUPABASE_URL=https://<project-ref>.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=<service-role-key>
   ```
   *(File `.env` otomatis diabaikan oleh `.gitignore`. Jangan pernah menaruh kunci Supabase di firmware ESP32.)*

3. Jalankan server FastAPI Cloud AI:

   ```powershell
   .\.venv\Scripts\uvicorn.exe api_server:app --app-dir src --host 0.0.0.0 --port 8000
   ```

4. Verifikasi live API & konektivitas Supabase di terminal kedua:

   ```powershell
   # Uji API lokal (tetap berjalan walau Supabase belum diisi)
   .\.venv\Scripts\python.exe src/verify_live_api.py --base-url http://127.0.0.1:8000

   # Uji API + wajib terhubung & tersimpan ke Supabase
   .\.venv\Scripts\python.exe src/verify_live_api.py --base-url http://127.0.0.1:8000 --require-supabase
   ```

### Daftar Endpoint Cloud AI API

| Method | Endpoint | Fungsi |
|---|---|---|
| `GET` | `/` atau `/dashboard` | Dashboard web monitoring realtime (kamera, peta slot, status IR, riwayat Supabase) |
| `GET` | `/dashboard/state` | Snapshot JSON terpadu untuk dashboard web |
| `POST` | `/capture/predict` | Tarik 1 frame langsung dari ESP32-CAM, inferensi ROI, & simpan ke Supabase |
| `GET` | `/camera/latest.jpg` | Frame terbaru hasil inferensi lengkap dengan kotak ROI |
| `GET` | `/health` | Status checkpoint model, device (`cuda`/`cpu`), ROI, & status konfigurasi Supabase |
| `GET` | `/supabase/check` | Cek konektivitas langsung & keberadaan 3 tabel di Supabase PostgreSQL |
| `GET` | `/rois` | Ambil koordinat ROI aktif yang sedang dipakai server |
| `POST` | `/rois` | Perbarui koordinat ROI di server cloud tanpa rebuild (via `src/push_rois.py`) |
| `POST` | `/rois/auto` | Deteksi otomatis kotak ROI dari garis pembatas (upload gambar atau tarik ESP32-CAM) |
| `POST` | `/predict/slot` | Klasifikasi 1 crop slot parkir (`EMPTY`/`OCCUPIED` + `confidence`) |
| `POST` | `/predict/frame` | Potong seluruh ROI dari 1 frame penuh, batch inference, & simpan ke Supabase |
| `GET` | `/observations/latest` | Ambil hasil observasi terakhir per `camera_id` (dipoll oleh ESP32 Main Board) |
| `POST` | `/events/ir` | Terima event JSON sensor IR, jalankan debounce, & simpan log ke Supabase |
| `GET` | `/events/ir/status` | Cek status jendela aktif IR (30 detik) & riwayat event IR terakhir |
| `POST` | `/telemetry/edge` | Terima ringkasan keputusan Edge AI & status darurat dari ESP32 FreeRTOS |
| `GET` | `/telemetry/latest` | Ambil telemetri Edge AI terakhir per `device_id` |

---

## 3. Pipeline Dataset & Training Cloud AI

### A. Akuisisi Data Prototipe (ESP32-CAM + Miniatur)

Edit `config.json` (`camera.capture_url`, `camera_id`, `slots`), lalu jalankan berurutan:

| Langkah | Perintah | Output |
|---|---|---|
| 1. Ambil frame & label | `python src/collect.py --session siang --note "lampu ruangan"` | `data/raw/<sesi>/*.jpg` + `labels.csv` |
| 2. Kalibrasi ROI | `python src/calibrate_roi.py --capture` (atau `--auto` / `--grid 1x6`) | `data/rois.json` + preview |
| 3. Ekstrak crop `224×224` | `python src/extract_rois.py` | `data/crops/<sesi>/<LABEL>/` |
| 4. Split anti-leakage | `python src/split_dataset.py` | `data/dataset/{train,validation,test}/` |
| 5. Audit kualitas | `python src/check_dataset.py` | Laporan + `samples_*.jpg` |

### B. Dataset Publik & Hybrid Transfer / Fine-Tuning

```powershell
# Impor dataset publik (CNRPark-EXT atau PKLot)
python src/import_public.py --source cnrpark-ext --root <folder_patches> --labels <folder_LABELS> --cap 200

# Gabungkan dataset publik + prototipe (mode transfer untuk ukur domain gap, lalu finetune)
python src/split_hybrid.py --mode transfer
python src/split_hybrid.py --mode finetune
```

### C. Training & Perbandingan 5 Model Cloud AI

```powershell
# Contoh melatih baseline MobileNetV3-Small (pilihan --model: mobilenetv3_small, efficientnet_b0, resnet18, densenet121, vit_tiny)
python src/train_baseline.py --model mobilenetv3_small --dataset data/dataset_hybrid --out-dir experiments/mobilenetv3_hybrid

# Bandingkan seluruh hasil eksperimen
python src/compare_models.py --runs experiments/task3_mobilenetv3_small_public experiments/task4_* --out-dir data/reports/task4_comparison_public
```

Hasil eksperimen publik saat ini (9.200 crop CNRPark-EXT): **MobileNetV3-Small** unggul dengan **akurasi test 99,08%**, F1-macro **99,08%**, latensi **3,00 ms**, dan ukuran checkpoint **5,92 MB**.

---

## 4. Pipeline Edge AI (Decision Tree → C/C++)

Untuk mengumpulkan dataset nyata Phase 6 (observasi Cloud AI + event IR + `ground_truth` aktual), gunakan helper logger:

```powershell
.\.venv\Scripts\python.exe src/log_edge_dataset.py --capture-first --out data/edge_ai_real.csv
```

Setelah data observasi Cloud AI + event IR + `ground_truth` aktual terkumpul sesuai skema [data/edge_ai_template.csv](data/edge_ai_template.csv):

```powershell
python src/train_edge_tree.py `
  --csv data/edge_ai_real.csv `
  --out-dir experiments/task5_edge_tree `
  --cpp-out firmware/esp32_edge_ai/edge_decision_tree.h
```

Perintah di atas otomatis melatih `DecisionTreeClassifier`, menyimpan metrik & aturan pohon di `experiments/task5_edge_tree/`, serta memperbarui header C/C++ yang di-`#include` oleh firmware `firmware/esp32_freertos/`.

---

## 5. Deploy Publik Gratis (Vercel Hobby & Cloudflare Tunnel)

- **URL HTTPS permanen (tetap hidup walau laptop mati):** ikuti [DEPLOY_VERCEL.md](DEPLOY_VERCEL.md) — menggunakan `best.onnx` (~5,8 MB) + `onnxruntime` di Vercel Fluid Compute (Root Directory: `Smart Parking`, cukup isi `SUPABASE_URL` & `SUPABASE_SERVICE_ROLE_KEY`).
- **Alternatif demo lokal langsung ke ESP32-CAM LAN:** jalankan `.\start_demo_tunnel.ps1` sesuai [DEPLOY_CLOUDFLARE.md](DEPLOY_CLOUDFLARE.md).

---

## 6. Firmware (STM32 Blue Pill, ESP32-CAM, & ESP32 FreeRTOS)

Panduan wiring pinout, protokol UART NDJSON, dan perintah PlatformIO lengkap tersedia di [firmware/README.md](firmware/README.md).

---

## 7. Pengujian Otomatis (Python + C++ Host)

```powershell
# 1. Unit test Cloud AI API & 10 skenario Edge AI (Python)
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 2. Unit test C++ native untuk protokol UART, debounce IR, edge_decision_tree.h, & esp32_freertos
g++ -std=c++17 -Wall -Wextra -Werror -Ifirmware/common -Ifirmware/esp32_edge_ai -Ifirmware/esp32_freertos/lib/edge_ai -Ifirmware/esp32_freertos/lib/memory firmware/tests/test_firmware_host.cpp firmware/esp32_freertos/lib/memory/memory.cpp -o firmware/tests/test_firmware_host.exe
.\firmware\tests\test_firmware_host.exe
```

---

## Keterbatasan & Kejujuran Eksperimen

- Evaluasi **99,08%** berasal dari dataset publik **CNRPark-EXT** (plus validasi visual 54/54 slot pada 4 foto parkir penuh termasuk 2 foto kampus TULT); evaluasi pada prototipe **ESP32-CAM + mobil miniatur** menyusul setelah akuisisi data fisik.
- File `firmware/esp32_edge_ai/edge_decision_tree.h` saat ini adalah **header bootstrap** untuk kompilasi dan uji pipeline, bukan klaim performa model Edge AI final. Model final harus dilatih ulang menggunakan `ground_truth` lapangan pada Phase 6–7.
- Lisensi dataset publik: **PKLot** (CC BY 4.0) dan **CNRPark-EXT** (ODbL v1.0) — wajib mencantumkan atribusi sesuai ketentuan masing-masing bila mendistribusikan turunan dataset.
