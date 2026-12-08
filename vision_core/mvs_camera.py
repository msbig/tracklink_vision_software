from __future__ import annotations

import importlib
import math
import os
import sys
import time
import ctypes
import struct
from contextlib import ExitStack, contextmanager
from ctypes import POINTER, c_ubyte, cast
from ipaddress import IPv4Address
from pathlib import Path

import cv2
import numpy as np

from .camera import CameraSource
from .config import CameraConfig
from .capture_turns import sdk_turn


# PFNC Bayer8 codes; explicit four-letter patterns avoid ambiguous OpenCV aliases.
_BAYER8_TO_BGR = {
    0x01080008: "COLOR_BayerGRBG2BGR",
    0x01080009: "COLOR_BayerRGGB2BGR",
    0x0108000A: "COLOR_BayerGBRG2BGR",
    0x0108000B: "COLOR_BayerBGGR2BGR",
}


def _load_sdk(configured_path: str | None):
    if configured_path:
        directory = Path(configured_path)
        if not (directory / "MvCameraControl_class.py").is_file():
            raise RuntimeError(f"camera.sdk_python_path 未找到 MvCameraControl_class.py — {directory}")
    else:
        roots = [Path("/opt/MVS"), Path.home() / "MVS"]
        for variable in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432"):
            if folder := os.environ.get(variable):
                roots.append(Path(folder) / "MVS")
        # 海康安装程序把该变量指到 Development 目录，Python 示例在 Samples/Python/MvImport。
        if runenv := os.environ.get("MVCAM_COMMON_RUNENV"):
            run = Path(runenv)
            roots.extend((run, run.parent))
        candidates = (
            root / subpath / "Samples" / "Python" / "MvImport"
            for root in roots
            for subpath in ("Development", "")
        )
        directory = next(
            (path for path in candidates if (path / "MvCameraControl_class.py").is_file()),
            None,
        )

    if directory is not None and str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
    try:
        return importlib.import_module("MvCameraControl_class")
    except (ImportError, OSError) as exc:
        raise RuntimeError(
            "无法加载海康 MVS SDK。请安装包含 SDK 和 Python 示例的 MVS，"
            "并在需要时将 camera.sdk_python_path 指向 MvImport 目录。"
            f"（{exc}）"
        ) from exc


def _check(operation: str, code: int) -> None:
    if code != 0:
        raise RuntimeError(f"MVS {operation} failed (0x{code & 0xffffffff:08X})")


class _NoFrame(TimeoutError):
    """The SDK returned MV_E_NODATA for this polling interval."""


def _runtime_description(sdk):
    library = getattr(sdk, "MvCamCtrldll", None)
    dll_name = getattr(library, "_name", "?")
    if os.name == "nt" and getattr(library, "_handle", None):
        from ctypes import wintypes
        get_path = ctypes.WinDLL("kernel32", use_last_error=True).GetModuleFileNameW
        get_path.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
        get_path.restype = wintypes.DWORD
        path = ctypes.create_unicode_buffer(32768)
        if get_path(library._handle, path, len(path)):
            dll_name = path.value
    get_version = getattr(sdk.MvCamera, "MV_CC_GetSDKVersion", None)
    try:
        version = f"0x{get_version() & 0xffffffff:08X}" if get_version else "?"
    except (AttributeError, OSError, TypeError, ValueError):
        version = "?"
    return f"dll={dll_name} sdk_version={version}"


