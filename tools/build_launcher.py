"""在 Windows 上运行 python tools/build_launcher.py，用 PyInstaller 生成启动检测软件.exe。"""

import ctypes
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory


NAME = "启动检测软件"


def build():
    root = Path(__file__).resolve().parents[1]
    bat = root / f"{NAME}.bat"
    icon = root / "track_link_detection_re.ico"
    for path in (bat, icon):
        if not path.is_file():
            raise SystemExit(f"缺少文件：{path}")

    with TemporaryDirectory(prefix="tracklink-") as tmp:
        # 单文件模式会把 BAT 解压到临时目录。只修改打包副本，让它在 EXE 旁查找 start.ps1。
        payload = Path(tmp) / "launch.bat"
        payload.write_bytes(bat.read_bytes().replace(b"%~dp0", b"%TRACKLINK_HOME%"))
        subprocess.run([
            sys.executable, "-m", "PyInstaller",
            "--onefile", "--console", "--noupx",
            "--name", NAME,
            "--icon", str(icon),
            "--add-data", f"{payload}:.",
            "--specpath", tmp,
            "--workpath", str(Path(tmp) / "build"),
            "--distpath", str(root),
            str(Path(__file__).resolve()),
        ], cwd=root, check=True)
    print(f"已生成 {root / ('链轨节视觉检测' + '.exe')}")


def launch():
    root = Path(sys.executable).parent
    env = os.environ.copy()
    env["TRACKLINK_HOME"] = str(root) + os.sep
    env["TRACKLINK_BAT"] = str(Path(__file__).with_name("launch.bat"))

    # 参数通过环境变量传递，保留带空格的路径，避免 cmd 将 & 等字符解释为命令。
    parts = ['"%TRACKLINK_BAT%"']
    for index, arg in enumerate(sys.argv[1:]):
        if any(c in arg for c in '"\r\n'):
            raise SystemExit("启动参数不能包含双引号或换行。")
        key = f"TRACKLINK_ARG_{index}"
        env[key] = arg
        parts.append(f'"%{key}%"')

    # 外部 Python 应加载自己的 DLL。让子进程处理 Ctrl+C，等待其退出后再清理临时目录。
    ctypes.windll.kernel32.SetDllDirectoryW(None)
    signal.signal(signal.SIGINT, lambda *_: None)
    cmd = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    command = 'cmd.exe /d /v:off /s /c "' + " ".join(parts) + '"'
    return subprocess.call(command, executable=str(cmd), cwd=root, env=env)


if __name__ == "__main__":
    if os.name != "nt":
        raise SystemExit("请在 Windows 上运行。")
    if getattr(sys, "frozen", False):
        sys.exit(launch())
    build()
