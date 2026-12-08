"""操作台用的缩小预览图与叠加几何。文件格式：一行 JSON 元数据 + JPEG 字节。"""
from __future__ import annotations

import json
import math

import cv2

from .types import Detection, InspectionResult

RESULT_MAX_SIDE = 1280
LIVE_MAX_SIDE = 960


def shrink(image, max_side: int):
    """返回 (独立的小图, 缩放比例)。结果不与原图共享内存，可交给其他线程编码。"""
    height, width = image.shape[:2]
    scale = min(1.0, max_side / max(height, width))
    if scale >= 1.0:
        return image.copy(), 1.0
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA), scale


def overlay(detections: list[Detection], inspection: InspectionResult,
            names: dict[int, str], scale: float) -> dict:
    flagged = set()
    for pair in inspection.pair_overlaps:
        if pair.below_min or pair.above_max:
            flagged.update((pair.first_index, pair.second_index))
    unexpected = set(inspection.unexpected_indices)

    def point(x, y):
        return [round(float(x) * scale, 1), round(float(y) * scale, 1)]

    boxes = []
    for index, d in enumerate(detections):
        corners = cv2.boxPoints(((d.cx, d.cy), (d.width, d.height), math.degrees(d.angle)))
        boxes.append(dict(
            points=[point(x, y) for x, y in corners],
            label=names.get(d.class_id, str(d.class_id)),
            conf=round(d.confidence, 3),
            unexpected=index in unexpected,
            flagged=index in flagged,
        ))
    pairs = []
    for pair in inspection.pair_overlaps:
        first, second = detections[pair.first_index], detections[pair.second_index]
        pairs.append(dict(
            a=point(first.cx, first.cy), b=point(second.cx, second.cy),
            px=round(pair.overlap_px, 2), bad=bool(pair.below_min or pair.above_max),
        ))
    return dict(boxes=boxes, pairs=pairs)


def encode(meta: dict, image) -> bytes:
    ok, jpg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise ValueError("JPEG encoding failed")
    height, width = image.shape[:2]
    header = dict(meta, width=width, height=height)
    return json.dumps(header, ensure_ascii=False).encode("utf-8") + b"\n" + jpg.tobytes()


def decode(blob: bytes) -> tuple[dict, bytes]:
    header, jpg = blob.split(b"\n", 1)
    return json.loads(header.decode("utf-8")), jpg
