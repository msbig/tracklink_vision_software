from __future__ import annotations

import json
import math
from dataclasses import dataclass
from ipaddress import IPv4Address
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class InspectionConfig:
    expected_label: str | int
    minimum_overlap_px: float
    overlap_axis: str = "x"
    maximum_overlap_px: float | None = None


@dataclass(frozen=True)
class ModelConfig:
    path: str
    imgsz: int = 1280
    confidence: float = 0.25
    device: str | int = "cpu"


@dataclass(frozen=True)
class CameraConfig:
    backend: str = "opencv"
    source: int | str = 0
    api: str = "any"
    width: int = 0
    height: int = 0
    fps: float = 0.0
    reconnect_seconds: float = 1.0
    ip: str = ""
    user_set: str | None = None
    sdk_python_path: str | None = None
    grab_timeout_ms: int = 1000
    grab_api: str = "caller_buffer"


@dataclass(frozen=True)
class RuntimeConfig:
    max_inference_fps: float = 0.0
    show_window: bool = False
    save_ng_images: bool = False
    ng_output_dir: str = "output/ng"
    empty_frame_policy: str = "ok"  # ok / idle / ng; existing semantics by default


@dataclass(frozen=True)
class LineConfig:
    line_id: str
    camera: CameraConfig
    model: ModelConfig
    inspection: InspectionConfig
    runtime: RuntimeConfig
    enabled: bool = True


@dataclass(frozen=True)
class PLCConfig:
    ip: str
    rack: int = 0
    slot: int = 1
    connection_type: int = 3
    db_number: int = 1
    result_byte_offset: int = 1
    heartbeat_byte_offset: int = 2
    permit_byte_offset: int = 3
    poll_seconds: float = 2.0
    permit_poll_seconds: float = 0.1
    heartbeat_interval_seconds: float = 0.2


@dataclass(frozen=True)
class SupervisorConfig:
    state_timeout_seconds: float = 2.0
    first_result_timeout_seconds: float = 30.0
    loop_interval_seconds: float = 0.02
    write_keepalive_seconds: float = 1.0
    startup_stop: bool = True
    enable_plc: bool = False
    permit_stale_seconds: float = 3.5
    plc_reconnect_seconds: float = 1.0
    slow_plc_operation_ms: float = 500.0
    heartbeat_log_every: int = 1
    command_stale_seconds: float = 2.5
    worker_restart_enabled: bool = True
    worker_restart_delay_seconds: float = 3.0
    worker_restart_max: int = 3
    worker_restart_window_seconds: float = 300.0
    serialize_mvs: bool = True
    mvs_call_watchdog_seconds: float = 20.0
    worker_recovery_seconds: float = 12.0  # 0 表示子进程异常立即锁存 NG


@dataclass(frozen=True)
class AppConfig:
    base_dir: Path
    supervisor: SupervisorConfig
    plc: PLCConfig
    lines: tuple[LineConfig, ...]

    @property
    def active_lines(self) -> tuple[LineConfig, ...]:
        return tuple(line for line in self.lines if line.enabled)


def _inspection(data: dict[str, Any]) -> InspectionConfig:
    if "expected_label" in data:
        label = data["expected_label"]
        if not isinstance(label, str) or not label.strip():
            raise ValueError("inspection.expected_label 必须是模型中的标签名称。")
        label = label.strip()
        if "expected_class_id" in data:
            raise ValueError("inspection.expected_label 与 expected_class_id 只能填写一项。")
    else:
        label = data.get("expected_class_id")
        if type(label) is not int or label < 0:
            raise ValueError("请填写 inspection.expected_label 或非负整数 expected_class_id。")

    threshold = data.get("minimum_overlap_px")
    if type(threshold) not in (int, float) or not math.isfinite(threshold):
        raise ValueError("inspection.minimum_overlap_px 必须是有限的像素值，负值表示允许的分离量。")
    maximum = data.get("maximum_overlap_px")
    if maximum is not None:
        if type(maximum) not in (int, float) or not math.isfinite(maximum) or maximum < 0:
            raise ValueError("inspection.maximum_overlap_px 必须是不小于 0 的有限像素值，或填写 null。")
        if maximum < threshold:
            raise ValueError("inspection.maximum_overlap_px 必须大于或等于 minimum_overlap_px。")
        maximum = float(maximum)
    # 现场图像为横向链轨节，重叠只沿图像水平方向（x）计算。
    return InspectionConfig(label, float(threshold), "x", maximum)


