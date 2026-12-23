"""Install the pinned Windows x64 Python/WASI runtime, outside the website checkout.

Run from the project root: python -B -m automation.install_workbench_sandbox
For offline installation, pass --offline-dir containing the three release files.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from zipfile import ZipFile

from .workbench_sandbox import runtime_path, verified


# Independently pinned to the publishers' GitHub release digests and PyPI hash.
# The official Python binding wheel predates the ABI-compatible 51.0.2 fixes.
RELEASE = (
    ("https://github.com/brettcannon/cpython-wasi-build/releases/download/v3.15.3/"
     "python-3.15.3-wasi_sdk-33.zip",
     "5c16423350e8ea3fc91d197ba17a3bff79e3ff17e4378c8e47f8f69be277ae09"),
    ("https://files.pythonhosted.org/packages/8c/77/4ab35eab43a4c333c19b41c6150335444b95cb45069959e3ea73b3b6ad7b/"
     "wasmtime-51.0.0-py3-none-win_amd64.whl",
     "ee0f1c5da515e1b8caaeb755102421a610704777830771d06290fb1e37a9cc49"),
    ("https://github.com/bytecodealliance/wasmtime/releases/download/v51.0.2/"
     "wasmtime-v51.0.2-x86_64-windows-c-api.zip",
     "347b94aa34323358debd03a4cdba15e04a8daeb6db0073d1d11d8e3545e21962"),
)


def fetch(folder, offline, url, expected):
    name = url.rsplit("/", 1)[-1]
    src = offline / name if offline else urllib.request.urlopen(url, timeout=90)
    path = folder / name
    with (src.open("rb") if offline else src) as stream, path.open("xb") as target:
        shutil.copyfileobj(stream, target)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError("安装包校验失败 " + name)
    return path


def install(offline=None):
    if os.name != "nt" or sys.maxsize < 2 ** 32 or not hasattr(os.path, "isreserved"):
        raise OSError("仅支持 Windows x64 和 Python 3.13 及以上版本。")
    dest = runtime_path()
    if dest.exists():
        if verified(dest):
            return
        raise ValueError("已有运行时未通过校验，请检修后重装。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="install-", dir=dest.parent) as tmp:
        folder = Path(tmp)
        python, wheel, engine = [fetch(folder, offline, *item) for item in RELEASE]
        stage = folder / "runtime"
        subprocess.run([sys.executable, "-I", "-B", "-m", "pip", "--isolated", "install",
                        "--disable-pip-version-check", "--no-index", "--no-deps", "--no-compile",
                        "--target", str(stage), str(wheel)], check=True)
        with ZipFile(python) as archive:
            archive.extractall(stage / "python")
        with ZipFile(engine) as archive:
            (stage / "wasmtime/win32-x86_64/_wasmtime.dll").write_bytes(
                archive.read(engine.stem + "/lib/wasmtime.dll"))
            (stage / "LICENSE-wasmtime").write_bytes(archive.read(engine.stem + "/LICENSE"))
        if not verified(stage):
            raise ValueError("运行时未通过校验。")
        stage.rename(dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline-dir", type=Path)
    install(parser.parse_args().offline_dir)
    print("Python WASI 运行时已完成校验。")
