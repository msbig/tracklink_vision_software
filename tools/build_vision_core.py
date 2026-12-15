"""Build a source-free vision_core package for the active Windows Python."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
ENTRIES = {"runner", "snapshot"}


def build(output):
    from Cython.Build import cythonize
    from setuptools import Distribution, Extension

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        work = Path(directory)
        source = work / "src" / "vision_core"
        source.mkdir(parents=True)
        package = work / "lib" / "vision_core"
        package.mkdir(parents=True)
        (package / "__init__.py").touch()
        extensions = []
        for path in sorted((ROOT / "vision_core").glob("*.py")):
            if path.stem == "__init__":
                if path.read_text(encoding="utf-8-sig").strip():
                    raise ValueError("Review non-empty vision_core/__init__.py before release")
                continue
            name = path.stem
            if name in ENTRIES:
                name = "_" + name
                preamble = "    from multiprocessing import freeze_support\n    freeze_support()\n" if path.stem == "runner" else ""
                (package / path.name).write_text(
                    f'if __name__ == "__main__":\n{preamble}    from .{name} import main\n    raise SystemExit(main())\n',
                    encoding="utf-8",
                )
            target = source / (name + ".py")
            shutil.copyfile(path, target)
            extensions.append(Extension("vision_core." + name, [str(target)]))

        modules = cythonize(extensions, compiler_directives={
            "language_level": 3, "annotation_typing": False, "infer_types": False,
        })
        dist = Distribution({"name": "vision-core", "ext_modules": modules})
        command = dist.get_command_obj("build_ext")
        command.build_lib = str(package.parent)
        command.build_temp = str(work / "obj")
        command.ensure_finalized()
        # MSVC 将源文件路径拼到 obj 下，使用相对路径避免重复嵌套后超过 Windows 限制。
        previous = Path.cwd()
        try:
            os.chdir(work)
            for module in modules:
                module.sources = [os.path.relpath(path) for path in module.sources]
            command.run()
        finally:
            os.chdir(previous)

        for module in modules:
            if not Path(command.get_ext_fullpath(module.name)).is_file():
                raise RuntimeError(f"Missing compiled extension: {module.name}")
        # Verify the CLI names used by the backend with the staged package first on sys.path.
        for entry in sorted(ENTRIES):
            subprocess.run([sys.executable, "-B", "-m", "vision_core." + entry, "--help"],
                           cwd=package.parent, check=True)
        package.rename(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "release" / "vision_core",
                        help="New package directory (default: release/vision_core)")
    args = parser.parse_args()
    output = args.out.resolve()
    if os.name != "nt" or output.exists() or output.name != "vision_core":
        parser.error("Use Windows and a new output directory named vision_core")
    build(output)
    print(f"Built {output}")
