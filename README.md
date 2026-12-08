# 链轨视觉检测系统（现场操作台）

FastAPI + React 的现场软件。检测核心在 `vision_core/`（海康 MVS 双路链轨检测）。工程师在浏览器里配置参数、抓拍试检测、启动检测，并在监控页查看实时判定。

## 启动

双击 `启动检测软件.bat`，或在 PowerShell 中运行：

```powershell
.\start.ps1                                    # 自动查找 yolo_env 的 python.exe
.\start.ps1 -Python D:\...\envs\yolo_env\python.exe -Port 8765
.\start.ps1 -Listen 0.0.0.0                    # 允许局域网其他电脑查看
.\start.ps1 -Build                             # 修改前端后重新构建
```

脚本会启动服务并用 Edge 应用窗口打开 http://127.0.0.1:8765 。关闭控制台窗口或按 Ctrl+C，会先停止检测（向 PLC 写安全值、释放相机），然后退出。依赖见 `backend/requirements.txt`（现场 yolo_env 已具备）。只有修改前端时才需要 Node.js。

## 使用流程

1. **参数配置页**：按工位设置相机 IP、目标标签（从模型类别中选择）、置信度、水平方向重叠阈值、检测频率、无目标时的判定和 NG 图片保存。图像按相机原图使用，不做旋转；重叠只沿水平方向计算。PLC 卡片可以开关联动，并支持只读的连接测试。不常改的参数收在「高级参数」中，内部时序参数不在界面上显示，保留在 `data/settings.json` 中。
2. 右侧「抓拍画面 / 抓拍并试检测」使用表单中尚未保存的参数，从相机取一帧并执行一次推理，用于现场调整阈值。原图按次保存到 `data/snapshots/<工位>/`，试检测同时保存带框结果图。
3. 点击「保存并启动检测」进入**检测监控页**。监控页显示整机判定、PLC 状态、NG 锁存，以及每路的检测结果帧（带 OBB 框和重叠量标注）和实时画面，并有统计、NG 记录（可查看已保存的 NG 图片）、状态变化和运行日志。
4. NG 锁存可以在监控页手动复位。PLC 联动时，许可位下降再上升也会复位。工件仍不合格时，新的一轮检测会再次锁存。

## 工程结构

| 目录 | 说明 |
| --- | --- |
| `vision_core/` | 检测核心。判定逻辑在 `inspection.py`、`worker.py`、`supervisor.py`。操作台增加了 `runner.py`（受控入口）、`snapshot.py`（单帧抓拍/试检测）、`preview.py`（预览图与叠加数据），以及图片文件夹回放相机（`camera.backend = "images"`） |
| `backend/` | FastAPI：配置读写与校验（`settings_store.py`）、检测进程生命周期与数据汇总（`runtime.py`）、抓拍/PLC 测试（`tools.py`）、接口（`main.py`，文档见 /docs） |
| `frontend/` | React + TypeScript：`pages/ConfigPage.tsx`、`pages/MonitorPage.tsx` |
| `models/` | 模型文件，配置页可从中选择 |
| `data/` | 运行数据：`settings.json` 配置、`logs/sessions/<时间>/`（每次运行的日志、逐帧判定记录 `*.results.jsonl`、配置快照）、`ng/` NG 图片、`replay/` 回放样例图 |

## 运行架构

- 检测进程（`python -m vision_core.runner`）是 Web 服务的子进程，运行在隐藏控制台中。浏览器关闭或刷新不影响检测。Web 服务退出或崩溃时，检测进程的标准输入管道会断开，检测进程据此优雅停止，不会遗留占用相机的进程。
- 检测进程通过 `data/runtime/feed` 中的最新值文件发布状态和缩小后的预览图，各路 worker 写各自的日志文件。服务端汇总这些文件，经 WebSocket 推送给页面。原始大图不会经过 Web 服务。
- 相机是独占访问的，检测运行期间不能抓拍。启动前请关闭 MVS 客户端。

## 无相机调试

在「高级参数 → 相机类型」中选择「图片文件夹回放」，文件夹填 `data/replay/line1`（或 `line2`），即可在没有相机和 PLC 的电脑上跑完整流程。`data/replay` 中是从 11-24 现场采集复制的样例图，可以删除。
