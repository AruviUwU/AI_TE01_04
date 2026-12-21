// STM32 Blue Pill Firmware — IR Sensor Event Node (Phase 4 & 5 PLAN.md)
//
// Tugas utama:
// 1. Membaca 2–4 sensor IR/break-beam pada jalur masuk & keluar area parkir.
// 2. Melakukan glitch filtering (stable read) dan debounce lokal (2 detik).
// 3. Menetapkan event_id monotonik dan timestamp relatif (ESP32 akan melengkapi UTC via NTP).
// 4. Mengirim event JSON per baris (NDJSON) ke ESP32 Main Board melalui UART1 (PA9/PA10).
//
// Catatan: Event IR hanya indikasi kendaraan melewati jalur masuk/keluar, bukan okupansi slot.

#include <Arduino.h>
#include "config.h"
#include "uart_protocol.h"

// Gunakan Serial1 (USART1: PA9=TX, PA10=RX) menuju ESP32 Main Board
HardwareSerial Esp32Uart(PA10, PA9);

struct SensorChannel {
    uint8_t pin;
    const char* sensor_id;
    IrEventType event_type;
    bool last_raw_triggered;
    bool stable_triggered;
    uint32_t raw_changed_ms;
    uint32_t last_emitted_ms;
    bool has_emitted;
};

static SensorChannel g_sensors[] = {
    { PIN_IR_ENTRY_01, "IR_ENTRY_01", IR_EVENT_ENTRY, false, false, 0, 0, false },
    { PIN_IR_EXIT_01,  "IR_EXIT_01",  IR_EVENT_EXIT,  false, false, 0, 0, false },
#if ENABLE_SECONDARY_IR_SENSORS
    { PIN_IR_ENTRY_02, "IR_ENTRY_02", IR_EVENT_ENTRY, false, false, 0, 0, false },
    { PIN_IR_EXIT_02,  "IR_EXIT_02",  IR_EVENT_EXIT,  false, false, 0, 0, false },
#endif
};

static const size_t kNumSensors = sizeof(g_sensors) / sizeof(g_sensors[0]);
static uint32_t g_next_event_id = 1;
static uint32_t g_led_off_at_ms = 0;
static uint32_t g_last_heartbeat_ms = 0;
static char g_uart_rx_buf[128];
static size_t g_uart_rx_pos = 0;

static void handle_esp32_command(const char* line) {
    if (strstr(line, "\"cmd\":\"GATE\"") != nullptr) {
        if (strstr(line, "\"OPEN\"") != nullptr) {
            digitalWrite(PIN_GATE_RELAY, HIGH);
#ifdef USBCON
            Serial.println("[STM32] Perintah ESP32: GATE OPEN");
#endif
        } else if (strstr(line, "\"CLOSE\"") != nullptr) {
            digitalWrite(PIN_GATE_RELAY, LOW);
#ifdef USBCON
            Serial.println("[STM32] Perintah ESP32: GATE CLOSE");
#endif
        }
    }
}

static void poll_esp32_uart() {
    while (Esp32Uart.available() > 0) {
        char c = (char)Esp32Uart.read();
        if (c == '\r') continue;
        if (c == '\n') {
            g_uart_rx_buf[g_uart_rx_pos] = '\0';
            if (g_uart_rx_pos > 0) {
                handle_esp32_command(g_uart_rx_buf);
            }
            g_uart_rx_pos = 0;
        } else if (g_uart_rx_pos + 1 < sizeof(g_uart_rx_buf)) {
            g_uart_rx_buf[g_uart_rx_pos++] = c;
        } else {
            g_uart_rx_pos = 0;
        }
    }
}

static void format_uptime_timestamp(uint32_t now_ms, char* buf, size_t buf_size) {
    uint32_t total_s = now_ms / 1000UL;
    uint32_t hrs = (total_s / 3600UL) % 24UL;
    uint32_t mins = (total_s / 60UL) % 60UL;
    uint32_t secs = total_s % 60UL;
    // Prefix 1970-01-01 menandakan waktu relatif STM32; ESP32 akan menggantinya dengan waktu NTP UTC.
    snprintf(buf, buf_size, "1970-01-01T%02lu:%02lu:%02luZ",
             (unsigned long)hrs, (unsigned long)mins, (unsigned long)secs);
}

