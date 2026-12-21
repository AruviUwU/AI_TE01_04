#pragma once
#include <Arduino.h>
#include "memory.h"
#include "edge_ai.h"

// ===== Variabel yang boleh diubah =====
// Diselaraskan dengan config.json (6 slot: A01..A06). Ubah keduanya bersama bila prototipe berbeda.
constexpr int TOTAL_SLOT = 6;
static const char* const kSlotIds[TOTAL_SLOT] = {
    "A01", "A02", "A03", "A04", "A05", "A06"
};

constexpr int SISA_HAMPIR_PENUH = 1;
constexpr uint32_t CAM_TIMEOUT_MS = 15000;    // Selaras dengan EdgeConfig.max_observation_age_s (15s)
constexpr int BATAS_BEDA = 3;                 // Inkonsistensi / UNCERTAIN berturut-turut -> EV_IR_FAULT
constexpr uint32_t BUKA_MANUAL_MS = 5000;
constexpr uint32_t CEK_EMERGENCY_MS = 2000;
constexpr uint32_t WDT_DETIK = 5;
constexpr int PIN_LED = 2;                    // LED biru onboard
constexpr int PIN_TOMBOL = 27;                // Tombol emergency override ke GND

enum SensorId : uint8_t { IR_MASUK, IR_KELUAR, KAMERA, IR_MACET, IR_PULIH };
struct SensorMsg_t { SensorId id_sensor; int nilai; uint32_t timestamp; };

void logf(const char *fmt, ...);              // satu-satunya jalan ke Serial
bool kirimSensor(SensorId id, int nilai);

// comm.cpp — integrasi UART2 STM32, Wi-Fi, & FastAPI Cloud AI (plus simulasi Serial opsional)
void commInit();
void commBacaSTM32();
void commGerbang(bool buka);
void commLCD(const char *baris1, const char *baris2);
bool commBacaKameraFrame(CameraFrame_t &frame);
bool commBacaKamera(int &terisi);
void commAmbilIrWindow(uint32_t now_ms, int &irEntry, int &irExit);
void commCloudSync(const ParkingState_t &state, bool emergency);
void commCloud(int terisi, bool valid, bool emergency);

void simTombol();                             // ada di rtos_tasks.cpp
void simMacetkanTask();
