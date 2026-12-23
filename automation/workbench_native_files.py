"""Collect explicit attachments and native image receipts after all writers exit."""
from __future__ import annotations

from pathlib import Path
import re
import stat
import tempfile
import unicodedata
from urllib.parse import unquote

from .workbench_execution import (
    Cancelled, FORMATS, LIMIT, MAX_FILES, OUTPUT_ERROR, TaskError, extension, helper,
)
from .workbench_workspace import safe_info


# Preserve examples and public links. Only actual local Markdown destinations
# are candidates. A balanced pair is common in generated filenames.
_LINK = re.compile(
    r'`[^`\n]*`|(?<!\\)(!?)\[([^\]\n]{0,300})\]\('
    r'(<[^<>\n]+>|(?:[^()\n]|\([^()\n]*\))+)\)'
)
_CITATION = re.compile(r'^\s*::?codex-file-citation\{path="([^"\r\n]+)" purpose="(source|output)"\}\s*$')
_FENCE = re.compile(r'^[ \t]{0,3}(`{3,}|~{3,})')


def _check(path, directory=False):
    info = safe_info(path)
    if stat.S_ISDIR(info.st_mode) != directory:
        raise ValueError
    return info


def _local(root, link):
    value = unquote(link, errors="strict").replace("\\", "/")
    if value.startswith("file:///"):
        value = value[len("file://"):]
    value = re.sub(r"^Workspace:/", "", value.removeprefix("sandbox:"), flags=re.I)
    if value.startswith("/mnt/data/"):
        value = value[len("/mnt/data/"):]
    if re.match(r"^/[a-zA-Z]:/", value):
        value = value[1:]
    if value.startswith("//") or "\0" in value:
        raise ValueError
    path = Path(value)
    if path.anchor:
        # Lexical containment before *any* filesystem access. In particular
        # reject drive-relative paths, UNC and other chat directories.
        path = path.relative_to(root)
    return root / path, "/" not in value


def _validated(root, path):
    parts = path.relative_to(root).parts
    if not parts or parts[0].casefold() == "in" or any(s.startswith(".") for s in parts):
        raise ValueError
    extension(path.name, OUTPUT_ERROR)
    current = root
    for part in parts[:-1]:
        # Apply the same Windows device, stream and separator rules to folders.
        if part != part.strip() or part.endswith("."):
            raise ValueError
        extension(part + ".txt", OUTPUT_ERROR)
        current /= part
        _check(current, directory=True)
    return _check(path)


def _rewrite(text, replace):
    lines = []
    fence = None
    for line in text.splitlines(keepends=True):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif citation := _CITATION.fullmatch(line):
            # First-party file directives are metadata. Do not publish source
            # paths. Explicit outputs use exactly the Markdown path validator.
            if citation[2] == "source":
                continue
            if any(c in citation[1] for c in "<>"):
                raise ValueError
            line = _LINK.sub(replace, "[](<" + citation[1] + ">)") + "\n"
        else:
            line = _LINK.sub(replace, line)
        lines.append(line)
    return "".join(lines)


def collect(root: Path, answer: str, images: list[Path], *, cancelled=lambda: False,
            destination: Path | None = None, baseline=None) -> tuple[str, list[Path]]:
    """Use a fresh private cwd, optionally populated by workspace.restore().

    With destination=task/out the worker's usual workbench_execution.collect
    validates the private copies in its isolated reader before upload. For
    standalone use validate the originals here, outside the model's cwd.
    """
    if cancelled():
        raise Cancelled
    baseline = baseline or set()
    selected = {}
    names = set()
    size = 0

    def select(path):
        nonlocal size
        if cancelled():
            raise Cancelled
        if path in selected:
            return selected[path]
        info = _validated(root, path)
        name = path.name
        if destination is not None:
            # Flat attachment names are also the page's Markdown targets.
            name = unicodedata.normalize("NFC", name).replace("(", "（").replace(")", "）")
        extension(name, OUTPUT_ERROR)
        if (len(selected) >= MAX_FILES or name.casefold() in names
                or not 0 < info.st_size <= LIMIT - size):
            raise ValueError
        selected[path] = name
        names.add(name.casefold())
        size += info.st_size
        return name

    def replace(match):
        marker, label, target = match.groups()
        if target is None:
            return match[0]
        target = re.sub(r""" +(?:"[^"]*"|'[^']*')$""", "", target.strip())
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]
        if re.match(r"^(?:https?://|mailto:|#)", target, re.I):
            return match[0]
        path, bare = _local(root, target)
        try:
            name = select(path)
        except FileNotFoundError:
            # A bare filename can also denote the designated output folder.
            # Never retry a missing explicit folder with an unrelated basename.
            if not bare or path.parent != root:
                raise
            try:
                name = select(root / "out" / path.name)
            except FileNotFoundError:
                image = root / "images" / path.name
                if image not in images and image.relative_to(root) not in baseline:
                    raise
                name = select(image)
        if marker and not FORMATS[extension(name, OUTPUT_ERROR)].startswith("image/"):
            raise ValueError
        return f"{marker}[{label or name}]({name})"

    try:
        _check(root, directory=True)
        if not isinstance(answer, str) or "\0" in answer:
            raise ValueError
        content = _rewrite(answer, replace).strip()
        # Explicit references can intentionally redeliver an earlier version.
        # With no links, only current image receipts constitute a selection.
        if not selected:
            for image in images:
                if (image.parent != root / "images"
                        or not FORMATS[extension(image.name, OUTPUT_ERROR)].startswith("image/")):
                    raise ValueError
                select(image)
        if not content and not selected:
            raise ValueError
        if not content:
            content = f"已生成 {len(selected)} 个文件。"
        if len(content.encode("utf-16-le")) > 120_000:
            raise ValueError
        if not selected:
            return content, []
        if destination is None:
            with tempfile.TemporaryDirectory() as temporary:
                helper(Path(temporary), {"action": "inspect", "paths": [str(p) for p in selected]},
                       cancelled, OUTPUT_ERROR)
            return content, list(selected)
        _check(destination, directory=True)
        outputs = []
        for source, name in selected.items():
            path = destination / name
            with source.open("rb") as src, path.open("xb") as dst:
                while chunk := src.read(1024 * 1024):
                    if cancelled():
                        raise Cancelled
                    dst.write(chunk)
            outputs.append(path)
        return content, outputs
    except (OSError, ValueError):
        raise TaskError(OUTPUT_ERROR) from None
