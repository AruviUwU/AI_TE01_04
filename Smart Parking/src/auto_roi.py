"""Deteksi otomatis ROI slot parkir (auto-detect garis marka & pembagian grid cepat).

Menyediakan dua mode tanpa mengubah arsitektur klasifikasi per-slot di PLAN.md:
1. detect_parking_slots_auto(): mendeteksi baris parkir & garis pembatas slot menggunakan
   ekstraksi garis vertikal top-hat/black-hat + pencocokan kisi periodik (lattice pitch/phase)
   sehingga tetap stabil walau sebagian slot berisi mobil atau bayangan pohon.
2. build_grid_rois(): membagi 1 kotak area baris/lahan menjadi ROWS x COLS slot sama rata.
"""
from __future__ import annotations

from datetime import datetime, timezone

import cv2
import numpy as np


def _line_response_map(img_bgr: np.ndarray, mode: str = "bright") -> np.ndarray:
    """Peta respons garis vertikal tipis (marka putih/terang di aspal atau garis gelap di kertas)."""
    h, w = img_bgr.shape[:2]
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]

    # Kernel horizontal tipis untuk menonjolkan garis pembatas sempit dan menekan bodi mobil lebar
    kw = max(9, int(round(w * 0.015)) | 1)
    kw = min(kw, 31)
    kernel_h = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1))

    if mode == "bright":
        resp = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, kernel_h)
        neutral_mask = (sat < 85).astype(np.uint8) * 255
        resp = cv2.bitwise_and(resp, neutral_mask)
    else:
        resp = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel_h)

    return cv2.GaussianBlur(resp, (3, 3), 0)


