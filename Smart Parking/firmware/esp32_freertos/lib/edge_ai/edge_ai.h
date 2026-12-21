// Integrasi Edge AI Decision Tree (edge_decision_tree.h) untuk ESP32 FreeRTOS.
// Header-only C/C++ tanpa dependensi Arduino agar dapat diuji native via g++ di PC.
#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "edge_decision_tree.h"
#include "uart_protocol.h"

#define EDGE_MAX_SLOTS 8

typedef struct {
    bool has_data;
    float cloud_prediction;   // 0.0=EMPTY, 1.0=OCCUPIED, -1.0=tidak tersedia
    float confidence;         // [0.0, 1.0]
    uint32_t received_ms;
} SlotCameraObs_t;

typedef struct {
    uint8_t num_slots;
    bool cloud_available;
    uint32_t captured_ms;
    SlotCameraObs_t slots[EDGE_MAX_SLOTS];
} CameraFrame_t;

typedef struct {
    int terisi_tervalidasi;
    int terisi_kamera;
    int jumlah_uncertain;
    bool valid;
    SystemState system_state;
    EdgeDecision slots[EDGE_MAX_SLOTS];
} EdgeFrameResult_t;

typedef struct {
    uint8_t num_slots;
    float camera_numeric_id;
    SlotTemporalState slot_states[EDGE_MAX_SLOTS];
    EdgeOutput confirmed_slots[EDGE_MAX_SLOTS];
} EdgeSlotEngine;

// Helper kompatibilitas untuk cek selisih counter sederhana
static inline bool validasiSlot(int counterIR, int counterKamera) {
    return counterIR == counterKamera;
}

static inline const char* edgeOutputName(EdgeOutput o) {
    switch (o) {
        case EDGE_EMPTY:    return "EMPTY";
        case EDGE_OCCUPIED: return "OCCUPIED";
        default:            return "UNCERTAIN";
    }
}

static inline const char* systemStateName(SystemState s) {
    switch (s) {
        case SYS_NORMAL:    return "NORMAL";
        case SYS_UNCERTAIN: return "UNCERTAIN";
        case SYS_DEGRADED:  return "DEGRADED";
        default:            return "FAULT";
    }
}

static inline void edgeEngineInit(EdgeSlotEngine* eng, uint8_t num_slots, float camera_numeric_id) {
    if (eng == NULL) return;
    memset(eng, 0, sizeof(*eng));
    eng->num_slots = (num_slots <= EDGE_MAX_SLOTS) ? num_slots : EDGE_MAX_SLOTS;
    eng->camera_numeric_id = camera_numeric_id;
    for (uint8_t i = 0; i < EDGE_MAX_SLOTS; ++i) {
        // EDGE_UNCERTAIN pada boot memungkinkan observasi valid pertama langsung menginisialisasi slot,
        // lalu transisi berikutnya (EMPTY <-> OCCUPIED) wajib konfirmasi temporal EDGE_CONFIRM_STEPS.
        eng->slot_states[i].previous_state = EDGE_UNCERTAIN;
        eng->slot_states[i].candidate_state = EDGE_UNCERTAIN;
        eng->slot_states[i].pending_count = 0;
        eng->confirmed_slots[i] = EDGE_EMPTY;
    }
}

static inline EdgeFrameResult_t edgeEngineEvaluate(
    EdgeSlotEngine* eng,
    const CameraFrame_t* cam,
    int ir_entry_event,
    int ir_exit_event,
    uint32_t now_ms,
    bool hardware_fault
) {
    EdgeFrameResult_t res;
    memset(&res, 0, sizeof(res));
    res.system_state = hardware_fault ? SYS_FAULT : SYS_NORMAL;

    if (eng == NULL) {
        res.system_state = SYS_FAULT;
        res.valid = false;
        return res;
    }

    const uint8_t n = eng->num_slots;
    for (uint8_t i = 0; i < n; ++i) {
        bool has_slot = (cam != NULL && i < cam->num_slots && cam->slots[i].has_data);
        bool slot_cloud_ok = (cam != NULL && cam->cloud_available && has_slot &&
                              cam->slots[i].cloud_prediction >= 0.0f);

        EdgeFeatures f;
        f.cloud_prediction = slot_cloud_ok ? cam->slots[i].cloud_prediction : -1.0f;
        f.confidence = slot_cloud_ok ? cam->slots[i].confidence : 0.0f;
        f.observation_age = has_slot
                                ? ((float)(uint32_t)(now_ms - cam->slots[i].received_ms) / 1000.0f)
                                : 999.0f;
        f.previous_state = (float)eng->slot_states[i].previous_state;
        f.ir_entry_event = (float)(ir_entry_event ? 1 : 0);
        f.ir_exit_event = (float)(ir_exit_event ? 1 : 0);
        f.camera_id = eng->camera_numeric_id;

        if (slot_cloud_ok && cam->slots[i].cloud_prediction >= 0.5f) {
            res.terisi_kamera++;
        }

        EdgeDecision dec = edge_validate_slot(&f, slot_cloud_ok, hardware_fault, &eng->slot_states[i]);
        res.slots[i] = dec;

        if (dec.output == EDGE_UNCERTAIN) {
            res.jumlah_uncertain++;
        } else {
            eng->confirmed_slots[i] = dec.output;
        }

        if (eng->confirmed_slots[i] == EDGE_OCCUPIED) {
            res.terisi_tervalidasi++;
        }

        if ((int)dec.system_state > (int)res.system_state) {
            res.system_state = dec.system_state;
        }
    }

    res.valid = (res.system_state == SYS_NORMAL && res.jumlah_uncertain == 0);
    return res;
}
