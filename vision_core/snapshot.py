"""配置页的单帧抓拍/试检测：python -m vision_core.snapshot --config X --line line1 --out F [--detect]

在独立进程中打开相机取一帧（可选执行一次推理与判定），按 preview 格式写入 --out 后退出。
相机为独占访问，检测运行期间不能使用。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from .config import load_config, validate_live_cameras


def grab(camera, timeout_s: float):
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return camera.read()
        except TimeoutError:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{timeout_s:.0f} 秒内未取得图像，请检查相机触发模式、曝光与网络") from None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--line", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--save-dir", default="", help="按次保存原图（以及试检测结果图）的目录")
    parser.add_argument("--detect", action="store_true")
    args = parser.parse_args()

    import cv2
    from . import preview
    from .camera import create_camera

    try:
        cfg = load_config(args.config, live=False)
        line = next((item for item in cfg.lines if item.line_id == args.line), None)
        if line is None:
            raise ValueError(f"配置中没有工位 {args.line}")
        validate_live_cameras((line,))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"配置错误 — {exc}", file=sys.stderr, flush=True)
        return 2

    cv2.setNumThreads(2)
    t0 = time.perf_counter()
    camera = create_camera(line.camera)
    try:
        camera.open()
        frame = grab(camera, max(5.0, line.camera.grab_timeout_ms / 1000 * 5))
    except Exception as exc:
        print(f"相机取图失败 — {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 3
    finally:
        try:
            camera.close()
        except Exception:
            pass
    grab_ms = (time.perf_counter() - t0) * 1000
    height, width = frame.shape[:2]
    meta = dict(stamp=time.time(), source_width=width, source_height=height,
                grab_ms=round(grab_ms, 1), detected=False)
    saved: list[str] = []
    save_dir = Path(args.save_dir) if args.save_dir else None
    stamp = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time() * 1000) % 1000:03d}"
    if save_dir is not None:
        from .visualization import save_image

        raw_path = save_dir / f"{stamp}_raw.jpg"
        try:
            save_image(raw_path, frame)
        except OSError as exc:
            print(f"保存原图失败 — {exc}", file=sys.stderr, flush=True)
            return 5
        saved.append(str(raw_path))
        meta["saved_raw"] = str(raw_path)

    small, scale = preview.shrink(frame, preview.RESULT_MAX_SIDE)
    if args.detect:
        try:
            from .detector import YoloObbDetector
            from .inspection import inspect_track_links

            detector = YoloObbDetector(line.model, cfg.base_dir)
            t1 = time.perf_counter()
            prediction, detections = detector.detect(frame)
            inspection = inspect_track_links(detections, line.inspection, prediction.names)
            inference_ms = (time.perf_counter() - t1) * 1000
        except Exception as exc:
            print(f"推理失败 — {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            return 4
        if save_dir is not None:
            from .visualization import draw_inspection_result, save_image

            annotated = draw_inspection_result(prediction.plot(), detections, inspection, line.inspection)
            result_path = save_dir / f"{stamp}_result.jpg"
            try:
                save_image(result_path, annotated)
            except OSError as exc:
                print(f"保存结果图失败 — {exc}", file=sys.stderr, flush=True)
                return 5
            saved.append(str(result_path))
            meta["saved_result"] = str(result_path)
        empty = not detections
        if empty and line.runtime.empty_frame_policy == "ng":
            inspection.add_reason("No target detected")
        waiting = empty and line.runtime.empty_frame_policy == "idle"
        meta.update(
            detected=True,
            verdict="idle" if waiting else ("ok" if inspection.passed else "ng"),
            reasons=list(inspection.reasons), expected=inspection.expected_label,
            inference_ms=round(inference_ms, 1), classes=prediction.names,
            **preview.overlay(detections, inspection, prediction.names, scale),
        )

    if saved:
        meta["saved"] = saved
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(preview.encode(meta, small))
    print(f"snapshot ok {width}x{height}" + (f" saved={len(saved)}" if saved else ""), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
