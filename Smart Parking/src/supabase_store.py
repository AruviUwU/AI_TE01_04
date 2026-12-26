"""Klien REST opsional untuk menyimpan observasi Cloud AI dan event IR ke Supabase.

Catatan keamanan (Bagian 6 PLAN.md):
- Gunakan SUPABASE_URL dan SUPABASE_SERVICE_ROLE_KEY hanya di server backend (env var),
  jangan pernah ditanam di firmware ESP32.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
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

    def fetch_recent_observations(self, limit: int = 12) -> list[dict]:
        """Ambil riwayat observasi kamera terbaru beserta ringkasan slot dari Supabase."""
        if not self.enabled:
            return []
        base = f"{self.url}/rest/v1"
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r = client.get(
                    f"{base}/camera_observations",
                    params={
                        "select": "observation_id,camera_id,observed_at,model_name,inference_ms",
                        "order": "observed_at.desc",
                        "limit": str(limit),
                    },
                    headers=self._headers(),
                )
                r.raise_for_status()
                obs_rows = r.json()
                if not obs_rows:
                    return []

                # Ambil detail slot untuk observasi terbaru agar dashboard bisa menampilkan peta slot
                latest_id = obs_rows[0]["observation_id"]
                rs = client.get(
                    f"{base}/slot_observations",
                    params={
                        "select": "slot_id,prediction,confidence",
                        "observation_id": f"eq.{latest_id}",
                        "order": "slot_id.asc",
                    },
                    headers=self._headers(),
                )
                rs.raise_for_status()
                latest_slots = rs.json()

            results = []
            for idx, row in enumerate(obs_rows):
                results.append({
                    "observation_id": row["observation_id"],
                    "camera_id": row["camera_id"],
                    "timestamp": row["observed_at"],
                    "model": row.get("model_name") or "",
                    "inference_ms": row.get("inference_ms"),
                    "slots": latest_slots if idx == 0 else [],
                    "source": "supabase",
                })
            return results
        except Exception:
            return []

    def fetch_recent_ir_events(self, limit: int = 15) -> list[dict]:
        """Ambil riwayat event sensor IR terbaru dari Supabase."""
        if not self.enabled:
            return []
        base = f"{self.url}/rest/v1"
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r = client.get(
                    f"{base}/ir_events",
                    params={
                        "select": "event_id,event_type,sensor_id,event_timestamp,status,accepted",
                        "order": "event_timestamp.desc",
                        "limit": str(limit),
                    },
                    headers=self._headers(),
                )
                r.raise_for_status()
                rows = r.json()
            return [
                {
                    "event_id": row["event_id"],
                    "event_type": row["event_type"],
                    "sensor_id": row["sensor_id"],
                    "timestamp": row["event_timestamp"],
                    "status": row["status"],
                    "accepted": row["accepted"],
                    "source": "supabase",
                }
                for row in rows
            ]
        except Exception:
            return []

    def save_runtime_state(self, state_key: str, payload: dict) -> dict:
        """Simpan state runtime ringan (ROI aktif, telemetri ESP32, frame terakhir) agar persisten di Vercel."""
        if not self.enabled:
            return {"stored": False, "reason": "supabase_not_configured"}

        headers = dict(self._headers())
        headers["Prefer"] = "resolution=merge-duplicates,return=minimal"
        row = {
            "state_key": state_key,
            "payload": payload,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r = client.post(
                    f"{self.url}/rest/v1/app_runtime_state",
                    params={"on_conflict": "state_key"},
                    json=row,
                    headers=headers,
                )
                r.raise_for_status()
            return {"stored": True}
        except Exception as exc:
            return {"stored": False, "error": str(exc)}

    def load_runtime_state_meta(self, state_key: str) -> str | None:
        """Ambil timestamp updated_at ringan (~40 byte) tanpa mengunduh payload base64."""
        if not self.enabled:
            return None
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r = client.get(
                    f"{self.url}/rest/v1/app_runtime_state",
                    params={"state_key": f"eq.{state_key}", "select": "updated_at", "limit": "1"},
                    headers=self._headers(),
                )
                r.raise_for_status()
                rows = r.json()
            if rows and rows[0].get("updated_at"):
                return str(rows[0]["updated_at"])
            return None
        except Exception:
            return None

    def load_runtime_state(self, state_key: str) -> dict | None:
        """Muat state runtime tersimpan dari Supabase (return None bila tabel/kunci belum ada)."""
        if not self.enabled:
            return None
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                r = client.get(
                    f"{self.url}/rest/v1/app_runtime_state",
                    params={"state_key": f"eq.{state_key}", "select": "payload", "limit": "1"},
                    headers=self._headers(),
                )
                r.raise_for_status()
                rows = r.json()
            if rows and isinstance(rows[0].get("payload"), dict):
                return rows[0]["payload"]
            return None
        except Exception:
            return None
