// Konfigurasi ESP32-CAM (AI-Thinker) — Smart Parking Cloud AI Capture Node
#pragma once

// Kredensial Wi-Fi lokal (isi sebelum flash; jangan commit kredensial asli)
#define WIFI_SSID               "YOUR_WIFI_SSID"
#define WIFI_PASSWORD           "YOUR_WIFI_PASSWORD"

// Identitas kamera (harus cocok dengan config.json -> camera.camera_id)
#define CAMERA_ID               "CAM_01"
#define HTTP_SERVER_PORT        80

// Mode opsional: aktifkan (1) agar ESP32-CAM otomatis mengirim frame ke FastAPI Cloud AI.
// Saat pengambilan dataset dengan src/collect.py, biarkan 0 agar endpoint /capture tetap responsif.
#define ENABLE_CLOUD_AUTO_PUSH  0
#define CLOUD_FRAME_ENDPOINT    "http://192.168.1.100:8000/predict/frame"
#define AUTO_PUSH_INTERVAL_MS   5000UL

// Pinout AI-Thinker ESP32-CAM (OV2640)
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27

#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

#define FLASH_LED_GPIO     4