def validate_live_cameras(lines: tuple[LineConfig, ...]) -> None:
    if not lines:
        raise ValueError("请在 config.json 中启用至少一条产线。")

    bound_ips: dict[IPv4Address, str] = {}
    for line in lines:
        camera = line.camera
        if not isinstance(camera.backend, str) or camera.backend.lower() not in ("opencv", "mvs", "images"):
            raise ValueError(f"{line.line_id}: camera.backend 只能是 mvs、opencv 或 images。")
        if camera.backend.lower() == "images" and not Path(str(camera.source)).is_dir():
            raise ValueError(f"{line.line_id}: 回放图片文件夹不存在 — {camera.source}")
        if camera.backend.lower() != "mvs":
            continue
        if not isinstance(camera.ip, str) or not camera.ip:
            raise ValueError(f"{line.line_id}: 请填写实际的 camera.ip。")
        try:
            ip = IPv4Address(camera.ip)
        except ValueError as exc:
            raise ValueError(f"{line.line_id}: camera.ip 必须是相机的 IPv4 地址。") from exc
        if ip in bound_ips:
            raise ValueError(f"{line.line_id} 与 {bound_ips[ip]} 绑定了同一台相机 {ip}。")
        bound_ips[ip] = line.line_id
        if type(camera.grab_timeout_ms) is not int or camera.grab_timeout_ms <= 0:
            raise ValueError(f"{line.line_id}: camera.grab_timeout_ms 必须是正整数。")
        if camera.grab_api not in ("caller_buffer", "sdk_buffer"):
            raise ValueError(f"{line.line_id}: camera.grab_api 必须为 caller_buffer 或 sdk_buffer。")
        if camera.user_set is not None and not isinstance(camera.user_set, str):
            raise ValueError(f"{line.line_id}: camera.user_set 必须是用户集名称或 null。")


def _positive_number(name: str, value: object) -> None:
    if type(value) not in (int, float) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} 必须是大于 0 的有限数值。")


def _plc(data: dict[str, Any]) -> PLCConfig:
    raw = dict(data)
    if "result_byte_offset" not in raw and "write_byte_offset" in raw:
        raw["result_byte_offset"] = raw["write_byte_offset"]
    raw.pop("write_byte_offset", None)
    cfg = PLCConfig(**raw)

    offsets = {
        "result_byte_offset": cfg.result_byte_offset,
        "heartbeat_byte_offset": cfg.heartbeat_byte_offset,
        "permit_byte_offset": cfg.permit_byte_offset,
    }
    for name, value in offsets.items():
        if type(value) is not int or isinstance(value, bool) or value < 0:
            raise ValueError(f"plc.{name} 必须是非负整数。")
    if cfg.result_byte_offset == 0 or cfg.heartbeat_byte_offset == 0:
        raise ValueError("plc 的结果字节和心跳字节不能是 DBB0。")
    if len(set(offsets.values())) != 3:
        raise ValueError("plc 的结果、心跳、允许位必须使用三个不同的字节偏移。")
    _positive_number("plc.poll_seconds", cfg.poll_seconds)
    _positive_number("plc.permit_poll_seconds", cfg.permit_poll_seconds)
    _positive_number("plc.heartbeat_interval_seconds", cfg.heartbeat_interval_seconds)
    return cfg


