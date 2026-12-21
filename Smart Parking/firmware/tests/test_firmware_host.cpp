// Uji unit C++ native (host PC) untuk protokol UART, debounce IR, Edge AI C/C++, dan modul esp32_freertos.
// Kompilasi & jalankan:
//   g++ -std=c++17 -Wall -Wextra -Werror -Ifirmware/common -Ifirmware/esp32_edge_ai -Ifirmware/esp32_freertos/lib/edge_ai -Ifirmware/esp32_freertos/lib/memory firmware/tests/test_firmware_host.cpp firmware/esp32_freertos/lib/memory/memory.cpp -o firmware/tests/test_firmware_host.exe
//   ./firmware/tests/test_firmware_host.exe

#include <cassert>
#include <cstdio>
#include <cstring>

#include "uart_protocol.h"
#include "edge_decision_tree.h"
#include "edge_ai.h"
#include "memory.h"

static void test_uart_roundtrip() {
    IrEvent src{};
    src.event_id = 101;
    src.event_type = IR_EVENT_ENTRY;
    std::strncpy(src.sensor_id, "IR_ENTRY_01", sizeof(src.sensor_id) - 1);
    std::strncpy(src.timestamp, "2026-12-05T10:00:00", sizeof(src.timestamp) - 1);
    std::strncpy(src.status, "DETECTED", sizeof(src.status) - 1);

    char line[256];
    size_t n = uart_format_ir_event_json(&src, line, sizeof(line));
    assert(n > 0);

    IrEvent parsed{};
    bool ok = uart_parse_ir_event_json(line, &parsed);
    assert(ok);
    assert(parsed.event_id == 101);
    assert(parsed.event_type == IR_EVENT_ENTRY);
    assert(std::strcmp(parsed.sensor_id, "IR_ENTRY_01") == 0);
    assert(std::strcmp(parsed.timestamp, "2026-12-05T10:00:00") == 0);
    assert(std::strcmp(parsed.status, "DETECTED") == 0);

    // Payload invalid harus ditolak
    IrEvent bad{};
    assert(!uart_parse_ir_event_json("{\"heartbeat\":true,\"uptime_ms\":5000}", &bad));
    assert(!uart_parse_ir_event_json("{\"event_id\":1,\"event_type\":\"UNKNOWN\",\"sensor_id\":\"X\"}", &bad));
    std::puts("[PASS] test_uart_roundtrip");
}

static void test_ir_debounce_and_window() {
    IrWindowTracker tracker;
    ir_tracker_init(&tracker, 2000, 30000);

    IrEvent e1{};
    e1.event_id = 1;
    e1.event_type = IR_EVENT_ENTRY;
    std::strncpy(e1.sensor_id, "IR_ENTRY_01", sizeof(e1.sensor_id) - 1);
    std::strncpy(e1.status, "DETECTED", sizeof(e1.status) - 1);

    // Event pertama diterima
    assert(ir_tracker_ingest(&tracker, &e1, 10000));
    // Trigger berulang dalam 500 ms harus didebounce
    e1.event_id = 2;
    assert(!ir_tracker_ingest(&tracker, &e1, 10500));
    assert(tracker.accepted_count == 1);
    assert(tracker.debounced_count == 1);

    // Masih aktif dalam jendela 30 detik
    int entry = 0, exit_ = 0;
    ir_tracker_features_at(&tracker, 25000, &entry, &exit_);
    assert(entry == 1 && exit_ == 0);

    // Setelah > 30 detik harus kedaluwarsa
    ir_tracker_features_at(&tracker, 45000, &entry, &exit_);
    assert(entry == 0 && exit_ == 0);

    // Sensor EXIT diterima terpisah
    IrEvent e3{};
    e3.event_id = 3;
    e3.event_type = IR_EVENT_EXIT;
    std::strncpy(e3.sensor_id, "IR_EXIT_01", sizeof(e3.sensor_id) - 1);
    std::strncpy(e3.status, "DETECTED", sizeof(e3.status) - 1);
    assert(ir_tracker_ingest(&tracker, &e3, 46000));
    ir_tracker_features_at(&tracker, 50000, &entry, &exit_);
    assert(entry == 0 && exit_ == 1);
    std::puts("[PASS] test_ir_debounce_and_window");
}

