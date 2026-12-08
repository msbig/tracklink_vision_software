from __future__ import annotations

import queue
import json
import time
from collections.abc import Callable, Mapping

from .config import AppConfig
from .console_feed import LatestFile
from .plc import RESULT_IDLE, RESULT_LABEL, RESULT_NG, RESULT_OK
from .plc_io import PLCIOBridge
from .types import LineState
from .worker_progress import phase_description, read_progress


def decide_vision_result(
    *,
    permit: bool,
    hold_ng: bool,
    generation: int,
    permit_since: float,
    now: float,
    line_ids: tuple[str, ...],
    states: Mapping[str, LineState],
    state_timeout: float,
    first_result_timeout: float,
) -> tuple[int, bool, dict[str, str]]:
    """输出 0=空闲, 1=合格, 2=NG。NG 锁存由许可位上升沿或操作员手动复位解除。"""
    if not permit:
        paused = "PLC 允许位为 0 或通信不新鲜，检测暂停"
        return (
            RESULT_NG if hold_ng else RESULT_IDLE,
            hold_ng,
            {line_id: paused for line_id in line_ids},
        )

    reasons: dict[str, str] = {}
    ng = False
    waiting = False
    for line_id in line_ids:
        state = states.get(line_id)
        if state is None or state.generation != generation:
            if now - permit_since > first_result_timeout:
                ng = True
                reasons[line_id] = "允许检测后仍无新结果"
            else:
                waiting = True
                reasons[line_id] = "等待本轮新检测"
            continue
        age = now - state.updated_mono
        if not state.healthy:
            ng = True
            reasons[line_id] = "; ".join(state.reasons) or "worker unhealthy"
        elif state.updated_mono <= 0 or age > state_timeout:
            ng = True
            reasons[line_id] = f"状态超时 ({age:.2f}s)"
        elif state.waiting:
            waiting = True
            reasons[line_id] = "无有效目标，等待检测"
        elif not state.passed:
            ng = True
            reasons[line_id] = "; ".join(state.reasons) or "inspection NG"
        else:
            reasons[line_id] = "OK"

    if ng:
        return RESULT_NG, True, reasons
    if hold_ng:
        held = "NG 已锁存，等待复位"
        return RESULT_NG, True, {line_id: held for line_id in line_ids}
    if waiting:
        return RESULT_IDLE, False, reasons
    return RESULT_OK, False, reasons


