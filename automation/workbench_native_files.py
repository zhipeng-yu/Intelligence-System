"""Collect explicit attachments and native image receipts after all writers exit."""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re
import stat
import tempfile
import unicodedata
import zipfile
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
_CITATION = re.compile(r'::?codex-file-citation\{path="([^"\r\n]+)" purpose="(source|output)"\}')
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


def validated_output(root, path):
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


_OUTPUT_DIRS = {"out", "output", "outputs", "deliverables", "成品", "作品"}
_DOCUMENTS = {"docx", "xlsx", "pptx", "pdf", "zip", "html", "htm", "csv", "tsv"}
_SCRATCH = re.compile(r"^(?:~\$|(?:tmp|temp|draft|scratch|preview|thumb|check|render)(?:\d|[._ -]|$))"
                      r"|(?:草稿|初稿|临时|预览|中间图|缩略图)", re.I)


def candidates(root):
    """Observe this chat's root and designated output trees, never project dependencies."""
    result = {}
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            _check(folder, directory=True)
            for path in folder.iterdir():
                if path.name.startswith(".") or path.name.casefold() == "browser-preview.png":
                    continue
                try:
                    if (folder == root and path.name.casefold() not in _OUTPUT_DIRS
                            and path.suffix[1:].lower() not in FORMATS):
                        continue
                    info = safe_info(path)
                    if stat.S_ISDIR(info.st_mode):
                        if folder != root or path.name.casefold() in _OUTPUT_DIRS:
                            pending.append(path)
                    elif stat.S_ISREG(info.st_mode) and path.suffix[1:].lower() in FORMATS:
                        result[path] = info.st_size, info.st_mtime_ns, info.st_ino
                except (ValueError, OSError):
                    continue
        except (ValueError, OSError):
            continue
    return result


def inferred_output(root, path):
    if any(_SCRATCH.search(part) for part in path.relative_to(root).parts):
        return False
    ext = path.suffix[1:].lower()
    return (ext in _DOCUMENTS or FORMATS[ext].startswith(("audio/", "video/", "image/"))
            or path.parent != root and ext in ("txt", "md", "markdown"))


class _WebAssets(HTMLParser):
    """Only explicit static resources of this HTML, never directory contents."""
    def __init__(self):
        super().__init__()
        self.resources = []
        self.has_base = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "base" and attrs.get("href"):
            self.has_base = True
        if tag == "link" and "stylesheet" in (attrs.get("rel") or "").lower().split():
            self.resources.append((attrs.get("href"), ("text/css",)))
        elif tag in ("script", "img", "audio", "video", "source"):
            kinds = ("text/javascript",) if tag == "script" else ("image/", "audio/", "video/")
            self.resources.append((attrs.get("src"), kinds))


def _web_package(root, source, copy, remaining, cancelled):
    # Keep the source file unchanged. The companion archive works offline
    # and lets the browser resolve sibling paths without a host filesystem.
    bundle = copy.with_name(copy.name + ".zip")
    extension(bundle.name, OUTPUT_ERROR)
    parser = _WebAssets()
    with copy.open(encoding="utf-8-sig") as html:
        while chunk := html.read(65536):
            if cancelled():
                raise Cancelled
            parser.feed(chunk)
    parser.close()
    if parser.has_base:
        return
    parts = {copy: copy.name}
    for value, kinds in parser.resources:
        if not value:
            continue
        raw = unquote(re.split(r"[?#]", value.strip(), maxsplit=1)[0])
        if not raw or ":" in raw or raw.startswith(("/", "\\")) or "\\" in raw:
            continue
        path = source.parent / raw
        try:
            relative = path.relative_to(source.parent)
            if any(part.startswith(".") for part in relative.parts):
                continue
            if not FORMATS.get(path.suffix[1:].lower(), "").startswith(kinds):
                continue
            validated_output(root, path)
            parts[path] = relative.as_posix()
        except (ValueError, OSError, TaskError):
            continue
    if len(parts) < 2:
        return
    # Match the existing archive reader. An optional package must never
    # crowd out the original files or make them fail validation.
    from .workbench_files import MAX_EXPANDED
    if len(parts) > 1024 or sum(p.stat().st_size for p in parts) > min(remaining, MAX_EXPANDED):
        return
    with tempfile.TemporaryDirectory(dir=copy.parent) as folder:
        temp = Path(folder) / bundle.name
        with zipfile.ZipFile(temp, "x", strict_timestamps=False) as archive:
            for path, name in parts.items():
                with path.open("rb") as data, archive.open(name, "w") as out:
                    chunk = data.read(65536)
                    if chunk.startswith((b"PK\x03\x04", b"PK\x05\x06", b"7z\xbc\xaf", b"Rar!", b"\x1f\x8b")):
                        return
                    while chunk:
                        if cancelled():
                            raise Cancelled
                        out.write(chunk)
                        chunk = data.read(65536)
        if temp.stat().st_size <= remaining and not bundle.exists():
            temp.rename(bundle)
            return bundle


