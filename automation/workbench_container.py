"""Start the official exec-server in a fresh Windows low-privilege AppContainer.

The caller owns a temporary workspace with no credentials or transcript. The
launcher never grants access to ancestor directories, the login or App Server.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
import ctypes as c
from ctypes.wintypes import DWORD, WORD
from functools import lru_cache
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import threading
import time
from types import SimpleNamespace

from .workbench_execution import clean_environment


PTR = c.c_void_p
SIZE = c.c_size_t

# Well-known capability SIDs from Windows DeriveCapabilitySidsFromName.
# registryRead is required by Winsock initialization and Python's loader.
# lpacInstrumentation is required by pwsh to register its ETW provider.
# No internet, LAN, user-library, credential or device capabilities.
_RUNTIME_CAPABILITIES = (
    "S-1-15-3-1024-1065365936-1281604716-3511738428-1654721687-432734479-3232135806-4053264122-3456934681",
    "S-1-15-3-1024-3153509613-960666767-3724611135-2725662640-12138253-543910227-1950414635-4190290187",
)


class _Startup(c.Structure):
    _fields_ = [
        ("cb", DWORD), ("reserved", PTR), ("desktop", PTR), ("title", PTR),
        ("positions", DWORD * 7), ("flags", DWORD), ("show", WORD), ("unused", WORD),
        ("buffer", PTR), ("stdin", PTR), ("stdout", PTR), ("stderr", PTR), ("attrs", PTR),
    ]


class _Process(c.Structure):
    _fields_ = [("process", PTR), ("thread", PTR), ("pid", DWORD), ("tid", DWORD)]


class _Capabilities(c.Structure):
    _fields_ = [("sid", PTR), ("capabilities", PTR), ("count", DWORD), ("reserved", DWORD)]


class _SidAttributes(c.Structure):
    _fields_ = [("sid", PTR), ("attributes", DWORD)]


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


@lru_cache(maxsize=1)
def _runtime(cli):
    from .workbench_desktop import installed_cli
    if cli != installed_cli():
        raise ValueError("unexpected Codex executable")
    system = Path(os.environ["SystemRoot"]) / "System32"
    script = (
        "$p=Get-AppxPackage -Name OpenAI.CodexPrimaryRuntime* | "
        r"Where-Object {$_.PackageFamilyName -match '^OpenAI\.CodexPrimaryRuntime\.v[\d-]+_3k8sg7r9htsxt$'} | "
        "Sort-Object Version -Descending | Select-Object -First 1; "
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; [Console]::Write($p.InstallLocation)"
    )
    base = Path(subprocess.check_output(
        [system / "WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        cwd=system, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=15,
    ).decode("utf-8-sig"))
    if (not base.is_absolute() or base.resolve() != base
            or not re.fullmatch(r"OpenAI\.CodexPrimaryRuntime\.v[\d-]+_[\d.]+_\w+__3k8sg7r9htsxt", base.name)):
        raise ValueError("missing registered Codex runtime")
    runtime = base / "dependencies"
    for path in (runtime / "python/python.exe", runtime / "native/powershell/pwsh.exe"):
        if not path.is_file() or path.resolve() != path:
            raise ValueError("incomplete Codex runtime")
    return runtime


def _environment(cli, home):
    from .workbench_office import launcher_dir

    runtime = _runtime(cli)
    native = runtime / "native"
    system = Path(os.environ["SystemRoot"]) / "System32"
    paths = (native / "powershell", runtime / "python", runtime / "node/bin",
             native / "git/cmd", native / "poppler/Library/bin", cli.parent, system)
    office = launcher_dir(runtime)
    if office is not None:
        paths += (office,)
    return dict(clean_environment(home), CODEX_HOME=str(home), PATH=os.pathsep.join(map(str, paths)),
                **({"PYTHONPATH": str(office)} if office is not None else {}),
                SHELL=str(native / "powershell/pwsh.exe"), PATHEXT=".COM;.EXE;.BAT;.CMD",
                ComSpec=str(system / "cmd.exe"), NODE_PATH=str(runtime / "node/node_modules"),
                RUNTIME_NODE=str(runtime / "node/bin/node.exe"),
                RUNTIME_PYTHON=str(runtime / "python/python.exe"),
                RUNTIME_NODE_MODULES=str(runtime / "node/node_modules"),
                RUNTIME_BIN_DIR=str(runtime / "bin/override"),
                # Avoid Node traversing denied ancestors just to load a local module.
                NODE_OPTIONS="--preserve-symlinks --preserve-symlinks-main",
                PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                POWERSHELL_TELEMETRY_OPTOUT="1", POWERSHELL_UPDATECHECK="Off")


def _network(env, home, endpoint):
    from .workbench_egress import curl

    # Only untrusted LPAC processes load this compatibility module. Preserve
    # the Office tempfile fix when its verified kit is present.
    bootstrap = Path(__file__).with_name("workbench_egress_client.py").read_bytes()
    if env.get("PYTHONPATH"):
        bootstrap += b"\n" + Path(__file__).with_name("workbench_office_temp.py").read_bytes()
    (home / "sitecustomize.py").write_bytes(bootstrap)
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(home), env.get("PYTHONPATH")]))
    env["LEDU_HTTPS_SOCKET"] = str(endpoint)
    # Keep urllib off Windows' registry proxy path.
    env["NO_PROXY"] = "*"
    tools = home / "bin"
    tools.mkdir()
    (tools / "curl.exe").write_bytes(curl())
    ca = Path(env["RUNTIME_BIN_DIR"]).parents[1] / "native/git/ucrt64/etc/ssl/certs/ca-bundle.crt"
    if not ca.is_file():
        raise ValueError("missing TLS trust store")
    (tools / ".curlrc").write_text(
        'proto = "=https"\nproto-redir = "=https"\n'
        f'unix-socket = "{endpoint.as_posix()}"\ncacert = "{ca.as_posix()}"\n', encoding="utf8")
    env["CURL_HOME"] = str(tools)
    env["PATH"] = str(tools) + os.pathsep + env["PATH"]


# PowerShell initializes its provider by enumerating the ancestors of cwd.
# The LPAC cannot list C:\Users, so without this process-local drive native
# executables use the right cwd but PowerShell file cmdlets default to C:\.
# Pass the original command as one argument. A separate script block keeps
# leading "using" / "param" valid. Match pwsh -Command's final error status.
_PWSH_LOCATION = (
    "$cwdPath=[System.IO.Directory]::GetCurrentDirectory(); "
    "if ((Get-Location).ProviderPath -ne $cwdPath) { "
    "New-PSDrive -PSProvider FileSystem -Name Workspace -Root $cwdPath | Out-Null; "
    "Set-Location Workspace:/ -ErrorAction Stop }; "
    "& ([ScriptBlock]::Create($args[0]+[Environment]::NewLine+'if (-not $?) { exit 1 }'))"
)


def prepare_process(child, params):
    """Never pass the App Server's environment to an untrusted shell."""
    argv = list(params["argv"])
    if (len(argv) >= 3 and Path(argv[0]) == Path(child.shell)
            and argv[-2].lower() in {"-command", "-c"}):
        argv[-2:-1] = ["-CommandWithArgs", _PWSH_LOCATION]
    return {**params, "argv": argv, "env": dict(child.env)}


