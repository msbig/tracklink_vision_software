"""现场配置的读写与校验。

settings.json 与检测核心的 config.json 同构（另含 station 与各工位 display_name），
其中的相对路径以工程根目录为基准；启动检测时转换为绝对路径写入 active_config.json。
"""
from __future__ import annotations

import ast
import copy
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
SETTINGS_FILE = DATA / "settings.json"
ACTIVE_CONFIG = DATA / "active_config.json"
MODELS_DIR = ROOT / "models"
DEFAULT_FILE = Path(__file__).with_name("default_settings.json")
MODEL_SUFFIXES = (".onnx", ".pt", ".engine", ".openvino")

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision_core.config import SupervisorConfig, load_config  # noqa: E402

_lock = threading.Lock()
_class_cache: dict[str, tuple[float, list[str] | None]] = {}


def project_path(value: str | None) -> Path | None:
    if not value:
        return None
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


def default_settings() -> dict[str, Any]:
    return json.loads(DEFAULT_FILE.read_text(encoding="utf-8"))


def load_settings() -> dict[str, Any]:
    with _lock:
        if SETTINGS_FILE.is_file():
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return default_settings()


def save_settings(settings: dict[str, Any]) -> None:
    with _lock:
        _atomic_write(SETTINGS_FILE, settings)


def _atomic_write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def resolve_for_runtime(settings: dict[str, Any]) -> dict[str, Any]:
    """检测核心按配置文件所在目录解析相对路径，这里统一换成绝对路径。"""
    resolved = copy.deepcopy(settings)
    if isinstance(resolved.get("supervisor"), dict):
        resolved["supervisor"].setdefault("worker_recovery_seconds", SupervisorConfig.worker_recovery_seconds)
    for line in resolved.get("lines", []):
        model = line.get("model", {})
        if model.get("path"):
            model["path"] = str(project_path(model["path"]))
        runtime = line.setdefault("runtime", {})
        runtime["ng_output_dir"] = str(project_path(runtime.get("ng_output_dir") or f"data/ng/{line.get('line_id')}"))
        camera = line.get("camera", {})
        if camera.get("sdk_python_path"):
            camera["sdk_python_path"] = str(project_path(camera["sdk_python_path"]))
        if str(camera.get("backend", "")).lower() == "images" and camera.get("source"):
            camera["source"] = str(project_path(str(camera["source"])))
    return resolved


def write_runtime_config(settings: dict[str, Any], path: Path = ACTIVE_CONFIG) -> Path:
    _atomic_write(path, resolve_for_runtime(settings))
    return path


def list_models() -> list[str]:
    if not MODELS_DIR.is_dir():
        return []
    return sorted(
        p.relative_to(ROOT).as_posix() for p in MODELS_DIR.iterdir()
        if p.suffix.lower() in MODEL_SUFFIXES
    )


def model_classes(model_path: str | None) -> list[str] | None:
    """读取 ultralytics 导出的 ONNX 元数据中的类别名；其他格式返回 None。"""
    path = project_path(model_path)
    if path is None or not path.is_file() or path.suffix.lower() != ".onnx":
        return None
    key = str(path)
    mtime = path.stat().st_mtime
    cached = _class_cache.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    names = None
    try:
        import onnx

        model = onnx.load(str(path), load_external_data=False)
        meta = {item.key: item.value for item in model.metadata_props}
        if "names" in meta:
            parsed = ast.literal_eval(meta["names"])
            names = [parsed[k] for k in sorted(parsed)] if isinstance(parsed, dict) else list(parsed)
    except Exception:
        names = None
    _class_cache[key] = (mtime, names)
    return names


def validate(settings: dict[str, Any]) -> tuple[list[str], list[str]]:
    """返回 (错误, 提示)。错误存在时不能保存为可启动配置。"""
    errors: list[str] = []
    warnings: list[str] = []
    lines = settings.get("lines")
    if not isinstance(lines, list) or not lines:
        return ["至少需要配置一个工位。"], warnings
    enabled = [line for line in lines if line.get("enabled", True)]
    if not enabled:
        errors.append("请至少启用一个工位。")

    probe = DATA / f".validate_{threading.get_ident()}.json"
    try:
        write_runtime_config(settings, probe)
        load_config(probe, live=True)
    except (ValueError, TypeError, KeyError) as exc:
        message = str(exc)
        if isinstance(exc, TypeError) and "unexpected keyword" in message:
            message = f"配置中存在无法识别的字段：{message}"
        errors.append(message)
    except OSError as exc:
        errors.append(f"无法写入校验文件：{exc}")
    finally:
        probe.unlink(missing_ok=True)

    for line in enabled:
        line_id = line.get("line_id", "?")
        name = line.get("display_name") or line_id
        model_path = line.get("model", {}).get("path")
        path = project_path(model_path)
        if path is None or not path.is_file():
            errors.append(f"{name}：模型文件不存在 — {model_path}")
            continue
        classes = model_classes(model_path)
        label = line.get("inspection", {}).get("expected_label")
        if classes is not None and label is not None and label not in classes:
            errors.append(f"{name}：目标标签 {label!r} 不在模型类别 {classes} 中。")
        runtime = line.get("runtime", {})
        if not runtime.get("max_inference_fps"):
            warnings.append(f"{name}：检测频率为 0（不限速），CPU 推理可能占满。")
        if not runtime.get("save_ng_images"):
            warnings.append(f"{name}：未开启 NG 图片保存，事后无法追溯 NG 画面。")
        if line.get("camera", {}).get("backend") in ("opencv", "images"):
            warnings.append(f"{name}：相机类型为 {line['camera']['backend']}（调试用），不是海康 MVS。")

    if not settings.get("supervisor", {}).get("enable_plc"):
        warnings.append("PLC 联动关闭：检测结果只在本软件显示，不写入 PLC；NG 锁存需在监控页手动复位。")
    return errors, warnings
