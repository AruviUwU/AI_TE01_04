// ============================================================================
// BOOTSTRAP HEADER UNTUK KOMPILASI & UJI PIPELINE FIRMWARE (BELUM MODEL FINAL)
// ============================================================================
// PERINGATAN (Bagian 3 PLAN.md):
// File ini adalah header bootstrap awal agar firmware ESP32 FreeRTOS dapat
// dikompilasi dan diuji alurnya sebelum Phase 6 (pengumpulan ground truth nyata).
// JANGAN gunakan file ini untuk mengklaim performa model Edge AI final!
//
// Setelah dataset nyata tersedia (sesuai data/edge_ai_template.csv), timpa file
// ini secara otomatis dengan menjalankan:
//   python src/train_edge_tree.py --csv data/edge_ai_real.csv --out-dir experiments/task5_edge_tree --cpp-out firmware/esp32_edge_ai/edge_decision_tree.h
// ============================================================================
// Camera ID mapping:
//   CAM_01 -> 0
#pragma once

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    EDGE_EMPTY = 0,
    EDGE_OCCUPIED = 1,
    EDGE_UNCERTAIN = 2
} EdgeOutput;

typedef enum {
    SYS_NORMAL = 0,
    SYS_UNCERTAIN = 1,
    SYS_DEGRADED = 2,
    SYS_FAULT = 3
} SystemState;

typedef struct {
    float cloud_prediction;   // 0=EMPTY, 1=OCCUPIED
    float confidence;         // [0.0, 1.0]
    float observation_age;    // seconds
    float previous_state;     // 0=EMPTY, 1=OCCUPIED, 2=UNCERTAIN
    float ir_entry_event;     // 0 or 1
    float ir_exit_event;      // 0 or 1
    float camera_id;          // mapped integer code (-1 if unknown)
} EdgeFeatures;

typedef struct {
    EdgeOutput output;
    SystemState system_state;
} EdgeDecision;

typedef struct {
    EdgeOutput previous_state;
    EdgeOutput candidate_state;
    uint8_t pending_count;
} SlotTemporalState;

#define EDGE_MIN_CONFIDENCE      0.7000f
#define EDGE_MAX_OBS_AGE_S       15.0000f
#define EDGE_CONFIRM_STEPS       2U

static inline EdgeOutput edge_tree_predict(const EdgeFeatures* f) {
    if (f->confidence <= 0.675000f) {
        return EDGE_UNCERTAIN;
    } else {
        if (f->observation_age <= 13.500000f) {
            if (f->cloud_prediction <= 0.500000f) {
                if (f->ir_entry_event <= 0.500000f) {
                    return EDGE_EMPTY;
                } else {
                    return EDGE_UNCERTAIN;
                }
            } else {
                return EDGE_OCCUPIED;
            }
        } else {
            return EDGE_UNCERTAIN;
        }
    }
}

static inline EdgeDecision edge_validate_slot(
    const EdgeFeatures* f,
    bool cloud_available,
    bool hardware_fault,
    SlotTemporalState* state
) {
    EdgeDecision dec = { EDGE_UNCERTAIN, SYS_UNCERTAIN };
    if (hardware_fault) {
        dec.output = EDGE_UNCERTAIN;
        dec.system_state = SYS_FAULT;
        return dec;
    }
    if (!cloud_available || f->cloud_prediction < 0.0f) {
        dec.output = EDGE_UNCERTAIN;
        dec.system_state = SYS_DEGRADED;
        return dec;
    }
    if (f->observation_age > EDGE_MAX_OBS_AGE_S) {
        dec.output = EDGE_UNCERTAIN;
        dec.system_state = SYS_DEGRADED;
        return dec;
    }
    if (f->confidence < EDGE_MIN_CONFIDENCE) {
        dec.output = EDGE_UNCERTAIN;
        dec.system_state = SYS_UNCERTAIN;
        return dec;
    }

    // Cek konsistensi kamera vs event IR
    if (f->cloud_prediction == 1.0f && f->previous_state == 0.0f &&
        f->ir_exit_event == 1.0f && f->ir_entry_event == 0.0f) {
        return dec;
    }
    if (f->cloud_prediction == 0.0f && f->previous_state == 1.0f &&
        f->ir_entry_event == 1.0f && f->ir_exit_event == 0.0f) {
        return dec;
    }
    if ((f->previous_state == 0.0f && f->cloud_prediction == 0.0f && f->ir_entry_event == 1.0f) ||
        (f->previous_state == 1.0f && f->cloud_prediction == 1.0f && f->ir_exit_event == 1.0f)) {
        return dec;
    }

    // Validasi temporal untuk transisi status
    EdgeOutput cloud_cls = (f->cloud_prediction >= 0.5f) ? EDGE_OCCUPIED : EDGE_EMPTY;
    if (state != NULL && state->previous_state != EDGE_UNCERTAIN && cloud_cls != state->previous_state) {
        if (state->candidate_state == cloud_cls) {
            state->pending_count++;
        } else {
            state->candidate_state = cloud_cls;
            state->pending_count = 1;
        }
        if (state->pending_count < EDGE_CONFIRM_STEPS) {
            return dec;
        }
    } else if (state != NULL) {
        state->candidate_state = cloud_cls;
        state->pending_count = 0;
    }

    EdgeOutput tree_out = edge_tree_predict(f);
    dec.output = tree_out;
    dec.system_state = (tree_out == EDGE_UNCERTAIN) ? SYS_UNCERTAIN : SYS_NORMAL;
    if (state != NULL && tree_out != EDGE_UNCERTAIN) {
        state->previous_state = tree_out;
        state->pending_count = 0;
    }
    return dec;
}

#ifdef __cplusplus
}
#endif
