#include "app.h"
#include "rtos_tasks.h"

void setup() {
    Serial.begin(115200);
    pinMode(PIN_LED, OUTPUT);
    pinMode(PIN_TOMBOL, INPUT_PULLUP);
    commInit();
    rtosMulai();
    logf("Perintah Serial: m=masuk k=keluar i=IR mati/pulih s=IR macet c=kamera mati/hidup h=sim/cloud e=tombol x=uji WDT");
}

void loop() { vTaskDelete(NULL); }
