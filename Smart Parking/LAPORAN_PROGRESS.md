# Laporan Progres Pengembangan Sistem Smart Parking Berbasis Hybrid AI (Cloud + Edge)

**Tanggal Laporan:** 5 Desember 2026  
**Status Proyek:** Tahap Implementasi & Validasi Modul Software/AI Selesai; Siap Masuk Tahap Integrasi Hardware & Akuisisi Data Prototipe  

---

## 1. Ringkasan Eksekutif

Sistem Smart Parking dikembangkan menggunakan arsitektur **Hybrid AI** yang memisahkan proses **klasifikasi visual berbasis citra (Cloud AI)** dan **validasi keputusan lokal berbasis sensor & aturan temporal (Edge AI)**. Sistem tidak menggunakan OCR maupun pengenalan plat nomor kendaraan.

Hingga laporan ini disusun, seluruh fondasi *software* dan *machine learning* utama telah berhasil dibangun dan diuji:

1. **Pipeline Dataset & Preprocessing Cloud AI:** Selesai diimplementasikan, mencakup skrip akuisisi kamera ESP32-CAM, kalibrasi ROI, ekstraksi crop, importer dataset publik, serta pembagian dataset bebas *data leakage*.
2. **Eksperimen & Perbandingan 5 Model Cloud AI:** Telah dijalankan secara penuh pada **9.200 citra crop dataset publik CNRPark-EXT** menggunakan GPU NVIDIA GeForce RTX 3060. **MobileNetV3-Small** terpilih sebagai model terbaik dengan **akurasi test 99,08%**, **F1-score 99,08%**, **OCCUPIED recall 99,50%**, ukuran checkpoint paling ringkas (**5,92 MB**), dan latensi inferensi **3,00 ms/gambar**.
3. **Cloud AI API & Skema Penyimpanan Supabase:** Server inferensi berbasis **FastAPI** (`src/api_server.py`) dan skema PostgreSQL Supabase (`sql/supabase_schema.sql`) telah diimplementasikan serta diuji menggunakan checkpoint terlatih pada **4 citra area parkir penuh** (2 citra contoh top-down: 12 & 16 slot, serta **2 foto nyata area parkir kampus TULT**: 17 & 9 slot) dengan hasil **54 dari 54 slot (100%) terdeteksi tepat**.
4. **Edge AI Decision Tree, Pemrosesan IR, & Ekspor C/C++:** Modul pelatihan `DecisionTreeClassifier` (`scikit-learn`), pemrosesan debounce/windowing sensor IR (`IRProcessor`), validator aturan & temporal (`EdgeValidator`), serta generator header C/C++ untuk ESP32 (`edge_decision_tree.h`) telah selesai dibuat dan lolos uji 10 skenario simulasi.

**Catatan Kejujuran Eksperimen:**  
- Performa klasifikasi citra (99,08%) merupakan hasil evaluasi nyata pada dataset publik **CNRPark-EXT** (*domain* parkir dunia nyata), serta telah diuji generalisasinya secara visual pada **2 foto nyata area parkir kampus TULT** (26/26 slot tepat). Namun evaluasi pada prototipe fisik **ESP32-CAM + mobil miniatur** belum dilakukan karena akuisisi data hardware belum dijalankan.
- Pengujian modul Edge AI saat ini memverifikasi kebenaran logika pipeline, debounce IR, fallback keamanan, dan kesetaraan kode C/C++ menggunakan **data simulasi** (`tests/test_edge_pipeline.py`), bukan klaim performa model Edge AI final di lapangan.

---

## 2. Peta Progres terhadap Roadmap Pengembangan

