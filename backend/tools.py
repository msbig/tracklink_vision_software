"""配置页的现场调试工具：相机抓拍/试检测、PLC 只读连通测试。"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
import threading
import time
from typing import Any

from .settings_store import DATA, ROOT, write_runtime_config

TOOLS_DIR = DATA / "tools"
_camera_lock = threading.Lock()


def camera_busy() -> bool:
    return _camera_lock.locked()


def snapshot(settings: dict[str, Any], line_id: str, detect: bool) -> dict[str, Any]:
    from vision_core.preview import decode

    if not _camera_lock.acquire(blocking=False):
        raise RuntimeError("另一个抓拍任务正在进行，请稍候。")
    try:
        TOOLS_DIR.mkdir(parents=True, exist_ok=True)
        config = write_runtime_config(settings, TOOLS_DIR / "snapshot_config.json")
        out = TOOLS_DIR / f"snapshot_{line_id}.bin"
        out.unlink(missing_ok=True)
        save_dir = DATA / "snapshots" / line_id
        command = [os.environ.get("VISION_PYTHON") or sys.executable, "-X", "faulthandler", "-m",
                   "vision_core.snapshot", "--config", str(config), "--line", line_id, "--out", str(out),
                   "--save-dir", str(save_dir)]
        if detect:
            command.append("--detect")
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        started = time.perf_counter()
        try:
            proc = subprocess.run(command, cwd=ROOT, env=env, capture_output=True,
                                  timeout=90 if detect else 40, creationflags=flags)
        except subprocess.TimeoutExpired:
            raise RuntimeError("抓拍超时：相机无响应或被其他程序（如 MVS 客户端）占用。") from None
        if proc.returncode != 0 or not out.is_file():
            stderr = proc.stderr.decode("utf-8", "replace").strip().splitlines()
            message = next((line for line in reversed(stderr) if " — " in line), None)
            raise RuntimeError(message or (stderr[-1] if stderr else f"抓拍失败（退出码 {proc.returncode}）"))
        meta, jpeg = decode(out.read_bytes())
        meta["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
        return dict(meta=meta, image="data:image/jpeg;base64," + base64.b64encode(jpeg).decode())
    finally:
        _camera_lock.release()


def plc_test(plc: dict[str, Any]) -> dict[str, Any]:
    """只读：连接后读取结果/心跳/许可三个字节，不做任何写入。"""
    try:
        import snap7
    except ImportError:
        raise RuntimeError("未安装 python-snap7，无法测试 PLC。") from None
    client_class = snap7.Client if hasattr(snap7, "Client") else snap7.client.Client
    client = client_class()
    offsets = {name: int(plc[f"{name}_byte_offset"]) for name in ("result", "heartbeat", "permit")}
    started = time.perf_counter()
    try:
        client.set_connection_type(int(plc.get("connection_type", 3)))
        client.connect(str(plc["ip"]), int(plc.get("rack", 0)), int(plc.get("slot", 1)))
        if not client.get_connected():
            raise RuntimeError("connect() 后仍未连接")
        connect_ms = (time.perf_counter() - started) * 1000
        data = client.db_read(int(plc["db_number"]), 0, max(offsets.values()) + 1)
        values = {name: int(data[offset]) for name, offset in offsets.items()}
    except Exception as exc:
        raise RuntimeError(f"PLC 测试失败：{type(exc).__name__}: {exc}") from None
    finally:
        try:
            client.disconnect()
        except Exception:
            pass
    return dict(connect_ms=round(connect_ms, 1), values=values,
                total_ms=round((time.perf_counter() - started) * 1000, 1))


def open_folder(path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        os.startfile(str(path))
    else:
        subprocess.Popen(["xdg-open", str(path)])
