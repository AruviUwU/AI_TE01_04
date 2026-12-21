// ESP32-CAM Sketch untuk Arduino IDE (AI-Thinker + ESP32-CAM-MB)
//
// Cara buka & upload di Arduino IDE:
// 1. Buka file ini (esp32_cam_arduino.ino) — tab config.h akan ikut terbuka otomatis.
// 2. Edit WIFI_SSID & WIFI_PASSWORD di tab config.h (harus Wi-Fi 2.4 GHz).
// 3. Tools -> Board            : AI Thinker ESP32-CAM
//    Tools -> Partition Scheme : Huge APP (3MB No OTA/1MB SPIFFS)
//    Tools -> Port             : COM port CH340 ESP32-CAM-MB
// 4. Klik Upload. Jika stuck di "Connecting...", tahan tombol IO0, tekan singkat RST, lalu lepas IO0.
// 5. Buka Serial Monitor (115200 baud), tekan RST sekali, lalu catat URL http://<IP>/capture.

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <string.h>
#include "esp_camera.h"
#include "config.h"

static WebServer g_server(HTTP_SERVER_PORT);
static uint32_t g_last_push_ms = 0;

static bool init_camera() {
    camera_config_t cfg;
    memset(&cfg, 0, sizeof(cfg));

    cfg.ledc_channel = LEDC_CHANNEL_0;
    cfg.ledc_timer = LEDC_TIMER_0;
    cfg.pin_d0 = Y2_GPIO_NUM;
    cfg.pin_d1 = Y3_GPIO_NUM;
    cfg.pin_d2 = Y4_GPIO_NUM;
    cfg.pin_d3 = Y5_GPIO_NUM;
    cfg.pin_d4 = Y6_GPIO_NUM;
    cfg.pin_d5 = Y7_GPIO_NUM;
    cfg.pin_d6 = Y8_GPIO_NUM;
    cfg.pin_d7 = Y9_GPIO_NUM;
    cfg.pin_xclk = XCLK_GPIO_NUM;
    cfg.pin_pclk = PCLK_GPIO_NUM;
    cfg.pin_vsync = VSYNC_GPIO_NUM;
    cfg.pin_href = HREF_GPIO_NUM;
    cfg.pin_sccb_sda = SIOD_GPIO_NUM;
    cfg.pin_sccb_scl = SIOC_GPIO_NUM;
    cfg.pin_pwdn = PWDN_GPIO_NUM;
    cfg.pin_reset = RESET_GPIO_NUM;
    cfg.xclk_freq_hz = 20000000;
    cfg.pixel_format = PIXFORMAT_JPEG;

    // Resolusi tetap VGA (640x480) agar koordinat ROI di data/rois.json selalu konsisten
    if (psramFound()) {
        cfg.frame_size = FRAMESIZE_VGA;
        cfg.jpeg_quality = 12;
        cfg.fb_count = 2;
        cfg.fb_location = CAMERA_FB_IN_PSRAM;
        cfg.grab_mode = CAMERA_GRAB_LATEST;
    } else {
        cfg.frame_size = FRAMESIZE_VGA;
        cfg.jpeg_quality = 15;
        cfg.fb_count = 1;
        cfg.fb_location = CAMERA_FB_IN_DRAM;
        cfg.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
    }

    esp_err_t err = esp_camera_init(&cfg);
    if (err != ESP_OK) {
        Serial.printf("[ESP32-CAM] Camera init gagal: 0x%x\n", err);
        return false;
    }
    return true;
}

static void handle_root() {
    String html =
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<title>Smart Parking ESP32-CAM</title></head>"
        "<body style='font-family:sans-serif;max-width:720px;margin:24px auto'>"
        "<h2>Smart Parking — ESP32-CAM (" + String(CAMERA_ID) + ")</h2>"
        "<p>IP: <b>" + WiFi.localIP().toString() + "</b> | "
        "<a href='/capture'>/capture</a> | <a href='/status'>/status</a></p>"
        "<img id='cam' src='/capture' style='width:100%;border:1px solid #ccc'/>"
        "<p><button onclick=\"document.getElementById('cam').src='/capture?t='+Date.now()\">"
        "Refresh Capture</button></p></body></html>";
    g_server.send(200, "text/html", html);
}

static void handle_capture() {
    camera_fb_t* fb = esp_camera_fb_get();
    if (!fb) {
        g_server.send(503, "application/json", "{\"error\":\"camera_capture_failed\"}");
        return;
    }

    g_server.sendHeader("Cache-Control", "no-store");
    g_server.sendHeader("Connection", "close");
    g_server.sendHeader("X-Camera-Id", CAMERA_ID);
    g_server.setContentLength(fb->len);
    g_server.send(200, "image/jpeg", "");
    WiFiClient client = g_server.client();
    client.write(fb->buf, fb->len);
    esp_camera_fb_return(fb);
}

static void handle_status() {
    char body[220];
    snprintf(
        body,
        sizeof(body),
        "{\"camera_id\":\"%s\",\"ip\":\"%s\",\"rssi\":%d,\"resolution\":\"640x480\",\"auto_push\":%s}",
        CAMERA_ID,
        WiFi.localIP().toString().c_str(),
        WiFi.RSSI(),
        ENABLE_CLOUD_AUTO_PUSH ? "true" : "false"
    );
    g_server.send(200, "application/json", body);
}

