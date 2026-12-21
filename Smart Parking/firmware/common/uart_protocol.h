// Shared UART JSON protocol & IR debounce/window tracker for STM32 & ESP32.
// Mengikuti Bagian 3 & 4 PLAN.md:
// - Event IR hanya menunjukkan lintasan kendaraan di jalur masuk/keluar (ENTRY/EXIT),
//   BUKAN bukti okupansi slot parkir secara langsung.
// - Header-only, tanpa alokasi heap dinamis, dapat dikompilasi di STM32, ESP32, & host g++.
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    IR_EVENT_NONE = 0,
    IR_EVENT_ENTRY = 1,
    IR_EVENT_EXIT = 2
} IrEventType;

typedef struct {
    uint32_t event_id;
    IrEventType event_type;
    char sensor_id[24];
    char timestamp[32];
    char status[16];
    uint32_t local_ms;
} IrEvent;

static inline const char* ir_event_type_str(IrEventType t) {
    switch (t) {
        case IR_EVENT_ENTRY: return "ENTRY";
        case IR_EVENT_EXIT:  return "EXIT";
        default:             return "NONE";
    }
}

static inline IrEventType ir_event_type_from_str(const char* s) {
    if (s == NULL) return IR_EVENT_NONE;
    if (strcmp(s, "ENTRY") == 0) return IR_EVENT_ENTRY;
    if (strcmp(s, "EXIT") == 0)  return IR_EVENT_EXIT;
    return IR_EVENT_NONE;
}

// Format IrEvent menjadi satu baris NDJSON sesuai Bagian 4 PLAN.md.
// Mengembalikan jumlah karakter ditulis (tidak termasuk null terminator), atau 0 bila buffer kurang.
static inline size_t uart_format_ir_event_json(const IrEvent* ev, char* out, size_t out_size) {
    if (ev == NULL || out == NULL || out_size == 0 || ev->event_type == IR_EVENT_NONE) {
        return 0;
    }
    const char* status = (ev->status[0] != '\0') ? ev->status : "DETECTED";
    const char* ts = (ev->timestamp[0] != '\0') ? ev->timestamp : "1970-01-01T00:00:00Z";
    int n = snprintf(
        out,
        out_size,
        "{\"event_id\":%lu,\"event_type\":\"%s\",\"sensor_id\":\"%s\",\"timestamp\":\"%s\",\"status\":\"%s\"}\n",
        (unsigned long)ev->event_id,
        ir_event_type_str(ev->event_type),
        ev->sensor_id,
        ts,
        status
    );
    if (n <= 0 || (size_t)n >= out_size) {
        return 0;
    }
    return (size_t)n;
}

static inline bool _uart_extract_json_string(
    const char* json,
    const char* key,
    char* out,
    size_t out_size
) {
    char pattern[40];
    int pn = snprintf(pattern, sizeof(pattern), "\"%s\"", key);
    if (pn <= 0 || (size_t)pn >= sizeof(pattern)) return false;

    const char* p = strstr(json, pattern);
    if (p == NULL) return false;
    p += pn;
    while (*p == ' ' || *p == '\t' || *p == ':') p++;
    if (*p != '"') return false;
    p++;

    size_t i = 0;
    while (*p != '\0' && *p != '"') {
        if (*p == '\\' && *(p + 1) != '\0') {
            p++;
        }
        if (i + 1 >= out_size) {
            return false;
        }
        out[i++] = *p++;
    }
    if (*p != '"') return false;
    out[i] = '\0';
    return true;
}

static inline bool _uart_extract_json_uint32(
    const char* json,
    const char* key,
    uint32_t* out_val
) {
    char pattern[40];
    int pn = snprintf(pattern, sizeof(pattern), "\"%s\"", key);
    if (pn <= 0 || (size_t)pn >= sizeof(pattern)) return false;

    const char* p = strstr(json, pattern);
    if (p == NULL) return false;
    p += pn;
    while (*p == ' ' || *p == '\t' || *p == ':') p++;
    if (*p < '0' || *p > '9') return false;

    char* endptr = NULL;
    unsigned long v = strtoul(p, &endptr, 10);
    if (endptr == p) return false;
    *out_val = (uint32_t)v;
    return true;
}