class MVSCameraSource(CameraSource):
    def __init__(self, cfg: CameraConfig):
        self.cfg = cfg
        self.sdk = None
        self.camera = None
        self.raw_buffer = None
        self._cleanup = ExitStack()
        self.phase_callback = lambda phase: None
        self.last_frame_diagnostics = ""
        self._last_frame_num = None
        self._received_frames = 0
        self._skipped_frames = 0
        self._frame_start = 0.0
        self._payload = 0
        self.turn_connection = None
        self.last_received_mono = 0.0
        self._frame_lost_packets = "?"
        self._polls = 0
        self._turn_wait_ms = 0.0

    @contextmanager
    def _operation(self, name, phase):
        if self.turn_connection is not None:
            self.phase_callback(16)
        with sdk_turn(self.turn_connection, name):
            self.phase_callback(phase)
            yield

    def open(self) -> None:
        with self._operation("open", 2):
            self._open()

    def _open(self):
        sdk = _load_sdk(self.cfg.sdk_python_path)
        target_ip = int(IPv4Address(self.cfg.ip))
        print(f"[MVS {self.cfg.ip}] SDK python={getattr(sdk, '__file__', '?')} python_bits={struct.calcsize('P')*8} grab_api={self.cfg.grab_api} {_runtime_description(sdk)}", flush=True)
        with ExitStack() as cleanup:
            if hasattr(sdk.MvCamera, "MV_CC_Initialize"):
                _check("MV_CC_Initialize", sdk.MvCamera.MV_CC_Initialize())
                cleanup.callback(sdk.MvCamera.MV_CC_Finalize)

            devices = sdk.MV_CC_DEVICE_INFO_LIST()
            _check("MV_CC_EnumDevices", sdk.MvCamera.MV_CC_EnumDevices(sdk.MV_GIGE_DEVICE, devices))
            device_info = None
            for index in range(devices.nDeviceNum):
                device = cast(devices.pDeviceInfo[index], POINTER(sdk.MV_CC_DEVICE_INFO)).contents
                if device.SpecialInfo.stGigEInfo.nCurrentIp == target_ip:
                    device_info = device
                    break
            if device_info is None:
                raise RuntimeError(f"MVS 未发现相机 {self.cfg.ip}，请检查相机 IP 和网卡连接。")

            camera = sdk.MvCamera()
            _check("MV_CC_CreateHandle", camera.MV_CC_CreateHandle(device_info))
            cleanup.callback(camera.MV_CC_DestroyHandle)
            _check("MV_CC_OpenDevice", camera.MV_CC_OpenDevice(sdk.MV_ACCESS_Exclusive, 0))
            cleanup.callback(camera.MV_CC_CloseDevice)

            if self.cfg.user_set:
                _check(
                    "UserSetSelector",
                    camera.MV_CC_SetEnumValueByString("UserSetSelector", self.cfg.user_set),
                )
                _check("UserSetLoad", camera.MV_CC_SetCommandValue("UserSetLoad"))
            _check("AcquisitionMode", camera.MV_CC_SetEnumValueByString("AcquisitionMode", "Continuous"))
            _check("TriggerMode", camera.MV_CC_SetEnumValueByString("TriggerMode", "Off"))

            payload = sdk.MVCC_INTVALUE()
            _check("PayloadSize", camera.MV_CC_GetIntValue("PayloadSize", payload))
            if not 0 < payload.nCurValue <= 512 * 1024 * 1024:
                raise RuntimeError("MVS 返回了无效的 PayloadSize。")
            self._payload = int(payload.nCurValue)
            if self.cfg.grab_api == "sdk_buffer":
                if not all(hasattr(camera, method) for method in ("MV_CC_GetImageBuffer", "MV_CC_FreeImageBuffer")) or not hasattr(sdk, "MV_FRAME_OUT"):
                    raise RuntimeError("MVS Python SDK 不支持 sdk_buffer；请核对 SDK 或显式切回 caller_buffer")
                raw_buffer = None
            else:
                if not hasattr(camera, "MV_CC_GetOneFrameTimeout"):
                    raise RuntimeError("MVS Python SDK 缺少 MV_CC_GetOneFrameTimeout，请核对 MvImport 和运行库版本")
                raw_buffer = (c_ubyte * self._payload)()
            self._log_camera_parameters(camera, sdk)
            _check("MV_CC_StartGrabbing", camera.MV_CC_StartGrabbing())
            cleanup.callback(camera.MV_CC_StopGrabbing)

            self.sdk = sdk
            self.camera = camera
            self.raw_buffer = raw_buffer
            self._cleanup = cleanup.pop_all()
            self._last_frame_num = None
            self._received_frames = 0
            self._skipped_frames = 0
            self._frame_start = time.monotonic()

    def _log_camera_parameters(self, camera, sdk):
        values = {"PayloadSize": self._payload}
        for name in ("Width", "Height", "GevSCPSPacketSize", "GevSCPD"):
            try:
                value = sdk.MVCC_INTVALUE()
                if camera.MV_CC_GetIntValue(name, value) == 0:
                    values[name] = value.nCurValue
            except Exception:
                pass
        for name in ("AcquisitionFrameRate", "ResultingFrameRate", "ExposureTime"):
            try:
                value = sdk.MVCC_FLOATVALUE()
                if camera.MV_CC_GetFloatValue(name, value) == 0:
                    values[name] = value.fCurValue
            except Exception:
                pass
        try:
            value = ctypes.c_bool()
            if camera.MV_CC_GetBoolValue("AcquisitionFrameRateEnable", value) == 0:
                values["AcquisitionFrameRateEnable"] = value.value
        except Exception:
            pass
        for name in ("PixelFormat", "TriggerMode"):
            try:
                value = sdk.MVCC_ENUMVALUE()
                if camera.MV_CC_GetEnumValue(name, value) == 0:
                    values[name] = hex(value.nCurValue)
            except Exception:
                pass
        print(f"[MVS {self.cfg.ip}] parameters={values}; sizeof_frame_info={ctypes.sizeof(sdk.MV_FRAME_OUT_INFO_EX)}", flush=True)

    def _validate_frame(self, info):
        height, width, length = int(info.nHeight), int(info.nWidth), int(info.nFrameLen)
        if width <= 0 or height <= 0 or not 0 < length <= self._payload:
            raise RuntimeError(f"MVS invalid frame: {width}x{height}, len={length}, payload={self._payload}")
        # Hard allocation cap for corrupt metadata; 512 MiB is far above this 5 MP camera.
        if width * height * 3 > 512 * 1024 * 1024:
            raise RuntimeError("MVS unreasonable image dimensions")
        self._frame_lost_packets = getattr(info, "nLostPacket", "?")
        return height, width, length

    def _check_grab(self, operation, code):
        if (code & 0xffffffff) == (getattr(self.sdk, "MV_E_NODATA", 0x80000007) & 0xffffffff):
            raise _NoFrame(f"MVS {operation} 无图像 (0x{code & 0xffffffff:08X})")
        _check(operation, code)

    def _get_owned_raw(self):
        # Release the turn after each attempt so the other camera can grab.
        # A shared poll must be long enough for one frame to finish arriving:
        # these cameras need about 150–300 ms, and a 50 ms poll returns NODATA
        # often enough to look like a disconnect. Queue time does not count.
        self._turn_wait_ms = 0.0
        self._polls = 0
        sdk_ms = 0.0
        budget = float(self.cfg.grab_timeout_ms)
        if self.turn_connection is not None:
            budget = max(budget, 3000.0)
        while True:
            queued = time.monotonic()
            with self._operation("grab", 9):
                started = time.monotonic()
                self._turn_wait_ms += (started - queued) * 1000
                remaining = budget - sdk_ms
                if remaining <= 0:
                    raise _NoFrame(f"MVS 取图超时（{budget:.0f} ms 内无图像）")
                timeout_ms = max(1, int(math.ceil(remaining)))
                if self.turn_connection is not None:
                    timeout_ms = min(400, timeout_ms)
                self._polls += 1
                try:
                    raw, h, w, pixel, number, get_ms = self._grab_once(timeout_ms)
                except _NoFrame:
                    sdk_ms += (time.monotonic() - started) * 1000
                    if self.turn_connection is None or sdk_ms >= budget:
                        raise
                else:
                    return raw, h, w, pixel, number, sdk_ms + get_ms

    def _grab_once(self, timeout_ms):
        sdk, cam = self.sdk, self.camera
        t0 = time.monotonic()
        if self.cfg.grab_api == "sdk_buffer":
            out = sdk.MV_FRAME_OUT()
            self._check_grab("MV_CC_GetImageBuffer", cam.MV_CC_GetImageBuffer(out, timeout_ms))
            try:
                self.last_received_mono = time.monotonic()
                get_ms = (self.last_received_mono - t0) * 1000
                info = out.stFrameInfo
                height, width, length = self._validate_frame(info)
                if not out.pBufAddr:
                    raise RuntimeError("MVS returned null frame pointer")
                # Copy metadata and pixels before returning the SDK-owned buffer.
                pixel, number = int(info.enPixelType), int(info.nFrameNum)
                self.phase_callback(10)
                raw = np.empty(length, dtype=np.uint8)
                ctypes.memmove(raw.ctypes.data, out.pBufAddr, length)
            finally:
                self.phase_callback(11)
                _check("MV_CC_FreeImageBuffer", cam.MV_CC_FreeImageBuffer(out))
        else:
            info = sdk.MV_FRAME_OUT_INFO_EX()
            self._check_grab("MV_CC_GetOneFrameTimeout", cam.MV_CC_GetOneFrameTimeout(
                self.raw_buffer, len(self.raw_buffer), info, timeout_ms))
            self.last_received_mono = time.monotonic()
            get_ms = (self.last_received_mono - t0) * 1000
            height, width, length = self._validate_frame(info)
            pixel, number = int(info.enPixelType), int(info.nFrameNum)
            self.phase_callback(10)
            raw = np.ctypeslib.as_array(self.raw_buffer)[:length].copy()
        return raw, height, width, pixel, number, get_ms

    def read(self) -> np.ndarray:
        if self.camera is None:
            raise RuntimeError("MVS 相机尚未打开。")
        raw, height, width, pixel, number, get_ms = self._get_owned_raw()
        self.phase_callback(12)
        t0 = time.perf_counter()
        conversion_backend = "none"
        if pixel in _BAYER8_TO_BGR:
            # Owned, contiguous raw memory; avoid the MVS native pixel conversion
            # path for the Bayer8 formats used on these cameras.
            if raw.size != width * height:
                raise RuntimeError(f"MVS Bayer8 size mismatch: {raw.size} != {width * height}")
            conversion_backend = "opencv_bayer8"
            frame = cv2.cvtColor(raw.reshape(height, width), getattr(cv2, _BAYER8_TO_BGR[pixel]))
        elif pixel == self.sdk.PixelType_Gvsp_BGR8_Packed:
            if raw.size < width * height * 3:
                raise RuntimeError("MVS returned short BGR8 frame")
            frame = raw[:width * height * 3].reshape(height, width, 3)
        elif pixel == self.sdk.PixelType_Gvsp_Mono8:
            if raw.size < width * height:
                raise RuntimeError("MVS returned short Mono8 frame")
            conversion_backend = "opencv_mono8"
            frame = cv2.cvtColor(raw[:width * height].reshape(height, width), cv2.COLOR_GRAY2BGR)
        else:
            conversion_backend = "mvs_sdk"
            frame = np.empty((height, width, 3), dtype=np.uint8)
            conversion = self.sdk.MV_CC_PIXEL_CONVERT_PARAM()
            conversion.nWidth = width
            conversion.nHeight = height
            conversion.pSrcData = raw.ctypes.data_as(POINTER(c_ubyte))
            conversion.nSrcDataLen = raw.nbytes
            conversion.enSrcPixelType = pixel
            conversion.enDstPixelType = self.sdk.PixelType_Gvsp_BGR8_Packed
            conversion.pDstBuffer = frame.ctypes.data_as(POINTER(c_ubyte))
            conversion.nDstBufferSize = frame.nbytes
            with self._operation("convert", 12):
                _check("MV_CC_ConvertPixelType", self.camera.MV_CC_ConvertPixelType(conversion))
            if conversion.nDstLen != frame.nbytes:
                raise RuntimeError("MVS 像素转换后的帧长度不正确。")
        convert_ms = (time.perf_counter() - t0) * 1000
        delta = 0 if self._last_frame_num is None else (number - self._last_frame_num) & 0xffffffff
        self._last_frame_num = number
        if 1 < delta < 0x80000000:
            self._skipped_frames += delta - 1
        self._received_frames += 1
        fps = self._received_frames / max(.001, time.monotonic() - self._frame_start)
        self.last_frame_diagnostics = (f"sdk_frame={number} sdk_delta={delta} rx_count={self._received_frames} "
            f"sdk_skipped_total={self._skipped_frames} rx_avg_fps={fps:.2f} sdk_get={get_ms:.1f}ms convert={convert_ms:.1f}ms "
            f"turn_wait={self._turn_wait_ms:.1f}ms sdk_polls={self._polls} "
            f"frame_lost_packets={self._frame_lost_packets} "
            f"pixel=0x{pixel:08X} convert_backend={conversion_backend} shape={width}x{height}")
        return frame

    def close(self) -> None:
        try:
            if self.camera is not None:
                with self._operation("close", 15):
                    self._cleanup.close()
        finally:
            self.camera = None
            self.sdk = None
            self.raw_buffer = None