static void test_edge_10_scenarios_cpp() {
    // 1. Slot kosong tanpa event IR
    SlotTemporalState s1 = { EDGE_EMPTY, EDGE_EMPTY, 0 };
    EdgeFeatures f1 = { 0.0f, 0.96f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f };
    EdgeDecision d1 = edge_validate_slot(&f1, true, false, &s1);
    assert(d1.output == EDGE_EMPTY && d1.system_state == SYS_NORMAL);

    // 2. Slot terisi tanpa event IR
    SlotTemporalState s2 = { EDGE_OCCUPIED, EDGE_OCCUPIED, 0 };
    EdgeFeatures f2 = { 1.0f, 0.96f, 1.0f, 1.0f, 0.0f, 0.0f, 0.0f };
    EdgeDecision d2 = edge_validate_slot(&f2, true, false, &s2);
    assert(d2.output == EDGE_OCCUPIED && d2.system_state == SYS_NORMAL);

    // 3. Kendaraan masuk + konfirmasi temporal 2 langkah
    SlotTemporalState s3 = { EDGE_EMPTY, EDGE_EMPTY, 0 };
    EdgeFeatures f3 = { 1.0f, 0.93f, 1.2f, 0.0f, 1.0f, 0.0f, 0.0f };
    EdgeDecision d3a = edge_validate_slot(&f3, true, false, &s3);
    assert(d3a.output == EDGE_UNCERTAIN);
    EdgeDecision d3b = edge_validate_slot(&f3, true, false, &s3);
    assert(d3b.output == EDGE_OCCUPIED && d3b.system_state == SYS_NORMAL);

    // 4. Kendaraan keluar + konfirmasi temporal 2 langkah
    SlotTemporalState s4 = { EDGE_OCCUPIED, EDGE_OCCUPIED, 0 };
    EdgeFeatures f4 = { 0.0f, 0.92f, 1.2f, 1.0f, 0.0f, 1.0f, 0.0f };
    EdgeDecision d4a = edge_validate_slot(&f4, true, false, &s4);
    assert(d4a.output == EDGE_UNCERTAIN);
    EdgeDecision d4b = edge_validate_slot(&f4, true, false, &s4);
    assert(d4b.output == EDGE_EMPTY && d4b.system_state == SYS_NORMAL);

    // 5. Event IR ENTRY terdeteksi tapi kamera belum berubah -> UNCERTAIN (tidak boleh paksa OCCUPIED)
    SlotTemporalState s5 = { EDGE_EMPTY, EDGE_EMPTY, 0 };
    EdgeFeatures f5 = { 0.0f, 0.95f, 1.0f, 0.0f, 1.0f, 0.0f, 0.0f };
    EdgeDecision d5 = edge_validate_slot(&f5, true, false, &s5);
    assert(d5.output == EDGE_UNCERTAIN && d5.system_state == SYS_UNCERTAIN);

    // 6. Confidence rendah
    SlotTemporalState s6 = { EDGE_EMPTY, EDGE_EMPTY, 0 };
    EdgeFeatures f6 = { 1.0f, 0.42f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f };
    EdgeDecision d6 = edge_validate_slot(&f6, true, false, &s6);
    assert(d6.output == EDGE_UNCERTAIN && d6.system_state == SYS_UNCERTAIN);

    // 7. Data Cloud AI kedaluwarsa (> 15 detik) -> DEGRADED
    SlotTemporalState s7 = { EDGE_EMPTY, EDGE_EMPTY, 0 };
    EdgeFeatures f7 = { 0.0f, 0.95f, 25.0f, 0.0f, 0.0f, 0.0f, 0.0f };
    EdgeDecision d7 = edge_validate_slot(&f7, true, false, &s7);
    assert(d7.output == EDGE_UNCERTAIN && d7.system_state == SYS_DEGRADED);

    // 8. Koneksi Cloud AI terputus -> DEGRADED
    SlotTemporalState s8 = { EDGE_EMPTY, EDGE_EMPTY, 0 };
    EdgeFeatures f8 = { -1.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f };
    EdgeDecision d8 = edge_validate_slot(&f8, false, false, &s8);
    assert(d8.output == EDGE_UNCERTAIN && d8.system_state == SYS_DEGRADED);

    // 10. Inkonsistensi kamera vs sensor IR (kamera jadi OCCUPIED saat hanya EXIT)
    SlotTemporalState s10 = { EDGE_EMPTY, EDGE_EMPTY, 0 };
    EdgeFeatures f10 = { 1.0f, 0.93f, 1.0f, 0.0f, 0.0f, 1.0f, 0.0f };
    EdgeDecision d10 = edge_validate_slot(&f10, true, false, &s10);
    assert(d10.output == EDGE_UNCERTAIN && d10.system_state == SYS_UNCERTAIN);

    // Tambahan: Hardware fault -> FAULT
    EdgeDecision df = edge_validate_slot(&f1, true, true, &s1);
    assert(df.output == EDGE_UNCERTAIN && df.system_state == SYS_FAULT);

    std::puts("[PASS] test_edge_10_scenarios_cpp");
}

