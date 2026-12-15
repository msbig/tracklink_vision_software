"""在 IDE 中直接运行本文件，生成可交付的 Windows ZIP。"""
from __future__ import annotations

import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

VERSION = "1.1.0"
NAME = "链轨节视觉检测软件"
ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "releases"
TOOLS = ROOT / ".release-tools"


def find_python():
    if path := os.environ.get("VISION_PYTHON"):
        return Path(path)
    if sys.version_info[:2] == (3, 10) and sys.maxsize > 2**32:
        return Path(sys.executable)
    # IDE 可能使用 conda base 启动本脚本。
    for base in (Path(sys.base_prefix), Path.home() / "anaconda3", Path.home() / "miniconda3",
                 Path("D:/Users") / Path.home().name / "anaconda3", Path("D:/anaconda3")):
        candidate = base / "envs/yolo_env/python.exe"
        if candidate.is_file():
            return candidate
    raise RuntimeError("请在 IDE 选择 Python 3.10 x64 的 yolo_env，或设置 VISION_PYTHON。")


def run(*args, cwd=ROOT, env=None):
    subprocess.run(args, cwd=cwd, env=env, check=True)


def build_env(python):
    env = dict(os.environ, PYTHONPATH=str(TOOLS), PYTHONIOENCODING="utf-8")
    run(python, "-c", """
import sys
if sys.version_info[:2] != (3, 10) or sys.maxsize <= 2**32:
    sys.exit("请使用 Python 3.10 x64 的 yolo_env")
from importlib.util import find_spec
missing = [m for m in "setuptools fastapi uvicorn ultralytics cv2 onnx onnxruntime snap7".split() if not find_spec(m)]
if missing:
    sys.exit("请先在 yolo_env 安装 backend/requirements.txt 和 setuptools，缺少 " + ", ".join(missing))
""", env=env)
    for module, requirement in (("Cython", "Cython==3.2.9"), ("PyInstaller", "PyInstaller>=6,<7")):
        if subprocess.run([python, "-c", f"import {module}"], env=env,
                          stderr=subprocess.DEVNULL).returncode:
            print(f"安装 {requirement} 到项目专用工具目录…", flush=True)
            run(python, "-m", "pip", "install", "--target", TOOLS, "--only-binary=:all:", requirement)
    return env


def check_zip(archive, target):
    with ZipFile(archive) as bundle:
        # 解压时校验每个文件的 CRC。只操作本次构建生成的压缩包。
        bundle.extractall(target)
    folder = target / archive.stem
    for item in (NAME + ".exe", "start.ps1", "stop.ps1", "frontend/dist/index.html",
                 "启动检测软件.bat", "结束检测软件.bat", "data/settings.json"):
        if not (folder / item).is_file():
            raise RuntimeError(f"缺少发布文件 {item}")
    return folder


def publish(version):
    python = find_python()
    npm = shutil.which("npm.cmd") or str(Path(os.environ["ProgramFiles"]) / "nodejs/npm.cmd")
    if not Path(npm).is_file():
        raise RuntimeError("未找到 npm.cmd，请安装 Node.js 并重启 IDE。")
    print(f"[1/6] 检查发布环境  {python}", flush=True)
    env = build_env(python)
    print("[2/6] 运行自动化测试", flush=True)
    run(python, "-m", "unittest", "discover", "-s", "tests", "-b", env=env)

    OUTPUT.mkdir(exist_ok=True)
    stem = f"{NAME}_v{version}_{datetime.now():%Y%m%d_%H%M%S}"
    with TemporaryDirectory(dir=OUTPUT) as tmp:
        work = Path(tmp)
        env["PYINSTALLER_CONFIG_DIR"] = str(work / "pyinstaller")
        stage = work / "release"
        frontend = ROOT / "frontend"
        dist = work / "dist"
        print("[3/6] 构建前端", flush=True)
        env["PATH"] = str(Path(npm).parent) + os.pathsep + env["PATH"]
        if not (frontend / "node_modules/.bin/vite.cmd").is_file():
            run(npm, "ci", "--prefer-offline", "--no-audit", "--no-fund", cwd=frontend, env=env)
        run(npm, "run", "build", "--", "--outDir", dist, "--emptyOutDir", cwd=frontend, env=env)

        print("[4/6] 编译检测核心和后端", flush=True)
        run(python, "tools/build_vision_core.py", "--out", stage / "vision_core", env=env)
        run(python, "tools/build_backend.py", "--release", stage, "--frontend", dist, "--factory", env=env)
        print("[5/6] 生成启动器和交付说明", flush=True)
        run(python, "tools/build_launcher.py", "--out", stage / (NAME + ".exe"), env=env)
        shutil.copyfile(ROOT / "tools/现场使用说明.txt", stage / "现场使用说明.txt")

        print("[6/6] 打包并在解压目录验证程序和模型配置", flush=True)
        archive = work / (stem + ".zip")
        with ZipFile(archive, "x", ZIP_DEFLATED) as bundle:
            for path in sorted(stage.rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                    bundle.write(path, Path(stem) / path.relative_to(stage))
        extracted = check_zip(archive, work / "check")
        run(python, "-I", "-B", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from backend.main import app
from backend import settings_store as store
from vision_core import worker_manager
settings = store.load_settings()
if settings != store.default_settings() or settings["supervisor"]["enable_plc"]:
    sys.exit("发布配置必须为关闭 PLC 联动的出厂配置")
errors, _ = store.validate(settings)
if errors:
    sys.exit(str(errors))
""", cwd=extracted)
        # Windows 上目标已存在时 rename 会失败，旧包始终保留。
        return archive.rename(OUTPUT / archive.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default=VERSION, help="发布版本号，默认 %(default)s")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("请在 Windows 上发布。")
    if not re.fullmatch(r"\d+\.\d+(?:\.\d+)?(?:-[A-Za-z0-9.-]+)?", args.version):
        parser.error("版本号示例 1.1.0")
    try:
        result = publish(args.version)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"\n发布失败，请检查上方报错。\n{exc}")
    print(f"\n发布成功，发送此 ZIP 即可：\n{result}")
