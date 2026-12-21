#include "memory.h"

static Event_t buf[RING_SIZE];
static int head = 0, jumlah = 0;

void ringPush(const Event_t &e) {
    buf[(head + jumlah) % RING_SIZE] = e;
    if (jumlah < RING_SIZE) jumlah++;
    else head = (head + 1) % RING_SIZE;      // timpa yang tertua
}

bool ringPop(Event_t &e) {
    if (!jumlah) return false;
    e = buf[head];
    head = (head + 1) % RING_SIZE;
    jumlah--;
    return true;
}