def prose_paths(root, mentioned, quoted):
    """Plain paths outside designated output folders need an exact mention."""
    names = set(quoted)
    names.update(re.findall(r'(?<![\w./\\:])(?:[\w.-]+[/\\])+[\w.-]+\.[a-zA-Z0-9]+', mentioned))
    for name in sorted(names):
        if "/" not in name and "\\" not in name:
            continue
        try:
            path, _ = _local(root, name)
            if len(path.relative_to(root).parts) > 1:
                validated_output(root, path)
                yield path
        except (ValueError, OSError, TaskError):
            continue


def _rewrite(text, replace, cite, prose, quoted):
    lines = []
    fence = None
    for line in text.splitlines(keepends=True):
        marker = _FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = None
        elif marker:
            fence = marker[1]
        else:
            # Exclude examples, URL targets and explicit links from name inference.
            prose.append(_CITATION.sub(" ", _LINK.sub(" ", line)))
            parts = []
            pos = 0
            for match in _LINK.finditer(line):
                if match[3] is None:
                    quoted.add(match[0][1:-1].replace("\\", "/").casefold())
                parts.extend((_CITATION.sub(cite, line[pos:match.start()]), replace(match)))
                pos = match.end()
            parts.append(_CITATION.sub(cite, line[pos:]))
            line = "".join(parts)
        lines.append(line)
    return "".join(lines)