static void emit_ir_event(const SensorChannel& ch, uint32_t now_ms) {
    IrEvent ev;
    memset(&ev, 0, sizeof(ev));
    ev.event_id = g_next_event_id++;
    ev.event_type = ch.event_type;
    strncpy(ev.sensor_id, ch.sensor_id, sizeof(ev.sensor_id) - 1);
    format_uptime_timestamp(now_ms, ev.timestamp, sizeof(ev.timestamp));
    strncpy(ev.status, "DETECTED", sizeof(ev.status) - 1);
    ev.local_ms = now_ms;

    char json_line[192];
    size_t len = uart_format_ir_event_json(&ev, json_line, sizeof(json_line));
    if (len > 0) {
        Esp32Uart.write((const uint8_t*)json_line, len);
        Esp32Uart.flush();
#ifdef USBCON
        Serial.print("[STM32->ESP32] ");
        Serial.print(json_line);
#endif
    }

    // Nyalakan LED indikator singkat (PC13 active-low)
    digitalWrite(PIN_STATUS_LED, LOW);
    g_led_off_at_ms = now_ms + LED_BLINK_MS;
}

void setup() {
    pinMode(PIN_STATUS_LED, OUTPUT);
    digitalWrite(PIN_STATUS_LED, HIGH); // LED off (active-low)
    pinMode(PIN_GATE_RELAY, OUTPUT);
    digitalWrite(PIN_GATE_RELAY, LOW);

    for (size_t i = 0; i < kNumSensors; ++i) {
        pinMode(g_sensors[i].pin, INPUT_PULLUP);
    }

    Esp32Uart.begin(ESP32_UART_BAUD);
#ifdef USBCON
    Serial.begin(115200);
    delay(200);
    Serial.println("{\"node\":\"stm32_ir_node\",\"status\":\"READY\"}");
#endif
}

void loop() {
    const uint32_t now_ms = millis();
    poll_esp32_uart();

    for (size_t i = 0; i < kNumSensors; ++i) {
        SensorChannel& ch = g_sensors[i];
        bool raw_triggered = (digitalRead(ch.pin) == IR_TRIGGER_LEVEL);

        if (raw_triggered != ch.last_raw_triggered) {
            ch.last_raw_triggered = raw_triggered;
            ch.raw_changed_ms = now_ms;
        }

        // Terapkan perubahan hanya jika sinyal stabil >= IR_STABLE_READ_MS
        if ((uint32_t)(now_ms - ch.raw_changed_ms) >= IR_STABLE_READ_MS) {
            if (raw_triggered != ch.stable_triggered) {
                ch.stable_triggered = raw_triggered;

                // Hanya kirim pada transisi rising-edge (tidak terhalang -> terhalang) + lolos debounce
                if (ch.stable_triggered) {
                    bool cooldown_ok = !ch.has_emitted ||
                                       ((uint32_t)(now_ms - ch.last_emitted_ms) >= IR_DEBOUNCE_MS);
                    if (cooldown_ok) {
                        ch.last_emitted_ms = now_ms;
                        ch.has_emitted = true;
                        emit_ir_event(ch, now_ms);
                    }
                }
            }
        }
    }

    if (g_led_off_at_ms != 0 && (int32_t)(now_ms - g_led_off_at_ms) >= 0) {
        digitalWrite(PIN_STATUS_LED, HIGH);
        g_led_off_at_ms = 0;
    }

    // Heartbeat diagnostik ke USB Serial (tidak mengganggu parser JSON ESP32 karena bukan event IR)
    if ((uint32_t)(now_ms - g_last_heartbeat_ms) >= HEARTBEAT_INTERVAL_MS) {
        g_last_heartbeat_ms = now_ms;
        Esp32Uart.printf("{\"heartbeat\":true,\"uptime_ms\":%lu,\"events_sent\":%lu}\n",
                         (unsigned long)now_ms, (unsigned long)(g_next_event_id - 1));
    }

    delay(5);
}
