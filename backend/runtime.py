"""检测进程的生命周期与运行数据汇总。

检测核心（vision_core.runner）作为子进程运行，与 Web 服务隔离：浏览器关闭、刷新不影响检测；
Web 服务退出时子进程的标准输入随之关闭，检测进程据此优雅停止，不会遗留占用相机的进程。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any

from .settings_store import DATA, ROOT, resolve_for_runtime, write_runtime_config

FEED = DATA / "runtime" / "feed"
SESSIONS = DATA / "logs" / "sessions"
STOP_TIMEOUT_S = 20.0
STATUS_STALE_S = 5.0
POLL_INTERVAL_S = 0.25


class Tail:
    """增量读取一个正在被其他进程追加的文本文件。"""

    def __init__(self, path: Path):
        self.path = path
        self.offset = 0
        self.partial = b""

    def read_lines(self, limit: int = 1 << 20) -> list[str]:
        try:
            size = self.path.stat().st_size
        except OSError:
            return []
        if size < self.offset:
            self.offset, self.partial = 0, b""
        if size == self.offset:
            return []
        with open(self.path, "rb") as handle:
            handle.seek(self.offset)
            chunk = handle.read(min(size - self.offset, limit))
        self.offset += len(chunk)
        parts = (self.partial + chunk).split(b"\n")
        self.partial = parts.pop()
        return [part.decode("utf-8", "replace").rstrip("\r") for part in parts]


class FrameCache:
    """每路每种画面保留最近几帧，保证前端按 stamp 取到与叠加数据一致的图。"""

    def __init__(self, keep: int = 3):
        self.keep = keep
        self.items: OrderedDict[float, tuple[dict, bytes]] = OrderedDict()
        self.mtime_ns = 0

    def put(self, meta: dict, jpeg: bytes) -> None:
        self.items[meta["stamp"]] = (meta, jpeg)
        while len(self.items) > self.keep:
            self.items.popitem(last=False)

    def latest(self) -> dict | None:
        return next(reversed(self.items.values()))[0] if self.items else None

    def get(self, stamp: float | None) -> bytes | None:
        if stamp is None:
            return next(reversed(self.items.values()))[1] if self.items else None
        item = self.items.get(stamp)
        return item[1] if item else None


def _new_stats() -> dict[str, Any]:
    return dict(total=0, ok=0, ng=0, idle=0, last_ng=None, inference_ms=None)


class RuntimeController:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.state = "stopped"          # stopped / starting / running / stopping / failed
        self.message = ""
        self.proc: subprocess.Popen | None = None
        self.started_at: float | None = None
        self.stopped_at: float | None = None
        self.exit_code: int | None = None
        self.session_dir: Path | None = None
        self.line_ids: list[str] = []
        self.ng_dirs: list[Path] = []
        self.plc_enabled = False
        self._log_file = None
        self._tails: dict[Path, Tail] = {}
        self.logs: deque[dict] = deque(maxlen=3000)
        self.log_seq = 0
        self.status: dict | None = None
        self._status_mtime = 0
        self.frames: dict[tuple[str, str], FrameCache] = {}
        self.stats: dict[str, dict] = {}
        self.ng_records: deque[dict] = deque(maxlen=200)
        self.events: deque[dict] = deque(maxlen=200)
        self._last_result: str | None = None
        self.version = 0
        self._closing = False
        self._poller = threading.Thread(target=self._poll_loop, name="runtime-poll", daemon=True)
        self._poller.start()

    # ------------------------------------------------------------------ control
    @property
    def active(self) -> bool:
        return self.state in ("starting", "running", "stopping")

    def start(self, settings: dict[str, Any]) -> None:
        with self._lock:
            if self.active:
                raise RuntimeError("检测已在运行。")
            config_path = write_runtime_config(settings)
            resolved = resolve_for_runtime(settings)
            enabled = [line for line in resolved["lines"] if line.get("enabled", True)]
            self.line_ids = [line["line_id"] for line in enabled]
            self.ng_dirs = [Path(line["runtime"]["ng_output_dir"]) for line in enabled]
            self.plc_enabled = bool(resolved["supervisor"].get("enable_plc"))

            FEED.mkdir(parents=True, exist_ok=True)
            for stale in FEED.iterdir():
                stale.unlink(missing_ok=True)
            session = SESSIONS / time.strftime("%Y%m%d_%H%M%S")
            session.mkdir(parents=True, exist_ok=True)
            (session / "config.json").write_text(json.dumps(resolved, ensure_ascii=False, indent=2), encoding="utf-8")

            self.session_dir = session
            self._tails = {}
            self.logs.clear()
            self.status = None
            self._status_mtime = 0
            self.frames = {(line_id, kind): FrameCache() for line_id in self.line_ids for kind in ("result", "live")}
            self.stats = {line_id: _new_stats() for line_id in self.line_ids}
            self.ng_records.clear()
            self.events.clear()
            self._last_result = None
            self.exit_code = None

            env = os.environ.copy()
            env.update(VISION_FEED=str(FEED), VISION_LOG_DIR=str(session),
                       PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
            python = os.environ.get("VISION_PYTHON") or sys.executable
            command = [python, "-X", "faulthandler", "-u", "-m", "vision_core.runner", "--config", str(config_path)]
            kwargs: dict[str, Any] = {}
            if os.name == "nt":
                # 独立的隐藏控制台：spawn 出的各路 worker 共用它，不会弹出窗口，也不接收本控制台的 Ctrl+C。
                info = subprocess.STARTUPINFO()
                info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                info.wShowWindow = 0
                kwargs.update(startupinfo=info, creationflags=subprocess.CREATE_NEW_CONSOLE | subprocess.CREATE_NEW_PROCESS_GROUP)
            self._log_file = open(session / "runner.log", "ab")
            try:
                self.proc = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                                             stdout=self._log_file, stderr=subprocess.STDOUT, **kwargs)
            except OSError:
                self._log_file.close()
                self._log_file = None
                raise
            self.state = "starting"
            self.message = "正在加载模型并连接相机…"
            self.started_at = time.time()
            self.stopped_at = None
            self._add_event("system", f"启动检测（{', '.join(self.line_ids)}，PLC {'联动' if self.plc_enabled else '关闭'}）")
            self.version += 1

    def _send(self, command: str) -> bool:
        proc = self.proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            return False
        try:
            proc.stdin.write((command + "\n").encode())
            proc.stdin.flush()
            return True
        except OSError:
            return False

    def stop(self) -> None:
        with self._lock:
            if self.proc is None or self.state == "stopping":
                return
            self.state = "stopping"
            self.message = "正在停止：写入安全结果并释放相机…"
            self._send("stop")
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            proc = self.proc
            self.version += 1
        threading.Thread(target=self._ensure_exit, args=(proc,), daemon=True).start()

    def _ensure_exit(self, proc: subprocess.Popen) -> None:
        try:
            proc.wait(STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self._add_log("console", f"检测进程 {STOP_TIMEOUT_S:.0f}s 内未退出，强制结束进程树")
            self._kill_tree(proc)

    @staticmethod
    def _kill_tree(proc: subprocess.Popen) -> None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            proc.kill()

    def reset_ng(self) -> None:
        with self._lock:
            if self.state != "running":
                raise RuntimeError("检测未运行。")
            if not self._send("reset"):
                raise RuntimeError("无法向检测进程发送复位命令。")
            self._add_event("system", "操作员手动复位 NG 锁存")

    def shutdown(self) -> None:
        self._closing = True
        proc = self.proc
        if proc is None:
            return
        self.stop()
        try:
            proc.wait(STOP_TIMEOUT_S + 2)
        except subprocess.TimeoutExpired:
            self._kill_tree(proc)

    # ------------------------------------------------------------------ polling
    def _poll_loop(self) -> None:
        while not self._closing:
            try:
                self._poll()
            except Exception as exc:  # 轮询线程不能因单次读文件失败退出
                self._add_log("console", f"状态轮询异常：{type(exc).__name__}: {exc}")
            time.sleep(POLL_INTERVAL_S)

    def _poll(self) -> None:
        with self._lock:
            proc = self.proc
            if proc is None:
                return
            changed = self._read_status()
            changed |= self._read_frames()
            changed |= self._read_logs()
            code = proc.poll()
            if code is not None:
                self._read_logs()
                self.exit_code = code
                self.stopped_at = time.time()
                if self.state == "stopping":
                    self.state, self.message = "stopped", "检测已停止。"
                    self._add_event("system", "检测已停止")
                else:
                    self.state = "failed"
                    self.message = f"检测进程意外退出（退出码 {code}），请查看运行日志。"
                    self._add_event("system", self.message)
                self.proc = None
                if self._log_file is not None:
                    self._log_file.close()
                    self._log_file = None
                changed = True
            elif self.state == "starting" and self.status_fresh():
                self.state, self.message = "running", ""
                changed = True
            if changed:
                self.version += 1

    def status_fresh(self) -> bool:
        return bool(self.status) and time.time() - self.status.get("time", 0) <= STATUS_STALE_S

    def _read_status(self) -> bool:
        path = FEED / "status.json"
        try:
            mtime = path.stat().st_mtime_ns
            if mtime == self._status_mtime:
                return False
            status = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return False
        self._status_mtime = mtime
        self.status = status
        result = status.get("result")
        if result != self._last_result:
            if self._last_result is not None or result == "NG":
                detail = " / ".join(f"{line['id']}: {line.get('reason', '')}" for line in status.get("lines", []))
                self._add_event(result, detail)
            self._last_result = result
        return True

    def _read_frames(self) -> bool:
        from vision_core.preview import decode

        changed = False
        for (line_id, kind), cache in self.frames.items():
            path = FEED / f"{line_id}.{kind}"
            try:
                mtime = path.stat().st_mtime_ns
                if mtime == cache.mtime_ns:
                    continue
                meta, jpeg = decode(path.read_bytes())
            except (OSError, ValueError):
                continue
            cache.mtime_ns = mtime
            cache.put(meta, jpeg)
            changed = True
        return changed

    def _read_logs(self) -> bool:
        if self.session_dir is None:
            return False
        changed = False
        for path in list(self.session_dir.glob("*.log")) + list(self.session_dir.glob("*.results.jsonl")):
            tail = self._tails.get(path)
            if tail is None:
                tail = self._tails[path] = Tail(path)
            lines = tail.read_lines()
            if not lines:
                continue
            changed = True
            if path.name.endswith(".results.jsonl"):
                for text in lines:
                    try:
                        self._add_record(json.loads(text))
                    except ValueError:
                        pass
            else:
                for text in lines:
                    if text.strip():
                        self._add_log(path.stem, text)
        return changed

    def _add_record(self, record: dict) -> None:
        stats = self.stats.setdefault(record.get("line", "?"), _new_stats())
        verdict = record.get("verdict")
        stats["total"] += 1
        if verdict in ("ok", "ng", "idle"):
            stats[verdict] += 1
        stats["inference_ms"] = record.get("inference_ms")
        if verdict == "ng":
            stats["last_ng"] = record.get("time")
            self.ng_records.append(record)

    def _add_log(self, source: str, text: str) -> None:
        with self._lock:
            self.log_seq += 1
            self.logs.append(dict(seq=self.log_seq, time=time.time(), source=source, text=text))

    def _add_event(self, kind: str, detail: str) -> None:
        self.events.append(dict(time=time.time(), kind=kind, detail=detail))

    # ------------------------------------------------------------------ views
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            frames: dict[str, dict] = {}
            for (line_id, kind), cache in self.frames.items():
                frames.setdefault(line_id, {})[kind] = cache.latest()
            return dict(
                server_time=time.time(),
                runtime=dict(
                    state=self.state, message=self.message, pid=self.proc.pid if self.proc else None,
                    started_at=self.started_at, stopped_at=self.stopped_at, exit_code=self.exit_code,
                    session=self.session_dir.name if self.session_dir else None,
                    lines=self.line_ids, plc_enabled=self.plc_enabled,
                ),
                status=self.status,
                status_fresh=self.status_fresh(),
                frames=frames,
                stats=self.stats,
                ng_records=list(self.ng_records)[-60:],
                events=list(self.events)[-60:],
                log_seq=self.log_seq,
            )

    def logs_after(self, seq: int, limit: int = 300) -> list[dict]:
        with self._lock:
            items = [item for item in self.logs if item["seq"] > seq]
        return items[-limit:]

    def frame(self, line_id: str, kind: str, stamp: float | None) -> bytes | None:
        with self._lock:
            cache = self.frames.get((line_id, kind))
            return cache.get(stamp) if cache else None

    def allowed_image(self, path: Path) -> bool:
        resolved = path.resolve()
        roots = [DATA.resolve(), *(directory.resolve() for directory in self.ng_dirs)]
        return resolved.suffix.lower() in (".jpg", ".jpeg", ".png") and any(
            resolved.is_relative_to(root) for root in roots
        )