def _extract_vertical_segments(
    resp: np.ndarray,
    img_h: int,
) -> list[tuple[float, float, float]]:
    """Ekstrak segmen garis hampir-vertikal sebagai (x_mid, y_top, y_bot)."""
    nz = resp[resp > 0]
    if nz.size < 50:
        return []

    thresh_val = max(18, min(int(np.percentile(nz, 88)), int(np.max(nz) * 0.55)))
    _, binary = cv2.threshold(resp, thresh_val, 255, cv2.THRESH_BINARY)

    kv = max(5, int(round(img_h * 0.018)) | 1)
    binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (3, kv)))
    binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(5, kv // 2))))

    min_len = max(25, int(img_h * 0.16))
    max_gap = max(10, int(img_h * 0.04))
    raw_lines = cv2.HoughLinesP(
        binary,
        rho=1,
        theta=np.pi / 180.0,
        threshold=max(25, int(min_len * 0.48)),
        minLineLength=min_len,
        maxLineGap=max_gap,
    )
    if raw_lines is None:
        return []

    segs: list[tuple[float, float, float]] = []
    for x1, y1, x2, y2 in raw_lines.reshape(-1, 4):
        x1, y1, x2, y2 = float(x1), float(y1), float(x2), float(y2)
        dx = abs(x2 - x1)
        dy = abs(y2 - y1)
        if dy < min_len:
            continue
        if dx > dy * 0.18:
            continue
        y_top, y_bot = (y1, y2) if y1 < y2 else (y2, y1)
        if (y_bot - y_top) > img_h * 0.52:
            continue
        segs.append(((x1 + x2) * 0.5, y_top, y_bot))
    return segs


def _group_rows(segs: list[tuple[float, float, float]]) -> list[list[tuple[float, float, float]]]:
    """Kelompokkan segmen vertikal ke baris parkir berdasarkan irisan rentang Y."""
    if not segs:
        return []
    ordered = sorted(segs, key=lambda s: (s[1] + s[2]) * 0.5)
    rows: list[list[tuple[float, float, float]]] = []
    for seg in ordered:
        _, y0, y1 = seg
        placed = False
        for row in rows:
            ry0 = float(np.median([s[1] for s in row]))
            ry1 = float(np.median([s[2] for s in row]))
            overlap = min(y1, ry1) - max(y0, ry0)
            min_h = max(1.0, min(y1 - y0, ry1 - ry0))
            if overlap / min_h >= 0.50:
                row.append(seg)
                placed = True
                break
        if not placed:
            rows.append([seg])
    # Baris parkir minimal memiliki 3 segmen pembatas vertikal (minimal 2 slot bersebelahan)
    rows = [r for r in rows if len(r) >= 3]
    rows.sort(key=lambda r: float(np.median([s[1] for s in r])))
    return rows


def _extract_slots_lattice(
    row_segs: list[tuple[float, float, float]],
    resp: np.ndarray,
    img_bgr: np.ndarray,
) -> tuple[list[dict[str, int]], float]:
    """Temukan kisi pembatas slot periodik x_k = x0 + k * pitch di dalam satu baris parkir."""
    img_h, img_w = img_bgr.shape[:2]
    y_top = int(round(float(np.percentile([s[1] for s in row_segs], 25))))
    y_bot = int(round(float(np.percentile([s[2] for s in row_segs], 75))))
    row_h = y_bot - y_top
    if row_h < max(28, int(img_h * 0.14)):
        return [], 0.0

    # Hitung profil 1D kekuatan garis vertikal pada bagian INTI (tengah 70%) baris
    # agar koridor jalan tengah yang hanya terkena ujung baris atas/bawah otomatis tertolak.
    core_margin = max(2, int(round(row_h * 0.15)))
    band = resp[y_top + core_margin : y_bot - core_margin, :]
    nz = band[band > 0]
    if nz.size < 30:
        return [], 0.0
    thr = max(18, min(int(np.percentile(nz, 85)), int(np.max(nz) * 0.55)))
    col_cov = (band >= thr).mean(axis=0).astype(np.float32)
    smooth_k = max(5, int(round(img_w * 0.009)) | 1)
    # Pakai max-pooling lokal kecil lalu rata-rata agar garis miring ringan tetap terjaga tinggi
    proj = np.convolve(col_cov, np.ones(smooth_k, dtype=np.float32) / smooth_k, mode="same")
    # Skala kembali agar puncak garis tipis (3-8px) tetap merepresentasikan kontinuitas vertikalnya
    local_peak = cv2.dilate(col_cov.reshape(1, -1), np.ones((1, smooth_k), np.uint8)).ravel()
    proj = 0.55 * local_peak + 0.45 * proj

    p_min = max(22, int(round(row_h * 0.36)))
    p_max = min(int(img_w * 0.35), int(round(row_h * 0.95)))
    if p_max <= p_min + 4:
        return [], 0.0

    # Garis pembatas slot nyata harus menerus minimal 40% di bagian tengah baris
    peak_thr = max(0.36, float(np.max(proj)) * 0.48)
    best_score = -1.0
    best_pitch = 0
    best_phase = 0

    def _score_lattice(pitch: int, phase: int) -> float:
        xs = np.arange(phase, img_w, pitch)
        vals = proj[xs]
        hits = vals >= peak_thr
        n_hits = int(np.sum(hits))
        if n_hits < 3:
            return -1.0
        idx = np.flatnonzero(hits)
        span_pts = int(idx[-1] - idx[0] + 1)
        hit_ratio = n_hits / max(1, span_pts)
        # Penalti keras terhadap sub-harmonik (P/2) yang hanya cocok di setiap titik genap
        return float(np.sum(vals[hits])) * (hit_ratio ** 1.5)

    step_p = max(1, (p_max - p_min) // 90)
    for pitch in range(p_min, p_max + 1, step_p):
        step_ph = max(1, pitch // 45)
        for phase in range(0, pitch, step_ph):
            score = _score_lattice(pitch, phase)
            if score > best_score:
                best_score = score
                best_pitch = pitch
                best_phase = phase

    if best_pitch <= 0:
        return [], 0.0

    # Penyempurnaan halus di sekitar best_pitch & best_phase (langkah 1 piksel)
    fine_best = best_score
    for pitch in range(max(p_min, best_pitch - step_p), min(p_max, best_pitch + step_p) + 1):
        for phase in range(max(0, best_phase - 6), min(pitch, best_phase + 7)):
            score = _score_lattice(pitch, phase)
            if score > fine_best:
                fine_best = score
                best_pitch = pitch
                best_phase = phase

    # Susun kandidat garis pembatas kisi dan pilih rentang kontigu terkuat
    grid_xs = list(range(best_phase, img_w, best_pitch))
    # Cek dukungan garis lokal (ambil max dalam jendela +-2% lebar gambar di sekitar titik kisi)
    win_tol = max(3, int(round(best_pitch * 0.08)))
    strong = []
    for gx in grid_xs:
        lo = max(0, gx - win_tol)
        hi = min(img_w, gx + win_tol + 1)
        strong.append(float(np.max(proj[lo:hi])) >= peak_thr)

    # Temukan rantai indeks pembatas kontigu terpanjang (boleh melewati maks 1 garis tertutup mobil di tengah)
    best_run: tuple[int, int] = (0, -1)
    best_run_len = 0
    n = len(grid_xs)
    for i in range(n):
        if not strong[i]:
            continue
        last_strong = i
        misses = 0
        for j in range(i + 1, n):
            if strong[j]:
                last_strong = j
                misses = 0
            else:
                misses += 1
                if misses > 1:
                    break
        run_len = last_strong - i
        if run_len > best_run_len:
            best_run_len = run_len
            best_run = (i, last_strong)

    start_i, end_i = best_run
    if end_i - start_i < 2:
        return [], 0.0

    # Periksa apakah slot paling kiri/kanan masih valid (mis. marka ujung kiri/kanan ikut terdeteksi
    # atau slot ujung punya tepi luar tanpa garis marka ganda)
    hsv_band = cv2.cvtColor(img_bgr[y_top:y_bot, :], cv2.COLOR_BGR2HSV)
    green_mask = (
        (hsv_band[:, :, 0] >= 28) & (hsv_band[:, :, 0] <= 90) &
        (hsv_band[:, :, 1] >= 45) & (hsv_band[:, :, 2] >= 35)
    )

    pad_x = max(2, int(round(best_pitch * 0.04)))
    pad_y = max(2, int(round(row_h * 0.02)))

    # Haluskan posisi tiap garis pembatas ke puncak aktual di sekitarnya
    refined_xs: list[int] = []
    for k in range(start_i, end_i + 1):
        gx = grid_xs[k]
        lo = max(0, gx - win_tol)
        hi = min(img_w, gx + win_tol + 1)
        if strong[k]:
            refined_xs.append(lo + int(np.argmax(proj[lo:hi])))
        else:
            refined_xs.append(gx)

    boxes: list[dict[str, int]] = []
    for k in range(len(refined_xs) - 1):
        bx0 = max(0, refined_xs[k] + pad_x)
        bx1 = min(img_w, refined_xs[k + 1] - pad_x)
        by0 = max(0, y_top + pad_y)
        by1 = min(img_h, y_bot - pad_y)
        if bx1 - bx0 < 16 or by1 - by0 < 20:
            continue
        # Buang area pinggir yang didominasi semak/pohon hijau (> 28% piksel hijau)
        veg_ratio = float(green_mask[:, bx0:bx1].mean()) if bx1 > bx0 else 1.0
        if veg_ratio > 0.28:
            continue
        boxes.append({"x": bx0, "y": by0, "w": bx1 - bx0, "h": by1 - by0})
    row_score = float(sum(float(np.max(proj[max(0, x - win_tol):min(img_w, x + win_tol + 1)])) for x in refined_xs))
    return boxes, row_score


def _nms_rows(scored_rows: list[tuple[list[dict[str, int]], float]]) -> list[list[dict[str, int]]]:
    """Buang kandidat baris yang tumpang-tindih vertikal (> 15%) dengan baris berskor lebih kuat."""
    kept: list[tuple[list[dict[str, int]], float, int, int]] = []
    for boxes, score in sorted(scored_rows, key=lambda item: item[1], reverse=True):
        if not boxes:
            continue
        y0 = min(b["y"] for b in boxes)
        y1 = max(b["y"] + b["h"] for b in boxes)
        overlaps = False
        for _, _, ky0, ky1 in kept:
            ov = min(y1, ky1) - max(y0, ky0)
            min_h = max(1, min(y1 - y0, ky1 - ky0))
            if ov / min_h > 0.15:
                overlaps = True
                break
        if not overlaps:
            kept.append((boxes, score, y0, y1))
    kept.sort(key=lambda item: item[2])
    return [item[0] for item in kept]


def detect_parking_slots_auto(
    img_bgr: np.ndarray,
    camera_id: str = "CAM_01",
    max_slots: int | None = None,
    slot_names: list[str] | None = None,
) -> tuple[dict, dict]:
    """Deteksi otomatis kotak slot parkir dari 1 frame BGR.

    Mengembalikan (rois_dict, meta_info).
    """
    h, w = img_bgr.shape[:2]
    best_mode = "bright"
    best_rows_boxes: list[list[dict[str, int]]] = []

    for mode in ("bright", "dark"):
        resp = _line_response_map(img_bgr, mode=mode)
        segs = _extract_vertical_segments(resp, img_h=h)
        row_groups = _group_rows(segs)
        scored_rows = []
        for rg in row_groups:
            rb, sc = _extract_slots_lattice(rg, resp, img_bgr)
            if rb:
                scored_rows.append((rb, sc))
        rows_boxes = _nms_rows(scored_rows)
        total = sum(len(rb) for rb in rows_boxes)
        best_total = sum(len(rb) for rb in best_rows_boxes)
        if total > best_total:
            best_rows_boxes = rows_boxes
            best_mode = mode
        if mode == "bright" and total >= 2:
            break

    slots: dict[str, dict[str, int]] = {}
    flat_boxes: list[tuple[str, dict[str, int]]] = []
    for r_idx, rb in enumerate(best_rows_boxes):
        prefix = chr(ord("A") + (r_idx % 26))
        for c_idx, box in enumerate(rb, start=1):
            flat_boxes.append((f"{prefix}{c_idx:02d}", box))

    if max_slots is not None and max_slots > 0:
        flat_boxes = flat_boxes[:max_slots]

    for idx, (default_name, box) in enumerate(flat_boxes):
        name = slot_names[idx] if (slot_names and idx < len(slot_names)) else default_name
        slots[name] = box

    rois = {
        "camera_id": camera_id,
        "image_size": [w, h],
        "calibrated_at": datetime.now(timezone.utc).isoformat(),
        "method": f"auto_{best_mode}",
        "slots": slots,
    }
    meta = {
        "mode": best_mode,
        "rows_detected": len(best_rows_boxes),
        "slots_detected": len(slots),
    }
    return rois, meta


def build_grid_rois(
    area_box: tuple[int, int, int, int],
    rows: int,
    cols: int,
    image_size: tuple[int, int],
    camera_id: str = "CAM_01",
    lane_gap_ratio: float = 0.0,
    slot_names: list[str] | None = None,
) -> dict:
    """Bagi 1 kotak area (x, y, w, h) menjadi grid ROWS x COLS slot parkir sama rata.

    lane_gap_ratio (0.0..0.5): proporsi tinggi untuk jalur jalan di tengah bila rows == 2.
    """
    if rows < 1 or cols < 1:
        raise ValueError("rows dan cols harus >= 1")
    ax, ay, aw, ah = area_box
    if aw < cols * 8 or ah < rows * 8:
        raise ValueError(f"Area terlalu kecil untuk grid {rows}x{cols}: {area_box}")

    w_img, h_img = image_size
    gap_px = int(round(ah * max(0.0, min(0.5, lane_gap_ratio)))) if rows > 1 else 0
    total_gap = gap_px * (rows - 1)
    row_h = (ah - total_gap) / rows
    col_w = aw / cols
    pad_x = max(2, int(round(col_w * 0.04)))
    pad_y = max(2, int(round(row_h * 0.03)))

    slots: dict[str, dict[str, int]] = {}
    idx = 0
    for r in range(rows):
        prefix = chr(ord("A") + (r % 26))
        ry0 = ay + r * (row_h + gap_px)
        for c in range(cols):
            cx0 = ax + c * col_w
            bx0 = max(0, int(round(cx0)) + pad_x)
            by0 = max(0, int(round(ry0)) + pad_y)
            bx1 = min(w_img, int(round(cx0 + col_w)) - pad_x)
            by1 = min(h_img, int(round(ry0 + row_h)) - pad_y)
            default_name = f"{prefix}{c + 1:02d}"
            name = slot_names[idx] if (slot_names and idx < len(slot_names)) else default_name
            slots[name] = {"x": bx0, "y": by0, "w": max(4, bx1 - bx0), "h": max(4, by1 - by0)}
            idx += 1

    return {
        "camera_id": camera_id,
        "image_size": [w_img, h_img],
        "calibrated_at": datetime.now(timezone.utc).isoformat(),
        "method": f"grid_{rows}x{cols}",
        "slots": slots,
    }
