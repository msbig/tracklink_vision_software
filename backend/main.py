"""链轨视觉检测操作台：python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import settings_store as store
from . import tools
from .runtime import SESSIONS, RuntimeController

runtime = RuntimeController()


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await asyncio.to_thread(runtime.shutdown)


app = FastAPI(title="链轨视觉检测操作台", lifespan=lifespan)


def _require_stopped(action: str) -> None:
    if runtime.active:
        raise HTTPException(409, f"检测运行中，不能{action}。请先停止检测。")


def _local_only(request: Request) -> None:
    if request.client and request.client.host not in ("127.0.0.1", "::1", "localhost"):
        raise HTTPException(403, "仅允许在工控机本机操作。")


# ---------------------------------------------------------------- settings
@app.get("/api/settings")
def get_settings():
    settings = store.load_settings()
    return dict(settings=settings, saved=store.SETTINGS_FILE.is_file(), meta=_settings_meta(settings))


def _settings_meta(settings: dict[str, Any]) -> dict[str, Any]:
    paths = set(store.list_models())
    paths.update(line.get("model", {}).get("path") for line in settings.get("lines", []) if line.get("model"))
    return dict(models=sorted(p for p in paths if p),
                classes={p: store.model_classes(p) for p in paths if p})


@app.post("/api/settings/validate")
def validate_settings(settings: dict = Body(...)):
    errors, warnings = store.validate(settings)
    return dict(ok=not errors, errors=errors, warnings=warnings, meta=_settings_meta(settings))


@app.put("/api/settings")
def save_settings(settings: dict = Body(...)):
    _require_stopped("修改配置")
    errors, warnings = store.validate(settings)
    if errors:
        return dict(ok=False, errors=errors, warnings=warnings)
    store.save_settings(settings)
    return dict(ok=True, errors=[], warnings=warnings)


@app.get("/api/settings/default")
def factory_settings():
    return dict(settings=store.default_settings())


# ---------------------------------------------------------------- runtime
@app.post("/api/runtime/start")
def start_runtime(settings: dict | None = Body(None)):
    _require_stopped("重复启动")
    if tools.camera_busy():
        raise HTTPException(409, "相机正在抓拍测试，请稍后再启动。")
    settings = settings or store.load_settings()
    errors, warnings = store.validate(settings)
    if errors:
        return dict(ok=False, errors=errors, warnings=warnings)
    store.save_settings(settings)
    try:
        runtime.start(settings)
    except (OSError, RuntimeError) as exc:
        raise HTTPException(500, f"启动失败：{exc}") from exc
    return dict(ok=True, errors=[], warnings=warnings)


@app.post("/api/runtime/stop")
def stop_runtime():
    runtime.stop()
    return dict(ok=True)


@app.post("/api/runtime/reset-ng")
def reset_ng():
    try:
        runtime.reset_ng()
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return dict(ok=True)


@app.get("/api/runtime")
def runtime_snapshot():
    return runtime.snapshot()


@app.get("/api/logs")
def logs(after: int = 0, limit: int = 300):
    return runtime.logs_after(after, min(limit, 3000))


@app.get("/api/frames/{line_id}/{kind}")
def frame(line_id: str, kind: str, stamp: float | None = None):
    if kind not in ("result", "live"):
        raise HTTPException(404)
    jpeg = runtime.frame(line_id, kind, stamp)
    if jpeg is None:
        raise HTTPException(404, "画面不可用")
    return Response(jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/api/records/image")
def record_image(path: str):
    target = Path(path)
    if not target.is_file() or not runtime.allowed_image(target):
        raise HTTPException(404, "图片不存在")
    return FileResponse(target, headers={"Cache-Control": "no-store"})


@app.websocket("/ws")
async def stream(ws: WebSocket):
    await ws.accept()
    version, log_seq, last_sent = -1, 0, 0.0
    loop = asyncio.get_running_loop()
    try:
        while True:
            now = loop.time()
            if runtime.version != version or now - last_sent >= 2.0:
                version = runtime.version
                payload = await asyncio.to_thread(runtime.snapshot)
                new_logs = runtime.logs_after(log_seq)
                if new_logs:
                    log_seq = new_logs[-1]["seq"]
                payload["logs"] = new_logs
                await ws.send_json(payload)
                last_sent = now
            await asyncio.sleep(0.3)
    except (WebSocketDisconnect, RuntimeError):
        pass


# ---------------------------------------------------------------- tools
@app.post("/api/tools/snapshot")
async def snapshot(body: dict = Body(...)):
    _require_stopped("抓拍（相机被检测进程独占）")
    try:
        return await asyncio.to_thread(tools.snapshot, body["settings"], body["line_id"], bool(body.get("detect")))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/tools/plc-test")
async def plc_test(plc: dict = Body(...)):
    try:
        return await asyncio.wait_for(asyncio.to_thread(tools.plc_test, plc), timeout=15)
    except asyncio.TimeoutError:
        raise HTTPException(400, "PLC 连接超时，请检查 IP、网线与 PLC 的 PUT/GET 访问权限。") from None
    except (RuntimeError, KeyError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/tools/open-folder")
def open_folder(request: Request, body: dict = Body(...)):
    _local_only(request)
    folders = {"logs": SESSIONS, "ng": store.DATA / "ng", "data": store.DATA,
               "snapshots": store.DATA / "snapshots"}
    which = body.get("which")
    if which == "session" and runtime.session_dir is not None:
        target = runtime.session_dir
    elif which in folders:
        target = folders[which]
    else:
        raise HTTPException(400, "未知目录")
    tools.open_folder(target)
    return dict(ok=True)


dist = store.ROOT / "frontend" / "dist"
if dist.is_dir():
    app.mount("/", StaticFiles(directory=dist, html=True), name="console")
