"""跨进程控制标志和诊断。原生进程退出不会遗留跨进程锁。"""
from __future__ import annotations

from contextlib import contextmanager
import faulthandler
import os
from pathlib import Path
import time
import traceback


class SharedFlag:
    """Windows/Linux 部署中的单字节标志，读写不持有跨进程锁。"""
    def __init__(self, ctx):
        self._byte = ctx.RawValue("B", 0)

    def set(self):
        self._byte.value = 1

    def clear(self):
        self._byte.value = 0

    def is_set(self):
        return bool(self._byte.value)

    def wait(self, timeout):
        deadline = time.monotonic() + timeout
        while not self.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(0.05, remaining))
        return True


# 前四项是两个线程的阶段和时间。最后一项由检测线程单独写入，
# 即使结果管道随进程关闭，父进程也能识别已判 NG 的轮次。
NG_GENERATION = 4


PHASE_NAMES = {
    0: "starting", 1: "loading_model", 2: "opening_camera",
    3: "waiting_frame", 4: "permit_off", 5: "inference",
    6: "reporting_result", 7: "reconnect_wait", 8: "stopped",
    9: "mvs_get_frame", 10: "mvs_copy_buffer", 11: "mvs_free_buffer",
    12: "mvs_pixel_convert", 14: "visualization",
    15: "closing_camera", 16: "waiting_mvs_turn",
}


def update_progress(progress, phase: int, offset: int = 0) -> None:
    if progress is not None:
        progress[offset + 1] = time.monotonic()
        progress[offset] = float(phase)


def read_progress(progress, offset: int = 0) -> tuple[int, float]:
    return int(progress[offset]), float(progress[offset + 1])


def phase_description(phase: int) -> str:
    return PHASE_NAMES.get(phase, f"unknown({phase})")


@contextmanager
def native_trace(base_dir, name):
    log_dir = Path(base_dir) / "logs" / "workers"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{name}_{time.time_ns()}_{os.getpid()}.log"
    with path.open("w", encoding="utf-8", buffering=1) as log:
        print(f"[{name}] native crash log={path}", flush=True)
        faulthandler.enable(file=log, all_threads=True)
        try:
            yield
        except BaseException:
            traceback.print_exc(file=log)
            raise
        finally:
            faulthandler.disable()
