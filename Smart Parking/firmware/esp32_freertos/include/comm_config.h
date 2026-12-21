// Konfigurasi Koneksi Hardware & Cloud AI untuk ESP32 FreeRTOS Main Board
//
// ATURAN KEAMANAN (Bagian 6 PLAN.md):
// - JANGAN PERNAH menyimpan SUPABASE_SERVICE_ROLE_KEY di firmware ini.
// - ESP32 hanya berkomunikasi dengan backend FastAPI (CLOUD_API_BASE_URL).
#pragma once

// 1 = Mode Hardware + Cloud API (UART2 STM32 + Wi-Fi + FastAPI)
// 0 = Mode Simulasi Offline murni lewat Serial Monitor (m, k, i, s, c, e, x)
#define COMM_USE_HARDWARE_MODE     1

// 1 = Tetap izinkan perintah uji Serial Monitor (m, k, i, s, c, e, x) untuk debugging/demo
#define COMM_ENABLE_SIM_SERIAL     1

// Kredensial Wi-Fi lokal (isi sebelum flash; jangan commit kredensial asli)
#define WIFI_SSID                  "YOUR_WIFI_SSID"
#define WIFI_PASSWORD              "YOUR_WIFI_PASSWORD"

// Server FastAPI Cloud AI (bisa lokal http://192.168.x.x:8000 atau cloud https://<space>.hf.space)
#define CLOUD_API_BASE_URL         "http://192.168.1.100:8000"
#define DEVICE_ID                  "ESP32_MAIN_01"
#define CAMERA_ID                  "CAM_01"
#define CAMERA_NUMERIC_ID          0.0f   // Cocok dengan mapping di edge_decision_tree.h

// UART2 ke STM32 Blue Pill (STM32 PA9 TX -> ESP32 GPIO16 RX, PA10 RX -> GPIO17 TX, common GND)
#define STM32_UART_RX_PIN          16
#define STM32_UART_TX_PIN          17
#define STM32_UART_BAUD            115200UL
#define STM32_HEARTBEAT_TIMEOUT_MS 20000UL

// Parameter filter IR & timeout HTTP/HTTPS (selaras dengan EdgeConfig di src/edge_common.py)
#define IR_DEBOUNCE_MS             2000UL
#define IR_WINDOW_MS               30000UL
#define CLOUD_HTTP_TIMEOUT_MS      6000UL

// Sinkronisasi waktu UTC NTP untuk melengkapi timestamp event IR dari STM32
#define NTP_SERVER_1               "pool.ntp.org"
#define NTP_SERVER_2               "time.nist.gov"