def collect(root: Path, answer: str, images: list[Path], *, cancelled=lambda: False,
            destination: Path | None = None, baseline=None, before=None,
            source_files=None, sources=None, issues=None, questions=False) -> tuple[str, list[Path]]:
    """Use a fresh private cwd, optionally populated by workspace.restore().

    With destination=task/out the worker's usual workbench_execution.collect
    validates the private copies in its isolated reader before upload. For
    standalone use validate the originals here, outside the model's cwd.
    """
    if cancelled():
        raise Cancelled
    baseline = baseline or set()
    selected = {}
    prose, quoted = [], set()
    if issues is None:
        issues = []
    names = set()
    size = 0

    def select(path):
        nonlocal size
        if cancelled():
            raise Cancelled
        if path in selected:
            return selected[path]
        info = validated_output(root, path)
        name = path.name
        if destination is not None:
            # Flat attachment names are also the page's Markdown targets.
            name = unicodedata.normalize("NFC", name).replace("(", "（").replace(")", "）")
        extension(name, OUTPUT_ERROR)
        if name.casefold() in names:
            index = 2
            original = Path(name)
            while name.casefold() in names:
                name = f"{original.stem}（{index}）{original.suffix}"
                index += 1
            extension(name, OUTPUT_ERROR)
        if len(selected) >= MAX_FILES or not 0 < info.st_size <= LIMIT - size:
            raise ValueError
        selected[path] = name
        names.add(name.casefold())
        size += info.st_size
        return name

    def replace(match):
        try:
            return link(match)
        except (OSError, ValueError, TaskError):
            issues.append("link:" + Path((match[3] or "").split("?")[0].rstrip(">")).name)
            # Keep the model's label, never substitute another file or expose
            # an invalid local path as a browser target.
            return match[2] or ""

    def cite(match):
        target, purpose = match.groups()
        try:
            if purpose == "source":
                path, _ = _local(root, target)
                key = path.relative_to(root).as_posix().lower()
                if sources is not None and key in (source_files or {}):
                    sources[key] = source_files[key]
                    return f':codex-file-citation{{path="{key}" purpose="source"}}'
                issues.append("source:" + Path(target).name)
                return ""
            if any(c in target for c in "<>"):
                raise ValueError
            return replace(_LINK.fullmatch("[](<" + target + ">)"))
        except (OSError, ValueError, TaskError):
            issues.append("citation:" + Path(target).name)
            return ""

    def link(match):
        marker, label, target = match.groups()
        if target is None:
            return match[0]
        target = re.sub(r""" +(?:"[^"]*"|'[^']*')$""", "", target.strip())
        if target.startswith("<") and target.endswith(">"):
            target = target[1:-1]
        if re.match(r"^(?:https?://|mailto:|#)", target, re.I):
            return match[0]
        # A URI fragment or query belongs to the viewer, not the filename.
        # Encoded literal '#' remains part of the filename.
        page = re.search(r"#page=([1-9][0-9]*)$", target, re.I)
        target = re.split(r"[?#]", target, maxsplit=1)[0]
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
        suffix = f"#page={page[1]}" if page and name.lower().endswith(".pdf") else ""
        return f"{marker}[{label if marker else label or name}]({name}{suffix})"

    try:
        _check(root, directory=True)
        if not isinstance(answer, str) or "\0" in answer:
            raise ValueError
        content = _rewrite(answer, replace, cite, prose, quoted)
        if before is not None:
            mentioned = re.sub(r"https?://\S+", "", "\n".join(prose))
            for path in prose_paths(root, mentioned, quoted):
                try:
                    info = validated_output(root, path)
                    if before.get(path) == (info.st_size, info.st_mtime_ns, info.st_ino):
                        continue
                    select(path)
                except (ValueError, TaskError, OSError):
                    issues.append("file:" + path.name)
            fresh = {}
            for path, stamp in candidates(root).items():
                if before.get(path) != stamp:
                    fresh.setdefault(path.name.casefold(), []).append(path)
            for paths in fresh.values():
                if len(paths) != 1 or paths[0] in selected:
                    continue
                path = paths[0]
                # Require a complete filename, not the suffix of another path.
                token = r"(?<![a-z0-9_./\\-])(?:out[/\\])?" if path.parent != root else r"(?<![a-z0-9_./\\-])"
                if (path.name.casefold() in quoted or path.relative_to(root).as_posix().casefold() in quoted
                        or re.search(token + re.escape(path.name) + r"(?![a-z0-9_-]|\.[a-z0-9])", mentioned, re.I)):
                    try:
                        select(path)
                    except (ValueError, TaskError, OSError):
                        issues.append("file:" + path.name)
            # Keep explicit links first. A final answer often omits some or
            # all links. Only infer new/changed deliverables, never inputs,
            # installation files, browser frames or an older version.
            claimed = {p.name.casefold() for p in selected}
            for name, paths in fresh.items():
                if name in claimed:
                    continue
                choices = [p for p in paths if inferred_output(root, p)]
                public = [p for p in choices if p.parent != root]
                for path in sorted(public or choices):
                    try:
                        select(path)
                    except (ValueError, TaskError, OSError):
                        issues.append("file:" + path.name)
        # On the local route images contains only this turn's signed receipts.
        # An unrelated document link or broken sibling must not suppress them.
        if before is not None or not selected and not issues:
            for image in images:
                try:
                    if (image.parent != root / "images"
                            or not FORMATS[extension(image.name, OUTPUT_ERROR)].startswith("image/")):
                        raise ValueError
                    select(image)
                except (OSError, ValueError, TaskError):
                    issues.append("image:" + image.name)
        if not content.strip() and not selected and not questions and not issues:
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
            try:
                with source.open("rb") as src, path.open("xb") as dst:
                    while chunk := src.read(1024 * 1024):
                        if cancelled():
                            raise Cancelled
                        dst.write(chunk)
                outputs.append(path)
            except OSError:
                issues.append("copy:" + name)
        if before is not None:
            for source, name in selected.items():
                if (source.suffix.lower() not in (".html", ".htm") or destination / name not in outputs
                        or (name + ".zip").casefold() in names or len(outputs) >= MAX_FILES):
                    continue
                try:
                    bundle = _web_package(root, source, destination / name, LIMIT-size, cancelled)
                    if bundle:
                        size += bundle.stat().st_size
                        outputs.append(bundle)
                except (OSError, ValueError, TaskError, AssertionError, zipfile.LargeZipFile):
                    issues.append("bundle:" + name)
        return content, outputs
    except (OSError, ValueError):
        raise TaskError(OUTPUT_ERROR) from None
