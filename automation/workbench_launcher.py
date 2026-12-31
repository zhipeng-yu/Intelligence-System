"""Windowless entry point for the Windows sign-in shortcut and recovery task."""
import ctypes
import os
import subprocess
import sys


def supervisor_running(event_name):
    # Look up the supervisor's existing event without signalling or creating it.
    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenEventW.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p)
    kernel.OpenEventW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenEventW(0x00100000, False, event_name)  # SYNCHRONIZE
    if not handle:
        return False
    kernel.CloseHandle(handle)
    return True


def main():
    event_name, script, *options = sys.argv[1:]
    if "-Recover" in options and supervisor_running(event_name):
        return 0
    shell = os.path.join(os.environ["WINDIR"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    # -WindowStyle Hidden alone takes effect after Windows creates a console.
    return subprocess.call(
        [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
         "-File", script, *options],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


if __name__ == "__main__":
    sys.exit(main())
