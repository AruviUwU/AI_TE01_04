// Implementasi komunikasi hardware & Cloud AI untuk ESP32 FreeRTOS Main Board:
// - UART2 (GPIO16 RX / GPIO17 TX) <-> STM32 Blue Pill (event IR NDJSON + perintah gerbang)
// - Wi-Fi + HTTPClient <-> FastAPI Cloud AI Server (GET /observations/latest, POST /events/ir, POST /telemetry/edge)
// - Mode simulasi Serial Monitor (m, k, i, s, c, e, x) tetap aktif bila COMM_ENABLE_SIM_SERIAL = 1
//
// ATURAN KEAMANAN: TIDAK menyimpan SUPABASE_SERVICE_ROLE_KEY di firmware ini.

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <time.h>

#include "app.h"
#include "comm_config.h"
#include "uart_protocol.h"

static SemaphoreHandle_t mtxComm = nullptr;
static QueueHandle_t qIrCloudTx = nullptr;
static IrWindowTracker g_irTracker;

static char g_uartLineBuf[256];
static size_t g_uartLinePos = 0;
static bool g_stm32Seen = false;
static bool g_stm32TimeoutReported = false;
static uint32_t g_lastStm32RxMs = 0;
static bool g_ntpConfigured = false;

// State simulasi Serial Monitor (opsional untuk uji cepat tanpa hardware)
static volatile int mobilNyata = 0;
static volatile bool irMati = false;
static volatile bool camMati = false;
static volatile bool simCamOverride = (COMM_USE_HARDWARE_MODE == 0);
static uint32_t g_simEventId = 8000;

static int cariIndeksSlot(const char *slot_id) {
    if (!slot_id) return -1;
    for (int i = 0; i < TOTAL_SLOT; ++i) {
        if (strcmp(kSlotIds[i], slot_id) == 0) return i;
    }
    return -1;
}

static bool mulaiHttp(HTTPClient &http, WiFiClientSecure &secureClient, const String &url) {
    http.setTimeout(CLOUD_HTTP_TIMEOUT_MS);
    http.setFollowRedirects(HTTPC_STRICT_FOLLOW_REDIRECTS);
    if (url.startsWith("https://")) {
        // Prototipe demo: lewati validasi CA untuk kompatibilitas TLS cloud (HF Spaces).
        secureClient.setInsecure();
        return http.begin(secureClient, url);
    }
    return http.begin(url);
}

static void isiTimestampUtc(char *buf, size_t buf_size) {
    struct tm timeinfo;
    if (getLocalTime(&timeinfo, 10) && timeinfo.tm_year + 1900 >= 2024) {
        strftime(buf, buf_size, "%Y-%m-%dT%H:%M:%SZ", &timeinfo);
    } else {
        uint32_t s = millis() / 1000UL;
        snprintf(buf, buf_size, "1970-01-01T%02lu:%02lu:%02luZ",
                 (unsigned long)((s / 3600UL) % 24UL),
                 (unsigned long)((s / 60UL) % 60UL),
                 (unsigned long)(s % 60UL));
    }
}

