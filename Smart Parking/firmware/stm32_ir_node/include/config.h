// Konfigurasi Hardware STM32 Blue Pill — Pembacaan IR Break-Beam & UART ke ESP32
#pragma once

#include <Arduino.h>

// UART1 (PA9 = TX, PA10 = RX) terhubung ke ESP32 Main Board UART2 (RX=GPIO16, TX=GPIO17).
// Kedua board beroperasi pada level logika 3.3V (sambungkan GND bersama!).
#define ESP32_UART_BAUD       115200UL

// Jumlah sensor IR aktif: 2 sampai 4 sensor (sesuai Bagian 3 PLAN.md).
// Set ENABLE_SECONDARY_IR_SENSORS ke 1 bila menggunakan 4 sensor (2 jalur masuk + 2 jalur keluar).
#define ENABLE_SECONDARY_IR_SENSORS 0

// Pin GPIO STM32 Blue Pill untuk IR / Break-Beam Sensor
#define PIN_IR_ENTRY_01       PA0
#define PIN_IR_EXIT_01        PA1
#define PIN_IR_ENTRY_02       PA4
#define PIN_IR_EXIT_02        PA5

// Kebanyakan modul IR obstacle / break-beam berlogika ACTIVE-LOW (LOW saat terhalang kendaraan).
// Ubah ke HIGH jika sensor fisik kamu berlogika active-high.
#define IR_TRIGGER_LEVEL      LOW

// Filter glitch hardware: sinyal harus stabil minimal 35 ms sebelum dianggap valid.
#define IR_STABLE_READ_MS     35UL

// Cooldown / debounce per sensor sesuai EdgeConfig (2.0 detik) untuk menahan trigger berulang.
#define IR_DEBOUNCE_MS        2000UL

// Pin kontrol aktuator palang / relay gerbang (opsional, active-high)
#define PIN_GATE_RELAY        PB0

// LED onboard Blue Pill (PC13, active-low) sebagai indikator heartbeat & deteksi event.
#define PIN_STATUS_LED        PC13
#define LED_BLINK_MS          120UL
#define HEARTBEAT_INTERVAL_MS 5000UL