static void test_freertos_edge_engine_and_ring() {
    EdgeSlotEngine eng;
    edgeEngineInit(&eng, 6, 0.0f);

    // Boot frame pertama: 2 slot terisi (A02, A05), 4 kosong, tanpa IR
    CameraFrame_t cam{};
    cam.num_slots = 6;
    cam.cloud_available = true;
    cam.captured_ms = 10000;
    for (int i = 0; i < 6; ++i) {
        cam.slots[i].has_data = true;
        cam.slots[i].cloud_prediction = (i == 1 || i == 4) ? 1.0f : 0.0f;
        cam.slots[i].confidence = 0.96f;
        cam.slots[i].received_ms = 10000;
    }

    EdgeFrameResult_t r1 = edgeEngineEvaluate(&eng, &cam, 0, 0, 11000, false);
    assert(r1.terisi_tervalidasi == 2);
    assert(r1.terisi_kamera == 2);
    assert(r1.jumlah_uncertain == 0);
    assert(r1.valid);
    assert(r1.system_state == SYS_NORMAL);

    // Mobil baru masuk (IR ENTRY aktif), slot A01 mulai berubah ke OCCUPIED
    cam.slots[0].cloud_prediction = 1.0f;
    cam.slots[0].received_ms = 15000;
    for (int i = 1; i < 6; ++i) cam.slots[i].received_ms = 15000;

    // Observasi ke-1: A01 masih butuh konfirmasi temporal ke-2 -> terisi tetap 2 dulu
    EdgeFrameResult_t r2 = edgeEngineEvaluate(&eng, &cam, 1, 0, 16000, false);
    assert(r2.terisi_tervalidasi == 2);
    assert(!r2.valid);

    // Observasi ke-2: A01 terkonfirmasi OCCUPIED -> terisi menjadi 3
    EdgeFrameResult_t r3 = edgeEngineEvaluate(&eng, &cam, 1, 0, 21000, false);
    assert(r3.terisi_tervalidasi == 3);
    assert(r3.slots[0].output == EDGE_OCCUPIED);

    // Setelah window IR berakhir (ir_entry=0, ir_exit=0), seluruh 6 slot kembali NORMAL
    for (int i = 0; i < 6; ++i) cam.slots[i].received_ms = 50000;
    EdgeFrameResult_t r4 = edgeEngineEvaluate(&eng, &cam, 0, 0, 51000, false);
    assert(r4.terisi_tervalidasi == 3);
    assert(r4.valid);
    assert(r4.system_state == SYS_NORMAL);

    // Kamera stale (> 15s) -> DEGRADED, nilai confirmed terakhir tetap dijaga (3)
    EdgeFrameResult_t r5 = edgeEngineEvaluate(&eng, &cam, 0, 0, 75000, false);
    assert(r5.terisi_tervalidasi == 3);
    assert(!r5.valid);
    assert(r5.system_state == SYS_DEGRADED);

    // Hardware fault -> FAULT
    EdgeFrameResult_t r6 = edgeEngineEvaluate(&eng, &cam, 0, 0, 52000, true);
    assert(r6.system_state == SYS_FAULT);
    assert(!r6.valid);

    // Uji ring buffer memory.cpp
    Event_t out{};
    for (int i = 0; i < RING_SIZE + 2; ++i) {
        ringPush({(uint32_t)(i * 100), 'C', i});
    }
    assert(ringPop(out));
    assert(out.terisi == 2); // 2 item tertua tertimpa
    std::puts("[PASS] test_freertos_edge_engine_and_ring");
}

int main() {
    test_uart_roundtrip();
    test_ir_debounce_and_window();
    test_edge_10_scenarios_cpp();
    test_freertos_edge_engine_and_ring();
    std::puts("[OK] Semua uji C++ host firmware lulus.");
    return 0;
}
