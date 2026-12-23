"""Private workspace copies between native turns. Never share writable trees."""
from __future__ import annotations

import os
from pathlib import Path
import stat

from .workbench_execution import Cancelled


# No login/session directories, repo-discovered instructions, or interpreter
# startup files. Ordinary scripts, source data and renders survive by default.
_EXCLUDED = {
    ".runtime", ".codex", ".agents", ".git", ".ssh", ".env", ".npmrc",
    "agents.md", "agents.override.md", "hooks.json", "auth.json",
    "sitecustomize.py", "usercustomize.py", "pyvenv.cfg", "profile.ps1",
    "microsoft.powershell_profile.ps1", "powershell.config.json", "desktop.ini",
}


def safe_info(path):
    """Check each component in order, only while no process can mutate it."""
    info = path.lstat()
    if (getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            or path.resolve(strict=True) != path):
        raise ValueError("unsafe workspace entry")
    return info


def _directory(path):
    if not path.is_absolute() or path.parent == path or path.anchor.startswith(("//", "\\\\")):
        raise ValueError("invalid workspace directory")
    for part in (*reversed(path.parents), path):
        if not stat.S_ISDIR(safe_info(part).st_mode):
            raise ValueError("invalid workspace directory")


def _copy(source, destination, cancelled, *, restoring):
    if cancelled():
        raise Cancelled
    if source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError("overlapping workspace directories")
    _directory(source)
    _directory(destination.parent)
    try:
        destination.mkdir(mode=0o777 if restoring else 0o700)
    except FileExistsError:
        pass  # Validate with lstat before treating an existing entry as a directory.
    _directory(destination)
    for entry in destination.iterdir():
        if not (restoring and entry.name == "in" and stat.S_ISDIR(safe_info(entry).st_mode)):
            raise ValueError("workspace already populated")

    baseline = set()
    pending = [source]
    while pending:
        current = pending.pop()
        for entry in current.iterdir():
            if cancelled():
                raise Cancelled
            name = entry.name.casefold()
            if (name.endswith((".", " ")) or ":" in name
                    or getattr(os.path, "isreserved", lambda _: False)(name)):
                raise ValueError("unsafe workspace name")
            info = safe_info(entry)
            if (current == source and name == "in" or name in _EXCLUDED
                    or name.startswith(".env.") or name.endswith(".pth")):
                continue
            relative = entry.relative_to(source)
            path = destination / relative
            if stat.S_ISDIR(info.st_mode):
                # On Windows, mode 0700 blocks inheritance from the parent's
                # ACL. Restored subfolders need the next job's writable SID.
                path.mkdir()
                pending.append(entry)
                continue
            # Copy the default stream only, without source ACLs, alternate
            # streams, link semantics or any prior AppContainer's permissions.
            with entry.open("rb") as reader, path.open("xb") as target:
                while chunk := reader.read(1024 * 1024):
                    if cancelled():
                        raise Cancelled
                    target.write(chunk)
                if target.tell() != info.st_size:
                    raise OSError("workspace copy incomplete")
            if restoring:
                baseline.add(relative)
    if cancelled():
        raise Cancelled
    return baseline


def restore(saved: Path, root: Path, cancelled) -> set[Path]:
    """Restore one verified chat's last committed files before granting access."""
    return _copy(saved, root, cancelled, restoring=True)


def save_workspace(root: Path, saved: Path, cancelled) -> None:
    """Copy to a fresh, unpublished directory after terminating all writers."""
    _copy(root, saved, cancelled, restoring=False)
