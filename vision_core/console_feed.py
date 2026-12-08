"""Optional latest-value feed. Each producer owns one file and one I/O thread."""
import os
import queue
import threading
import time
from pathlib import Path


class LatestFile:
    def __init__(self, name, encode):
        self.enabled = bool(os.environ.get("VISION_FEED"))
        if self.enabled:
            self.path = Path(os.environ["VISION_FEED"]) / name
            self.encode = encode
            self.pending = queue.Queue(maxsize=1)
            threading.Thread(target=self._write, daemon=True).start()

    def offer(self, value):
        try:
            self.pending.get_nowait()
        except queue.Empty:
            pass
        self.pending.put_nowait(value)

    def _write(self):
        temp = self.path.with_suffix(".tmp")
        while True:
            value = self.pending.get()
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temp.write_bytes(self.encode(value))
                self._replace(temp)
            except Exception as exc:
                print(f"[console] {self.path.name}: {exc}", flush=True)

    def _replace(self, temp):
        # Windows 上读取方正打开目标文件时替换会被拒绝，读取只需几毫秒，稍后重试即可。
        for _ in range(10):
            try:
                os.replace(temp, self.path)
                return
            except PermissionError:
                time.sleep(0.02)
        os.replace(temp, self.path)
