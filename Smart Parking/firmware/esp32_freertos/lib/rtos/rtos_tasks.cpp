#include <Arduino.h>
#include <stdarg.h>
#include <string.h>
#include <esp_task_wdt.h>
#include <freertos/event_groups.h>
#include <freertos/timers.h>
#include "app.h"
#include "comm_config.h"
#include "memory.h"
#include "edge_ai.h"
#include "rtos_tasks.h"

#define EV_EMERGENCY    (1 << 0)
#define EV_GATE_OPEN    (1 << 1)
#define EV_IR_FAULT     (1 << 2)
#define EV_CAM_FAULT    (1 << 3)
#define EV_SENSOR_FAULT (EV_IR_FAULT | EV_CAM_FAULT)

static QueueHandle_t qSensor;
static SemaphoreHandle_t mtxData, mtxSerial, semEmergency;
static EventGroupHandle_t egSystem;
static TimerHandle_t tmrHeartbeat;
static TaskHandle_t hEmg, hEdge, hIR, hCam, hCloud, hDisp, hLog;

static ParkingState_t state;
static CameraFrame_t latestCamFrame;
static EdgeSlotEngine edgeEngine;

static volatile uint32_t gagalKirim = 0;
static volatile bool irMacet = false, macetkan = false;
static portMUX_TYPE muxGagal = portMUX_INITIALIZER_UNLOCKED;

void logf(const char *fmt, ...) {
    static char buf[220];
    xSemaphoreTake(mtxSerial, portMAX_DELAY);
    va_list a; va_start(a, fmt); vsnprintf(buf, sizeof(buf), fmt, a); va_end(a);
    Serial.println(buf);
    xSemaphoreGive(mtxSerial);
}

bool kirimSensor(SensorId id, int nilai) {
    SensorMsg_t m = {id, nilai, millis()};
    if (xQueueSend(qSensor, &m, pdMS_TO_TICKS(10)) == pdTRUE) return true;
    portENTER_CRITICAL(&muxGagal); gagalKirim++; portEXIT_CRITICAL(&muxGagal);
    return false;
}

static void IRAM_ATTR isrTombol() {
    static uint32_t terakhir = 0;
    uint32_t kini = xTaskGetTickCountFromISR();
    if (kini - terakhir < pdMS_TO_TICKS(200)) return;    // debounce
    terakhir = kini;
    BaseType_t woken = pdFALSE;
    xSemaphoreGiveFromISR(semEmergency, &woken);
    if (woken) portYIELD_FROM_ISR();
}
void simTombol() { xSemaphoreGive(semEmergency); }
void simMacetkanTask() { macetkan = true; }

static void beritahu() { xTaskNotifyGive(hLog); xTaskNotifyGive(hDisp); }

static void setGerbang(bool buka) {
    xSemaphoreTake(mtxData, portMAX_DELAY);
    bool berubah = state.gerbangDibuka != buka;
    state.gerbangDibuka = buka;
    if (berubah) ringPush({millis(), buka ? 'B' : 'T', state.terisi});
    xSemaphoreGive(mtxData);
    if (!berubah) return;
    if (buka) xEventGroupSetBits(egSystem, EV_GATE_OPEN);
    else xEventGroupClearBits(egSystem, EV_GATE_OPEN);
    commGerbang(buka);
    beritahu();
}

static void TaskEmergency(void *) {
    esp_task_wdt_add(NULL);
    bool manual = false;
    uint32_t mulai = 0;
    for (;;) {
        TickType_t tunggu = pdMS_TO_TICKS(manual ? 250 : CEK_EMERGENCY_MS);
        bool tombol = xSemaphoreTake(semEmergency, tunggu) == pdTRUE;
        esp_task_wdt_reset();
        EventBits_t b = xEventGroupGetBits(egSystem);
        bool gagalTotal = (b & EV_SENSOR_FAULT) == EV_SENSOR_FAULT;

        if (gagalTotal) xEventGroupSetBits(egSystem, EV_EMERGENCY);
        else if (!manual) xEventGroupClearBits(egSystem, EV_EMERGENCY);

        if (tombol && !manual) {                  // override petugas
            manual = true; mulai = millis();
            xEventGroupSetBits(egSystem, EV_EMERGENCY);
        } else if (manual && !gagalTotal) {
            bool habis = millis() - mulai >= BUKA_MANUAL_MS;
            if ((habis && !irMacet) || (tombol && irMacet)) {
                manual = false;
                xEventGroupClearBits(egSystem, EV_EMERGENCY);
            }
        }
        setGerbang(manual || gagalTotal);
    }
}

static void setFault(EventBits_t bit, bool aktif) {
    bool lama = (xEventGroupGetBits(egSystem) & bit) != 0;
    if (lama == aktif) return;
    if (aktif) xEventGroupSetBits(egSystem, bit);
    else xEventGroupClearBits(egSystem, bit);
    logf("[FAULT] %s %s", bit == EV_IR_FAULT ? "IR" : "KAMERA", aktif ? "GAGAL" : "pulih");
    beritahu();
}

