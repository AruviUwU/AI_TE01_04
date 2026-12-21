# Smart Parking — Kerangka Firmware (Phase 4, 5, & 9)

Folder ini berisi kerangka firmware modular untuk ketiga node hardware pada arsitektur **Hybrid AI (Cloud + Edge)** sesuai `PLAN.md`:

| Folder | Hardware | Tugas Utama |
|---|---|---|
| `stm32_ir_node/` | **STM32 Blue Pill** (`STM32F103C8`) | Membaca 2–4 sensor IR/break-beam, glitch filter (35 ms) + debounce (2 s), mengirim event NDJSON via UART1 ke ESP32 Main Board. |
| `esp32_cam/` | **ESP32-CAM** (AI-Thinker OV2640) | Menyediakan HTTP `GET /capture` (JPEG VGA `640×480`) untuk `src/collect.py` & `src/calibrate_roi.py`, serta opsional auto-push ke `POST /predict/frame`. |
| `esp32_freertos/` | **ESP32 Main Board** (`esp32doit-devkit-v1`, FreeRTOS) | Menjalankan 7 task FreeRTOS (Emergency + ISR tombol + WDT, Edge AI Decision Tree `edge_decision_tree.h`, UART2 STM32, polling Cloud AI, sinkronisasi `/events/ir` & `/telemetry/edge`, LCD, dan logger). |
| `common/` | Bersama (STM32 + ESP32 + Host) | `uart_protocol.h` (serialisasi/parsing NDJSON tanpa heap + `IrWindowTracker` debounce 2 s & window 30 s). |
| `esp32_edge_ai/` | Output ekspor Edge AI | `edge_decision_tree.h` (saat ini berisi **header bootstrap** untuk kompilasi; wajib ditimpa hasil `src/train_edge_tree.py` setelah Phase 6). |
| `tests/` | Uji Host PC (`g++`) | `test_firmware_host.cpp` untuk memverifikasi protokol UART, debounce IR, dan 10 skenario validasi C/C++ tanpa hardware fisik. |

> **Aturan Keamanan (`PLAN.md` Bagian 6):**
> **JANGAN PERNAH** menyimpan `SUPABASE_SERVICE_ROLE_KEY` di firmware ESP32 maupun STM32. Firmware hanya berkomunikasi dengan backend FastAPI (`src/api_server.py`), dan backend-lah yang menulis ke Supabase.

---

## 1. Wiring & Pinout

### A. Sensor IR ↔ STM32 Blue Pill (`stm32_ir_node`)

| Sensor | Pin STM32 | Jalur | Catatan |
|---|---|---|---|
| `IR_ENTRY_01` | `PA0` | Masuk 1 | Default `INPUT_PULLUP`, `ACTIVE-LOW` (`LOW` saat terhalang) |
| `IR_EXIT_01` | `PA1` | Keluar 1 | Default `INPUT_PULLUP`, `ACTIVE-LOW` |
| `IR_ENTRY_02` *(opsional)* | `PA4` | Masuk 2 | Aktifkan `ENABLE_SECONDARY_IR_SENSORS 1` di `config.h` |
| `IR_EXIT_02` *(opsional)* | `PA5` | Keluar 2 | Aktifkan `ENABLE_SECONDARY_IR_SENSORS 1` di `config.h` |
| LED Indikator | `PC13` | Onboard | Berkedip 120 ms setiap event terkirim |

### B. UART STM32 Blue Pill ↔ ESP32 Main Board (`115200 8N1`, logika 3.3V)

| STM32 Blue Pill (UART1) | ESP32 Main Board (UART2) | Keterangan |
|---|---|---|
| `PA9` (TX1) | `GPIO16` (RX2) | Event IR NDJSON & heartbeat STM32 → ESP32 |
| `PA10` (RX1) | `GPIO17` (TX2) | Perintah kontrol palang ESP32 → STM32 (`{"cmd":"GATE","action":"OPEN"\|"CLOSE"}`) |
| `GND` | `GND` | **Wajib disambungkan (Common Ground)** |

---

## 2. Protokol UART (NDJSON)

Setiap event kendaraan melewati sensor IR dikirim sebagai satu baris JSON diakhiri `\n`:

```json
{"event_id":101,"event_type":"ENTRY","sensor_id":"IR_ENTRY_01","timestamp":"1970-01-01T00:01:42Z","status":"DETECTED"}
```

- Saat `timestamp` masih berawalan `1970-01-01` (uptime STM32), ESP32 Main Board menggantinya dengan waktu UTC aktual dari NTP sebelum meneruskannya ke `POST /events/ir`.
- Setiap 5 detik STM32 mengirim baris diagnostik `{"heartbeat":true,"uptime_ms":...}` agar ESP32 dapat mendeteksi `SYS_FAULT` bila komunikasi STM32 terputus > 20 detik.

---

## 3. Cara Build & Flash (PlatformIO)

Pastikan [PlatformIO CLI](https://platformio.org/) atau ekstensi PlatformIO di VS Code terpasang, lalu sesuaikan `include/config.h` (SSID Wi-Fi, password, IP server FastAPI):

```bash
# 1. Build & upload STM32 Blue Pill
cd firmware/stm32_ir_node
pio run -t upload

# 2. Build & upload ESP32-CAM
cd ../esp32_cam
pio run -t upload

# 3. Build & upload ESP32 Main Board (FreeRTOS + Edge AI)
#    Atur Wi-Fi & IP server FastAPI di firmware/esp32_freertos/include/comm_config.h
cd ../esp32_freertos
pio run -t upload
pio device monitor
```

---

## 4. Uji Logika C/C++ di PC (Tanpa Hardware)

Gunakan `g++` dari root proyek `Smart Parking`:

```powershell
g++ -std=c++17 -Wall -Wextra -Werror -Ifirmware/common -Ifirmware/esp32_edge_ai -Ifirmware/esp32_freertos/lib/edge_ai -Ifirmware/esp32_freertos/lib/memory firmware/tests/test_firmware_host.cpp firmware/esp32_freertos/lib/memory/memory.cpp -o firmware/tests/test_firmware_host.exe
.\firmware\tests\test_firmware_host.exe
```

---

## 5. Pembaruan Model Edge AI Setelah Phase 6

Setelah data lapangan + `ground_truth` aktual terkumpul sesuai kolom `data/edge_ai_template.csv`, latih ulang Decision Tree agar `firmware/esp32_edge_ai/edge_decision_tree.h` otomatis diperbarui:

```powershell
python src/train_edge_tree.py --csv data/edge_ai_real.csv --out-dir experiments/task5_edge_tree --cpp-out firmware/esp32_edge_ai/edge_decision_tree.h
```

Lalu compile ulang `firmware/esp32_freertos` dan flash ke ESP32 Main Board.