def _supervisor(data: dict[str, Any]) -> SupervisorConfig:
    cfg = SupervisorConfig(**data)
    _positive_number("supervisor.state_timeout_seconds", cfg.state_timeout_seconds)
    _positive_number("supervisor.first_result_timeout_seconds", cfg.first_result_timeout_seconds)
    _positive_number("supervisor.loop_interval_seconds", cfg.loop_interval_seconds)
    _positive_number("supervisor.write_keepalive_seconds", cfg.write_keepalive_seconds)
    _positive_number("supervisor.permit_stale_seconds", cfg.permit_stale_seconds)
    _positive_number("supervisor.plc_reconnect_seconds", cfg.plc_reconnect_seconds)
    _positive_number("supervisor.slow_plc_operation_ms", cfg.slow_plc_operation_ms)
    _positive_number("supervisor.command_stale_seconds", cfg.command_stale_seconds)
    _positive_number("supervisor.worker_restart_delay_seconds", cfg.worker_restart_delay_seconds)
    _positive_number("supervisor.worker_restart_window_seconds", cfg.worker_restart_window_seconds)
    recovery = cfg.worker_recovery_seconds
    if type(recovery) not in (int, float) or not math.isfinite(recovery) or recovery < 0:
        raise ValueError("supervisor.worker_recovery_seconds 必须为非负有限数值。")
    _positive_number("supervisor.mvs_call_watchdog_seconds", cfg.mvs_call_watchdog_seconds)
    if type(cfg.serialize_mvs) is not bool:
        raise ValueError("supervisor.serialize_mvs 必须为布尔值")
    if type(cfg.worker_restart_enabled) is not bool or type(cfg.worker_restart_max) is not int or cfg.worker_restart_max < 0:
        raise ValueError("worker_restart_enabled 必须为布尔值，worker_restart_max 为非负整数")
    if cfg.command_stale_seconds <= cfg.loop_interval_seconds:
        raise ValueError("supervisor.command_stale_seconds 必须大于 loop_interval_seconds")
    if type(cfg.heartbeat_log_every) is not int or cfg.heartbeat_log_every <= 0:
        raise ValueError("supervisor.heartbeat_log_every 必须是正整数")
    if type(cfg.startup_stop) is not bool or type(cfg.enable_plc) is not bool:
        raise ValueError("supervisor.startup_stop 和 enable_plc 必须是 true 或 false。")
    return cfg


def load_config(path: str | Path, *, live: bool = True) -> AppConfig:
    path = Path(path).resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    base_dir = path.parent

    lines: list[LineConfig] = []
    for item in data["lines"]:
        line_id = str(item["line_id"])
        try:
            enabled = item.get("enabled", True)
            if type(enabled) is not bool:
                raise ValueError("enabled 必须是 true 或 false。")
            camera = dict(item["camera"])
            camera.pop("rotate", None)
            if camera.get("sdk_python_path"):
                camera["sdk_python_path"] = str(base_dir / camera["sdk_python_path"])
            lines.append(
                LineConfig(
                    line_id=line_id,
                    camera=CameraConfig(**camera),
                    model=ModelConfig(**item["model"]),
                    inspection=_inspection(item["inspection"]),
                    runtime=RuntimeConfig(**item.get("runtime", {})),
                    enabled=enabled,
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"{line_id}: {exc}") from exc

    for line in lines:
        if line.runtime.empty_frame_policy not in ("ok", "idle", "ng"):
            raise ValueError(f"{line.line_id}: empty_frame_policy 必须为 ok/idle/ng")
    if not lines:
        raise ValueError("config.json 中 lines 至少需要配置一条产线。")
    if len({line.line_id for line in lines}) != len(lines):
        raise ValueError("line_id 不能重复。")

    cfg = AppConfig(
        base_dir=base_dir,
        supervisor=_supervisor(data["supervisor"]),
        plc=_plc(data["plc"]),
        lines=tuple(lines),
    )
    if cfg.supervisor.permit_stale_seconds <= cfg.plc.permit_poll_seconds:
        raise ValueError("supervisor.permit_stale_seconds 必须大于 plc.permit_poll_seconds。")
    if live:
        validate_live_cameras(cfg.active_lines)
    return cfg
