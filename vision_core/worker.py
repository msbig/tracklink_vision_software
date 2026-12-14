from __future__ import annotations

import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
import traceback

from .config import LineConfig
from .frame_stream import FrameStream
from .types import LineState
from .worker_progress import NG_GENERATION, native_trace, update_progress


def _publish(channel, state: LineState) -> None:
    # A dedicated pipe per worker. No silent dropping of transient NG results.
    channel.send(state)


def _redirect_console(line_id: str) -> None:
    # spawn 子进程不继承父进程的管道/文件句柄，由操作台指定目录时各路写自己的日志文件。
    folder = os.environ.get("VISION_LOG_DIR")
    if folder:
        stream = open(Path(folder) / f"{line_id}.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = stream


class ResultLog:
    """每次判定追加一行 JSON，供操作台统计和追溯。"""

    def __init__(self, line_id: str):
        folder = os.environ.get("VISION_LOG_DIR")
        self.file = None
        if folder:
            self.file = open(Path(folder) / f"{line_id}.results.jsonl", "a", encoding="utf-8", buffering=1)

    def write(self, record: dict) -> None:
        if self.file is not None:
            self.file.write(json.dumps(record, ensure_ascii=False) + "\n")


def camera_worker_main(line, base_dir, result_queue, stop_event,
                       permit_event, inspect_generation, progress=None, turn_connection=None):
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Parent handles console Ctrl+C.
    _redirect_console(line.line_id)
    try:
        with native_trace(base_dir, line.line_id):
            _run_worker(line, base_dir, result_queue, stop_event, permit_event, inspect_generation,
                        progress, turn_connection)
    finally:
        result_queue.close()
        if turn_connection is not None:
            turn_connection.close()


def _run_worker(line: LineConfig, base_dir: str, result_queue, stop_event,
                permit_event, inspect_generation, progress=None, turn_connection=None):
    import cv2
    from .console_feed import LatestFile
    from . import preview

    result_feed = LatestFile(f"{line.line_id}.result", lambda item: preview.encode(*item))
    live_feed = LatestFile(f"{line.line_id}.live", lambda item: preview.encode(*item))
    live_interval = float(os.environ.get("VISION_LIVE_INTERVAL", "1.0"))
    last_live = 0.0
    records = ResultLog(line.line_id)
    from .camera import create_camera
    from .detector import YoloObbDetector
    from .inspection import inspect_track_links
    from .visualization import draw_inspection_result, save_image
    base_dir_path = Path(base_dir)
    camera_name = line.camera.ip if line.camera.backend.lower() == "mvs" else line.camera.backend
    if line.inspection.maximum_overlap_px is None:
        overlap_text = f">={line.inspection.minimum_overlap_px:g}px"
    else:
        overlap_text = (
            f"{line.inspection.minimum_overlap_px:g}px~{line.inspection.maximum_overlap_px:g}px"
        )
    print(
        f"[{line.line_id}] worker started, pid={os.getpid()}, camera={camera_name}, "
        f"expected={line.inspection.expected_label}, overlap={overlap_text}",
        flush=True,
    )

    # 模型只加载一次；连续采图循环中重复复用。
    cv2.setNumThreads(1)
    update_progress(progress, 1)
    detector = YoloObbDetector(line.model, base_dir_path)
    frame_id = 0
    last_inference_started = 0.0
    inspection_enabled = False
    generation = 0
    minimum_interval = 0.0 if line.runtime.max_inference_fps <= 0 else 1.0 / line.runtime.max_inference_fps

    def active_generation():
        # The supervisor increments the epoch before enabling the next round.
        return int(inspect_generation.value) if permit_event.is_set() else None

    result_lock = threading.Lock()

    def report_failure(exc):
        if stop_event.is_set():
            return
        reason = f"{type(exc).__name__}: {exc}"
        with result_lock:
            _publish(result_queue, LineState(
                line.line_id, False, False, time.time(), frame_id=frame_id,
                generation=int(inspect_generation.value), updated_mono=time.monotonic(),
                reasons=[reason],
            ))
        print(f"[{line.line_id}] worker/camera error: {reason}", flush=True)

    is_mvs = line.camera.backend.lower() == "mvs"
    while not stop_event.is_set():
        camera = create_camera(line.camera)
        if is_mvs:
            camera.turn_connection = turn_connection
            camera.phase_callback = lambda phase: update_progress(progress, phase, 2)
        stream = FrameStream(camera, stop_event, active_generation, line.line_id,
                             threaded=is_mvs, on_failure=report_failure)
        try:
            update_progress(progress, 2)
            with stream:
                while not stop_event.is_set():
                    update_progress(progress, 3)
                    packet = stream.read()
                    if packet is None:
                        break
                    if live_feed.enabled and packet.received_mono - last_live >= live_interval:
                        last_live = packet.received_mono
                        small, _ = preview.shrink(packet.image, preview.LIVE_MAX_SIDE)
                        live_feed.offer((dict(stamp=time.time(), permit=permit_event.is_set()), small))
                    if not permit_event.is_set():
                        update_progress(progress, 4)
                        if inspection_enabled:
                            print(f"[{line.line_id}] PLC permit off, inspection paused", flush=True)
                            inspection_enabled = False
                        continue
                    if packet.generation is None or active_generation() != packet.generation:
                        continue
                    if not inspection_enabled or generation != packet.generation:
                        print(f"[{line.line_id}] PLC permit on, inspection resumed", flush=True)
                        inspection_enabled = True
                        last_inference_started = 0.0
                        generation = packet.generation

                    now_mono = time.monotonic()
                    if minimum_interval > 0 and (now_mono - last_inference_started) < minimum_interval:
                        continue
                    last_inference_started = now_mono
                    frame_id += 1
                    update_progress(progress, 5)
                    t0 = time.perf_counter()
                    prediction, detections = detector.detect(packet.image)
                    inspection = inspect_track_links(detections, line.inspection, prediction.names)
                    inference_ms = (time.perf_counter() - t0) * 1000.0
                    # 推理期间 PLC 可能关许可或开始下一代：旧帧不能算本轮结果。
                    current_generation = active_generation()
                    if stop_event.is_set() or current_generation != generation:
                        print(
                            f"[{line.line_id}] discarded stale frame={frame_id} "
                            f"gen={generation}, current_gen={current_generation}",
                            flush=True,
                        )
                        continue
                    update_progress(progress, 6)

                    empty = not detections
                    waiting = empty and line.runtime.empty_frame_policy == "idle"
                    if empty and line.runtime.empty_frame_policy == "ng":
                        inspection.add_reason("No target detected")
                    if not inspection.passed and not waiting and progress is not None:
                        progress[NG_GENERATION] = generation
                    state = LineState(
                        line_id=line.line_id,
                        passed=inspection.passed,
                        healthy=True,
                        updated_at=time.time(),
                        frame_id=frame_id,
                        detection_count=len(detections),
                        inference_ms=inference_ms,
                        generation=generation,
                        # 按结果写出时刻计时。第一帧会把加载模型的时间算进推理，
                        # 若改用取图时刻，结果刚公布就会被 10 秒状态超时判成停更。
                        updated_mono=time.monotonic(),
                        reasons=list(inspection.reasons),
                        waiting=waiting,
                    )
                    with result_lock:
                        stream.check_health()
                        _publish(result_queue, state)
                    verdict = "idle" if waiting else ("ok" if inspection.passed else "ng")
                    if result_feed.enabled:
                        small, scale = preview.shrink(packet.image, preview.RESULT_MAX_SIDE)
                        result_feed.offer((dict(
                            stamp=state.updated_at, frame=frame_id, generation=generation,
                            verdict=verdict, reasons=list(inspection.reasons),
                            inference_ms=round(inference_ms, 1), grab_ms=round(packet.grab_ms, 1),
                            expected=inspection.expected_label,
                            **preview.overlay(detections, inspection, prediction.names, scale),
                        ), small))
                    print(
                        f"[{line.line_id}] frame={frame_id} gen={generation} "
                        f"{'IDLE' if waiting else ('OK' if inspection.passed else 'NG')} "
                        f"grab={packet.grab_ms:.1f}ms inference={inference_ms:.1f}ms "
                        f"frame_age={(time.monotonic() - packet.received_mono):.2f}s "
                        f"detections={len(detections)} "
                        f"slot_overwrites={stream.overwritten} {packet.diagnostics}",
                        flush=True,
                    )

                    ng_image = None
                    if line.runtime.show_window or (line.runtime.save_ng_images and not inspection.passed):
                        update_progress(progress, 14)
                        annotated = prediction.plot()
                        annotated = draw_inspection_result(annotated, detections, inspection, line.inspection)

                        if line.runtime.save_ng_images and not inspection.passed:
                            out_dir = Path(line.runtime.ng_output_dir)
                            if not out_dir.is_absolute():
                                out_dir = base_dir_path / out_dir
                            stamp = time.strftime("%Y%m%d_%H%M%S")
                            ng_path = out_dir / f"{line.line_id}_{stamp}_{frame_id}.jpg"
                            try:
                                save_image(ng_path, annotated)
                                ng_image = str(ng_path)
                            except OSError as exc:
                                print(f"[{line.line_id}] NG image not saved: {exc}", flush=True)

                        if line.runtime.show_window:
                            cv2.imshow(line.line_id, annotated)
                            if cv2.waitKey(1) & 0xFF == 27:
                                stop_event.set()
                                break

                    records.write(dict(
                        time=state.updated_at, line=line.line_id, frame=frame_id, generation=generation,
                        verdict=verdict, detections=len(detections), inference_ms=round(inference_ms, 1),
                        reasons=list(inspection.reasons), image=ng_image,
                    ))

        except Exception as exc:
            update_progress(progress, 7)
            if stop_event.is_set():
                break
            if not stream.failed_with(exc):
                report_failure(exc)
            traceback.print_exc()
            inspection_enabled = False
        finally:
            if line.runtime.show_window:
                try:
                    cv2.destroyWindow(line.line_id)
                except Exception:
                    pass
        update_progress(progress, 7)
        if stop_event.wait(line.camera.reconnect_seconds):
            break

    update_progress(progress, 8)
    print(f"[{line.line_id}] worker stopped", flush=True)
