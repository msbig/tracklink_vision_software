"""S7 独占 I/O 线程。

所有 Snap7 调用都在此线程中执行；主 Supervisor 只收快照和发布最新期望值。
不缓存待写操作队列，避免重连后发送过期的 OK。PLC 侧必须另设心跳超时联锁。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import threading
import time
from typing import Callable

from .config import PLCConfig, SupervisorConfig
from .plc import PLCManager, RESULT_IDLE, RESULT_NG, RESULT_OK


@dataclass(frozen=True)
class PLCSnapshot:
    online: bool = False
    permit: bool = False
    permit_at: float = 0.0
    epoch: int = 0
    rise_count: int = 0  # 已确认的真实 low->high 边沿计数；避免快边沿被 Supervisor 漏读
    heartbeat: int = 0
    heartbeat_at: float = 0.0
    heartbeat_interval: float = 0.0
    last_result: int | None = None
    last_error: str = ""
    last_operation: str = ""
    reconnects: int = 0


class PLCIOBridge:
    """线程安全的最新值邮箱；不会在同一 Client 上并发读写。"""

    def __init__(
        self,
        plc_cfg: PLCConfig,
        supervisor_cfg: SupervisorConfig,
        *,
        manager_factory: Callable[[], PLCManager] | None = None,
    ):
        self.cfg = plc_cfg
        self.supervisor_cfg = supervisor_cfg
        self.enabled = supervisor_cfg.enable_plc
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._snapshot = PLCSnapshot()
        self._desired_result = RESULT_IDLE
        self._desired_epoch = -1
        self._desired_at = 0.0
        self._hold_ng = False
        self._manager_factory = manager_factory or (lambda: PLCManager(plc_cfg, True))
        self._local_rearm_at: float | None = None
        self._local_low_seen = False
        self._operator_resets = 0

    def start(self) -> None:
        if not self.enabled:
            with self._lock:
                self._snapshot = PLCSnapshot(
                    online=True, permit=True, permit_at=time.monotonic(), epoch=1,
                )
            print("[PLC IO] PLC disabled; local permit=1", flush=True)
            return
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="plc-s7-io", daemon=True)
        self._thread.start()

    def snapshot(self) -> PLCSnapshot:
        with self._lock:
            if self._local_rearm_at is not None:
                if self._local_low_seen and time.monotonic() >= self._local_rearm_at:
                    prev = self._snapshot
                    self._snapshot = replace(
                        prev, permit=True, permit_at=time.monotonic(),
                        epoch=prev.epoch + 1, rise_count=prev.rise_count + 1,
                    )
                    self._local_rearm_at = None
                else:
                    self._local_low_seen = True
            return replace(self._snapshot)

    def request_local_reset(self) -> bool:
        """解除 NG 锁存并开始新一轮。

        PLC 关闭时模拟一次许可 low->high。PLC 联动时不改真实许可位，只记一次操作员复位，
        由 Supervisor 清除锁存；许可位下降再上升仍然会复位。
        """
        if self.enabled:
            with self._lock:
                self._operator_resets += 1
            print("[PLC IO] operator reset requested (PLC enabled)", flush=True)
            return True
        with self._lock:
            prev = self._snapshot
            self._snapshot = replace(prev, permit=False, epoch=prev.epoch + 1)
            self._local_rearm_at = time.monotonic() + max(1.0, 2 * self.supervisor_cfg.loop_interval_seconds)
            self._local_low_seen = False
        print("[PLC IO] local reset requested (PLC disabled)", flush=True)
        return True

    def take_operator_resets(self) -> int:
        with self._lock:
            count = self._operator_resets
            self._operator_resets = 0
            return count

    def publish_result(self, result: int, epoch: int, hold_ng: bool) -> None:
        if result not in (RESULT_IDLE, RESULT_OK, RESULT_NG):
            raise ValueError(f"invalid PLC result {result}")
        with self._lock:
            self._desired_result = result
            self._desired_epoch = epoch
            self._desired_at = time.monotonic()
            self._hold_ng = bool(hold_ng)

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                print(
                    "[PLC IO] WARNING: S7 thread did not stop (blocked SDK call); "
                    "PLC watchdog must reject stale heartbeat/OK",
                    flush=True,
                )

    def _safe_result(self) -> int:
        with self._lock:
            return RESULT_NG if self._hold_ng else RESULT_IDLE

    def _result_for_epoch(self) -> int:
        with self._lock:
            state = self._snapshot
            # 允许位不新鲜、代际不匹配、未确认连接时严禁写 OK。
            if self._hold_ng:
                return RESULT_NG
            fresh = (
                state.online and state.permit
                and state.permit_at > 0
                and time.monotonic() - state.permit_at <= self.supervisor_cfg.permit_stale_seconds
            )
            command_fresh = (
                self._desired_at > 0 and
                time.monotonic() - self._desired_at <= self.supervisor_cfg.command_stale_seconds
            )
            if not fresh or not command_fresh or self._desired_epoch != state.epoch:
                return RESULT_IDLE
            return self._desired_result

    def _mark_failed(self, operation: str, exc: Exception) -> None:
        with self._lock:
            self._snapshot = replace(
                self._snapshot,
                online=False,
                permit_at=0.0,
                epoch=self._snapshot.epoch + 1,
                last_error=f"{type(exc).__name__}: {exc}",
                last_operation=operation,
            )
        print(f"[PLC IO] {operation} failed: {type(exc).__name__}: {exc}", flush=True)

    def _accept_permit(self, allowed: bool, completed: float) -> None:
        with self._lock:
            prev = self._snapshot
            # 任何真实许可状态变化（含首次收到数据）都废弃旧 OK 命令。
            changed = (not prev.online) or prev.permit != allowed
            confirmed_rise = not prev.permit and allowed
            self._snapshot = replace(
                prev,
                online=True,
                permit=allowed,
                permit_at=completed,
                epoch=prev.epoch + (1 if changed else 0),
                rise_count=prev.rise_count + (1 if confirmed_rise else 0),
                last_error="",
                last_operation="read_permit",
            )

    def _run(self) -> None:
        manager = self._manager_factory()
        connected = False
        result_written: int | None = None
        last_result_at = 0.0
        last_heartbeat_at = 0.0
        heartbeat = 0
        next_permit_at = 0.0
        operation = "connect"
        try:
            while not self._stop.is_set():
                try:
                    if not connected:
                        operation = "connect"
                        t0 = time.monotonic()
                        manager.connect()
                        # 重连时先写安全值，再读取许可；绝不重放旧 OK。
                        operation = "startup_safe_result"
                        safety = self._safe_result()
                        manager.write_result(safety)
                        connected = True
                        completed = time.monotonic()
                        result_written = safety
                        last_result_at = completed
                        next_permit_at = 0.0
                        last_heartbeat_at = 0.0
                        with self._lock:
                            self._snapshot = replace(
                                self._snapshot,
                                reconnects=self._snapshot.reconnects + 1,
                                last_result=safety,
                            )
                        print(
                            f"[PLC IO] connected; safe_result={safety}; "
                            f"connect+safe_write={(completed - t0) * 1000:.1f}ms",
                            flush=True,
                        )

                    if time.monotonic() >= next_permit_at:
                        operation = "read_permit"
                        t0 = time.monotonic()
                        allowed = manager.read_permit()
                        completed = time.monotonic()
                        self._accept_permit(allowed, completed)
                        next_permit_at = completed + self.cfg.permit_poll_seconds
                        elapsed_ms = (completed - t0) * 1000
                        if elapsed_ms > self.supervisor_cfg.slow_plc_operation_ms:
                            print(f"[PLC IO] SLOW read_permit: {elapsed_ms:.1f}ms", flush=True)

                    target = self._result_for_epoch()
                    now = time.monotonic()
                    if (target != result_written or
                            now - last_result_at >= self.supervisor_cfg.write_keepalive_seconds):
                        operation = "write_result"
                        t0 = time.monotonic()
                        manager.write_result(target)
                        completed = time.monotonic()
                        changed_result = target != result_written
                        result_written = target
                        last_result_at = completed  # 必须保存实际完成时间
                        with self._lock:
                            self._snapshot = replace(self._snapshot, last_result=target)
                        elapsed_ms = (completed - t0) * 1000
                        if changed_result:
                            print(
                                f"[PLC IO] DB{self.cfg.db_number}.DBB{self.cfg.result_byte_offset} "
                                f"confirmed_result={target} io={elapsed_ms:.1f}ms",
                                flush=True,
                            )
                        elif elapsed_ms > self.supervisor_cfg.slow_plc_operation_ms:
                            print(f"[PLC IO] SLOW write_result({target}): {elapsed_ms:.1f}ms", flush=True)

                    if time.monotonic() - last_heartbeat_at >= self.cfg.heartbeat_interval_seconds:
                        operation = "write_heartbeat"
                        next_value = (heartbeat + 1) & 0xFF
                        t0 = time.monotonic()
                        manager.write_heartbeat(next_value)
                        completed = time.monotonic()
                        actual_interval = completed - last_heartbeat_at if last_heartbeat_at else 0.0
                        heartbeat = next_value
                        last_heartbeat_at = completed  # 完成时刻计时，不追赶错过的心跳
                        with self._lock:
                            self._snapshot = replace(
                                self._snapshot, heartbeat=heartbeat,
                                heartbeat_at=completed, heartbeat_interval=actual_interval,
                            )
                        if heartbeat % self.supervisor_cfg.heartbeat_log_every == 0:
                            print(
                                f"[PLC IO] DBB{self.cfg.heartbeat_byte_offset} heartbeat={heartbeat} "
                                f"interval={actual_interval:.2f}s "
                                f"io={(completed - t0) * 1000:.1f}ms",
                                flush=True,
                            )

                    self._stop.wait(min(0.05, self.supervisor_cfg.loop_interval_seconds))
                except Exception as exc:
                    self._mark_failed(operation, exc)
                    connected = False
                    result_written = None
                    try:
                        manager.close()
                    except Exception as close_exc:
                        print(f"[PLC IO] close warning: {close_exc}", flush=True)
                    self._stop.wait(self.supervisor_cfg.plc_reconnect_seconds)
        finally:
            try:
                # 停机时尽力写安全值。通信不通时只能依靠 PLC 侧超时保护。
                if connected:
                    manager.write_result(self._safe_result())
            except Exception as exc:
                print(f"[PLC IO] shutdown safe write failed: {exc}", flush=True)
            try:
                manager.close()
            except Exception:
                pass
            with self._lock:
                self._snapshot = replace(self._snapshot, online=False, permit_at=0.0)
