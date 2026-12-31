"""Materialize only files authorized by this lease for one native Codex turn."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import stat

from .workbench_execution import (
    Cancelled, FORMATS, INPUT_ERROR, LIMIT, MAX_FILES, TaskError, extension, helper,
)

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
    if resumed and "native_manifest" in job:
        if len(latest) != 1:
            raise ValueError
        manifest = job["native_manifest"]
        last = 0
        for row in manifest:
            number = row["number"]
            if (type(number) is not int or number <= last or not row["files"]
                    or row["role"] != ("user" if number % 2 else "assistant")):
                raise ValueError
            last = number
        pages.append([dict(row, content="") for row in manifest])
        cursor = None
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


def _digest(path, cancelled, output=None):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            if cancelled():
                raise Cancelled
            digest.update(block)
            if output is not None:
                output.write(block)
    return digest.hexdigest()


def _reuse(prior, entry, meta, target, cancelled):
    # The old workspace is writable. Verify the bytes *as copied*, never
    # hard-link, trust timestamps, or make a path from a website filename.
    if not prior or not entry or entry.get("meta") != meta:
        return False
    if not re.fullmatch(r"in/[0-9]{6,}\.[a-z0-9]+", entry.get("path", "")):
        return False
    source = prior / entry["path"]
    try:
        info = source.lstat()
        if (info.st_size != meta[2] or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or source.resolve(strict=True) != source):
            return False
        with target.open("xb") as stream:
            if _digest(source, cancelled, stream) == entry.get("sha256"):
                return True
    except OSError:
        pass
    target.unlink(missing_ok=True)
    return False


def inputs(task, root, job, messages, history, resumed, cancelled, *, source_files=None,
           prior=None, cache=None, verified=None):
    """Keep the request verbatim. Put prior versions and any cold history on disk."""
    try:
        if cancelled():
            raise Cancelled
        if root.parent != task or root.resolve(strict=True) != root:
            raise ValueError
        (root / "in").mkdir(mode=0o700)
        rows, eager = _messages(job, messages, history, resumed, cancelled)
        paths, references, current, inspect = [], [], [], []
        pending = []
        selected = set(job.get("selected_files") or ())
        incoming = {item["name"] for item in rows[-1]["files"]}
        validator = hashlib.sha256(Path(__file__).with_name("workbench_files.py").read_bytes()).hexdigest() if verified is not None else None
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
                meta = [item["name"], item["mime"], item["size"], validator]
                entry = (cache or {}).get(item["id"])
                reused = (verified is not None and item["id"] not in eager
                          and _reuse(prior, entry, meta, root / relative, cancelled))
                if not reused:
                    pending.append((item, relative))
                    inspect.append(relative)
                if verified is not None:
                    verified[item["id"]] = dict(meta=meta, path=relative)
                    if reused:
                        verified[item["id"]]["sha256"] = entry["sha256"]
                paths.append(relative)
                if source_files is not None:
                    source_files[relative] = item["id"]
                label = "　[教师选定的当前版本]" if item["id"] in selected and item["name"] not in incoming else ""
                lines.append(f"{relative}\t{item['name']}{label}")
                if number == len(rows) and ext in ("png", "jpg", "jpeg", "webp"):
                    references.append(relative)
            if number == len(rows):
                current = lines
            elif not resumed or lines:
                author = "工作台状态" if role == "assistant" and row.get("system_status") else role
                index.extend([f"第 {row.get('number', number)} 条　{author}", *lines])
                if not resumed:
                    index.append(row["content"])
                    for part in row.get("supplements", []):
                        if part["kind"] == "answer":
                            index.extend(["追问", part["question"], "教师回答", part["text"]])
                        elif part["kind"] == "steer":
                            index.extend(["教师追加", part["text"]])
                index.append("")

        # Resolve every ID, path and index in conversation order. Only cache
        # misses need the lease's existing transfer pool. Do not process a
        # partially transferred batch or let workers outlive this task.
        def receive(item, relative):
            if cancelled():
                raise Cancelled
            _receive(task, root, item, eager, history, relative)
            if verified is not None:
                verified[item["id"]]["sha256"] = _digest(root / relative, cancelled)

        batch = getattr(history, "batch", None)
        if batch and len(pending) > 1:
            batch(receive, iter(pending))
        else:
            for item, relative in pending:
                receive(item, relative)

        # Every original must pass, including old versions, before the model
        # or a reference decoder receives the first byte.
        for offset in range(0, len(inspect), MAX_FILES):
            helper(root, {"action": "inspect", "paths": inspect[offset:offset + MAX_FILES]}, cancelled)
        result = [{"type": "text", "text": rows[-1]["content"], "text_elements": []}]
        notes = []
        if index:
            (root / INDEX).write_text("\n".join(index), encoding="utf-8", newline="")
            notes.append(("历史文件版本" if resumed else "此前对话与附件") + "　" + INDEX)
        if current:
            notes.extend(["本轮附件", *current])
        if notes:
            result.append({"type": "text", "text": "\n\n" + "\n".join(notes), "text_elements": []})
        # Bind to the final workspace after the verified input directory moves.
        result.extend(dict(type="localImage", path=path, detail="original") for path in references)
        if cancelled():
            raise Cancelled
        return result
    except (ValueError, OSError, TypeError, KeyError, IndexError):
        raise TaskError(INPUT_ERROR) from None