| Phase | Pekerjaan (sesuai `PLAN.md`) | Status Saat Ini | Keterangan |
|---|---|---|---|
| **1** | Persiapan dataset Cloud AI | **Selesai (Publik)** / **Menunggu Hardware (Prototipe)** | Pipeline akuisisi, ROI, split anti-leakage, & 9.200 crop CNRPark-EXT siap. Foto prototipe ESP32-CAM belum diambil. |
| **2** | Preprocessing & baseline MobileNetV3-Small | **Selesai** | Akurasi test **99,08%**, F1-score **99,08%** (`experiments/task3_mobilenetv3_small_public`). |
| **3** | Eksperimen 5 model Cloud AI | **Selesai** | MobileNetV3-Small, EfficientNet-B0, ResNet18, DenseNet121, dan ViT-Tiny telah dilatih & dibandingkan pada split identik. |
| **4** | Implementasi pembacaan IR sensor & event logging | **Selesai (Backend/Logika)** / **Menunggu Hardware** | `IRProcessor` (debounce 2s, window 30s) & endpoint `/events/ir` teruji; pembacaan GPIO fisik di STM32 menyusul. |
| **5** | Integrasi komunikasi STM32–ESP32 (UART) | **Belum (Tahap Hardware)** | Format JSON event IR sudah didefinisikan; firmware UART STM32–ESP32 belum diuji di board fisik. |
| **6** | Pengumpulan observasi Cloud AI, event IR, & ground truth | **Siap Skema & Template** | Template `data/edge_ai_template.csv` & tabel Supabase siap; menunggu pengambilan data nyata dari hardware. |
| **7** | Training & evaluasi Decision Tree Edge AI | **Pipeline Selesai (Teruji Simulasi)** | `src/train_edge_tree.py` siap digunakan untuk data nyata setelah Phase 6 selesai. |
| **8** | Export Decision Tree ke C/C++ | **Selesai & Terverifikasi** | `src/export_edge_cpp.py` menghasilkan header C/C++ (`edge_decision_tree.h`) yang setara dengan prediksi `scikit-learn`. |
| **9** | Integrasi Edge AI dengan FreeRTOS | **Belum (Tahap Firmware)** | Logika C/C++ (`edge_validate_slot`) siap ditanam ke task FreeRTOS di ESP32 Main Board. |
| **10** | Pengujian keseluruhan sistem | **Teruji Parsial (Unit & API)** | 5/5 uji unit & integrasi software lulus (`unittest`); uji *end-to-end* hardware fisik dijadwalkan berikutnya. |

---

## 3. Arsitektur Sistem Hybrid AI

Sistem membagi tanggung jawab komputasi antara **Cloud AI** (analisis visual berat) dan **Edge AI** (validasi cepat berbasis konteks lokal dan *safety fallback*), sehingga sistem tetap aman ketika koneksi cloud terganggu atau hasil kamera kurang meyakinkan.

![Arsitektur Sistem Smart Parking Hybrid AI](data/reports/progress/hybrid_architecture.png)

Komponen utama dalam arsitektur:
- **ESP32-CAM (`CAM_01`):** Mengambil frame JPEG area parkir yang dipotong berdasarkan kalibrasi ROI per slot (`A01`–`A06`, dst.).
- **IR / Break-Beam Sensors + STM32 Blue Pill:** 2–4 sensor pada jalur masuk/keluar mendeteksi lintasan kendaraan (`ENTRY` / `EXIT`), melakukan filtering lokal, dan mengirim event via UART ke ESP32 Main Board. *Sensor IR diperlakukan sebagai sinyal peristiwa jalur, bukan bukti okupansi slot langsung.*
- **Cloud AI Server (`src/api_server.py`):** Server FastAPI yang menjalankan inferensi **MobileNetV3-Small** pada crop slot `224×224` dan menghasilkan prediksi `EMPTY`/`OCCUPIED` beserta skor `confidence`.
- **Edge AI (`ESP32 Main Board`):** Menggabungkan prediksi Cloud AI, `confidence`, umur observasi (`observation_age`), status slot sebelumnya (`previous_state`), dan jendela event IR untuk menghasilkan keputusan akhir (`EMPTY`, `OCCUPIED`, atau `UNCERTAIN`) serta status kesehatan sistem (`NORMAL`, `UNCERTAIN`, `DEGRADED`, `FAULT`).
- **Supabase PostgreSQL (`sql/supabase_schema.sql`):** Menyimpan riwayat observasi kamera, status per slot, dan log event IR melalui backend server (tanpa menanam *service role key* di firmware ESP32).

