"""Decode native image receipts. savedPath is a text alias, never an I/O source."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from pathlib import Path
import re
import shutil
import stat
from urllib.parse import unquote
from uuid import UUID

from .workbench_execution import OUTPUT_ERROR, TaskError
from .workbench_native_files import _LINK
from .workbench_workspace import _directory, safe_info


def _thread_images(home, tid, *, create, bound_thread=None):
    """The only allowed directory comes from the trusted App Server thread."""
    if not isinstance(tid, str) or str(UUID(tid)) != tid or (home == Path.home() / ".codex" and tid != bound_thread):
        raise ValueError("invalid image scope")
    _directory(home)
    parent = home / "generated_images"
    folder = parent / tid
    for path in (parent, folder):
        if create:
            path.mkdir(mode=0o700, exist_ok=True)
        try:
            info = safe_info(path)
        except FileNotFoundError:
            if not create:
                return None
            raise
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError("invalid image directory")
    # Both recursive deletion and an inheritable ACL affect existing children.
    pending = [folder]
    while pending:
        for entry in pending.pop().iterdir():
            if stat.S_ISDIR(safe_info(entry).st_mode):
                pending.append(entry)
    return folder


@contextmanager
def image_access(home: Path, tid: str, child, *, bound_thread=None):
    """Allow just this LPAC to read its thread's current and future images."""
    import win32security as sec
    import pywintypes
    folder = _thread_images(home, tid, create=True, bound_thread=bound_thread)
    args = str(folder), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION
    try:
        original = sec.GetNamedSecurityInfo(*args).GetSecurityDescriptorDacl()
        acl = sec.GetNamedSecurityInfo(*args).GetSecurityDescriptorDacl()
        if original is None or acl is None:
            raise PermissionError("missing image ACL")
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3, 0x120089, child.sid)
        sec.SetNamedSecurityInfo(*args, None, None, acl, None)
    except pywintypes.error:
        raise PermissionError("cannot grant image access") from None
    try:
        yield
    finally:
        try:
            sec.SetNamedSecurityInfo(*args, None, None, original, None)
        except pywintypes.error:
            raise PermissionError("cannot revoke image access") from None


def remove_images(home: Path, tid: str, *, bound_thread=None):
    """Remove just the trusted thread's image cache, never receipt paths."""
    folder = _thread_images(home, tid, create=False, bound_thread=bound_thread)
    if folder is not None:
        shutil.rmtree(folder)


def _format(raw):
    if not isinstance(raw, bytes):
        raise TaskError(OUTPUT_ERROR)
    if (len(raw) >= 45 and raw.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
            and raw.endswith(b"\0\0\0\0IEND\xaeB`\x82")):
        return "png"
    if len(raw) >= 5 and raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"):
        return "jpeg"
    if (len(raw) >= 20 and raw[:4] == b"RIFF" and int.from_bytes(raw[4:8], "little") + 8 == len(raw)
            and raw[8:12] == b"WEBP" and raw[12:16] in (b"VP8 ", b"VP8L", b"VP8X")):
        return "webp"
    raise TaskError(OUTPUT_ERROR)


def decode(value: str) -> bytes:
    """Accept inline bytes from result or url, never remote or file URLs."""
    if not isinstance(value, str) or not value:
        raise TaskError(OUTPUT_ERROR)
    header = re.match(r"data:image/(png|jpeg|webp);base64,", value, re.I | re.ASCII)
    try:
        raw = base64.b64decode(value[header.end():] if header else value, validate=True)
    except ValueError:
        raise TaskError(OUTPUT_ERROR) from None
    kind = _format(raw)
    if header and header[1].lower() != kind:
        raise TaskError(OUTPUT_ERROR)
    return raw


def _key(value):
    """Match exact path identities across Markdown, URL and Windows forms."""
    value = value.replace("\\", "/").removeprefix("sandbox:")
    if value.lower().startswith("file:///"):
        value = value[len("file://"):]
    value = value.removeprefix("//?/")
    if re.match(r"^/?[A-Za-z]:/", value):
        return value.lstrip("/").casefold()
    if value.startswith("/") and not value.startswith("//"):
        return value
    return None


def _rewrite(text, paths):
    def replace(match):
        marker, label, target = match.groups()
        if not target:
            return match[0]
        target = re.sub(r""" +(?:"[^"]*"|'[^']*')$""", "", target.strip())
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]
        dest = paths.get(_key(target)) or paths.get(_key(unquote(target)))
        if dest is None:
            return match[0]
        return f"{marker}[{label}]({dest})"
    return _LINK.sub(replace, text)


def store_images(root: Path, text: str, images: list[tuple[str | None, bytes]], *, issues=None) -> tuple[str, list[Path]]:
    """Writers have exited. Allocate private filenames independent of savedPath."""
    if not images:
        return text, []
    try:
        if not stat.S_ISDIR(safe_info(root).st_mode):
            raise ValueError
        folder = root / "images"
        try:
            folder.mkdir()
        except FileExistsError:
            if not stat.S_ISDIR(safe_info(folder).st_mode):
                raise ValueError
        taken = {entry.stem.casefold() for entry in folder.iterdir()}
        aliases, originals, generated = {}, {}, []
        index = 1
        for saved, raw in images:
            try:
                kind = _format(raw)
                while f"生成图片-{index}" in taken:
                    index += 1
                target = folder / f"生成图片-{index}.{kind}"
                index += 1
                with target.open("xb") as output:
                    output.write(raw)
                generated.append(target)
                if saved:
                    key = _key(saved)
                    if key is None or key in aliases:
                        raise ValueError
                    relative = target.relative_to(root).as_posix()
                    aliases[key] = relative
                    # Plain-text references outside link destinations may also
                    # contain the exact path. Do not expose a private thread path.
                    ordinary = saved.removeprefix("\\\\?\\")
                    for alias in {saved, saved.replace("\\", "/"), ordinary, ordinary.replace("\\", "/")}:
                        originals[alias] = relative
            except (ValueError, OSError, TaskError, TypeError, AttributeError):
                if issues is None:
                    raise
                issues.append("image")
        if aliases:
            text = _rewrite(text, aliases)
            for alias in sorted(originals, key=len, reverse=True):
                text = text.replace(alias, originals[alias])
        return text, generated
    except (ValueError, OSError, TypeError, AttributeError):
        if issues is None:
            raise TaskError(OUTPUT_ERROR) from None
        issues.append("image")
        return text, []
