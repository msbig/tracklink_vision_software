from __future__ import annotations

from pathlib import Path

import cv2

from .config import InspectionConfig
from .types import Detection, InspectionResult


def draw_inspection_result(image, detections: list[Detection], inspection: InspectionResult, cfg: InspectionConfig):
    output = image.copy()

    for index in inspection.unexpected_indices:
        center = (round(detections[index].cx), round(detections[index].cy))
        cv2.circle(output, center, 18, (0, 0, 255), 4, cv2.LINE_AA)

    for pair in inspection.pair_overlaps:
        first = detections[pair.first_index]
        second = detections[pair.second_index]
        p1 = (round(first.cx), round(first.cy))
        p2 = (round(second.cx), round(second.cy))
        color = (0, 0, 255) if pair.below_min or pair.above_max else (0, 200, 0)
        cv2.line(output, p1, p2, color, 2, cv2.LINE_AA)
        midpoint = ((p1[0] + p2[0]) // 2, (p1[1] + p2[1]) // 2)
        label = (
            f"gap {-pair.overlap_px:.2f} px"
            if pair.overlap_px < 0
            else f"{pair.overlap_px:.2f} px"
        )
        cv2.putText(output, label, (midpoint[0] + 12, midpoint[1] - 8),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2, cv2.LINE_AA)

    status_color = (0, 180, 0) if inspection.passed else (0, 0, 255)
    cv2.rectangle(output, (10, 10), (min(output.shape[1] - 10, 1000), 102), (20, 20, 20), -1)
    status = "INSPECTION: OK" if inspection.passed else "INSPECTION: NG / STOP"
    cv2.putText(output, status, (28, 48), cv2.FONT_HERSHEY_SIMPLEX, 1.0, status_color, 3, cv2.LINE_AA)
    if cfg.maximum_overlap_px is None:
        overlap_limit = f"Min {cfg.overlap_axis.upper()} overlap: {cfg.minimum_overlap_px:g} px"
    else:
        overlap_limit = (
            f"{cfg.overlap_axis.upper()} overlap range: "
            f"{cfg.minimum_overlap_px:g}-{cfg.maximum_overlap_px:g} px"
        )
    detail = (f"Expected: {inspection.expected_label} | "
              f"{overlap_limit} | "
              f"Pairs: {len(inspection.pair_overlaps)}")
    cv2.putText(output, detail, (28, 82), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (230, 230, 230), 2, cv2.LINE_AA)
    return output


def save_image(path: Path, image) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    success, encoded = cv2.imencode(path.suffix or ".jpg", image)
    if not success:
        raise OSError(f"无法编码输出图像 — {path}")
    encoded.tofile(str(path))
