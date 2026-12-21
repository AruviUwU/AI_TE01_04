#pragma once
#include <stdint.h>

enum StatusParkir : uint8_t { KOSONG, TERSEDIA, HAMPIR_PENUH, PENUH };

constexpr int MAX_PARKING_SLOTS = 8;

struct ParkingState_t {          // overwrite: hanya nilai terbaru
    int terisi;                  // jumlah slot OCCUPIED hasil validasi Edge AI
    int kamera;                  // jumlah slot OCCUPIED mentah dari Cloud AI
    bool valid;                  // false = UNCERTAIN / DEGRADED / FAULT
    bool gerbangDibuka;          // dibuka paksa (emergency / manual override)
    StatusParkir status;
    uint8_t systemState;         // 0=NORMAL, 1=UNCERTAIN, 2=DEGRADED, 3=FAULT (SystemState)
    int jumlahUncertain;
    int irEntryEvent;            // 0/1 aktif dalam jendela 30 detik
    int irExitEvent;             // 0/1 aktif dalam jendela 30 detik
    uint8_t slotOutputs[MAX_PARKING_SLOTS];  // EdgeOutput per slot
    uint8_t slotStates[MAX_PARKING_SLOTS];   // SystemState per slot
};

struct Event_t { uint32_t waktu; char kode; int terisi; };
constexpr int RING_SIZE = 10;

// Panggil semua fungsi ini saat memegang mtxData
void ringPush(const Event_t &e);
bool ringPop(Event_t &e);        // ambil yang tertua
