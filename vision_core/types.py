from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Detection:
    cx: float
    cy: float
    width: float
    height: float
    confidence: float
    class_id: int
    angle: float


@dataclass
class PairOverlap:
    first_index: int
    second_index: int
    overlap_px: float
    below_min: bool
    above_max: bool = False


@dataclass
class InspectionResult:
    expected_label: str
    passed: bool = True
    unexpected_indices: list[int] = field(default_factory=list)
    pair_overlaps: list[PairOverlap] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def add_reason(self, reason: str) -> None:
        self.passed = False
        self.reasons.append(reason)


@dataclass
class LineState:
    line_id: str
    passed: bool
    healthy: bool
    updated_at: float
    frame_id: int = 0
    detection_count: int = 0
    inference_ms: float = 0.0
    generation: int = 0
    updated_mono: float = 0.0
    reasons: list[str] = field(default_factory=list)
    waiting: bool = False
    recovering: bool = False  # 仅监督进程设置，恢复期间没有可用检测结果

    @property
    def ok(self) -> bool:
        return self.healthy and self.passed and not self.waiting