static void pastikanWifi() {
#if COMM_USE_HARDWARE_MODE
    if (WiFi.status() == WL_CONNECTED) {
        if (!g_ntpConfigured) {
            configTime(0, 0, NTP_SERVER_1, NTP_SERVER_2);
            g_ntpConfigured = true;
            logf("[WIFI] Terhubung IP=%s", WiFi.localIP().toString().c_str());
        }
        return;
    }
    static uint32_t lastAttemptMs = 0;
    const uint32_t now_ms = millis();
    if (lastAttemptMs == 0 || (uint32_t)(now_ms - lastAttemptMs) >= 15000UL) {
        lastAttemptMs = now_ms;
        WiFi.mode(WIFI_STA);
        WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
#endif
}

void commInit() {
    mtxComm = xSemaphoreCreateMutex();
    qIrCloudTx = xQueueCreate(16, sizeof(IrEvent));
    ir_tracker_init(&g_irTracker, IR_DEBOUNCE_MS, IR_WINDOW_MS);

#if COMM_USE_HARDWARE_MODE
    Serial2.begin(STM32_UART_BAUD, SERIAL_8N1, STM32_UART_RX_PIN, STM32_UART_TX_PIN);
    WiFi.mode(WIFI_STA);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
#endif
}

void commAmbilIrWindow(uint32_t now_ms, int &irEntry, int &irExit) {
    irEntry = 0;
    irExit = 0;
    if (mtxComm && xSemaphoreTake(mtxComm, pdMS_TO_TICKS(50)) == pdTRUE) {
        ir_tracker_features_at(&g_irTracker, now_ms, &irEntry, &irExit);
        xSemaphoreGive(mtxComm);
    }
}

static void prosesBarisUartStm32(const char *line, uint32_t now_ms) {
    if (mtxComm && xSemaphoreTake(mtxComm, pdMS_TO_TICKS(50)) == pdTRUE) {
        g_stm32Seen = true;
        g_lastStm32RxMs = now_ms;
        xSemaphoreGive(mtxComm);
    }

    if (g_stm32TimeoutReported) {
        g_stm32TimeoutReported = false;
        kirimSensor(IR_PULIH, 0);
        logf("[UART] Heartbeat STM32 pulih");
    }

    if (strstr(line, "\"heartbeat\"") != nullptr) {
        return;
    }

    IrEvent ev;
    if (!uart_parse_ir_event_json(line, &ev)) {
        logf("[UART] Baris STM32 tidak dikenal: %s", line);
        return;
    }

    ev.local_ms = now_ms;
    if (strncmp(ev.timestamp, "1970-01-01", 10) == 0) {
        isiTimestampUtc(ev.timestamp, sizeof(ev.timestamp));
    }

    bool accepted = false;
    if (mtxComm && xSemaphoreTake(mtxComm, pdMS_TO_TICKS(50)) == pdTRUE) {
        accepted = ir_tracker_ingest(&g_irTracker, &ev, now_ms);
        xSemaphoreGive(mtxComm);
    }

    if (accepted) {
        kirimSensor(ev.event_type == IR_EVENT_ENTRY ? IR_MASUK : IR_KELUAR, 1);
        if (qIrCloudTx) xQueueSend(qIrCloudTx, &ev, 0);
        logf("[UART] IR %s id=%lu sensor=%s",
             ir_event_type_str(ev.event_type), (unsigned long)ev.event_id, ev.sensor_id);
    } else {
        logf("[UART] IR debounced id=%lu sensor=%s", (unsigned long)ev.event_id, ev.sensor_id);
    }
}

void commBacaSTM32() {
    const uint32_t now_ms = millis();

#if COMM_USE_HARDWARE_MODE
    // 1. Baca event NDJSON dari STM32 Blue Pill melalui UART2 (non-blocking)
    while (Serial2.available() > 0) {
        char c = (char)Serial2.read();
        if (c == '\r') continue;
        if (c == '\n') {
            g_uartLineBuf[g_uartLinePos] = '\0';
            if (g_uartLinePos > 0) {
                prosesBarisUartStm32(g_uartLineBuf, now_ms);
            }
            g_uartLinePos = 0;
        } else if (g_uartLinePos + 1 < sizeof(g_uartLineBuf)) {
            g_uartLineBuf[g_uartLinePos++] = c;
        } else {
            g_uartLinePos = 0;
        }
    }

    // Cek timeout heartbeat STM32 (jika sebelumnya sudah terhubung lalu hilang > 20s)
    bool stm32TimedOut = false;
    if (mtxComm && xSemaphoreTake(mtxComm, pdMS_TO_TICKS(20)) == pdTRUE) {
        stm32TimedOut = g_stm32Seen &&
                        ((uint32_t)(now_ms - g_lastStm32RxMs) > STM32_HEARTBEAT_TIMEOUT_MS);
        xSemaphoreGive(mtxComm);
    }
    if (stm32TimedOut && !g_stm32TimeoutReported) {
        g_stm32TimeoutReported = true;
        kirimSensor(IR_MACET, 1);
        logf("[UART] Timeout heartbeat STM32 > %lu ms", (unsigned long)STM32_HEARTBEAT_TIMEOUT_MS);
    }
#endif

#if COMM_ENABLE_SIM_SERIAL
    // 2. Perintah simulasi Serial Monitor tetap dipertahankan untuk uji cepat/demo
    while (Serial.available()) {
        char c = (char)Serial.read();
        if (c == 'm' && mobilNyata < TOTAL_SLOT) {
            simCamOverride = true;
            mobilNyata++;
            if (!irMati) {
                IrEvent ev{};
                ev.event_id = g_simEventId++;
                ev.event_type = IR_EVENT_ENTRY;
                strncpy(ev.sensor_id, "IR_ENTRY_SIM", sizeof(ev.sensor_id) - 1);
                isiTimestampUtc(ev.timestamp, sizeof(ev.timestamp));
                strncpy(ev.status, "DETECTED", sizeof(ev.status) - 1);
                if (mtxComm && xSemaphoreTake(mtxComm, pdMS_TO_TICKS(50)) == pdTRUE) {
                    ir_tracker_ingest(&g_irTracker, &ev, now_ms);
                    xSemaphoreGive(mtxComm);
                }
                kirimSensor(IR_MASUK, 1);
            }
        }
        if (c == 'k' && mobilNyata > 0) {
            simCamOverride = true;
            mobilNyata--;
            if (!irMati) {
                IrEvent ev{};
                ev.event_id = g_simEventId++;
                ev.event_type = IR_EVENT_EXIT;
                strncpy(ev.sensor_id, "IR_EXIT_SIM", sizeof(ev.sensor_id) - 1);
                isiTimestampUtc(ev.timestamp, sizeof(ev.timestamp));
                strncpy(ev.status, "DETECTED", sizeof(ev.status) - 1);
                if (mtxComm && xSemaphoreTake(mtxComm, pdMS_TO_TICKS(50)) == pdTRUE) {
                    ir_tracker_ingest(&g_irTracker, &ev, now_ms);
                    xSemaphoreGive(mtxComm);
                }
                kirimSensor(IR_KELUAR, 1);
            }
        }
        if (c == 'i') {
            irMati = !irMati;
            if (!irMati) kirimSensor(IR_PULIH, 0);
            logf("[SIM] IR mati=%d", irMati);
        }
        if (c == 's') {
            irMati = true;
            kirimSensor(IR_MACET, 1);
            logf("[SIM] IR macet (pulihkan: i)");
        }
        if (c == 'c') {
            camMati = !camMati;
            logf("[SIM] kamera mati=%d", camMati);
        }
        if (c == 'h') {
            simCamOverride = !simCamOverride;
            logf("[SIM] mode kamera=%s", simCamOverride ? "SIMULASI" : "CLOUD_API");
        }
        if (c == 'e') simTombol();
        if (c == 'x') simMacetkanTask();
    }
#endif
}

bool commBacaKameraFrame(CameraFrame_t &frame) {
    memset(&frame, 0, sizeof(frame));
    frame.num_slots = TOTAL_SLOT;
    const uint32_t now_ms = millis();

    if (camMati) return false;

#if COMM_USE_HARDWARE_MODE
    if (!simCamOverride) {
        pastikanWifi();
        if (WiFi.status() != WL_CONNECTED) return false;

        HTTPClient http;
        WiFiClientSecure secureClient;
        String url = String(CLOUD_API_BASE_URL) + "/observations/latest?camera_id=" + CAMERA_ID;
        if (!mulaiHttp(http, secureClient, url)) return false;

        int code = http.GET();
        if (code != 200) {
            http.end();
            return false;
        }

        String payload = http.getString();
        http.end();

        JsonDocument doc;
        DeserializationError err = deserializeJson(doc, payload);
        if (err || !doc["slots"].is<JsonArray>()) return false;

        JsonArray slots = doc["slots"].as<JsonArray>();
        int parsedCount = 0;
        for (JsonObject s : slots) {
            const char *sid = s["slot_id"] | "";
            const char *pred = s["prediction"] | "";
            float conf = s["confidence"] | 0.0f;
            int idx = cariIndeksSlot(sid);
            if (idx >= 0) {
                frame.slots[idx].has_data = true;
                frame.slots[idx].cloud_prediction =
                    (strcmp(pred, "OCCUPIED") == 0) ? 1.0f :
                    (strcmp(pred, "EMPTY") == 0)    ? 0.0f : -1.0f;
                frame.slots[idx].confidence = conf;
                frame.slots[idx].received_ms = now_ms;
                parsedCount++;
            }
        }
        if (parsedCount == 0) return false;
        frame.cloud_available = true;
        frame.captured_ms = now_ms;
        return true;
    }
#endif

    // Mode simulasi offline: buat frame sintetik 6 slot sesuai mobilNyata agar Decision Tree tetap teruji
    frame.cloud_available = true;
    frame.captured_ms = now_ms;
    for (int i = 0; i < TOTAL_SLOT; ++i) {
        frame.slots[i].has_data = true;
        frame.slots[i].cloud_prediction = (i < mobilNyata) ? 1.0f : 0.0f;
        frame.slots[i].confidence = 0.95f;
        frame.slots[i].received_ms = now_ms;
    }
    return true;
}

bool commBacaKamera(int &terisi) {
    CameraFrame_t frame;
    if (!commBacaKameraFrame(frame)) return false;
    int n = 0;
    for (int i = 0; i < TOTAL_SLOT; ++i) {
        if (frame.slots[i].has_data && frame.slots[i].cloud_prediction >= 0.5f) n++;
    }
    terisi = n;
    return true;
}

void commGerbang(bool buka) {
#if COMM_USE_HARDWARE_MODE
    Serial2.printf("{\"cmd\":\"GATE\",\"action\":\"%s\"}\n", buka ? "OPEN" : "CLOSE");
#endif
    logf("[STM32] kedua palang %s", buka ? "BUKA" : "TUTUP");
}

void commLCD(const char *a, const char *b) {
    logf("[LCD] %s | %s", a, b);
}

static void kirimEventIrKeCloud(const IrEvent &ev) {
#if COMM_USE_HARDWARE_MODE
    if (WiFi.status() != WL_CONNECTED) return;

    char jsonBody[220];
    size_t len = uart_format_ir_event_json(&ev, jsonBody, sizeof(jsonBody));
    if (len == 0) return;

    HTTPClient http;
    WiFiClientSecure secureClient;
    String url = String(CLOUD_API_BASE_URL) + "/events/ir";
    if (mulaiHttp(http, secureClient, url)) {
        http.addHeader("Content-Type", "application/json");
        int code = http.POST((uint8_t *)jsonBody, len);
        if (code != 200) {
            logf("[CLOUD] POST /events/ir gagal HTTP %d", code);
        }
        http.end();
    }
#else
    (void)ev;
#endif
}

void commCloudSync(const ParkingState_t &s, bool emergency) {
#if COMM_USE_HARDWARE_MODE
    pastikanWifi();

    // 1. Teruskan semua event IR dari antrean ke FastAPI POST /events/ir (lalu disimpan ke Supabase)
    IrEvent ev;
    while (qIrCloudTx && xQueueReceive(qIrCloudTx, &ev, 0) == pdTRUE) {
        kirimEventIrKeCloud(ev);
    }

    // 2. Kirim ringkasan keputusan Edge AI ke FastAPI POST /telemetry/edge
    if (WiFi.status() == WL_CONNECTED) {
        static const char *namaStatus[] = {"KOSONG", "TERSEDIA", "HAMPIR_PENUH", "PENUH"};
        JsonDocument doc;
        doc["device_id"] = DEVICE_ID;
        doc["camera_id"] = CAMERA_ID;
        doc["occupied_count"] = s.terisi;
        doc["total_slots"] = TOTAL_SLOT;
        doc["valid"] = s.valid;
        doc["system_state"] = systemStateName((SystemState)s.systemState);
        doc["parking_status"] = namaStatus[s.status <= PENUH ? s.status : KOSONG];
        doc["emergency"] = emergency;
        doc["gate_open"] = s.gerbangDibuka;
        doc["ir_entry_event"] = s.irEntryEvent;
        doc["ir_exit_event"] = s.irExitEvent;

        JsonArray arr = doc["slots"].to<JsonArray>();
        for (int i = 0; i < TOTAL_SLOT; ++i) {
            JsonObject item = arr.add<JsonObject>();
            item["slot_id"] = kSlotIds[i];
            item["output"] = edgeOutputName((EdgeOutput)s.slotOutputs[i]);
            item["system_state"] = systemStateName((SystemState)s.slotStates[i]);
        }

        String body;
        serializeJson(doc, body);

        HTTPClient http;
        WiFiClientSecure secureClient;
        String url = String(CLOUD_API_BASE_URL) + "/telemetry/edge";
        if (mulaiHttp(http, secureClient, url)) {
            http.addHeader("Content-Type", "application/json");
            int code = http.POST(body);
            if (code != 200) {
                logf("[CLOUD] POST /telemetry/edge HTTP %d", code);
            }
            http.end();
        }
    }
#endif
    commCloud(s.terisi, s.valid, emergency);
}

void commCloud(int terisi, bool valid, bool emergency) {
    logf("[CLOUD] heartbeat terisi=%d/%d %s%s",
         terisi, TOTAL_SLOT, valid ? "VALID" : "UNCERTAIN", emergency ? " EMERGENCY" : "");
}
