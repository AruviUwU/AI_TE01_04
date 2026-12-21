"""Klien REST opsional untuk menyimpan observasi Cloud AI dan event IR ke Supabase.

Catatan keamanan (Bagian 6 PLAN.md):
- Gunakan SUPABASE_URL dan SUPABASE_SERVICE_ROLE_KEY hanya di server backend (env var),
  jangan pernah ditanam di firmware ESP32.
"""
from __future__ import annotations

import os
import httpx


class SupabaseStore:
    """Menyimpan observasi kamera dan event IR ke Supabase PostgreSQL via REST API."""

    def __init__(
        self,
        url: str | None = None,
        service_key: str | None = None,
        timeout_s: float = 5.0,
    ):
        self.url = (url or os.getenv("SUPABASE_URL", "")).rstrip("/")
        self.key = service_key or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
        self.timeout_s = timeout_s

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.key)

    def _headers(self) -> dict[str, str]:
        headers = {
            "apikey": self.key,
            "Content-Type": "application/json",
            "Prefer": "return=minimal",
        }
        # Legacy service_role key berbentuk JWT (3 segmen dipisah titik) dan butuh header Bearer;
        # secret key baru (sb_secret_...) cukup memakai header apikey agar tidak ditolak sebagai invalid JWT.
        if not self.key.startswith(("sb_secret_", "sb_publishable_")):
            headers["Authorization"] = f"Bearer {self.key}"
        return headers

    def save_observation(self, obs: dict) -> dict:
        """Simpan ringkasan observasi dan detail per-slot jika Supabase dikonfigurasi."""
        if not self.enabled:
            return {"stored": False, "reason": "supabase_not_configured"}

        base = f"{self.url}/rest/v1"
        obs_row = {
            "observation_id": obs["observation_id"],
            "camera_id": obs["camera_id"],
            "observed_at": obs["timestamp"],
            "model_name": obs.get("model", ""),
            "inference_ms": obs.get("inference_ms"),
        }
        slot_rows = [
            {
                "observation_id": obs["observation_id"],
                "camera_id": obs["camera_id"],
                "slot_id": s["slot_id"],
                "prediction": s["prediction"],
                "confidence": s["confidence"],
                "observed_at": obs["timestamp"],
            }
            for s in obs.get("slots", [])
        ]
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r1 = client.post(f"{base}/camera_observations", json=obs_row, headers=self._headers())
                r1.raise_for_status()
                if slot_rows:
                    r2 = client.post(f"{base}/slot_observations", json=slot_rows, headers=self._headers())
                    r2.raise_for_status()
            return {"stored": True}
        except Exception as exc:
            return {"stored": False, "error": str(exc)}

    def save_ir_event(self, event: dict, accepted: bool) -> dict:
        """Simpan log event sensor IR ke tabel ir_events."""
        if not self.enabled:
            return {"stored": False, "reason": "supabase_not_configured"}

        row = {
            "event_id": event["event_id"],
            "event_type": event["event_type"],
            "sensor_id": event["sensor_id"],
            "event_timestamp": event["timestamp"],
            "status": event.get("status", "DETECTED"),
            "accepted": accepted,
        }
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r = client.post(f"{self.url}/rest/v1/ir_events", json=row, headers=self._headers())
                r.raise_for_status()
            return {"stored": True}
        except Exception as exc:
            return {"stored": False, "error": str(exc)}

    def check_connection(self) -> dict:
        """Verifikasi konektivitas ke Supabase dan keberadaan 3 tabel utama."""
        if not self.enabled:
            return {
                "configured": False,
                "connected": False,
                "reason": "SUPABASE_URL atau SUPABASE_SERVICE_ROLE_KEY belum diatur.",
                "tables": {},
            }

        base = f"{self.url}/rest/v1"
        tables = ("camera_observations", "slot_observations", "ir_events")
        table_status: dict[str, str] = {}
        all_ok = True
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                for tbl in tables:
                    r = client.get(
                        f"{base}/{tbl}",
                        params={"select": "*", "limit": "1"},
                        headers=self._headers(),
                    )
                    if r.status_code == 200:
                        table_status[tbl] = "ok"
                    else:
                        all_ok = False
                        table_status[tbl] = f"http_{r.status_code}: {r.text[:160]}"
        except Exception as exc:
            return {
                "configured": True,
                "connected": False,
                "error": str(exc),
                "tables": table_status,
            }

        return {
            "configured": True,
            "connected": all_ok,
            "tables": table_status,
        }
