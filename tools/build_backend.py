"""Compile backend and assemble the Windows release beside the built vision_core."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]


def build(release, *, frontend=ROOT / "frontend/dist", factory=False):
    from Cython.Build import cythonize
    from setuptools import Distribution, Extension

    if not (release / "vision_core").is_dir():
        raise ValueError("Build release/vision_core with build_vision_core.py first.")
    assets = ["frontend/dist", "models", "data/settings.json", "start.ps1", "stop.ps1",
              "启动检测软件.bat", "结束检测软件.bat"]
    if not (frontend / "index.html").is_file():
        raise ValueError("Build frontend/dist before packaging.")
    # Only publish to a fresh staging release. Never overwrite field configuration.
    entries = ["backend", *(dict.fromkeys(Path(item).parts[0] for item in assets))]
    for entry in entries:
        if (release / entry).exists():
            raise FileExistsError(f"Use a fresh release directory: {release / entry}")

    with TemporaryDirectory(dir=release.parent) as directory:
        work = Path(directory)
        stage = work / "dist"
        package = stage / "backend"
        package.mkdir(parents=True)
        source = ROOT / "backend"
        for name in ("__init__.py", "default_settings.json", "requirements.txt"):
            shutil.copy2(source / name, package / name)
        extensions = [
            Extension(f"backend.{path.stem}", [str(path)])
            for path in sorted(source.glob("*.py")) if path.name != "__init__.py"
        ]
        modules = cythonize(extensions, build_dir=str(work / "cython"), compiler_directives={
            "language_level": 3, "annotation_typing": False, "infer_types": False,
        })
        command = Distribution({"name": "backend", "ext_modules": modules}).get_command_obj("build_ext")
        command.build_lib = str(stage)
        command.build_temp = str(work / "obj")
        command.ensure_finalized()
        # 和检测核心一样，避免 MSVC 在 obj 下重复嵌套整个工程路径。
        previous = Path.cwd()
        try:
            os.chdir(work)
            for module in modules:
                module.sources = [os.path.relpath(path) for path in module.sources]
            command.run()
        finally:
            os.chdir(previous)

        for item in assets:
            src, dest = ROOT / item, stage / item
            if item == "frontend/dist":
                src = frontend
            if item == "data/settings.json" and factory:
                src = source / "default_settings.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            if src.is_dir():
                shutil.copytree(src, dest)
            else:
                shutil.copy2(src, dest)
        shutil.copytree(release / "vision_core", stage / "vision_core")
        # Import via Uvicorn's normal entry point, in isolation from the checkout.
        subprocess.run([sys.executable, "-I", "-B", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from uvicorn.importer import import_from_string
app = import_from_string('backend.main:app')
from backend import settings_store as store
assert Path(store.__file__).suffix == '.pyd'
assert '/api/settings' in app.openapi()['paths']
assert store.default_settings() and store.load_settings()
assert any(route.name == 'console' for route in app.routes)
"""], cwd=stage, check=True)
        for entry in entries:
            (stage / entry).rename(release / entry)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, default=ROOT / "release",
                        help="Release root containing the compiled vision_core package")
    parser.add_argument("--frontend", type=Path, default=ROOT / "frontend/dist")
    parser.add_argument("--factory", action="store_true", help="Ship factory settings instead of local settings")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Use the Windows Python environment for the target machine.")
    build(args.release.resolve(), frontend=args.frontend.resolve(), factory=args.factory)
    print(f"Built {args.release.resolve()}")