#if ENABLE_CLOUD_AUTO_PUSH
static void push_frame_to_cloud() {
    if (WiFi.status() != WL_CONNECTED) return;

    camera_fb_t* fb = esp_camera_fb_get();
    if (!fb) {
        Serial.println("[ESP32-CAM] Auto-push gagal: fb null");
        return;
    }

    const String boundary = "----SmartParkingBoundary7MA4YWxkTrZu0gW";
    String head = "--" + boundary + "\r\n"
                  "Content-Disposition: form-data; name=\"camera_id\"\r\n\r\n" +
                  String(CAMERA_ID) + "\r\n" +
                  "--" + boundary + "\r\n"
                  "Content-Disposition: form-data; name=\"file\"; filename=\"frame.jpg\"\r\n"
                  "Content-Type: image/jpeg\r\n\r\n";
    String tail = "\r\n--" + boundary + "--\r\n";

    size_t total_len = head.length() + fb->len + tail.length();
    uint8_t* payload = (uint8_t*)ps_malloc(total_len);
    if (!payload) {
        payload = (uint8_t*)malloc(total_len);
    }

    if (payload) {
        memcpy(payload, head.c_str(), head.length());
        memcpy(payload + head.length(), fb->buf, fb->len);
        memcpy(payload + head.length() + fb->len, tail.c_str(), tail.length());

        HTTPClient http;
        WiFiClientSecure secureClient;
        http.setTimeout(10000);
        http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
        String endpoint = String(CLOUD_FRAME_ENDPOINT);
        bool started = false;
        if (endpoint.startsWith("https://")) {
            secureClient.setInsecure();
            started = http.begin(secureClient, endpoint);
        } else {
            started = http.begin(endpoint);
        }
        if (started) {
            http.addHeader("Content-Type", "multipart/form-data; boundary=" + boundary);
            int code = http.POST(payload, total_len);
            Serial.printf("[ESP32-CAM] POST %s -> HTTP %d\n", CLOUD_FRAME_ENDPOINT, code);
            http.end();
        }
        free(payload);
    } else {
        Serial.println("[ESP32-CAM] Auto-push gagal: alokasi memori multipart kurang");
    }

    esp_camera_fb_return(fb);
}
#endif

void setup() {
    Serial.begin(115200);
    delay(300);
    pinMode(FLASH_LED_GPIO, OUTPUT);
    digitalWrite(FLASH_LED_GPIO, LOW);

    // Tahan kamera OV2640 dalam mode sleep saat kalibrasi Wi-Fi agar arus puncak USB tidak drop
    pinMode(PWDN_GPIO_NUM, OUTPUT);
    digitalWrite(PWDN_GPIO_NUM, HIGH);

    Serial.println("\n[ESP32-CAM] Boot v2: menyambungkan Wi-Fi terlebih dahulu...");
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    WiFi.setTxPower(WIFI_POWER_15dBm);
    WiFi.onEvent([](WiFiEvent_t /*event*/, WiFiEventInfo_t info) {
        Serial.printf("\n[WIFI] Disconnected, reason=%d (201=NO_AP_FOUND, 202=AUTH_FAIL, 15=4WAY_TIMEOUT)\n",
                      info.wifi_sta_disconnected.reason);
    }, WiFiEvent_t::ARDUINO_EVENT_WIFI_STA_DISCONNECTED);

    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    Serial.printf("[ESP32-CAM] Menghubungkan ke Wi-Fi '%s'", WIFI_SSID);
    int tries = 0;
    while (WiFi.status() != WL_CONNECTED) {
        delay(500);
        Serial.print(".");
        if (++tries % 10 == 0) {
            Serial.printf(" (status=%d)\n", (int)WiFi.status());
        }
    }
    Serial.printf("\n[WIFI] Terhubung! IP=%s (RSSI=%d dBm)\n",
                  WiFi.localIP().toString().c_str(), WiFi.RSSI());

    if (!init_camera()) {
        Serial.println("[ESP32-CAM] Halting: periksa soket pita kamera OV2640.");
        while (true) {
            delay(1000);
        }
    }

    Serial.println("[ESP32-CAM] Kamera OV2640 & server HTTP SIAP!");
    Serial.printf("  Preview browser : http://%s/\n", WiFi.localIP().toString().c_str());
    Serial.printf("  Endpoint capture: http://%s/capture\n", WiFi.localIP().toString().c_str());
    Serial.printf("  Endpoint status : http://%s/status\n", WiFi.localIP().toString().c_str());

    g_server.on("/", HTTP_GET, handle_root);
    g_server.on("/capture", HTTP_GET, handle_capture);
    g_server.on("/status", HTTP_GET, handle_status);
    g_server.begin();
}

void loop() {
    g_server.handleClient();

#if ENABLE_CLOUD_AUTO_PUSH
    const uint32_t now_ms = millis();
    if ((uint32_t)(now_ms - g_last_push_ms) >= AUTO_PUSH_INTERVAL_MS) {
        g_last_push_ms = now_ms;
        push_frame_to_cloud();
    }
#endif
    delay(2);
}
