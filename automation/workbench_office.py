"""Opt in to isolated Office preview using the verified portable Windows release.

The native Windows command hangs in LPAC, including --terminate_after_init.
Only the PDF export subset used by render_docx.py is supplied, through the
official LibreOfficeKit ABI and pip's normal Windows console-script launcher.
No plugin edits, desktop Office automation or system PATH changes.
"""
from functools import lru_cache
from hashlib import file_digest, sha256
from io import BytesIO
import os
from pathlib import Path
import stat
import subprocess
import threading
from zipfile import ZipFile, ZipInfo


VERSION = "26.8.4"
TREE = "8375ad107dd69f18910475c080ca38520e3ae3b391eb20b129b300c6d2106035"
_lock = threading.Lock()


def _plain(path):
    info = os.stat(path, follow_symlinks=False)
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("linked Office runtime")
    if stat.S_ISDIR(info.st_mode):
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("unexpected Office file")
    return True


def _digest(root):
    digest = sha256()

    def include(folder):
        with os.scandir(folder) as scan:
            items = sorted(scan, key=lambda item: item.name)
        for item in items:
            if not _plain(item.path):
                include(item.path)
            else:
                digest.update(os.path.relpath(item.path, root).replace("\\", "/").encode() + b"\0")
                with open(item.path, "rb") as stream:
                    digest.update(file_digest(stream, "sha256").digest())

    if _plain(root):
        raise ValueError("missing Office directory")
    include(root)
    return digest.hexdigest()


def _launcher(runtime):
    python = runtime / "python/python.exe"
    stub = runtime / "python/Lib/site-packages/pip/_vendor/distlib/t64.exe"
    source = Path(__file__).with_name("workbench_office_kit.py").read_text(encoding="utf8").encode()
    script = BytesIO()
    with ZipFile(script, "w") as archive:
        archive.writestr(ZipInfo("__main__.py"), source)
    return stub.read_bytes() + f'#!"{python}" -I -B\n'.encode() + script.getvalue()


def _base():
    return Path(os.environ["LOCALAPPDATA"]) / "LeduWorkbench/runtime/LibreOffice"


def _files(runtime):
    return {
        "soffice.exe": _launcher(runtime),
        "sitecustomize.py": Path(__file__).with_name("workbench_office_temp.py").read_text(encoding="utf8").encode(),
    }


@lru_cache(maxsize=1)
def _verified(root):
    if root.resolve(strict=True) != root or _digest(root) != TREE:
        raise ValueError("unverified LibreOffice tree")
    return True


def launcher_dir(runtime):
    """Only expose a dedicated, exact entry point. Never fall back to host Office."""
    base = _base()
    kit = base / "kit"
    try:
        if not kit.is_dir() or kit.resolve(strict=True) != kit:
            return None
        files = _files(runtime)
        if {item.name for item in kit.iterdir()} != set(files):
            return None
        for name, data in files.items():
            if not _plain(kit / name) or (kit / name).read_bytes() != data:
                return None
        with _lock:
            _verified(base / VERSION)
        return kit
    except (OSError, ValueError):
        return None


def install(runtime):
    """Build only the local compatibility command, after verifying the data install."""
    base = _base()
    _verified(base / VERSION)
    kit = base / "kit"
    kit.mkdir(exist_ok=True)
    files = _files(runtime)
    if (kit.resolve(strict=True) != kit
            or any(item.name not in files or not _plain(item) for item in kit.iterdir())):
        raise ValueError("unexpected launcher directory")
    for name, data in files.items():
        temp = kit / (name + ".new")
        with temp.open("xb") as stream:
            stream.write(data)
        temp.replace(kit / name)
    icacls = Path(os.environ["SystemRoot"]) / "System32/icacls.exe"
    subprocess.run([icacls, kit, "/grant", "*S-1-15-2-2:(OI)(CI)(RX)"], check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    if launcher_dir(runtime) != kit:
        raise ValueError("Office command unavailable")


if __name__ == "__main__":
    from .workbench_container import _runtime
    from .workbench_desktop import installed_cli

    install(_runtime(installed_cli()))
