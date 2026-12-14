"""每路独立进程、独立结果管道；重启不清除 Supervisor 的 NG 锁存。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import time

from .capture_turns import CaptureTurns
from .types import LineState
from .worker_progress import NG_GENERATION, phase_description, read_progress


RECOVERABLE_EXITS = {0xC0000005, 0xC0000409}  # Windows access violation / fast fail


@dataclass
class Slot:
    line: object
    process: object = None
    reader: object = None
    progress: object = None
    fault: str | None = None
    recovery_until: float = 0.0
    restart_at: float = 0.0
    restarts: deque = field(default_factory=deque)
    exhausted: bool = False
    stopping_reason: str | None = None


class WorkerManager:
    def __init__(self, ctx, cfg, stop, permit, generation, target):
        self.ctx, self.cfg = ctx, cfg
        self.stop, self.permit, self.generation = stop, permit, generation
        self.target = target
        count = sum(line.camera.backend.lower() == "mvs" for line in cfg.active_lines)
        self.turns = CaptureTurns() if cfg.supervisor.serialize_mvs and count > 1 else None
        self.slots = {line.line_id: Slot(line) for line in cfg.active_lines}

    def _start(self, slot):
        reader, writer = self.ctx.Pipe(duplex=False)
        progress = self.ctx.RawArray('d', [0.0, time.monotonic(), 0.0, time.monotonic(), 0.0])
        args = (slot.line, str(self.cfg.base_dir), writer, self.stop, self.permit,
                self.generation, progress)
        turn = None
        if self.turns is not None and slot.line.camera.backend.lower() == "mvs":
            turn = self.turns.connect(self.ctx, slot.line.line_id)
            args += (turn,)
        process = self.ctx.Process(target=self.target, name=f'vision-{slot.line.line_id}',
                                   args=args, daemon=False)
        try:
            process.start()
        except Exception:
            reader.close()
            process.close()
            raise
        finally:
            writer.close()  # EOF must propagate on a native crash
            if turn is not None:
                turn.close()
        slot.stopping_reason = None
        slot.process, slot.reader, slot.progress = process, reader, progress
        print(f'[Watchdog] {slot.line.line_id} started pid={process.pid}', flush=True)

    def start(self):
        mode = "serialized" if self.turns is not None else "independent"
        print(f"[Watchdog] MVS scheduling={mode}", flush=True)
        for slot in self.slots.values():
            try:
                self._start(slot)
            except Exception as exc:
                self._fault(slot, f'worker start failed: {exc}', time.monotonic())

    def _fault(self, slot, reason, now, *, recoverable=False):
        policy = self.cfg.supervisor
        # 断管、确认退出、重启中再次退出，共用首次故障的截止时间。
        if not recoverable or not policy.worker_restart_enabled or not policy.worker_recovery_seconds:
            slot.recovery_until = 0.0
        elif slot.fault is None:
            slot.recovery_until = now + policy.worker_recovery_seconds
        slot.fault = reason
        slot.restart_at = now + policy.worker_restart_delay_seconds
        print(f'[Watchdog] {slot.line.line_id}: {reason}', flush=True)

    def _record_exit(self, slot, now):
        code = slot.process.exitcode & 0xffffffff
        self._fault(slot, self._exit_reason(slot), now,
                    recoverable=not slot.stopping_reason and code in RECOVERABLE_EXITS)
        self._dispose(slot)

    def _can_restart(self, slot, when):
        policy = self.cfg.supervisor
        recent = sum(when - t < policy.worker_restart_window_seconds for t in slot.restarts)
        return policy.worker_restart_enabled and not slot.exhausted and recent < policy.worker_restart_max

    def _fault_state(self, slot, now, generation):
        # 只有仍有重试机会或新进程正在启动，才允许等待。不能用旧帧维持 OK。
        pending = slot.process is None or slot.reader is None
        if generation and slot.progress is not None and slot.progress[NG_GENERATION] == generation:
            reason = "进程中断前已检测到 NG"
        elif pending and not self._can_restart(slot, max(now, slot.restart_at)):
            reason = "自动重启已关闭或次数已用尽，请人工检查"
        elif slot.recovery_until and now >= slot.recovery_until:
            reason = "子进程恢复超时，请检查相机和运行日志"
        elif slot.recovery_until:
            return LineState(slot.line.line_id, False, False, time.time(), generation=generation,
                             updated_mono=now, recovering=True, reasons=["子进程自动恢复中，等待新检测结果"])
        else:
            reason = slot.fault
        return LineState(slot.line.line_id, False, False, time.time(), generation=generation,
                         updated_mono=now, reasons=[reason])

    def _dispose(self, slot):
        if slot.reader is not None:
            slot.reader.close()
            slot.reader = None
        if slot.process is not None:
            slot.process.join(timeout=0)
            slot.process.close()
            slot.process = None

    def _terminate_stuck_owner(self, name, operation, age):
        slot = self.slots[name]
        process = slot.process
        if process is None or not process.is_alive() or slot.stopping_reason:
            return
        slot.stopping_reason = f"worker native call stalled ({operation}, {age:.1f}s)"
        self._fault(slot, slot.stopping_reason, time.monotonic())
        process.terminate()  # EOF releases this grant; never unlock a live SDK call by timer.

    @staticmethod
    def _exit_reason(slot):
        phase, _ = read_progress(slot.progress)
        capture, _ = read_progress(slot.progress, 2)
        code = slot.process.exitcode
        issue = slot.stopping_reason or "worker exited"
        return (f"{issue} (exitcode={code}, hex=0x{code & 0xffffffff:08X}, "
                f"phase={phase_description(phase)}, capture={phase_description(capture)})")

    def poll(self, now, generation):
        """Returns (new results, active faults). Crash overrides every pending OK."""
        results, faults = [], {}
        if self.turns is not None:
            self.turns.expire(now, self.cfg.supervisor.mvs_call_watchdog_seconds, self._terminate_stuck_owner)
        for name, slot in self.slots.items():
            process = slot.process
            if process is not None and slot.reader is not None:
                try:
                    # 先读取已发送的判定，避免退出前最后一个 NG 被丢弃。
                    for _ in range(256):
                        if not slot.reader.poll():
                            break
                        state = slot.reader.recv()
                        if isinstance(state, LineState) and state.line_id == name:
                            if slot.stopping_reason and state.ok:
                                continue
                            if state.healthy and state.generation == generation:
                                if slot.fault:
                                    # 上次轮询还未到期，但第一条结果已经超过时限。
                                    if slot.recovery_until and state.updated_mono >= slot.recovery_until:
                                        results.append(self._fault_state(slot, state.updated_mono, generation))
                                    print(f'[Watchdog] {name} recovered; PLC NG latch unchanged', flush=True)
                                slot.fault = None
                                slot.recovery_until = 0.0
                            results.append(state)
                except (EOFError, OSError, ValueError) as exc:
                    slot.reader.close()
                    slot.reader = None
                    if process.is_alive():
                        self._fault(slot, slot.stopping_reason or f'worker IPC closed: {type(exc).__name__}',
                                    now, recoverable=not slot.stopping_reason)
            if process is not None and not process.is_alive():
                self._record_exit(slot, now)
            if slot.process is None and slot.fault and now >= slot.restart_at and not self.stop.is_set():
                policy = self.cfg.supervisor
                while slot.restarts and now - slot.restarts[0] >= policy.worker_restart_window_seconds:
                    slot.restarts.popleft()
                if not self._can_restart(slot, now):
                    if not slot.exhausted:
                        slot.exhausted = True
                        print(f'[Watchdog] {name}: restart disabled/limit reached; manual intervention required', flush=True)
                else:
                    slot.restarts.append(now)
                    try:
                        self._start(slot)
                    except Exception as exc:
                        self._fault(slot, f'worker restart failed: {exc}', now)
            if slot.fault is not None:
                faults[name] = self._fault_state(slot, now, generation)
        return results, faults

    def detail(self, name, now):
        slot = self.slots[name]
        if slot.progress is None:
            return ''
        phase, since = read_progress(slot.progress)
        alive = slot.process is not None and slot.process.is_alive()
        capture, capture_since = read_progress(slot.progress, 2)
        return (f' [worker={"alive" if alive else "dead"}, phase={phase_description(phase)}, '
                f'phase_age={max(0, now-since):.1f}s, capture={phase_description(capture)}, '
                f'capture_age={max(0, now-capture_since):.1f}s]')

    def close(self):
        self.stop.set()
        # Drain/discard small messages while workers exit; avoid blocking the sender.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(s.process is not None and s.process.is_alive() for s in self.slots.values()):
            for slot in self.slots.values():
                if slot.reader is not None:
                    try:
                        for _ in range(64):
                            if not slot.reader.poll(): break
                            slot.reader.recv()
                    except (EOFError, OSError, ValueError):
                        slot.reader.close(); slot.reader = None
            time.sleep(.05)
        for slot in self.slots.values():
            if slot.process is not None:
                if slot.process.is_alive():
                    slot.process.terminate()
                    slot.process.join(timeout=2)
                if slot.process.is_alive():
                    slot.process.kill(); slot.process.join(timeout=2)
                if not slot.process.is_alive():
                    self._dispose(slot)
