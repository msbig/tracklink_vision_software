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

## 一键发布 Windows 版

在 IDE 中直接运行根目录的 [release.py](release.py)，无需填写参数。看到「发布成功」后，将控制台给出的 `releases/链轨节视觉检测软件_v1.1.0_日期_时间.zip` 发给接收方即可。重复运行保留历史包。版本号可改脚本顶部的 `VERSION`，也可单次指定 `python release.py --version 1.1.1`。

- **开发机**需要 Windows x64、Python 3.10 x64 的 `yolo_env`、`backend/requirements.txt` 中的运行依赖、setuptools、Visual Studio C++ 桌面开发工具和 Node.js。建议在 IDE 选用该解释器，也可用 `VISION_PYTHON` 指定 python.exe。首次缺少 Cython 或 PyInstaller 时脚本会通过 pip 安装到项目内的 `.release-tools/`，缺少 Vite 时执行 `npm ci`，此时需要网络或本地缓存。
- 脚本依次执行自动化测试、前端构建、检测核心和后端编译、启动器打包及解压校验。失败时停止，不覆盖已发布的 ZIP。发布使用当前工作目录中的源码和 `models/`，配置取自 `backend/default_settings.json`，PLC 联动默认关闭。开发机的 `data/`、历史日志和图片不随包发送。
- **接收方**需完整解压，按包内「现场使用说明.txt」准备 Python 3.10 x64 环境和相机 SDK，双击「链轨节视觉检测软件.exe」。包中已含前端，无需 Node.js 或编译工具。升级时先停止旧版并备份现场配置，在新目录验证后切换。

## 使用流程

1. **参数配置页**：按工位设置相机 IP、目标标签（从模型类别中选择）、置信度、水平方向重叠阈值、检测频率、无目标时的判定和 NG 图片保存。图像按相机原图使用，不做旋转；重叠只沿水平方向计算。PLC 卡片可以开关联动，并支持只读的连接测试。不常改的参数收在「高级参数」中，内部时序参数不在界面上显示，保留在 `data/settings.json` 中。
2. 右侧「抓拍画面 / 抓拍并试检测」使用表单中尚未保存的参数，从相机取一帧并执行一次推理，用于现场调整阈值。原图按次保存到 `data/snapshots/<工位>/`，试检测同时保存带框结果图。
3. 点击「保存并启动检测」进入**检测监控页**。监控页显示整机判定、PLC 状态、NG 锁存，以及每路的检测结果帧（带 OBB 框和重叠量标注）和实时画面，并有统计、NG 记录（可查看已保存的 NG 图片）、状态变化和运行日志。
4. NG 锁存可以在监控页手动复位。PLC 联动时，许可位下降再上升也会复位。工件仍不合格时，新的一轮检测会再次锁存。

## 子进程自动恢复

在「站点与容错 → 判定时限与自动恢复」中设置「子进程恢复时限」。对应 `data/settings.json` 的 `supervisor.worker_recovery_seconds`，旧配置未填写时按 12 秒处理，设为 0 恢复立即锁存的行为。

- 结果管道断开、Windows 子进程以 `0xC0000005` 或 `0xC0000409` 退出时，后台自动恢复。监控页按「待检测」显示，有画面时保留上一帧并标明时间，收到新画面前隐藏旧判定和标注。进程断开、重启和恢复的详细记录可在「运行日志 → 打开本次日志目录」中查看。
- 恢复时限从首次发现故障开始，含重启延时和加载模型的时间。连续重启且没有新结果时，截止时间不变。
- 检测许可有效且没有其他故障或已锁存 NG 时，恢复期间输出 0（等待）。中断期间没有检测覆盖，只有所有启用工位都有本轮有效合格结果后才输出 1。空画面仍按各工位的无目标策略处理。
- 任一工位实际检测到 NG、恢复超时、重启关闭或次数用尽、进程启动失败、相机报错、SDK 调用卡死、其他退出码仍按故障或不合格处理，输出 2 并锁存。自动重启不会复位已锁存的 NG。
- 现场联动前请核对 PLC 对 0 的处理。允许等待的时长应按工件通过检测区的时间设定。重启期间错过的工件无法通过重启后第一张图片补检。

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