class Supervisor:
    """视觉状态汇总线程。绝不调用会阻塞的 Snap7 API。"""

    def __init__(
        self, cfg: AppConfig, result_queue, stop_event, permit_event,
        inspect_generation, worker_watch=None, plc_bridge: PLCIOBridge | None = None, worker_manager=None,
    ):
        self.cfg = cfg
        self.active_lines = cfg.active_lines
        self.line_ids = tuple(line.line_id for line in self.active_lines)
        self.result_queue = result_queue
        self.stop_event = stop_event
        self.permit_event = permit_event
        self.inspect_generation = inspect_generation
        self.worker_watch = worker_watch or {}
        self.worker_manager = worker_manager
        self.states: dict[str, LineState] = {}
        self.plc = plc_bridge or PLCIOBridge(cfg.plc, cfg.supervisor)
        self.permit = False                   # 上次被确认的真实 PLC 允许值
        self.link_ok = False
        self.last_epoch = -1
        self.last_rise_count = 0
        self.permit_since = time.monotonic()
        self.generation = 0
        self.hold_ng = False
        self.permit_event.clear()
        self.inspect_generation.value = 0

    def _accept_state(self, state: LineState) -> None:
        if not isinstance(state, LineState) or state.line_id not in self.line_ids:
            return
        if state.generation != self.generation:
            return
        # Every NG in this generation latches, even if a newer OK is queued.
        if self.link_ok and self.permit and (not state.healthy or (not state.passed and not state.waiting)):
            self.hold_ng = True
        previous = self.states.get(state.line_id)
        if previous is None or (state.generation, state.updated_mono) >= (previous.generation, previous.updated_mono):
            self.states[state.line_id] = state

    def _drain_queue(self) -> None:
        if self.result_queue is None:
            return
        while True:
            try:
                state = self.result_queue.get_nowait()
            except queue.Empty:
                break
            self._accept_state(state)

    def _poll_workers(self, now):
        if self.worker_manager is None:
            return
        results, faults = self.worker_manager.poll(now, self.generation)
        for state in results:
            previous = self.states.get(state.line_id)
            if (state.healthy and state.generation == self.generation and state.line_id not in faults
                    and previous is not None and not previous.healthy
                    and any(reason.startswith("worker ") for reason in previous.reasons)):
                self.states.pop(state.line_id)  # recovery supersedes synthetic watchdog state
            self._accept_state(state)
        for line_id, reason in faults.items():
            self.states[line_id] = LineState(line_id, False, False, time.time(),
                generation=self.generation, updated_mono=now, reasons=[reason])

    def _new_generation(self, now: float, reset_ng: bool) -> None:
        if reset_ng:
            self.hold_ng = False
        self.generation += 1
        self.inspect_generation.value = self.generation
        self.states.clear()
        self.permit_since = now
        print(
            f"[Supervisor] new inspection generation={self.generation} "
            f"(reset_NG={int(reset_ng)})",
            flush=True,
        )

    def _refresh_permit(self, now: float) -> tuple[bool, int]:
        status = self.plc.snapshot()
        fresh = (
            status.online and
            (not self.cfg.supervisor.enable_plc or
             (status.permit_at > 0 and now - status.permit_at <= self.cfg.supervisor.permit_stale_seconds))
        )
        if not fresh:
            self.link_ok = False
            self.permit_event.clear()
            return False, status.epoch

        recovered_after_stale = not self.link_ok
        self.link_ok = True
        confirmed_rise = status.rise_count > self.last_rise_count
        self.last_rise_count = status.rise_count
        if status.epoch != self.last_epoch or recovered_after_stale:
            prior_permit = self.permit
            self.last_epoch = status.epoch
            self.permit = status.permit
            if not status.permit:
                self.permit_event.clear()
            else:
                # 原本 low->high 是真实复位。true->(通信中断)->true 只是重连，
                # 要求新帧，但绝不能把它当作 PLC 的复位边沿清除 NG。
                self._new_generation(now, reset_ng=confirmed_rise or not prior_permit)
                self.permit_event.set()
        else:
            if status.permit:
                self.permit_event.set()
            else:
                self.permit_event.clear()
        return self.permit and self.link_ok, status.epoch

    def _add_worker_failures(self, now: float) -> None:
        for line_id, (process, progress) in self.worker_watch.items():
            if process.is_alive():
                continue
            prior = self.states.get(line_id)
            if prior is not None and not prior.healthy and "worker exited" in " ".join(prior.reasons):
                continue
            reason = f"worker exited (exitcode={process.exitcode})"
            self.states[line_id] = LineState(
                line_id=line_id, passed=False, healthy=False, updated_at=time.time(),
                generation=self.generation, updated_mono=now, reasons=[reason],
            )
            print(f"[Supervisor] {line_id}: {reason}", flush=True)

    def _worker_detail(self, line_id: str, now: float) -> str:
        if self.worker_manager is not None:
            return self.worker_manager.detail(line_id, now)
        watched = self.worker_watch.get(line_id)
        if watched is None:
            return ""
        process, progress = watched
        phase, since = read_progress(progress)
        age = max(0.0, now - since) if since else 0.0
        return f" [worker={'alive' if process.is_alive() else 'dead'}, phase={phase_description(phase)}, phase_age={age:.1f}s]"

    def _announce_map(self) -> None:
        p = self.cfg.plc
        print(
            f"[Supervisor] PLC DB{p.db_number} result=DBB{p.result_byte_offset}"
            f"(0空闲/1合格/2NG) heartbeat=DBB{p.heartbeat_byte_offset} "
            f"permit=DBB{p.permit_byte_offset}(仅1为允许)",
            flush=True,
        )
        if self.cfg.supervisor.enable_plc:
            print("[Supervisor] 独立 PLC IO 线程，S7 请求不阻塞视觉监督", flush=True)

    def _line_state(self, state: LineState | None, permit: bool, now: float) -> str:
        """单路当前状态（不含整机 NG 锁存）：paused/waiting/fault/timeout/ng/ok。"""
        if not permit:
            return "paused"
        if state is None or state.generation != self.generation:
            if now - self.permit_since > self.cfg.supervisor.first_result_timeout_seconds:
                return "timeout"
            return "waiting"
        if not state.healthy:
            return "fault"
        if state.updated_mono <= 0 or now - state.updated_mono > self.cfg.supervisor.state_timeout_seconds:
            return "timeout"
        if state.waiting:
            return "waiting"
        return "ok" if state.passed else "ng"

    @staticmethod
    def _summary_key(permit: bool, result: int, reasons: dict[str, str]):
        # 超时秒数不断增加不应导致重复刷屏。
        def normalize(reason: str) -> str:
            return "状态超时" if reason.startswith("状态超时") else reason
        return permit, result, tuple(sorted((key, normalize(value)) for key, value in reasons.items()))

    def run(self, stop_requested: Callable[[], bool] | None = None) -> None:
        self._announce_map()
        self.plc.start()
        previous_summary = None
        feed = LatestFile("status.json", lambda data: json.dumps(data).encode())
        last_print = 0.0
        try:
            while not self.stop_event.is_set() and not (stop_requested and stop_requested()):
                now = time.monotonic()
                effective_permit, epoch = self._refresh_permit(now)
                if self.plc.take_operator_resets():
                    self._new_generation(now, reset_ng=True)
                    print("[Supervisor] operator reset NG latch", flush=True)
                self._drain_queue()
                self._add_worker_failures(now)
                self._poll_workers(now)
                now = time.monotonic()
                result, self.hold_ng, reasons = decide_vision_result(
                    permit=effective_permit,
                    hold_ng=self.hold_ng,
                    generation=self.generation,
                    permit_since=self.permit_since,
                    now=now,
                    line_ids=self.line_ids,
                    states=self.states,
                    state_timeout=self.cfg.supervisor.state_timeout_seconds,
                    first_result_timeout=self.cfg.supervisor.first_result_timeout_seconds,
                )
                if not self.link_ok:
                    status = self.plc.snapshot()
                    extra = f" ({status.last_operation}: {status.last_error})" if status.last_error else ""
                    reasons = {line: f"PLC 通信中断/许可过期，检测暂停{extra}" for line in self.line_ids}

                # 始终只发布最新目标；PLC IO 线程用 epoch 二次守门。
                self.plc.publish_result(result, epoch=epoch, hold_ng=self.hold_ng)
                if feed.enabled:
                    lines = []
                    for line in self.active_lines:
                        state = self.states.get(line.line_id)
                        fresh = (effective_permit and state and state.healthy and
                                 now - state.updated_mono <= self.cfg.supervisor.state_timeout_seconds)
                        lines.append(dict(id=line.line_id, label=line.inspection.expected_label,
                                          reason=reasons.get(line.line_id, ""),
                                          state=self._line_state(state, effective_permit, now),
                                          frame=state.frame_id if fresh else None,
                                          stamp=state.updated_at if fresh else None,
                                          ms=round(state.inference_ms, 1) if fresh else None,
                                          detections=state.detection_count if fresh else None))
                    plc_status = self.plc.snapshot()
                    feed.offer(dict(mode="live", time=time.time(), generation=self.generation,
                                    result=("IDLE", "OK", "NG")[result], lines=lines,
                                    plc=self.cfg.supervisor.enable_plc, permit=effective_permit,
                                    hold_ng=self.hold_ng, link_ok=self.link_ok,
                                    plc_link=dict(
                                        online=plc_status.online, permit=plc_status.permit,
                                        heartbeat=plc_status.heartbeat,
                                        heartbeat_age=(round(now - plc_status.heartbeat_at, 1)
                                                       if plc_status.heartbeat_at else None),
                                        last_result=plc_status.last_result,
                                        last_error=plc_status.last_error,
                                        reconnects=plc_status.reconnects)))

                summary = self._summary_key(effective_permit, result, reasons)
                if summary != previous_summary or now - last_print >= 10.0:
                    detail = " | ".join(
                        f"{line}: {reason}" + (
                            self._worker_detail(line, now) if reason.startswith("状态超时") or
                            "无新结果" in reason or "worker " in reason else ""
                        ) for line, reason in reasons.items()
                    )
                    print(
                        f"[Supervisor] PERMIT={int(effective_permit)} "
                        f"RESULT={result}({RESULT_LABEL[result]}) | {detail}",
                        flush=True,
                    )
                    previous_summary = summary
                    last_print = now
                self.stop_event.wait(self.cfg.supervisor.loop_interval_seconds)
        finally:
            self.permit_event.clear()
            # 停机写 0/2，不得让 PLC 保留上一个 OK；具体写入由 PLC IO 线程完成。
            self.plc.publish_result(
                RESULT_NG if self.hold_ng else RESULT_IDLE,
                epoch=-1,
                hold_ng=self.hold_ng,
            )
            self.plc.stop()