def _grant(root, sid):
    import win32security as sec
    # Inheritable ACL changes must never traverse an input link or junction.
    if (root.parent == root or root.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or root.resolve(strict=True) != root or not root.is_dir()):
        raise ValueError("invalid workspace")
    pending = [root]
    while pending:
        for path in pending.pop().iterdir():
            meta = path.lstat()
            if meta.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("linked workspace entry")
            if stat.S_ISDIR(meta.st_mode):
                pending.append(path)
            elif meta.st_nlink != 1 or not stat.S_ISREG(meta.st_mode):
                raise ValueError("linked workspace entry")

    def allow(path, rights, *, protect=False):
        flags = sec.DACL_SECURITY_INFORMATION
        dacl = sec.GetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, flags).GetSecurityDescriptorDacl()
        dacl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3, rights, sid)
        if protect:
            flags |= sec.PROTECTED_DACL_SECURITY_INFORMATION
        sec.SetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, flags, None, None, dacl, None)

    # Python 3.13 mkdir(mode=0o700) protects in/ against parent ACL
    # inheritance. Grant the job SID read/traverse there, never workspace write.
    if (root / "in").is_dir():
        allow(root / "in", 0x1200A9, protect=True)
    # FILE_GENERIC_READ | FILE_GENERIC_WRITE | FILE_GENERIC_EXECUTE | DELETE.
    # The disposable workspace alone is writable. No WRITE_DAC or WRITE_OWNER.
    allow(root, 0x1301BF)


