from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
import time

import cv2
import numpy as np

from .config import CameraConfig


class CameraSource(ABC):
    @abstractmethod
    def open(self) -> None: ...

    @abstractmethod
    def read(self): ...

    @abstractmethod
    def close(self) -> None: ...


def _opencv_api(name: str) -> int:
    name = name.lower()
    table = {
        "any": cv2.CAP_ANY,
        "dshow": cv2.CAP_DSHOW,
        "msmf": cv2.CAP_MSMF,
        "v4l2": getattr(cv2, "CAP_V4L2", cv2.CAP_ANY),
    }
    if name not in table:
        raise ValueError(f"不支持的 OpenCV camera api: {name}")
    return table[name]


class OpenCVCameraSource(CameraSource):
    def __init__(self, cfg: CameraConfig):
        self.cfg = cfg
        self.cap = None

    def open(self) -> None:
        source = self.cfg.source
        if isinstance(source, str) and source.isdigit():
            source = int(source)
        self.cap = cv2.VideoCapture(source, _opencv_api(self.cfg.api))
        if not self.cap.isOpened():
            raise RuntimeError(f"无法打开相机 source={source}")

        if self.cfg.width > 0:
            self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.width)
        if self.cfg.height > 0:
            self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.height)
        if self.cfg.fps > 0:
            self.cap.set(cv2.CAP_PROP_FPS, self.cfg.fps)
        # 尽量降低 USB/视频流缓存造成的延迟；并非所有后端都支持。
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

    def read(self):
        if self.cap is None:
            raise RuntimeError("相机尚未 open()")
        ok, frame = self.cap.read()
        if not ok or frame is None:
            raise RuntimeError("连续采图失败，未取得有效帧。")
        return frame

    def close(self) -> None:
        if self.cap is not None:
            self.cap.release()
            self.cap = None


IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff")


class ImageFolderSource(CameraSource):
    """离线回放：循环读取文件夹中的图片，按 camera.fps 节拍出图（默认 2 帧/秒）。"""

    def __init__(self, cfg: CameraConfig):
        self.cfg = cfg
        self.files = []
        self.index = 0
        self.next_at = 0.0

    def open(self) -> None:
        folder = Path(str(self.cfg.source))
        if not folder.is_dir():
            raise RuntimeError(f"回放图片文件夹不存在：{folder}")
        self.files = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
        if not self.files:
            raise RuntimeError(f"回放文件夹中没有图片：{folder}")
        self.index = 0
        self.next_at = time.monotonic()

    def read(self):
        interval = 1.0 / self.cfg.fps if self.cfg.fps > 0 else 0.5
        delay = self.next_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_at = max(self.next_at + interval, time.monotonic())
        path = self.files[self.index % len(self.files)]
        self.index += 1
        frame = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise RuntimeError(f"无法读取回放图片：{path}")
        return frame

    def close(self) -> None:
        self.files = []


def create_camera(cfg: CameraConfig) -> CameraSource:
    if cfg.backend.lower() == "opencv":
        return OpenCVCameraSource(cfg)
    if cfg.backend.lower() == "images":
        return ImageFolderSource(cfg)
    if cfg.backend.lower() == "mvs":
        from .mvs_camera import MVSCameraSource

        return MVSCameraSource(cfg)
    raise ValueError(f"不支持的 camera.backend={cfg.backend!r}")