---

## 4. Progres Cloud AI: Persiapan Dataset & Preprocessing

### 4.1 Pipeline Pengumpulan & Penyiapan Data
Seluruh skrip penyiapan data di folder `src/` telah diimplementasikan:
- `src/collect.py`: Pengambilan frame dari endpoint HTTP ESP32-CAM dan pencatatan label per sesi/ronde (`labels.csv`).
- `src/calibrate_roi.py` & `src/extract_rois.py`: Kalibrasi koordinat ROI slot parkir (`data/rois.json`) dan ekstraksi crop ke `224×224` piksel.
- `src/import_public.py`: Importer dataset publik **CNRPark-EXT** dan **PKLot Segmented** dengan pembatasan sampel (`--cap`) dan deduplikasi grup.
- `src/split_dataset.py` & `src/split_hybrid.py`: Pembagian dataset berbasis kelompok sesi/tanggal untuk mencegah *data leakage*, mendukung mode `transfer` maupun `finetune` saat data prototipe sudah tersedia.
- `src/check_dataset.py`: Audit keseimbangan kelas, deteksi duplikat MD5, statistik kecerahan, dan pembuatan kolase sampel.

### 4.2 Profil Dataset Publik yang Digunakan (`CNRPark-EXT`)
Untuk eksperimen awal Cloud AI, digunakan dataset publik **CNRPark-EXT** dengan pengaturan `--cap 200` per kelas per tanggal:
- **Total Data:** **9.200 citra crop** (`224×224` piksel), tersebar di **23 grup tanggal** (12 November 2015 – 12 Februari 2016), masing-masing 400 citra/tanggal.
- **Strategi Anti-Leakage:** Pembagian dilakukan per **tanggal utuh untuk semua kamera** (`seed=42`). Citra dari tanggal yang sama tidak pernah bercampur antar *train*, *validation*, dan *test*.
- **Distribusi Split & Keseimbangan Kelas (50% EMPTY / 50% OCCUPIED):**
  - **Train:** 15 tanggal = **6.000 crop** (3.000 `EMPTY`, 3.000 `OCCUPIED`) — 65,2%
  - **Validation:** 5 tanggal = **2.000 crop** (1.000 `EMPTY`, 1.000 `OCCUPIED`) — 21,7%
  - **Test:** 3 tanggal = **1.200 crop** (600 `EMPTY`, 600 `OCCUPIED`) — 13,0%
- **Konsistensi Kecerahan:** Rata-rata kecerahan relatif seragam antar split (`102,2–102,5` pada Train; `105,5–108,0` pada Validation; `100,5–102,2` pada Test).
- **Augmentasi Training:** `RandomResizedCrop(224, scale=(0.85, 1.0))`, `RandomHorizontalFlip(p=0.5)`, `RandomRotation(10°)`, dan `ColorJitter(brightness=0.25, contrast=0.25)`.

![Ringkasan Dataset CNRPark-EXT dan Strategi Split Anti-Leakage](data/reports/progress/dataset_split_overview.png)

Berikut contoh visual sampel crop dari dataset yang digunakan untuk pelatihan dan pengujian:

| Sampel Data Training (`samples_train.jpg`) | Sampel Data Testing (`samples_test.jpg`) |
|---|---|
| ![Sampel Training](data/reports/dataset_public/samples_train.jpg) | ![Sampel Testing](data/reports/dataset_public/samples_test.jpg) |

---

## 5. Progres Cloud AI: Eksperimen & Perbandingan 5 Model

