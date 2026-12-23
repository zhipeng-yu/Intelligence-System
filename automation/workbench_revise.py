"""Literal, simultaneous edits to ordinary Word paragraphs and table cells."""
from bisect import bisect_right
from collections import defaultdict
from itertools import accumulate
from pathlib import Path
import posixpath
import re
from xml.etree.ElementTree import ParseError
import zipfile

from lxml import etree

from .workbench_files import MAX_EXPANDED, inspect_file


MAIN = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
XML_LIMIT = 16 * 1024 * 1024


def _document(book):
    # The normal file validator handles ZIP paths, CRCs, expansion and macro
    # names. For copying parts verbatim, also reject active or external parts.
    names = set(book.namelist())
    document = None
    for info in book.infolist():
        name = info.filename
        if info.is_dir() or name.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp")):
            continue
        if not name.lower().endswith((".xml", ".rels")) or info.file_size > XML_LIMIT:
            raise ValueError
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
        root = etree.fromstring(book.read(info), parser)
        if root.getroottree().docinfo.doctype:
            raise ValueError
        if name.lower().endswith(".rels"):
            base = posixpath.dirname(posixpath.dirname(name))
            for rel in root:
                target = rel.get("Target", "")
                if (rel.get("TargetMode", "Internal") != "Internal"
                        or not re.fullmatch(r"[\w ./-]+", target)
                        or posixpath.normpath(posixpath.join(base, target)) not in names):
                    raise ValueError
        elif name == "[Content_Types].xml":
            if any(re.search("macro|vba|activex|oleobject", el.get("ContentType", ""), re.I) for el in root):
                raise ValueError
        elif name.startswith("word/"):
            if any(root.find(".//" + W + tag) is not None
                   for tag in ("instrText", "fldSimple", "altChunk", "object", "pict")):
                raise ValueError
        if name == MAIN:
            document = root
    if document is None or document.tag != W + "document" or document.find(W + "body") is None:
        raise ValueError
    return document


def _segments(paragraph):
    # Do not match across tabs, drawings, breaks, or non-text controls.
    nodes = []
    for run in paragraph:
        for child in (run if run.tag == W + "r" else [run]):
            if child.tag == W + "t":
                if child.text:
                    nodes.append(child)
            elif child.tag not in (W + "rPr", W + "pPr") and nodes:
                yield nodes
                nodes = []
    if nodes:
        yield nodes


def _edit(document, changes):
    pattern = re.compile("|".join(re.escape(s) for s in sorted(changes, key=len, reverse=True)))
    found = set()
    count = added = 0
    for paragraph in document.iter(W + "p"):
        for nodes in _segments(paragraph):
            starts = list(accumulate((len(n.text) for n in nodes), initial=0))
            edits = defaultdict(list)
            for match in pattern.finditer("".join(n.text for n in nodes)):
                old = match.group()
                new = changes[old]
                count += 1
                added += len(new)
                if count > 50000 or added > XML_LIMIT:
                    raise ValueError
                found.add(old)
                # Preserve the formatting boundary between runs. The last
                # affected run absorbs any increase in replacement length.
                first = bisect_right(starts, match.start()) - 1
                last = bisect_right(starts, match.end() - 1) - 1
                for i in range(first, last + 1):
                    a = max(starts[i], match.start())
                    b = min(starts[i + 1], match.end())
                    end = None if i == last else b - match.start()
                    text = new[a - match.start():end]
                    edits[i].append((a - starts[i], b - starts[i], text))
            for i, parts in edits.items():
                node = nodes[i]
                chunks, pos = [], 0
                for a, b, text in parts:
                    chunks.extend((node.text[pos:a], text))
                    pos = b
                node.text = "".join(chunks) + node.text[pos:]
                if node.text != node.text.strip():
                    node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    if found != changes.keys():
        raise ValueError
    return count


def revise_word(path: Path, replacements: list[dict], stream) -> int:
    """The caller supplies a checked job-local input and a temporary output."""
    if path.suffix.lower() != ".docx" or not isinstance(replacements, list) or not 1 <= len(replacements) <= 128:
        raise ValueError
    changes = {}
    for pair in replacements:
        if (not isinstance(pair, dict) or set(pair) != {"from", "to"}
                or any(not isinstance(s, str) or len(s) > 16000 or re.search(r"[\x00-\x1f]", s)
                       for s in pair.values())):
            raise ValueError
        old, new = pair["from"], pair["to"]
        if not old.strip() or old in changes or old == new:
            raise ValueError
        changes[old] = new
    try:
        inspect_file(path, preview=False)
        with zipfile.ZipFile(path) as source:
            document = _document(source)
            count = _edit(document, changes)
            xml = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
            other = sum(i.file_size for i in source.infolist() if i.filename != MAIN)
            if len(xml) > min(XML_LIMIT, MAX_EXPANDED - other):
                raise ValueError
            with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as target:
                for name in source.namelist():
                    target.writestr(name, xml if name == MAIN else source.read(name))
            return count
    except (KeyError, zipfile.BadZipFile, ParseError, etree.XMLSyntaxError) as exc:
        raise ValueError from exc
