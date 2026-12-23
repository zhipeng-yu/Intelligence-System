"""Run model-authored Python inside WASI. The host never evaluates guest code."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import stat
import struct
import sys


WASM = "python/python.wasm"
DLL = "wasmtime/win32-x86_64/_wasmtime.dll"
DIGESTS = {
    WASM: "2b7e7e868a882c0ab926ff1c08ac0928c1185764267a56076588e6bdbac7c091",
    DLL: "f0d4c631faa5cd74820e2f4874cec3cae34b62a5f4db172953f94482a722b2a7",
}
TIMEOUT_SECONDS = 45
OUTPUT_LIMIT = 32 * 1024
DISK_LIMIT = 512 * 1024 * 1024
FILE_LIMIT = 1024
ERROR = "Python 隔离运行失败，请检查资源用量、文件路径和可用模块。"
TRUNCATED = "\n[输出已截短]"


def runtime_path():
    return Path(os.environ["LOCALAPPDATA"]) / "LeduWorkbench/runtime/cpython3153-wasmtime5102"


def verified(base):
    try:
        if (not base.is_absolute() or base.resolve() != base or
                not (base / "python/lib/python3.15/os.py").is_file() or
                not (base / "wasmtime/__init__.py").is_file()):
            return False
        for filename, digest in DIGESTS.items():
            with (base / filename).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    return False
        return True
    except OSError:
        return False


def available():
    return (os.name == "nt" and hasattr(os.path, "isreserved") and
            bool(os.environ.get("LOCALAPPDATA")) and verified(runtime_path()))


def _directories(root):
    # Refuse any aliases into other jobs, even when a host-side tool populated
    # an earlier output. WASI link creation is separately disabled below.
    if not root.is_absolute() or root.resolve() != root:
        raise ValueError
    (root / "work").mkdir(mode=0o700, exist_ok=True)
    left, count = DISK_LIMIT, FILE_LIMIT
    for name in ("in", "out", "work"):
        folder = root / name
        if not folder.is_dir() or folder.resolve() != folder:
            raise ValueError
        pending = [(folder, 0)]
        while pending:
            parent, depth = pending.pop()
            for entry in parent.iterdir():
                attrs = entry.lstat()
                if (getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                        or depth > 24):
                    raise ValueError
                if stat.S_ISDIR(attrs.st_mode):
                    pending.append((entry, depth + 1))
                elif not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1:
                    raise ValueError
                elif name != "in":
                    left -= attrs.st_size
                if name != "in":
                    count -= 1
                    if count < 0:
                        raise ValueError
    return max(0, min(left, shutil.disk_usage(root).free - 64 * 1024 * 1024)), count


def run(root, code, cancelled):
    from .workbench_execution import Cancelled, TaskError, clean_environment, communicate

    if cancelled():
        raise Cancelled
    if not available():
        return "本机尚未安装通过校验的 Python WASI 运行时。"
    if not isinstance(code, str) or "\0" in code or len(code.encode("utf-8")) > 512 * 1024:
        return "Python 代码无效或超过 512 KiB。"
    try:
        _directories(root)
        # The worker's Windows job object limits committed memory and kills the
        # entire child on cancellation/timeout. No credentials, sockets or
        # inherited console handles are supplied to the WASI guest.
        data = communicate(root, [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()),
                                  str(runtime_path())], clean_environment(root), code.encode("utf-8"),
                           cancelled, TIMEOUT_SECONDS, ERROR, max_bytes=OUTPUT_LIMIT + 256)
        return data.decode("utf-8", "replace").replace("\x00", "�").strip() or "执行成功，无文字输出。"
    except (OSError, ValueError, TaskError) as error:
        return str(error) if isinstance(error, TaskError) else ERROR


def _quota(wasm, module, store, linker, left, count):
    """Wrap Preview 1 writes before they reach a preopened directory.

    A read-only preopen is the access-control boundary for inputs and the
    standard library. The extra interposition blocks links, sparse-file growth,
    device names and unbounded disk use inside the two writable directories.
    """
    linker.allow_shadowing = True
    forward = {}
    originals = {}
    denied = {"path_link", "path_symlink", "fd_filestat_set_size", "fd_pwrite",
              "sock_accept", "sock_recv", "sock_send", "sock_shutdown"}
    guarded = {"fd_write", "fd_close", "path_open", "path_create_directory", "path_rename",
               "path_remove_directory", "path_unlink_file", "path_filestat_get",
               "path_filestat_set_times", "path_readlink"}

    def safe(memory, caller, ptr, length):
        if ptr < 0 or not 0 < length <= 4096:
            return False
        path = memory.read(caller, ptr, ptr + length).decode("utf-8")
        return (not path.startswith("/") and len(path.split("/")) <= 24 and
                all(part == "." or (part not in ("", "..") and not os.path.isreserved(part))
                    for part in path.split("/")))

    def guard(name):
        def call(caller, *args):
            nonlocal left, count
            if name == "fd_close":
                # Keep stdout/stderr permanently reserved for the bounded
                # capture callbacks. Never let a disk file reuse either fd.
                return 63 if args[0] in (0, 1, 2) else forward[name](caller, *args)
            mem = caller.get("memory")
            if name == "fd_write" and args[0] not in (1, 2):
                fd, ptr, n, _ = args
                if ptr < 0 or not 0 <= n <= 1024:
                    return 28  # __WASI_ERRNO_INVAL
                iovecs = mem.read(caller, ptr, ptr + n * 8)
                if len(iovecs) != n * 8:
                    return 28
                size = sum(length for _, length in struct.iter_unpack("<II", iovecs))
                if size > left:
                    return 51  # __WASI_ERRNO_NOSPC
                # Preview 1 fd_tell and fd_filestat_get return their values
                # through linear memory. Save/restore scratch bytes while the
                # single-threaded guest is paused at the syscall.
                saved = mem.read(caller, 0, 64)
                try:
                    if forward["fd_tell"](caller, fd, 0):
                        return 63
                    pos = int.from_bytes(mem.read(caller, 0, 8), "little")
                    if forward["fd_filestat_get"](caller, fd, 0):
                        return 63
                    length = int.from_bytes(mem.read(caller, 32, 40), "little")
                    if pos > length:
                        return 51
                finally:
                    mem.write(caller, saved, 0)
                left -= size
            elif name != "fd_write":
                if name in ("path_open", "path_filestat_get", "path_filestat_set_times"):
                    paths = [args[2:4]]
                elif name == "path_rename":
                    paths = [args[1:3], args[4:6]]
                else:
                    paths = [args[1:3]]
                if not all(safe(mem, caller, *p) for p in paths):
                    return 63
                if name == "path_create_directory" or (name == "path_open" and args[4] & 1):
                    if count <= 0:
                        return 51
                    count -= 1
            return forward[name](caller, *args)
        return call

    for item in module.imports:
        if item.module != "wasi_snapshot_preview1":
            raise ValueError
        if item.name in denied:
            linker.define_func(item.module, item.name, item.type, lambda *args: 63)
        if item.name in guarded | {"fd_tell", "fd_filestat_get"}:
            originals[item.name] = (item.type, linker.get(store, item.module, item.name))
        if item.name in guarded:
            linker.define_func(item.module, item.name, item.type, guard(item.name), access_caller=True)

    instance = linker.instantiate(store, module)
    # Calls to native WASI require the guest memory export. These tiny static
    # trampolines share the interpreter's memory and expose no new imports.
    for name, (typ, original) in originals.items():
        params = " ".join(str(arg) for arg in typ.params)
        args = " ".join(f"local.get {i}" for i in range(len(typ.params)))
        trampoline = wasm.Module(store.engine, f"""(module
            (import "host" "memory" (memory 0))
            (import "host" "syscall" (func $f (param {params}) (result i32)))
            (export "memory" (memory 0))
            (func (export "call") (param {params}) (result i32) {args} call $f))""")
        shim = wasm.Instance(store, trampoline, [instance.exports(store)["memory"], original])
        forward[name] = shim.exports(store)["call"]
    return instance


def _child(base):
    if not verified(base):
        raise ValueError
    sys.path.insert(0, str(base))
    import wasmtime as wasm

    root = Path.cwd()
    left, count = _directories(root)
    config = wasm.Config()
    config.strategy = "cranelift"
    config.cranelift_opt_level = "none"
    config.wasm_threads = False
    engine = wasm.Engine(config)
    module = wasm.Module.from_file(engine, str(base / WASM))
    linker = wasm.Linker(engine)
    linker.define_wasi()
    output = bytearray()

    def capture(data):
        output.extend(data[:max(0, OUTPUT_LIMIT + 1 - len(output))])

    wasi = wasm.WasiConfig()
    code = sys.stdin.buffer.read(512 * 1024 + 1).decode("utf-8")
    wasi.argv = ["/python.wasm", "-B", "-s", "-S", "-P", "-u", "-c",
                 "import os,sys; os.chdir('/work'); exec(compile(sys.argv.pop(), '<task>', 'exec'))", code]
    wasi.env = [("PYTHONHOME", "/usr"), ("PYTHONUTF8", "1"), ("TMPDIR", "/work")]
    wasi.stdout_custom = capture
    wasi.stderr_custom = capture
    wasi.preopen_dir(str(base / "python/lib"), "/usr/lib", fs_mutable=False)
    for folder in ("in", "out", "work"):
        wasi.preopen_dir(str(root / folder), "/" + folder, fs_mutable=folder != "in")
    with wasm.Store(engine) as store:
        store.set_limits(memory_size=384 * 1024 * 1024)
        store.set_wasi(wasi)
        instance = _quota(wasm, module, store, linker, left, count)
        try:
            instance.exports(store)["_start"](store)
        except wasm.ExitTrap as exit_status:
            if exit_status.code:
                output.extend(f"\nPython 退出码 {exit_status.code}".encode())
        except (wasm.Trap, wasm.WasmtimeError):
            output.extend(ERROR.encode())
    sys.stdout.buffer.write(output[:OUTPUT_LIMIT])
    if len(output) > OUTPUT_LIMIT:
        sys.stdout.buffer.write(TRUNCATED.encode())


if __name__ == "__main__":
    _child(Path(sys.argv[1]))