static StatusParkir hitungStatus(int terisi) {
    if (terisi <= 0) return KOSONG;
    if (terisi >= TOTAL_SLOT) return PENUH;
    if (TOTAL_SLOT - terisi <= SISA_HAMPIR_PENUH) return HAMPIR_PENUH;
    return TERSEDIA;
}

static void TaskEdgeAI(void *) {
    esp_task_wdt_add(NULL);
    SensorMsg_t m;
    uint32_t camTerakhir = millis();
    bool pernahTerimaKamera = false;
    int beda = 0;

    for (;;) {
        if (macetkan) for (;;) vTaskDelay(10);        // uji watchdog
        bool ada = xQueueReceive(qSensor, &m, pdMS_TO_TICKS(1000)) == pdTRUE;
        esp_task_wdt_reset();

        const uint32_t now_ms = millis();
        int irEntry = 0, irExit = 0;
        commAmbilIrWindow(now_ms, irEntry, irExit);

        if (ada) {
            if (m.id_sensor == KAMERA) {
                camTerakhir = m.timestamp;
                pernahTerimaKamera = true;
            }
            if (m.id_sensor == IR_MACET) {
                irMacet = true;
            }
            if (m.id_sensor == IR_PULIH) {
                irMacet = false;
                beda = 0;
            }
        }

        bool camMati = (now_ms - camTerakhir > CAM_TIMEOUT_MS);

        CameraFrame_t camCopy;
        xSemaphoreTake(mtxData, portMAX_DELAY);
        camCopy = latestCamFrame;
        if (!pernahTerimaKamera || camMati) {
            camCopy.cloud_available = false;
        }
        ParkingState_t lama = state;
        xSemaphoreGive(mtxData);

        // Evaluasi seluruh slot dengan Decision Tree C/C++ + rule fallback + konfirmasi temporal
        EdgeFrameResult_t res = edgeEngineEvaluate(
            &edgeEngine,
            &camCopy,
            irEntry,
            irExit,
            now_ms,
            irMacet
        );

        // Hitung inkonsistensi kronis hanya saat kamera aktif namun status tidak pulih
        if (ada && m.id_sensor == KAMERA && !camMati) {
            if (res.valid) {
                beda = 0;
            } else if (res.system_state == SYS_UNCERTAIN) {
                // Jangan anggap fault bila kamera baru saja mendeteksi perubahan okupansi yang wajar
                bool transisiWajar = (res.terisi_tervalidasi != lama.terisi) ||
                                     (res.terisi_kamera != lama.kamera);
                if (!transisiWajar) {
                    beda = min(beda + 1, BATAS_BEDA);
                } else {
                    beda = 0;
                }
            }
        }

        xSemaphoreTake(mtxData, portMAX_DELAY);
        state.terisi = res.terisi_tervalidasi;
        state.kamera = res.terisi_kamera;
        state.valid = res.valid;
        state.systemState = (uint8_t)res.system_state;
        state.jumlahUncertain = res.jumlah_uncertain;
        state.irEntryEvent = irEntry;
        state.irExitEvent = irExit;
        state.status = hitungStatus(state.terisi);
        for (int i = 0; i < TOTAL_SLOT; ++i) {
            state.slotOutputs[i] = (uint8_t)res.slots[i].output;
            state.slotStates[i] = (uint8_t)res.slots[i].system_state;
        }
        bool berubah = (lama.terisi != state.terisi) ||
                       (lama.valid != state.valid) ||
                       (lama.systemState != state.systemState);
        if (berubah) ringPush({now_ms, 'C', state.terisi});
        xSemaphoreGive(mtxData);

        if (berubah) beritahu();

        setFault(EV_CAM_FAULT, camMati);
        setFault(EV_IR_FAULT, irMacet || beda >= BATAS_BEDA);
    }
}

static void TaskSensorIR(void *) {
    esp_task_wdt_add(NULL);
    TickType_t t = xTaskGetTickCount();
    for (;;) {
        commBacaSTM32();
        esp_task_wdt_reset();
        vTaskDelayUntil(&t, pdMS_TO_TICKS(500));
    }
}

static void TaskCameraData(void *) {
    TickType_t t = xTaskGetTickCount();
    for (;;) {
        CameraFrame_t frame;
        if (commBacaKameraFrame(frame)) {
            int terisiKamera = 0;
            for (int i = 0; i < TOTAL_SLOT && i < frame.num_slots; ++i) {
                if (frame.slots[i].has_data && frame.slots[i].cloud_prediction >= 0.5f) {
                    terisiKamera++;
                }
            }
            xSemaphoreTake(mtxData, portMAX_DELAY);
            latestCamFrame = frame;
            xSemaphoreGive(mtxData);
            kirimSensor(KAMERA, terisiKamera);
        }
        vTaskDelayUntil(&t, pdMS_TO_TICKS(5000));
    }
}

static ParkingState_t salinState() {
    xSemaphoreTake(mtxData, portMAX_DELAY);
    ParkingState_t s = state;
    xSemaphoreGive(mtxData);
    return s;
}