_pool_lock = threading.Lock()
_pool = None
_pool_users = 0


@contextmanager
def _shared_job():
    """Share a commit and process budget across simultaneous executors."""
    import win32api
    import win32job as j
    from .workbench_worker import MAX_PARALLEL

    global _pool, _pool_users
    with _pool_lock:
        if _pool is None:
            stats = win32api.GlobalMemoryStatusEx()
            job = j.CreateJobObject(None, "Ledu-pool-" + secrets.token_hex(16))
            limits = j.QueryInformationJobObject(job, j.JobObjectExtendedLimitInformation)
            limits["BasicLimitInformation"].update(
                LimitFlags=j.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | j.JOB_OBJECT_LIMIT_JOB_MEMORY
                | j.JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
                ActiveProcessLimit=MAX_PARALLEL * 4 * max(MAX_PARALLEL, os.cpu_count() or 1))
            # Job memory is committed bytes. Leave at least half of physical
            # capacity and one quarter of the currently available commit to
            # the desktop, App Servers and attachment validators.
            limits["JobMemoryLimit"] = min(stats["TotalPhys"] // 2, stats["AvailPageFile"] * 3 // 4)
            j.SetInformationJobObject(job, j.JobObjectExtendedLimitInformation, limits)
            _pool = job
        _pool_users += 1
    try:
        yield _pool
    finally:
        with _pool_lock:
            _pool_users -= 1
            if not _pool_users:
                _pool.Close()
                _pool = None


def _job(stack):
    import win32api
    import win32job as j
    pool = stack.enter_context(_shared_job())
    job = j.CreateJobObject(None, "Ledu-" + secrets.token_hex(16))
    stack.callback(job.Close)
    limits = j.QueryInformationJobObject(job, j.JobObjectExtendedLimitInformation)
    limits["BasicLimitInformation"]["LimitFlags"] = (
        j.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | j.JOB_OBJECT_LIMIT_JOB_MEMORY)
    limits["JobMemoryLimit"] = win32api.GlobalMemoryStatusEx()["TotalPhys"] // 4
    j.SetInformationJobObject(job, j.JobObjectExtendedLimitInformation, limits)
    j.SetInformationJobObject(job, j.JobObjectBasicUIRestrictions, {"UIRestrictionsClass": j.JOB_OBJECT_UILIMIT_ALL})
    return pool, job


def _stop(job):
    import win32job as j
    j.TerminateJobObject(job, 1)
    deadline = time.monotonic() + 5
    while j.QueryInformationJobObject(job, j.JobObjectBasicAccountingInformation)["ActiveProcesses"]:
        if time.monotonic() >= deadline:
            raise TimeoutError("executor did not stop")
        time.sleep(0.01)


def _delete_profile(userenv, name):
    result = userenv.DeleteAppContainerProfile(name)
    if result:
        raise c.WinError(result)


def _desktop(stack, sid):
    """Keep unexpected dialogs on a private desktop. Never switch the user to it."""
    import win32con
    import win32security as sec
    import win32service

    name = "Ledu-" + secrets.token_hex(16)
    desktop = win32service.CreateDesktop(name, 0, win32con.GENERIC_ALL, None)
    stack.callback(desktop.CloseDesktop)
    flags = sec.DACL_SECURITY_INFORMATION
    acl = sec.GetSecurityInfo(desktop, sec.SE_WINDOW_OBJECT, flags).GetSecurityDescriptorDacl()
    # Read/write desktop objects, create windows and enumerate this desktop.
    # No switching, journaling or hooks. The job's UI limits still apply.
    acl.AddAccessAllowedAce(sec.ACL_REVISION, 0xC3, sid)
    sec.SetSecurityInfo(desktop, sec.SE_WINDOW_OBJECT, flags, None, None, acl, None)
    return name


@contextmanager
def container(cli: Path, root: Path):
    """Launch only the registered exec-server. There is no unrestricted fallback."""
    import msvcrt
    import win32security as sec
    kernel = c.WinDLL("kernel32", use_last_error=True)
    advapi = c.WinDLL("advapi32", use_last_error=True)
    userenv = c.WinDLL("userenv", use_last_error=True)
    name = "ledu.workbench." + secrets.token_hex(16)
    home = root / ".runtime"
    env = _environment(cli, home)
    with ExitStack() as lifetime:
        sid = PTR()
        result = userenv.CreateAppContainerProfile(name, name, name, None, 0, c.byref(sid))
        if result:
            raise c.WinError(result)
        lifetime.callback(_delete_profile, userenv, name)
        lifetime.callback(advapi.FreeSid, sid)
        principal = sec.SID(c.string_at(sid, advapi.GetLengthSid(sid)))
        _grant(root, principal)
        desktop = _desktop(lifetime, principal)
        home.mkdir()
        # Windows resolves the effective temp directory below LOCALAPPDATA.
        (home / "Packages" / name / "AC/Temp").mkdir(parents=True)
        pool, job = _job(lifetime)
        from .workbench_egress import endpoint
        _network(env, home, lifetime.enter_context(endpoint(principal, job)))

        with ExitStack() as setup:
            def pipe(reader, writer):
                r, w = os.pipe()
                return reader.enter_context(os.fdopen(r, "rb")), writer.enter_context(os.fdopen(w, "wb"))

            inp, stdin = pipe(setup, lifetime)
            stdout, out = pipe(lifetime, setup)
            err = setup.enter_context(open(os.devnull, "wb"))
            handles = (PTR * 3)(*(msvcrt.get_osfhandle(f.fileno()) for f in (inp, out, err)))
            for h in handles:
                os.set_handle_inheritable(h, True)
            buffers = [c.create_string_buffer(bytes(sec.ConvertStringSidToSid(s))) for s in _RUNTIME_CAPABILITIES]
            caps = (_SidAttributes * len(buffers))(*(_SidAttributes(c.addressof(b), 4) for b in buffers))
            attrs = {
                0x20009: _Capabilities(sid, c.addressof(caps), len(caps)),  # SECURITY_CAPABILITIES
                0x2000F: DWORD(1),  # ALL_APPLICATION_PACKAGES_POLICY opt-out (LPAC)
                0x20002: handles,  # HANDLE_LIST: stdin, stdout and null only
                0x2000D: (PTR * 2)(int(pool), int(job)),  # JOB_LIST: contained at creation
            }
            size = SIZE()
            kernel.InitializeProcThreadAttributeList(None, len(attrs), 0, c.byref(size))
            buf = c.create_string_buffer(size.value)
            _check(kernel.InitializeProcThreadAttributeList(buf, len(attrs), 0, c.byref(size)))
            setup.callback(kernel.DeleteProcThreadAttributeList, buf)
            for key, value in attrs.items():
                _check(kernel.UpdateProcThreadAttribute(buf, 0, SIZE(key), c.byref(value),
                                                        SIZE(c.sizeof(value)), None, None))
            target = c.create_unicode_buffer("WinSta0\\" + desktop)
            si = _Startup(cb=c.sizeof(_Startup), desktop=c.cast(target, PTR),
                          flags=subprocess.STARTF_USESTDHANDLES, stdin=handles[0],
                          stdout=handles[1], stderr=handles[2], attrs=c.addressof(buf))
            info = _Process()
            variables = sorted(env.items(), key=lambda p: p[0].lower())
            block = c.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in variables))
            cmd = c.create_unicode_buffer(subprocess.list2cmdline([cli, "exec-server", "--listen", "stdio"]))
            # EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED
            flags = subprocess.CREATE_NO_WINDOW | 0x80000 | 0x400 | 4
            _check(kernel.CreateProcessW(str(cli), cmd, None, None, True, flags, block, str(root),
                                         c.byref(si), c.byref(info)))
            lifetime.callback(_stop, job)
            process, thread = PTR(info.process), PTR(info.thread)
            setup.callback(kernel.CloseHandle, process)
            setup.callback(kernel.CloseHandle, thread)
            token = PTR()
            _check(advapi.OpenProcessToken(process, 8, c.byref(token)))
            setup.callback(kernel.CloseHandle, token)
            # Verify TokenIsAppContainer and TokenCapabilities before executing.
            for kind, expected in ((29, 1), (30, len(caps))):
                data, count = (DWORD * 256)(), DWORD()
                _check(advapi.GetTokenInformation(token, kind, c.byref(data), c.sizeof(data), c.byref(count)))
                if data[0] != expected:
                    raise PermissionError("unexpected executor token")
            _check(kernel.ResumeThread(thread) == 1)
        yield SimpleNamespace(stdin=stdin, stdout=stdout, pid=info.pid, env=env, shell=env["SHELL"],
                              sid=principal, desktop=desktop)
