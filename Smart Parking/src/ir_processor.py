"""Pemrosesan event sensor IR (Bagian 4 PLAN.md).

Menangani parsing event UART dari STM32 -> ESP32, debounce/filtering untuk trigger
berulang, serta ekstraksi fitur berjendela waktu (ir_entry_event, ir_exit_event).
Event IR hanya informasi kejadian jalur masuk/keluar, bukan bukti okupansi slot langsung.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone


VALID_EVENT_TYPES = ("ENTRY", "EXIT")


def parse_timestamp(ts: str | float | int) -> float:
    """Konversi timestamp ISO-8601 atau epoch detik menjadi float detik UTC."""
    if isinstance(ts, (int, float)):
        return float(ts)
    dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


@dataclass(frozen=True)
class IREvent:
    event_id: int
    event_type: str
    sensor_id: str
    timestamp_s: float
    status: str = "DETECTED"

    @classmethod
    def from_dict(cls, payload: dict) -> "IREvent":
        etype = str(payload["event_type"]).strip().upper()
        if etype not in VALID_EVENT_TYPES:
            raise ValueError(f"event_type tidak valid: {etype} (harus ENTRY/EXIT)")
        status = str(payload.get("status", "DETECTED")).strip().upper()
        return cls(
            event_id=int(payload["event_id"]),
            event_type=etype,
            sensor_id=str(payload["sensor_id"]).strip(),
            timestamp_s=parse_timestamp(payload["timestamp"]),
            status=status,
        )


class IRProcessor:
    """Debounce dan windowing event sensor IR untuk fitur Edge AI."""

    def __init__(self, debounce_s: float = 2.0, window_s: float = 30.0):
        self.debounce_s = float(debounce_s)
        self.window_s = float(window_s)
        self._last_seen: dict[tuple[str, str], float] = {}
        self._events: deque[IREvent] = deque()
        self.accepted_count = 0
        self.debounced_count = 0

    def ingest(self, raw: dict | IREvent) -> bool:
        """Terima satu event IR; kembalikan True jika lolos filter & disimpan."""
        ev = raw if isinstance(raw, IREvent) else IREvent.from_dict(raw)
        if ev.status != "DETECTED":
            return False

        key = (ev.sensor_id, ev.event_type)
        prev_ts = self._last_seen.get(key)
        if prev_ts is not None and (ev.timestamp_s - prev_ts) < self.debounce_s:
            self.debounced_count += 1
            return False

        self._last_seen[key] = ev.timestamp_s
        self._events.append(ev)
        self.accepted_count += 1
        self._prune(ev.timestamp_s)
        return True

    def _prune(self, now_s: float) -> None:
        cutoff = now_s - self.window_s
        while self._events and self._events[0].timestamp_s < cutoff:
            self._events.popleft()

    def features_at(self, now: str | float | int) -> tuple[int, int]:
        """Kembalikan (ir_entry_event, ir_exit_event) bernilai 0/1 dalam window_s."""
        now_s = parse_timestamp(now)
        self._prune(now_s)
        entry = any(ev.event_type == "ENTRY" and ev.timestamp_s <= now_s for ev in self._events)
        exit_ = any(ev.event_type == "EXIT" and ev.timestamp_s <= now_s for ev in self._events)
        return int(entry), int(exit_)
