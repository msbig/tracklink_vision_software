from __future__ import annotations

import math

import cv2

from .config import InspectionConfig
from .types import Detection, InspectionResult, PairOverlap


def _expected_class_id(label: str | int, names: dict[int, str]) -> int:
    if isinstance(label, int) and label in names:
        return label
    matching = [class_id for class_id, name in names.items() if name == label]
    if len(matching) == 1:
        return matching[0]
    raise ValueError(f"模型中找不到唯一的预期标签 {label!r}。可用类别为 {names}。")


def _box_points(detection: Detection):
    center = (detection.cx, detection.cy)
    size = (detection.width, detection.height)
    return cv2.boxPoints((center, size, math.degrees(detection.angle)))


def _polygon_gap(first, second) -> float:
    """两个互不相交的凸多边形之间的最小距离。"""
    gap = math.inf
    for polygon, other in ((first, second), (second, first)):
        contour = other.reshape(-1, 1, 2)
        for point in polygon:
            distance = cv2.pointPolygonTest(contour, (float(point[0]), float(point[1])), True)
            gap = min(gap, abs(distance))
    return 0.0 if math.isinf(gap) else float(gap)


def inspect_track_links(
    detections: list[Detection], cfg: InspectionConfig, names: dict[int, str]
) -> InspectionResult:
    expected_class_id = _expected_class_id(cfg.expected_label, names)
    result = InspectionResult(expected_label=names[expected_class_id])
    expected_indices = []
    for index, detection in enumerate(detections):
        if detection.class_id == expected_class_id:
            expected_indices.append(index)
        else:
            result.unexpected_indices.append(index)

    if result.unexpected_indices:
        actual = sorted({detections[index].class_id for index in result.unexpected_indices})
        actual_labels = ", ".join(names.get(class_id, str(class_id)) for class_id in actual)
        result.add_reason(f"Unexpected label: expected={result.expected_label}, detected={actual_labels}")

    if len(expected_indices) < 2:
        return result

    axis = 0 if cfg.overlap_axis == "x" else 1
    center_coordinate = "cx" if axis == 0 else "cy"
    expected_indices.sort(key=lambda index: getattr(detections[index], center_coordinate))
    boxes = {index: _box_points(detections[index]) for index in expected_indices}

    for number, (first, second) in enumerate(zip(expected_indices, expected_indices[1:]), start=1):
        area, intersection = cv2.intersectConvexConvex(boxes[first], boxes[second])
        if area > 0 and intersection is not None:
            coordinates = intersection.reshape(-1, 2)[:, axis]
            overlap_px = float(coordinates.max() - coordinates.min())
        else:
            # 无交集时输出负值：0 表示相贴，负值大小表示两框间的最小分离距离。
            overlap_px = -_polygon_gap(boxes[first], boxes[second])

        below_min = overlap_px < cfg.minimum_overlap_px
        above_max = cfg.maximum_overlap_px is not None and overlap_px > cfg.maximum_overlap_px
        result.pair_overlaps.append(PairOverlap(first, second, overlap_px, below_min, above_max))
        if below_min:
            if overlap_px < 0:
                limit = (
                    f" > {-cfg.minimum_overlap_px:.2f} px"
                    if cfg.minimum_overlap_px < 0
                    else ""
                )
                result.add_reason(
                    f"Pair {number} {cfg.overlap_axis.upper()} separation too large: "
                    f"gap {-overlap_px:.2f} px{limit}"
                )
            else:
                result.add_reason(
                    f"Pair {number} {cfg.overlap_axis.upper()} overlap too small: "
                    f"{overlap_px:.2f} px < {cfg.minimum_overlap_px:.2f} px"
                )
        if above_max:
            result.add_reason(
                f"Pair {number} {cfg.overlap_axis.upper()} overlap too large: "
                f"{overlap_px:.2f} px > {cfg.maximum_overlap_px:.2f} px"
            )

    return result
