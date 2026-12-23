"""Single conversion for the Windows Codex document skill, in LPAC only."""
import argparse
import ctypes as c
import os
from pathlib import Path
import re
import shutil
import sys


def _isolated():
    desktop = c.create_unicode_buffer(96)
    user = c.WinDLL("user32")
    kernel = c.WinDLL("kernel32")
    token = c.c_void_p()
    if not c.WinDLL("advapi32").OpenProcessToken(c.c_void_p(-1), 8, c.byref(token)):
        return False
    try:
        flag, count = c.c_ulong(), c.c_ulong()
        ok = c.WinDLL("advapi32").GetTokenInformation(token, 29, c.byref(flag), c.sizeof(flag), c.byref(count))
        handle = user.GetThreadDesktop(kernel.GetCurrentThreadId())
        return (ok and flag.value == 1 and user.GetUserObjectInformationW(
            handle, 2, desktop, c.sizeof(desktop), None
        ) and re.fullmatch(r"Ledu-[a-f0-9]{32}", desktop.value))
    finally:
        kernel.CloseHandle(token)


def _export(program, profile, source, output):
    # LibreOfficeKit.h's stable ABI. Only use the first three vtable slots
    # of each class (nSize, destroy, documentLoad or saveAs respectively).
    string = c.c_char_p
    handle = c.POINTER(c.POINTER(c.c_void_p))
    destroy = c.CFUNCTYPE(None, handle)
    load = c.CFUNCTYPE(handle, handle, string)
    save = c.CFUNCTYPE(c.c_int, handle, string, string, string)
    with os.add_dll_directory(str(program)):
        library = c.CDLL(str(program / "mergedlo.dll"))
        start = library.libreofficekit_hook_2
        start.argtypes, start.restype = [string, string], handle
        office = start(str(program).encode(), profile.as_uri().encode())
        if not office:
            raise RuntimeError("could not initialize LibreOfficeKit")
        try:
            document = load(office[0][2])(office, source.as_uri().encode())
            if not document:
                raise ValueError("could not open document")
            try:
                if not save(document[0][2])(document, output.as_uri().encode(), b"pdf", None):
                    raise ValueError("could not write PDF")
            finally:
                destroy(document[0][1])(document)
        finally:
            destroy(office[0][1])(office)


def main():
    if not _isolated():
        raise SystemExit("Requires a private workbench AppContainer desktop")
    parser = argparse.ArgumentParser(description="Isolated LibreOfficeKit PDF export", allow_abbrev=False)
    parser.add_argument("-env:UserInstallation")
    for flag in ("--headless", "--invisible", "--norestore"):
        parser.add_argument(flag, action="store_true")
    parser.add_argument("--convert-to", choices=("pdf",), required=True)
    parser.add_argument("--outdir", type=Path, default=Path.cwd())
    parser.add_argument("source", type=Path)
    options = parser.parse_args()
    source = options.source.resolve(strict=True)
    target = options.outdir.resolve(strict=True) / (source.stem + ".pdf")
    program = Path(sys.argv[0]).resolve().parent.parent / "26.8.4/program"
    os.environ.update(SAL_DISABLE_OPENCL="1", SAL_DISABLESKIA="1", SAL_USE_VCLPLUGIN="svp")
    os.environ["PATH"] += os.pathsep + str(program)
    # Keep each profile separate even when multiple exports run in one turn.
    profile = Path(os.environ["TEMP"]) / ("lok_" + os.urandom(16).hex())
    profile.mkdir()
    try:
        output = profile / "export.pdf"
        _export(program, profile, source, output)
        with output.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise ValueError("invalid PDF")
        output.replace(target)
    finally:
        # Extensions can hold files open until process exit. The container
        # deletes the private runtime tree after terminating its entire job.
        # Bundled dictionary help names can cross the legacy MAX_PATH limit.
        shutil.rmtree("\\\\?\\" + str(profile), ignore_errors=True)


if __name__ == "__main__":
    main()
