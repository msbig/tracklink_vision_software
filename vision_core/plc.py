from __future__ import annotations

import time

from .config import PLCConfig

try:
    import snap7
except ImportError:
    snap7 = None


# 视觉写入的检测结果。允许位由 PLC 单独写入，不在这里编码。
RESULT_IDLE = 0
RESULT_OK = 1
RESULT_NG = 2

RESULT_LABEL = {
    RESULT_IDLE: "IDLE",
    RESULT_OK: "OK",
    RESULT_NG: "NG",
}


class PLCManager:
    """同一非优化 DB 上的三个字节：结果、心跳由本程序写，允许位只读。"""

    def __init__(self, cfg: PLCConfig, enabled: bool):
        self.cfg = cfg
        self.enabled = enabled
        self.client = None
        self.connected = False

    def _client_class(self):
        if snap7 is None:
            raise RuntimeError("未安装 python-snap7。")
        if hasattr(snap7, "Client"):
            return snap7.Client
        return snap7.client.Client

    def connect(self) -> None:
        if not self.enabled:
            return
        if self.cfg.result_byte_offset <= 0 or self.cfg.heartbeat_byte_offset <= 0:
            raise RuntimeError("拒绝写 DBB0；请确认 PLC 地址配置。")
        if self.connected and self.client is not None and self.client.get_connected():
            return

        self.close()
        self.client = self._client_class()()
        self.client.set_connection_type(self.cfg.connection_type)
        self.client.connect(self.cfg.ip, self.cfg.rack, self.cfg.slot)
        self.connected = bool(self.client.get_connected())
        if not self.connected:
            raise RuntimeError("PLC connect() 后仍不是 connected 状态。")

    def _read_byte(self, offset: int) -> int:
        return int(self.client.db_read(self.cfg.db_number, offset, 1)[0])

    def read_permit(self) -> bool:
        """允许位恰好为 1 才检测。未连接 PLC 时视为允许，便于单机看图。"""
        if not self.enabled:
            return True
        self.connect()
        try:
            value = self._read_byte(self.cfg.permit_byte_offset)
        except Exception:
            self.close()
            raise
        return value == 1

    def write_result(self, value: int) -> None:
        if value not in (RESULT_IDLE, RESULT_OK, RESULT_NG):
            raise RuntimeError(f"检测结果只能是 0、1 或 2，收到 {value}。")
        self._write_byte(self.cfg.result_byte_offset, value, verify=True, log_when_disabled=True)

    def write_heartbeat(self, value: int) -> None:
        self._write_byte(self.cfg.heartbeat_byte_offset, value & 0xFF, verify=False, log_when_disabled=False)

    def _write_byte(self, offset: int, value: int, *, verify: bool, log_when_disabled: bool) -> None:
        if offset <= 0:
            raise RuntimeError("拒绝写 DBB0；请确认 PLC 地址配置。")
        value &= 0xFF
        if not self.enabled:
            if log_when_disabled:
                print(
                    f"[PLC disabled] would write DB{self.cfg.db_number}.DBB{offset}={value}",
                    flush=True,
                )
            return

        self.connect()
        try:
            self.client.db_write(self.cfg.db_number, offset, bytearray([value]))
            if not verify:
                # db_write 已等待 S7 写入应答；心跳不再额外发起一次 db_read。
                # PLC 必须独占 DBB2，且由 PLC 程序监测增量/超时。
                return
            deadline = time.monotonic() + self.cfg.poll_seconds
            while True:
                direct = self._read_byte(offset)
                if direct == value:
                    return
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"PLC write verify timeout: DBB{offset} target={value}, direct={direct}"
                    )
                time.sleep(0.05)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self.client is not None:
            try:
                if self.client.get_connected():
                    self.client.disconnect()
            except Exception:
                pass
        self.client = None
        self.connected = False
