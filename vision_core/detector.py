from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from ultralytics import YOLO

from .config import ModelConfig
from .types import Detection


class YoloObbDetector:
    def __init__(self, cfg: ModelConfig, base_dir: Path):
        model_path = Path(cfg.path)
        if not model_path.is_absolute():
            model_path = base_dir / model_path
        if not model_path.is_file():
            raise FileNotFoundError(f"找不到模型：{model_path}")
        self.cfg = cfg
        self.model = YOLO(str(model_path), task="obb")

    def detect(self, frame) -> tuple[Any, list[Detection]]:
        predictions = self.model.predict(
            source=frame,
            imgsz=self.cfg.imgsz,
            conf=self.cfg.confidence,
            device=self.cfg.device,
            verbose=False,
        )
        if len(predictions) != 1:
            raise RuntimeError(f"单帧推理应返回 1 个结果，实际为 {len(predictions)}。")

        prediction = predictions[0]
        detections: list[Detection] = []
        obb = prediction.obb
        if obb is None:
            raise RuntimeError("模型未返回 OBB 结果，请检查该产线配置的模型。")
        if len(obb) == 0:
            return prediction, detections

        xywhr = obb.xywhr.detach().cpu().numpy()
        confidences = obb.conf.detach().cpu().numpy()
        class_ids = obb.cls.detach().cpu().numpy()

        for values, confidence, class_id in zip(xywhr, confidences, class_ids):
            cx, cy, width, height, angle = (float(value) for value in values)
            confidence = float(confidence)
            class_id = int(round(float(class_id)))
            if not all(math.isfinite(v) for v in (cx, cy, width, height, angle, confidence)):
                continue
            if confidence < self.cfg.confidence or width <= 0.0 or height <= 0.0:
                continue
            detections.append(
                Detection(
                    cx=cx,
                    cy=cy,
                    width=width,
                    height=height,
                    confidence=confidence,
                    class_id=class_id,
                    angle=angle,
                )
            )
        return prediction, detections