### 5.1 Pengaturan Eksperimen
Kelima arsitektur yang direncanakan pada `PLAN.md` dilatih pada dataset dan pembagian data yang sama menggunakan perangkat keras **NVIDIA GeForce RTX 3060 (`cuda`)**:
- **Hyperparameter:** `batch_size = 16`, `epochs_max = 50`, optimizer `AdamW`, loss `CrossEntropyLoss`, *early stopping* `patience = 8` berdasarkan *validation loss*, `seed = 42`.
- **Learning Rate:** `0.001` untuk seluruh model CNN (`MobileNetV3-Small`, `EfficientNet-B0`, `ResNet18`, `DenseNet121`), dan `0.0001` untuk `ViT-Tiny` (agar konvergensi transformer stabil).
- Pemilihan checkpoint terbaik dilakukan pada *validation set*; *test set* (1.200 gambar) hanya dievaluasi satu kali di akhir.

### 5.2 Tabel Hasil Evaluasi pada Test Set (1.200 Gambar)

| Model | LR | Best Epoch / Ran | Accuracy | Precision (Macro) | Recall (Macro) | F1-Score (Macro) | OCCUPIED Recall | Total Error (FP / FN) | Latency `bs=1` (ms) | Size (MB) | Params | Train Time (s) | Peak VRAM (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **MobileNetV3-Small** | 0.001 | 7 / 15 | **99,08%** | **99,09%** | **99,08%** | **99,08%** | **99,50%** | **11 (8 / 3)** | 3,00 | **5,92** | **1,52M** | **145,88** | **294,11** |
| DenseNet121 | 0.001 | 15 / 23 | 98,83% | 98,84% | 98,83% | 98,83% | 99,50% | 14 (11 / 3) | 10,00 | 27,07 | 6,96M | 1064,33 | 2116,60 |
| EfficientNet-B0 | 0.001 | 23 / 31 | 98,67% | 98,67% | 98,67% | 98,67% | 98,17% | 16 (5 / 11) | 5,04 | 15,56 | 4,01M | 740,20 | 1435,31 |
| ViT-Tiny | 0.0001 | 3 / 11 | 98,08% | 98,12% | 98,08% | 98,08% | 99,50% | 23 (20 / 3) | 3,55 | 21,12 | 5,52M | 208,87 | 551,52 |
| ResNet18 | 0.001 | 10 / 18 | 98,00% | 98,00% | 98,00% | 98,00% | 98,00% | 24 (12 / 12) | **1,36** | 42,71 | 11,18M | 291,81 | 523,96 |

### 5.3 Visualisasi Hasil Training & Evaluasi 5 Model

![Kurva Validasi Training 5 Model](data/reports/task4_comparison_public/training_curves.png)

![Perbandingan Metrik Klasifikasi 5 Model](data/reports/task4_comparison_public/metrics_comparison.png)

![Confusion Matrix 5 Model pada Test Set](data/reports/task4_comparison_public/confusion_matrices.png)

![Trade-off Akurasi vs Latensi dan Ukuran Model](data/reports/task4_comparison_public/efficiency_tradeoff.png)

### 5.4 Analisis Pemilihan Model Cloud AI
Berdasarkan hasil perbandingan pada `data/reports/task4_comparison_public/comparison_summary.json`:
1. **Performa Klasifikasi Terbaik:** **MobileNetV3-Small** mencapai akurasi tertinggi (**99,08%**) dan F1-macro tertinggi (**99,08%**), dengan hanya **11 kesalahan** dari 1.200 sampel uji (8 *false positive* dan 3 *false negative*), serta *OCCUPIED recall* sebesar **99,50%**.
2. **Efisiensi Komputasi Terbaik:** Dibandingkan DenseNet121 (posisi kedua akurasi 98,83%), MobileNetV3-Small memiliki ukuran file **4,6× lebih kecil** (5,92 MB vs 27,07 MB), **3,3× lebih cepat** pada latensi batch=1 (3,00 ms vs 10,00 ms), serta **7,2× lebih hemat VRAM** (294 MB vs 2.117 MB).
3. **Kesimpulan Seleksi:** **MobileNetV3-Small** ditetapkan sebagai model Cloud AI utama (`experiments/task3_mobilenetv3_small_public/best.pt`).

---

## 6. Implementasi Cloud API, Demo Inferensi Frame, & Integrasi Supabase

### 6.1 Layanan Inferensi FastAPI (`src/api_server.py` & `src/cloud_inference.py`)
Backend Cloud AI telah dibangun menggunakan **FastAPI** dengan endpoint berikut:
- `GET /health`: Memeriksa status pemuatan checkpoint model, perangkat (`cuda`/`cpu`), ROI, dan status konfigurasi Supabase.
- `POST /predict/slot`: Mengklasifikasikan satu gambar crop slot parkir menjadi `EMPTY`/`OCCUPIED` + `confidence` + probabilitas per kelas.
- `POST /predict/frame`: Menerima satu frame penuh area parkir, memotong seluruh slot berdasarkan koordinat ROI, menjalankan *batch inference*, dan menghasilkan JSON observasi terstruktur (`observation_id`, `camera_id`, `timestamp`, `inference_ms`, daftar `slots`).
- `GET /observations/latest`: Mengambil hasil observasi terakhir per `camera_id`.
- `POST /events/ir`: Menerima payload JSON event IR (`ENTRY`/`EXIT`), melakukan debounce otomatis, dan mengembalikan status fitur IR aktif.

### 6.2 Skema Database Supabase (`sql/supabase_schema.sql` & `src/supabase_store.py`)
Skema PostgreSQL Supabase telah disiapkan untuk tiga tabel utama:
1. `camera_observations` — metadata setiap frame observasi (`observation_id`, `camera_id`, `observed_at`, `model_name`, `inference_ms`).
2. `slot_observations` — hasil klasifikasi per slot (`slot_id`, `prediction`, `confidence`, relasi `observation_id`).
3. `ir_events` — log event sensor IR beserta status penerimaan setelah *debounce* (`accepted`).

### 6.3 Contoh Hasil Inferensi Frame Area Parkir Penuh (4 Pengujian)
Sebagai validasi visual kemampuan pemotongan ROI dan inferensi multi-slot, dilakukan empat pengujian frame penuh menggunakan model **MobileNetV3-Small** (total **54 slot ROI**, seluruhnya **54/54 tepat**):

1. **Skenario Lahan Kosong Top-Down (`parking-lot-example.png` — 12 slot `A01`–`A06`, `B01`–`B06`):**  
   Seluruh 12 slot terdeteksi akurat sebagai `EMPTY` dengan nilai *confidence* `1.00`, termasuk slot yang memiliki bayangan pohon.

![Hasil Inferensi Frame 12 Slot Kosong](data/reports/parking_lot_example_result.jpg)

2. **Skenario Okupansi Campuran Top-Down (`parking-lot-example-2.png` — 16 slot `A01`–`A08`, `B01`–`B08`):**  
   Dari total 16 slot ROI, model mendeteksi tepat **6 slot `OCCUPIED`** (`A02`, `A05`, `A06`, `B03`, `B05`, `B07` dengan berbagai warna kendaraan: putih, hitam, silver, dan biru) dan **10 slot `EMPTY`** (`A01`, `A03`, `A04`, `A07`, `A08`, `B01`, `B02`, `B04`, `B06`, `B08`), seluruhnya dengan *confidence* `1.00` (**16/16 slot tepat**), tanpa salah deteksi akibat bayangan pohon.

![Hasil Inferensi Frame 16 Slot Campuran](data/reports/parking_lot_example_2_result.jpg)

3. **Foto Nyata Area Parkir TULT — Skenario 2 Jalur (`parking-lot-tult-2.jpeg` — 17 slot `L01`–`L09`, `R01`–`R08`):**  
   Pengujian pada foto kondisi lapangan nyata (sudut pandang miring dari atas, permukaan *paving block*, pencahayaan agak berkabut, dan sebagian tertutup daun pohon). Model mendeteksi tepat **5 slot `OCCUPIED`** (`L05`, `R04`, `R05`, `R06`, `R08` — *confidence* `1.00`) dan **12 slot `EMPTY`** (`L01`–`L04`, `L06`–`L09`, `R01`–`R03`, `R07` — *confidence* `0.93`–`1.00`), dengan akurasi **17/17 slot (100%)**.

![Hasil Inferensi Foto Nyata TULT 17 Slot](data/reports/parking_lot_tult_2_result.jpg)

4. **Foto Nyata Area Parkir TULT — Skenario 1 Deret (`parking-lot-tult-3.jpeg` — 9 slot `S01`–`S09`):**  
   Pengujian pada deret slot parkir nyata dengan variasi kendaraan putih (`S05`, `OCCUPIED`, *confidence* `1.00`), mobil hitam yang sebagian tertutup rimbun daun pohon (`S09`, `OCCUPIED`, *confidence* `0.84`), dan 7 slot kosong (`S01`–`S04`, `S06`–`S08`, `EMPTY`, *confidence* `0.99`–`1.00`). Seluruh **9/9 slot (100%)** terprediksi tepat. Penurunan *confidence* pada `S09` akibat oklusi daun (`0.84`, masih di atas ambang `0.70`) juga menunjukkan relevansi mekanisme validasi *confidence* pada Edge AI.

![Hasil Inferensi Foto Nyata TULT 9 Slot](data/reports/parking_lot_tult_3_result.jpg)

---

## 7. Implementasi Edge AI (Decision Tree), Pemrosesan IR, & Ekspor C/C++

Untuk mencegah kesalahan keputusan apabila hasil Cloud AI ragu-ragu, terlambat, terputus, atau bertentangan dengan aktivitas sensor IR, telah dibangun modul Edge AI (`src/edge_common.py`, `src/ir_processor.py`, `src/edge_runtime.py`, `src/train_edge_tree.py`, dan `src/export_edge_cpp.py`).

![Alur Validasi Hybrid Edge AI dan 10 Skenario Uji](data/reports/progress/edge_validation_flowchart.png)

### 7.1 Fitur, Konfigurasi, & Guardrail Keamanan
- **7 Fitur Input Decision Tree:** `cloud_prediction`, `confidence`, `observation_age`, `previous_state`, `ir_entry_event`, `ir_exit_event`, dan `camera_id`.
- **Konfigurasi Rule & Temporal (`EdgeConfig`):**
  - Ambang kepercayaan minimum (`min_confidence`): **0,70**
  - Batas kedaluwarsa data Cloud (`max_observation_age_s`): **15,0 detik**
  - Konfirmasi temporal perubahan status (`confirm_steps`): **2 observasi berturut-turut**
  - Filter debounce sensor IR (`ir_debounce_s`): **2,0 detik**
  - Jendela waktu aktif event IR (`ir_window_s`): **30,0 detik**
- **Keputusan Fallback:** Sistem mengembalikan output `UNCERTAIN` dengan state `DEGRADED` saat koneksi Cloud putus atau data kedaluwarsa (> 15 detik), state `FAULT` saat kegagalan hardware, serta `UNCERTAIN` saat confidence rendah (< 0,70) atau terjadi konflik antara arah IR dan prediksi kamera.

### 7.2 Ekspor ke Header C/C++ untuk ESP32
Skrip `src/export_edge_cpp.py` mengonversi model `DecisionTreeClassifier` terlatih menjadi file header C/C++ mandiri (`edge_decision_tree.h`) yang berisi:
- Fungsi `edge_tree_predict(const EdgeFeatures* f)` (rantai `if-else` deterministik tanpa ketergantungan library ML berat).
- Fungsi `edge_validate_slot(...)` yang menggabungkan pengecekan *hardware fault*, koneksi cloud, umur observasi, *confidence*, konsistensi IR, konfirmasi temporal, dan inferensi Decision Tree.

---

## 8. Verifikasi & Pengujian Otomatis (`unittest`)

Seluruh modul *software* telah diuji menggunakan test suite di folder `tests/` (`python -m unittest discover -s tests -v`), dengan hasil **5/5 pengujian LULUS (0,518 detik)**:

1. `CloudAPITests.test_health` — Memverifikasi status server FastAPI dan pemuatan model MobileNetV3-Small (**OK**).
2. `CloudAPITests.test_predict_slot_real_crops` — Menguji endpoint `/predict/slot` menggunakan citra nyata dari `data/dataset_public/test/` untuk kelas `EMPTY` dan `OCCUPIED` (**OK**).
3. `CloudAPITests.test_predict_frame_with_rois_and_latest` — Menguji endpoint `/predict/frame` dengan ROI multi-slot serta penyimpanan state ke `/observations/latest` (**OK**).
4. `CloudAPITests.test_ir_event_endpoint_debounce` — Menguji endpoint `/events/ir` dan mekanisme debounce untuk trigger berulang dalam 0,4 detik (**OK**).
5. `EdgePipelineTests.test_10_scenarios_and_export` — Menguji seluruh **10 skenario uji minimal Bagian 8 `PLAN.md`** pada data simulasi, serta memverifikasi bahwa prediksi fungsi C/C++ hasil ekspor (`edge_tree_predict`) identik 100% dengan model `scikit-learn` (**OK**).

---

## 9. Keterbatasan Saat Ini & Rencana Kerja Selanjutnya

### Keterbatasan / Gap yang Teridentifikasi
1. **Domain Gap Prototipe Miniatur:** Meskipun model MobileNetV3-Small telah teruji akurat pada dataset publik (CNRPark-EXT) maupun foto nyata area parkir kampus TULT, performanya belum diuji pada prototipe fisik **mobil miniatur dengan kamera ESP32-CAM** (perbedaan skala, tekstur miniatur, dan kualitas optik lensa ESP32-CAM).
2. **Data Latih Edge AI Nyata Belum Tersedia:** Decision Tree baru diuji menggunakan pipeline & data simulasi; *ground truth* kondisi parkir nyata yang dipasangkan dengan observasi Cloud AI dan event IR fisik masih perlu dikumpulkan.
3. **Integrasi Hardware & Supabase Live Belum Dijalankan:** Komunikasi UART STM32–ESP32, task FreeRTOS pada ESP32 Main Board, jendela GUI kalibrasi ROI fisik, dan penyambungan *live* ke instance Supabase masih berstatus *pending*.

### Rencana Tindak Lanjut
1. **Akuisisi Data Prototipe Fisik:** Menjalankan `src/collect.py` & `src/calibrate_roi.py` bersama ESP32-CAM dan prototipe mobil miniatur di beberapa variasi pencahayaan (siang/malam/lampu).
2. **Evaluasi Transfer & Fine-Tuning:** Menggunakan `src/split_hybrid.py` (`--mode transfer` lalu `--mode finetune`) untuk mengukur *domain gap* dan menyesuaikan bobot MobileNetV3-Small terhadap domain miniatur.
3. **Integrasi Firmware STM32–ESP32 & Pengumpulan Dataset Edge AI:** Mengimplementasikan pembacaan sensor IR di STM32 Blue Pill, komunikasi UART ke ESP32, serta pencatatan observasi ke format `data/edge_ai_template.csv` dengan *ground truth* aktual.
4. **Training Final Edge AI & Uji End-to-End:** Melatih ulang `train_edge_tree.py` dengan data lapangan nyata, menanam `edge_decision_tree.h` ke FreeRTOS ESP32, mengaktifkan penyimpanan Supabase, dan melakukan uji penuh 10 skenario pada hardware nyata.
