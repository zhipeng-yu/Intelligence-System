"""Materialize only files authorized by this lease for one native Codex turn."""
from __future__ import annotations

import json
from pathlib import Path
import re
import stat
import sys

from .workbench_execution import (
    Cancelled, FORMATS, INPUT_ERROR, LIMIT, MAX_FILES, TaskError, clean_environment,
    communicate, extension, helper,
)

ARTWORK = Path(__file__).with_name("workbench_artwork.py").resolve()
INDEX = "in/000000.txt"


def _messages(job, prepared, history, resumed, cancelled):
    """The first page is newest. Each individual page is chronological."""
    latest = job["messages"]
    count = job["native_files"]
    if (type(count) is not int or count < 0 or not latest or latest[-1]["role"] != "user"
            or len(prepared) != len(latest)):
        raise ValueError
    # Codex already holds prior messages. A lease with no files needs no
    # archive reads, even after a long conversation.
    if resumed and not count:
        if any(row["files"] for row in latest) or latest[-1]["content"] != prepared[-1]["content"]:
            raise ValueError
        return latest[-1:], {}
    if not history or history.pages[0] != latest:
        raise ValueError
    cursor = history.cursor
    seen = set()
    pages = list(history.pages)
    while cursor is not None:
        if cancelled():
            raise Cancelled
        if not cursor or cursor in seen:
            raise ValueError
        seen.add(cursor)
        result = history.earlier(cursor)
        if not result["messages"]:
            raise ValueError
        pages.append(result["messages"])
        cursor = result["next_cursor"]
    rows = [row for page in reversed(pages) for row in page]
    if sum(len(row["files"]) for row in rows) != count:
        raise ValueError
    eager = {}
    for row, local in zip(latest, prepared):
        if (row["role"] != local["role"] or row["content"] != local["content"]
                or local["files"] and len(local["files"]) != len(row["files"])):
            raise ValueError
        for i, (item, cached) in enumerate(zip(row["files"], local["files"]), 1):
            expected = f"in/{row['role']}-{i}.{extension(item['name'])}"
            if cached["path"] != expected or cached["name"] != item["name"]:
                raise ValueError
            eager[item["id"]] = expected
    return rows, eager


def _receive(task, root, item, eager, history, relative):
    target = root / relative
    if item["id"] in eager:
        # prepare() already checked the network transfer. Move within the
        # same private job so a 5 GiB input does not need a second disk copy.
        source = task / eager[item["id"]]
        info = source.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or source.resolve(strict=True) != source):
            raise ValueError
        source.rename(target)
    else:
        with target.open("xb") as stream:
            history.load(item, stream)
    if target.stat().st_size != item["size"]:
        raise ValueError


def _references(root, paths, cancelled):
    # Reuse the isolated full-colour, orientation-corrected reference decoder
    # (8 images / 32 MiB). Never use document thumbnails for image editing.
    if not paths:
        return []
    data = json.dumps({"paths": paths, "references": True}).encode()
    raw = communicate(root, [sys.executable, "-I", "-B", "-X", "utf8", str(ARTWORK)],
                      clean_environment(root), data, cancelled, 120, INPUT_ERROR,
                      max_bytes=46 * 1024 * 1024)
    images = json.loads(raw)
    if len(images) != len(paths):
        raise ValueError
    return [{"type": "image", "url": item["image"]} for item in images]


def inputs(task, root, job, messages, history, resumed, cancelled):
    """Keep the request verbatim. Put prior versions and any cold history on disk."""
    try:
        if cancelled():
            raise Cancelled
        if root.parent != task or root.resolve(strict=True) != root:
            raise ValueError
        (root / "in").mkdir(mode=0o700)
        rows, eager = _messages(job, messages, history, resumed, cancelled)
        paths, references, current = [], [], []
        index, ids = [], set()
        for number, row in enumerate(rows, 1):
            if cancelled():
                raise Cancelled
            role = row["role"]
            files = row["files"]
            if role not in ("user", "assistant") or len(files) > MAX_FILES or not isinstance(row["content"], str):
                raise ValueError
            remaining = LIMIT
            lines = []
            for item in files:
                if cancelled():
                    raise Cancelled
                ext = extension(item["name"])
                if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", item["id"]) or item["id"] in ids
                        or item["mime"] != FORMATS[ext] or type(item["size"]) is not int
                        or not 0 < item["size"] <= remaining):
                    raise ValueError
                ids.add(item["id"])
                remaining -= item["size"]
                relative = f"in/{len(paths) + 1:06d}.{ext}"
                _receive(task, root, item, eager, history, relative)
                paths.append(relative)
                lines.append(f"{relative}\t{item['name']}")
                if (number == len(rows) and item["mime"].startswith("image/")
                        and len(references) < 8 and item["size"] <= 100 * 1024 * 1024):
                    references.append(relative)
            if number == len(rows):
                current = lines
            elif not resumed or lines:
                index.extend([f"第 {number} 条　{role}", *lines])
                if not resumed:
                    index.append(row["content"])
                index.append("")

        # Every original must pass, including old versions, before the model
        # or a reference decoder receives the first byte.
        for offset in range(0, len(paths), MAX_FILES):
            helper(root, {"action": "inspect", "paths": paths[offset:offset + MAX_FILES]}, cancelled)
        result = [{"type": "text", "text": rows[-1]["content"], "text_elements": []}]
        notes = []
        if index:
            (root / INDEX).write_text("\n".join(index), encoding="utf-8", newline="")
            notes.append(("历史文件版本" if resumed else "此前对话与附件") + "　" + INDEX)
        if current:
            notes.extend(["本轮附件", *current])
        if notes:
            result.append({"type": "text", "text": "\n\n" + "\n".join(notes), "text_elements": []})
        result.extend(_references(root, references, cancelled))
        if cancelled():
            raise Cancelled
        return result
    except (ValueError, OSError, TypeError, KeyError, IndexError):
        raise TaskError(INPUT_ERROR) from None