static void TaskCloud(void *) {
    for (;;) {
        ParkingState_t s = salinState();
        bool emergency = (xEventGroupGetBits(egSystem) & EV_EMERGENCY) != 0;
        commCloudSync(s, emergency);

        Event_t e;
        for (;;) {
            xSemaphoreTake(mtxData, portMAX_DELAY);
            bool ada = ringPop(e);
            xSemaphoreGive(mtxData);
            if (!ada) break;
            logf("[CLOUD] event %c t=%lu terisi=%d", e.kode, (unsigned long)e.waktu, e.terisi);
        }
        vTaskDelay(pdMS_TO_TICKS(10000));
    }
}

static void TaskDisplay(void *) {
    char b1[17], b2[17];
    for (;;) {
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(10000));
        ParkingState_t s = salinState();
        if (xEventGroupGetBits(egSystem) & EV_EMERGENCY) {
            commLCD("SYSTEM DALAM", "PERBAIKAN");
        } else if (s.systemState == (uint8_t)SYS_DEGRADED) {
            snprintf(b1, sizeof(b1), "SISA SLOT: %d*", TOTAL_SLOT - s.terisi);
            commLCD(b1, "MODE DEGRADED");
        } else if (!s.valid) {
            snprintf(b1, sizeof(b1), "SISA SLOT: %d?", TOTAL_SLOT - s.terisi);
            commLCD(b1, "VALIDASI...");
        } else {
            static const char *nama[] = {"KOSONG", "TERSEDIA", "HAMPIR PENUH", "PENUH"};
            snprintf(b1, sizeof(b1), "SISA SLOT: %d", TOTAL_SLOT - s.terisi);
            snprintf(b2, sizeof(b2), "%s", nama[s.status]);
            commLCD(b1, b2);
        }
    }
}

static void TaskLogger(void *) {
    for (;;) {
        ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(2500));
        ParkingState_t s = salinState();
        logf("[LOG] terisi=%d/%d cam=%d valid=%d sys=%s ir=(%d,%d) buka=%d ev=0x%02X gagalQ=%lu heapMin=%lu",
             s.terisi, TOTAL_SLOT, s.kamera, s.valid,
             systemStateName((SystemState)s.systemState),
             s.irEntryEvent, s.irExitEvent,
             s.gerbangDibuka, (unsigned)xEventGroupGetBits(egSystem),
             (unsigned long)gagalKirim, (unsigned long)ESP.getMinFreeHeap());
        logf("[STACK sisa] emg=%u edge=%u ir=%u cam=%u cloud=%u disp=%u log=%u",
             uxTaskGetStackHighWaterMark(hEmg), uxTaskGetStackHighWaterMark(hEdge),
             uxTaskGetStackHighWaterMark(hIR), uxTaskGetStackHighWaterMark(hCam),
             uxTaskGetStackHighWaterMark(hCloud), uxTaskGetStackHighWaterMark(hDisp),
             uxTaskGetStackHighWaterMark(NULL));
    }
}

static void heartbeat(TimerHandle_t) { digitalWrite(PIN_LED, !digitalRead(PIN_LED)); }

void rtosMulai() {
    memset(&state, 0, sizeof(state));
    state.status = KOSONG;
    state.systemState = (uint8_t)SYS_DEGRADED;
    memset(&latestCamFrame, 0, sizeof(latestCamFrame));
    latestCamFrame.num_slots = TOTAL_SLOT;
    edgeEngineInit(&edgeEngine, TOTAL_SLOT, CAMERA_NUMERIC_ID);

    qSensor = xQueueCreate(16, sizeof(SensorMsg_t));
    mtxData = xSemaphoreCreateMutex();
    mtxSerial = xSemaphoreCreateMutex();
    semEmergency = xSemaphoreCreateBinary();
    egSystem = xEventGroupCreate();
    tmrHeartbeat = xTimerCreate("hb", pdMS_TO_TICKS(500), pdTRUE, NULL, heartbeat);
    configASSERT(qSensor && mtxData && mtxSerial && semEmergency && egSystem && tmrHeartbeat);
    esp_task_wdt_init(WDT_DETIK, true);

    // Logger dan Display dibuat dulu karena handle-nya dinotifikasi task lain
    xTaskCreatePinnedToCore(TaskLogger,     "log",   3072, NULL, 1, &hLog,   0);
    xTaskCreatePinnedToCore(TaskDisplay,    "disp",  3072, NULL, 1, &hDisp,  0);
    xTaskCreatePinnedToCore(TaskCloud,      "cloud", 8192, NULL, 2, &hCloud, 0);
    xTaskCreatePinnedToCore(TaskCameraData, "cam",   8192, NULL, 3, &hCam,   0);
    xTaskCreatePinnedToCore(TaskSensorIR,   "ir",    3072, NULL, 3, &hIR,    1);
    xTaskCreatePinnedToCore(TaskEdgeAI,     "edge",  4096, NULL, 4, &hEdge,  1);
    xTaskCreatePinnedToCore(TaskEmergency,  "emg",   3072, NULL, 5, &hEmg,   1);

    attachInterrupt(digitalPinToInterrupt(PIN_TOMBOL), isrTombol, FALLING);
    xTimerStart(tmrHeartbeat, 0);
}
