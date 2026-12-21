"""Runtime validator Edge AI di Python (mirror logika C/C++ ESP32 untuk uji & simulasi)."""
from __future__ import annotations

from dataclasses import dataclass

from edge_common import EDGE_OUTPUT_CLASSES, EdgeConfig, encode_features


@dataclass
class SlotTemporalState:
    previous_state: str = "EMPTY"
    candidate_state: str = "EMPTY"
    pending_count: int = 0


@dataclass(frozen=True)
class EdgeDecision:
    output: str
    system_state: str
    reason: str
    used_tree: bool


class EdgeValidator:
    """Menggabungkan Decision Tree dengan rule-based & temporal validation."""

    def __init__(self, tree_model, camera_map: dict[str, int], config: EdgeConfig | None = None):
        self.tree = tree_model
        self.camera_map = camera_map
        self.cfg = config or EdgeConfig()
        self.slot_states: dict[str, SlotTemporalState] = {}

    def _get_state(self, slot_id: str, fallback_prev: str) -> SlotTemporalState:
        if slot_id not in self.slot_states:
            self.slot_states[slot_id] = SlotTemporalState(previous_state=fallback_prev, candidate_state=fallback_prev)
        return self.slot_states[slot_id]

    def validate(
        self,
        slot_id: str,
        observation: dict,
        cloud_available: bool = True,
        hardware_fault: bool = False,
    ) -> EdgeDecision:
        if hardware_fault:
            return EdgeDecision("UNCERTAIN", "FAULT", "hardware_fault", False)
        if not cloud_available or not observation.get("cloud_prediction"):
            return EdgeDecision("UNCERTAIN", "DEGRADED", "cloud_unavailable", False)

        age = float(observation["observation_age"])
        if age > self.cfg.max_observation_age_s:
            return EdgeDecision("UNCERTAIN", "DEGRADED", "stale_observation", False)

        conf = float(observation["confidence"])
        if conf < self.cfg.min_confidence:
            return EdgeDecision("UNCERTAIN", "UNCERTAIN", "low_confidence", False)

        cloud_pred = str(observation["cloud_prediction"]).strip().upper()
        prev_state = str(observation["previous_state"]).strip().upper()
        ir_entry = int(observation["ir_entry_event"])
        ir_exit = int(observation["ir_exit_event"])

        # Cek konsistensi arah IR vs perubahan prediksi kamera
        if cloud_pred == "OCCUPIED" and prev_state == "EMPTY" and ir_exit == 1 and ir_entry == 0:
            return EdgeDecision("UNCERTAIN", "UNCERTAIN", "inconsistent_ir_vs_camera", False)
        if cloud_pred == "EMPTY" and prev_state == "OCCUPIED" and ir_entry == 1 and ir_exit == 0:
            return EdgeDecision("UNCERTAIN", "UNCERTAIN", "inconsistent_ir_vs_camera", False)
        if (prev_state == "EMPTY" and cloud_pred == "EMPTY" and ir_entry == 1) or (
            prev_state == "OCCUPIED" and cloud_pred == "OCCUPIED" and ir_exit == 1
        ):
            return EdgeDecision("UNCERTAIN", "UNCERTAIN", "ir_transition_pending", False)

        # Temporal validation saat status berubah dari previous_state yang sudah mapan
        state = self._get_state(slot_id, prev_state)
        if state.previous_state != "UNCERTAIN" and cloud_pred != state.previous_state:
            if state.candidate_state == cloud_pred:
                state.pending_count += 1
            else:
                state.candidate_state = cloud_pred
                state.pending_count = 1
            if state.pending_count < self.cfg.confirm_steps:
                return EdgeDecision("UNCERTAIN", "UNCERTAIN", "awaiting_temporal_confirmation", False)
        else:
            state.candidate_state = cloud_pred
            state.pending_count = 0

        vec = encode_features(observation, self.camera_map)
        pred_idx = int(self.tree.predict([vec])[0])
        tree_out = EDGE_OUTPUT_CLASSES[pred_idx]
        sys_state = "UNCERTAIN" if tree_out == "UNCERTAIN" else "NORMAL"
        if tree_out != "UNCERTAIN":
            state.previous_state = tree_out
            state.pending_count = 0
        return EdgeDecision(tree_out, sys_state, "decision_tree", True)