// Parse satu baris JSON event IR dari UART STM32 -> ESP32 tanpa alokasi heap.
static inline bool uart_parse_ir_event_json(const char* line, IrEvent* out) {
    if (line == NULL || out == NULL) return false;
    memset(out, 0, sizeof(*out));

    uint32_t event_id = 0;
    char type_buf[16] = {0};
    char sensor_buf[24] = {0};
    char ts_buf[32] = {0};
    char status_buf[16] = {0};

    if (!_uart_extract_json_uint32(line, "event_id", &event_id)) return false;
    if (!_uart_extract_json_string(line, "event_type", type_buf, sizeof(type_buf))) return false;
    if (!_uart_extract_json_string(line, "sensor_id", sensor_buf, sizeof(sensor_buf))) return false;
    if (!_uart_extract_json_string(line, "timestamp", ts_buf, sizeof(ts_buf))) {
        strncpy(ts_buf, "1970-01-01T00:00:00Z", sizeof(ts_buf) - 1);
    }
    if (!_uart_extract_json_string(line, "status", status_buf, sizeof(status_buf))) {
        strncpy(status_buf, "DETECTED", sizeof(status_buf) - 1);
    }

    IrEventType etype = ir_event_type_from_str(type_buf);
    if (etype == IR_EVENT_NONE || sensor_buf[0] == '\0') return false;

    out->event_id = event_id;
    out->event_type = etype;
    strncpy(out->sensor_id, sensor_buf, sizeof(out->sensor_id) - 1);
    strncpy(out->timestamp, ts_buf, sizeof(out->timestamp) - 1);
    strncpy(out->status, status_buf, sizeof(out->status) - 1);
    return true;
}

// ---------- Debounce & Sliding Window Tracker (mirror src/ir_processor.py) ----------

#define IR_TRACKER_MAX_SENSORS 8
#define IR_TRACKER_HISTORY_CAP 32

typedef struct {
    bool used;
    char sensor_id[24];
    IrEventType event_type;
    uint32_t last_seen_ms;
} IrSensorLastSeen;

typedef struct {
    bool active;
    IrEventType event_type;
    uint32_t received_ms;
} IrWindowEntry;

typedef struct {
    uint32_t debounce_ms;
    uint32_t window_ms;
    IrSensorLastSeen last_seen[IR_TRACKER_MAX_SENSORS];
    IrWindowEntry history[IR_TRACKER_HISTORY_CAP];
    uint32_t write_idx;
    uint32_t accepted_count;
    uint32_t debounced_count;
} IrWindowTracker;

static inline void ir_tracker_init(IrWindowTracker* t, uint32_t debounce_ms, uint32_t window_ms) {
    if (t == NULL) return;
    memset(t, 0, sizeof(*t));
    t->debounce_ms = debounce_ms;
    t->window_ms = window_ms;
}

static inline bool ir_tracker_ingest(IrWindowTracker* t, const IrEvent* ev, uint32_t now_ms) {
    if (t == NULL || ev == NULL) return false;
    if (ev->event_type == IR_EVENT_NONE) return false;
    if (strcmp(ev->status, "DETECTED") != 0) return false;

    // Cari slot sensor yang sudah tercatat (atau slot kosong pertama)
    int slot = -1;
    for (int i = 0; i < IR_TRACKER_MAX_SENSORS; ++i) {
        if (t->last_seen[i].used &&
            t->last_seen[i].event_type == ev->event_type &&
            strcmp(t->last_seen[i].sensor_id, ev->sensor_id) == 0) {
            if ((uint32_t)(now_ms - t->last_seen[i].last_seen_ms) < t->debounce_ms) {
                t->debounced_count++;
                return false;
            }
            slot = i;
            break;
        }
        if (!t->last_seen[i].used && slot < 0) {
            slot = i;
        }
    }
    if (slot < 0) {
        slot = 0; // fallback overwrite slot terlama bila melebihi kapasitas
    }

    t->last_seen[slot].used = true;
    strncpy(t->last_seen[slot].sensor_id, ev->sensor_id, sizeof(t->last_seen[slot].sensor_id) - 1);
    t->last_seen[slot].sensor_id[sizeof(t->last_seen[slot].sensor_id) - 1] = '\0';
    t->last_seen[slot].event_type = ev->event_type;
    t->last_seen[slot].last_seen_ms = now_ms;

    uint32_t idx = t->write_idx % IR_TRACKER_HISTORY_CAP;
    t->history[idx].active = true;
    t->history[idx].event_type = ev->event_type;
    t->history[idx].received_ms = now_ms;
    t->write_idx++;
    t->accepted_count++;
    return true;
}

static inline void ir_tracker_features_at(
    IrWindowTracker* t,
    uint32_t now_ms,
    int* ir_entry_event,
    int* ir_exit_event
) {
    int entry = 0;
    int exit_ = 0;
    if (t != NULL) {
        for (int i = 0; i < IR_TRACKER_HISTORY_CAP; ++i) {
            if (!t->history[i].active) continue;
            uint32_t age = (uint32_t)(now_ms - t->history[i].received_ms);
            if (age > t->window_ms) {
                t->history[i].active = false;
                continue;
            }
            if (t->history[i].event_type == IR_EVENT_ENTRY) entry = 1;
            if (t->history[i].event_type == IR_EVENT_EXIT)  exit_ = 1;
        }
    }
    if (ir_entry_event != NULL) *ir_entry_event = entry;
    if (ir_exit_event != NULL)  *ir_exit_event = exit_;
}

#ifdef __cplusplus
}
#endif
