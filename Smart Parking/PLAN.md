# Smart Parking System — AI Training Plan

## 1. Overview

Sistem Smart Parking menggunakan pendekatan Hybrid AI yang menggabungkan:

- **Cloud AI:** Mengklasifikasikan kondisi slot parkir berdasarkan gambar dari ESP32-CAM.
- **Edge AI:** Memvalidasi hasil Cloud AI menggunakan Decision Tree pada ESP32 Main Board.
- **IR Sensor:** Mendeteksi peristiwa kendaraan melewati area masuk atau keluar parkir.
- **Supabase:** Menyimpan hasil observasi, riwayat, dan data dashboard.
- **STM32 Blue Pill:** Mengelola input/event lokal dan berkomunikasi dengan ESP32 Main Board.

Sistem tidak menggunakan OCR atau pengenalan plat nomor kendaraan.

## 2. Cloud AI — Image Classification

### Tujuan

Mengklasifikasikan kondisi setiap slot parkir berdasarkan gambar dari ESP32-CAM.

### Kelas

| Class | Keterangan |
|---|---|
| EMPTY | Slot parkir kosong |
| OCCUPIED | Slot parkir terisi |

Status UNCERTAIN digunakan pada tahap validasi sistem, bukan sebagai kelas utama dataset gambar.

### Dataset

Sumber dataset yang dapat digunakan:
- PKLot
- CNRPark-EXT
- Roboflow Universe
- Kaggle
- Dataset gambar yang diambil sendiri

Dataset harus diperiksa lisensi dan kesesuaian penggunaannya.

### Preprocessing

- Resize gambar menjadi 224 × 224.
- Normalisasi gambar.
- Augmentasi seperlunya.
- Pembagian dataset dengan mempertimbangkan kesamaan waktu dan lokasi pengambilan gambar agar tidak terjadi data leakage.

Pembagian awal: 70% training, 20% validation, dan 10% testing.

### Model yang Dibandingkan

Lima arsitektur image classification:

1. MobileNetV3-Small
2. EfficientNet-B0
3. ResNet18
4. DenseNet121
5. ViT-Tiny

Semua model menggunakan dataset dan pembagian data yang sama.

### Evaluasi

- Accuracy
- Precision
- Recall
- F1-score
- Confusion Matrix
- Model Size
- Inference Time
- Memory Usage

Jangan mengisi hasil evaluasi sebelum eksperimen benar-benar dijalankan.

## 3. Edge AI — Decision Tree

### Tujuan

Memvalidasi hasil prediksi Cloud AI menggunakan informasi tambahan dari sensor dan kondisi sistem lokal.

Model Decision Tree dilatih menggunakan Python dan Scikit-learn di PC, kemudian dikonversi ke C/C++ untuk ESP32 Main Board.

### Input Features

| Feature | Sumber | Keterangan |
|---|---|---|
| cloud_prediction | Cloud AI | Prediksi EMPTY/OCCUPIED |
| confidence | Cloud AI | Tingkat keyakinan prediksi |
| observation_age | ESP32 | Umur data observasi |
| previous_state | ESP32 | Kondisi slot sebelumnya |
| ir_entry_event | IR Sensor | Indikasi kendaraan melewati jalur masuk |
| ir_exit_event | IR Sensor | Indikasi kendaraan melewati jalur keluar |
| camera_id | ESP32-CAM | Identitas kamera pengirim |

**Catatan:** `ir_entry_event` dan `ir_exit_event` merupakan informasi kejadian, bukan bukti langsung bahwa slot tertentu sudah terisi atau kosong. Hubungan antara jalur masuk/keluar dan perubahan okupansi harus ditentukan melalui aturan sistem serta validasi kamera.

### IR Sensor Integration

Sistem menggunakan 2–4 IR/break-beam sensor sesuai rancangan hardware.

Fungsi utama:
- Mendeteksi kendaraan atau objek yang melewati jalur masuk.
- Mendeteksi kendaraan atau objek yang melewati jalur keluar.
- Mengirimkan event ke sistem pengendali lokal.
- Membantu Edge AI memahami perubahan kondisi parkir.
- Menjadi informasi tambahan untuk memvalidasi observasi Cloud AI.

Contoh alur:

1. Kendaraan melewati sensor masuk.
2. IR sensor menghasilkan event.
3. Event diteruskan melalui STM32 ke ESP32 Main Board.
4. ESP32 menyimpan event dan menghubungkannya dengan observasi kamera.
5. Edge AI memproses informasi tersebut bersama prediksi Cloud AI.
6. Sistem menentukan apakah kondisi slot dapat dipercaya atau perlu ditandai UNCERTAIN.

Untuk sensor tambahan, penempatannya perlu disesuaikan dengan desain jalur masuk dan keluar.

### Output Edge AI

| Output | Keterangan |
|---|---|
| EMPTY | Slot terindikasi kosong |
| OCCUPIED | Slot terindikasi terisi |
| UNCERTAIN | Informasi belum cukup atau tidak konsisten |

### System State

| State | Keterangan |
|---|---|
| NORMAL | Data dan validasi berjalan normal |
| UNCERTAIN | Informasi belum cukup konsisten |
| DEGRADED | Sebagian sumber data tidak tersedia |
| FAULT | Terdapat kegagalan sistem yang perlu ditangani |

### Training Configuration Awal

Gunakan konfigurasi awal berikut sebagai titik eksperimen:

