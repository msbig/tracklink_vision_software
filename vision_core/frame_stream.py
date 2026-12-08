"""每条 MVS 产线的取流线程独占相机，推理只取最新的一张自有图像。"""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time


@dataclass(frozen=True)
class CapturedFrame:
    image: object
    generation: int | None
    received_mono: float
    grab_ms: float
    diagnostics: str


class FrameStream:
    def __init__(self, camera, stop, active_generation, line_id, *, threaded, on_failure=None):
        self.camera = camera
        self.stop = stop
        self.active_generation = active_generation
        self.line_id = line_id
        self.threaded = threaded
        self.on_failure = on_failure
        self._closing = threading.Event()
        self._changed = threading.Condition()
        self._thread = None
        self._latest = None
        self._error = None
        self._finished = False
        self.overwritten = 0

    def _open(self):
        self.camera.open()
        print(f"[{self.line_id}] camera connected", flush=True)

    def __enter__(self):
        if self.threaded:
            self._thread = threading.Thread(target=self._pump, name=f"grab-{self.line_id}")
            self._thread.start()
        else:
            try:
                self._open()
            except BaseException:
                self.camera.close()
                raise
        return self

    def __exit__(self, *_):
        if self._thread is None:
            self.camera.close()
        else:
            self._closing.set()
            self._thread.join()  # The owner closes its handle after read() returns.

    def _read(self):
        generation = self.active_generation()
        start = time.monotonic()
        image = self.camera.read()
        end = time.monotonic()
        if generation != self.active_generation():
            generation = None
        return CapturedFrame(image, generation, getattr(self.camera, "last_received_mono", end),
                             (end - start) * 1000, getattr(self.camera, "last_frame_diagnostics", ""))

    def _fail(self, exc):
        with self._changed:
            self._latest = None
            if self._error is not None:
                return
            self._error = exc
            self._changed.notify_all()
        # Report before driver cleanup or a long inference can delay the NG.
        if self.on_failure is not None:
            self.on_failure(exc)

    def failed_with(self, exc):
        with self._changed:
            return self._error is exc

    def _pump(self):
        try:
            self._open()
            last_ok = time.monotonic()
            announced = False
            while not self.stop.is_set() and not self._closing.is_set():
                try:
                    packet = self._read()
                except TimeoutError:
                    # 两路轮流使用 SDK 时，一次没要到图不等于相机断开。
                    # 格子里仍留着上一张；连续 8 秒没有新图才按故障处理。
                    silent_for = time.monotonic() - last_ok
                    if silent_for >= 8.0:
                        raise
                    if not announced:
                        print(
                            f"[{self.line_id}] 已 {silent_for:.1f}s 未取到完整图像，相机保持连接，检测不中断",
                            flush=True,
                        )
                        announced = True
                    continue
                announced = False
                last_ok = time.monotonic()
                with self._changed:
                    if self._latest is not None:
                        self.overwritten += 1
                    self._latest = packet
                    self._changed.notify()
        except BaseException as exc:
            self._fail(exc)
        finally:
            try:
                self.camera.close()
            except BaseException as exc:
                self._fail(exc)
            with self._changed:
                self._finished = True
                self._changed.notify_all()

    def check_health(self):
        with self._changed:
            if self._error is not None:
                raise self._error

    def read(self):
        if not self.threaded:
            return self._read()
        with self._changed:
            while not self.stop.is_set():
                if self._error is not None:
                    raise self._error
                if self._latest is not None:
                    packet, self._latest = self._latest, None
                    return packet
                if self._finished:
                    return None
                self._changed.wait(0.1)
            return None
