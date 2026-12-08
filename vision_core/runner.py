"""操作台启动的检测进程入口：python -m vision_core.runner --config <file>

标准输入接收控制命令（每行一条）：
  stop   优雅停止：Supervisor 写安全结果、关闭 PLC 连接与相机
  reset  解除 NG 锁存并开始新一轮。PLC 联动时不改写许可位
标准输入关闭（操作台退出）等同 stop，避免留下占用相机的孤儿进程。
"""
from __future__ import annotations

import argparse
import multiprocessing as mp
import os
import signal
import sys
import threading
import time

from .config import load_config
from .supervisor import Supervisor
from .worker import camera_worker_main
from .worker_manager import WorkerManager
from .worker_progress import SharedFlag


def poll_commands(on_command) -> None:
    """逐行读取 stdin 命令，返回即表示管道已关闭。

    Windows 上不能让线程阻塞在 stdin 管道的同步 ReadFile 上：该期间 spawn 出的子进程会卡在
    解释器初始化阶段。因此用 PeekNamedPipe 轮询，只在确有数据时读取。
    """
    if sys.stdin is None:
        return
    fd = sys.stdin.fileno()
    if os.name != "nt":
        for raw in sys.stdin:
            on_command(raw.strip().lower())
        return

    import _winapi
    import msvcrt

    handle = msvcrt.get_osfhandle(fd)
    pending = b""
    while True:
        try:
            available = _winapi.PeekNamedPipe(handle, 0)[0]
        except OSError:
            return  # 写端关闭（操作台退出），或 stdin 不是管道
        if not available:
            time.sleep(0.2)
            continue
        pending += os.read(fd, available)
        *lines, pending = pending.split(b"\n")
        for raw in lines:
            on_command(raw.decode("utf-8", "replace").strip().lower())


def parse_args():
    parser = argparse.ArgumentParser(description="YOLO11-OBB 产线检测和 S7-1200 联动（操作台模式）")
    parser.add_argument("--config", required=True, help="配置文件路径")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        cfg = load_config(args.config)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"配置错误 — {exc}", file=sys.stderr, flush=True)
        return 2

    ctx = mp.get_context("spawn")
    stop_event = SharedFlag(ctx)
    permit_event = SharedFlag(ctx)
    inspect_generation = ctx.RawValue("i", 0)  # Supervisor is the only writer.
    manager = WorkerManager(ctx, cfg, stop_event, permit_event, inspect_generation, camera_worker_main)

    shutdown_requested = False

    def request_stop(*_):
        nonlocal shutdown_requested
        shutdown_requested = True

    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        try:
            signal.signal(getattr(signal, name), request_stop)
        except (AttributeError, ValueError, OSError):
            pass

    supervisor = Supervisor(
        cfg, None, stop_event, permit_event, inspect_generation,
        worker_manager=manager,
    )

    class StopListening(Exception):
        pass

    def on_command(command: str) -> None:
        if command == "stop":
            raise StopListening
        if command == "reset":
            supervisor.plc.request_local_reset()

    def listen():
        try:
            poll_commands(on_command)
        except (StopListening, OSError, ValueError):
            pass
        print("[runner] stop requested", flush=True)
        request_stop()

    if sys.stdin is not None and not sys.stdin.isatty():
        threading.Thread(target=listen, name="console-control", daemon=True).start()

    print(f"[runner] lines={','.join(line.line_id for line in cfg.active_lines)} "
          f"plc={'on' if cfg.supervisor.enable_plc else 'off'}", flush=True)
    try:
        manager.start()
        supervisor.run(stop_requested=lambda: shutdown_requested)
    except InterruptedError:
        if not shutdown_requested:
            raise
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        stop_event.set()
        manager.close()
        print("[runner] stopped", flush=True)

    return 0


if __name__ == "__main__":
    mp.freeze_support()
    sys.exit(main())