- Algorithm: DecisionTreeClassifier
- Criterion: gini
- Max Depth: 3–5
- Min Samples Leaf: 5
- Random State: 42

Konfigurasi dapat disesuaikan berdasarkan hasil evaluasi.

**Penting:** Dataset Edge AI harus menggunakan ground truth kondisi parkir yang sebenarnya. Jangan menggunakan prediksi Cloud AI sebagai label kebenaran tanpa verifikasi.

Data simulasi hanya boleh digunakan untuk menguji pipeline program, bukan untuk mengklaim performa model final.

## 4. IR Sensor Event Processing

Sebelum event IR digunakan sebagai fitur Edge AI, lakukan pemrosesan berikut:

1. Baca perubahan kondisi sensor.
2. Lakukan debounce atau filtering untuk mengurangi trigger palsu.
3. Identifikasi arah/event berdasarkan lokasi sensor.
4. Berikan timestamp dan event ID.
5. Kirim event dari STM32 ke ESP32 melalui UART.
6. Simpan event bersama informasi observasi kamera.

Contoh struktur data event:

```json
{
  "event_id": 101,
  "event_type": "ENTRY",
  "sensor_id": "IR_ENTRY_01",
  "timestamp": "2026-12-05T10:00:00",
  "status": "DETECTED"
}
```

Format tersebut merupakan contoh struktur data dan dapat disesuaikan dengan protokol komunikasi UART yang digunakan.

## 5. Dataset Edge AI

Siapkan dataset tabular dengan kolom:

```csv
cloud_prediction,confidence,observation_age,previous_state,ir_entry_event,ir_exit_event,camera_id,ground_truth
```

Keterangan:
- `cloud_prediction`: hasil klasifikasi Cloud AI.
- `confidence`: confidence score.
- `observation_age`: umur observasi dalam satuan detik.
- `previous_state`: kondisi sebelumnya.
- `ir_entry_event`: event masuk dalam rentang waktu yang ditentukan.
- `ir_exit_event`: event keluar dalam rentang waktu yang ditentukan.
- `camera_id`: identitas kamera.
- `ground_truth`: kondisi slot sebenarnya.

Nilai event IR harus dikaitkan dengan slot dan rentang waktu yang relevan. Jangan menganggap setiap event masuk berarti sebuah slot berubah menjadi OCCUPIED.

## 6. Software & Technology

### Cloud AI

- Python
- PyTorch
- OpenCV
- FastAPI
- Supabase
- Cloud server

### Edge AI

- Python
- Scikit-learn
- Decision Tree
- C/C++
- ESP32

### Embedded System

- ESP32 Main Board
- STM32 Blue Pill
- FreeRTOS
- UART
- IR Sensor
- ESP-NOW (opsional untuk telemetri ringan)

### Data Storage

- Supabase PostgreSQL
- Supabase Storage
- Event history
- Camera observations

Jangan menyimpan Supabase service role key di firmware ESP32.

## 7. Development Roadmap

| Phase | Pekerjaan |
|---|---|
| 1 | Persiapan dataset Cloud AI |
| 2 | Preprocessing dan baseline MobileNetV3-Small |
| 3 | Eksperimen lima model Cloud AI |
| 4 | Implementasi pembacaan IR sensor dan event logging |
| 5 | Integrasi komunikasi STM32–ESP32 |
| 6 | Pengumpulan observasi Cloud AI, event IR, dan ground truth |
| 7 | Training dan evaluasi Decision Tree |
| 8 | Export Decision Tree ke C/C++ |
| 9 | Integrasi Edge AI dengan FreeRTOS |
| 10 | Pengujian keseluruhan sistem |

Cloud AI dan pembacaan sensor dapat dikerjakan secara paralel. Training final Edge AI dilakukan setelah tersedia data observasi dan ground truth yang representatif.

## 8. Testing Scenarios

Pengujian minimal meliputi:

1. Slot kosong tanpa event IR.
2. Slot terisi tanpa event IR.
3. Kendaraan terdeteksi melewati sensor masuk.
4. Kendaraan terdeteksi melewati sensor keluar.
5. Event IR terdeteksi tetapi hasil kamera belum berubah.
6. Hasil Cloud AI memiliki confidence rendah.
7. Data Cloud AI sudah kedaluwarsa.
8. Koneksi Cloud AI terputus.
9. Sensor IR menghasilkan trigger berulang.
10. Hasil kamera dan event sensor tidak konsisten.

Sistem harus dapat menghasilkan status UNCERTAIN atau DEGRADED ketika informasi tidak cukup. Jangan memaksakan keputusan okupansi dari event IR saja.

## 9. Instructions for AI Coding Assistant

Saat membantu mengembangkan proyek:

- Ikuti arsitektur Hybrid AI Cloud + Edge.
- Jangan mengimplementasikan OCR atau pengenalan plat nomor.
- Jangan menganggap IR sensor sebagai sensor okupansi langsung untuk setiap slot.
- Pisahkan event IR dari prediksi kamera.
- Gunakan ground truth aktual untuk training Edge AI.
- Jangan membuat hasil eksperimen atau metrik palsu.
- Gunakan struktur kode modular.
- Dokumentasikan setiap fitur, preprocessing, dan konfigurasi training.
- Pastikan model Decision Tree dapat diekspor ke C/C++.
- Terapkan fallback ketika Cloud AI atau sensor tidak tersedia.
- Kerjakan secara bertahap dan uji setiap modul sebelum integrasi penuh.
