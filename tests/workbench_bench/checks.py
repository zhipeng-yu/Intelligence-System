"""Conservative evidence checks. They never assign a teacher rating."""
from __future__ import annotations

import re
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path

import pymupdf as pdf
from defusedxml import ElementTree
from PIL import Image

from automation.workbench_files import IMAGES, OFFICE, inspect_file


def compact(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def matching_spans(text, minutes, lessons=1):
    spans = []
    for line in text.splitlines():
        found = re.findall(r"(?<![\dPp])(\d{1,2})\s*[-—–~～至]\s*(\d{1,2})\s*分(?!屏|组|类|段)", line)
        # A repeated time label on one heading is a layout defect. Count
        # the actual duration once, without hiding conflicts or later repeats.
        if line.startswith("### ") and len(set(found)) == 1:
            found = found[:1]
        spans.extend(found)
    if not spans:
        spans = re.findall(r"(?m)^[|｜]\s*(\d{1,2})\s*[-—–~～至]\s*(\d{1,2})\s*[|｜]", text)
    end = count = 0
    for start, stop in spans:
        if int(start) != end or int(stop) <= end or int(stop) > minutes:
            return False
        end = int(stop)
        if end == minutes:
            end = 0
            count += 1
    return count == lessons and end == 0


def answers(text):
    return dict(Counter(re.findall(r"(?:答案|正确选项)[:：\s*为是]*([A-H])(?![A-Za-z])", text)))


def outline(text, source, checks, evidence):
    """Parse archived and current lesson Markdown. Unknown layouts need review."""
    parts = re.split(r"(?m)(?=^###\s)", text)
    lengths, groups, quotes, pages = [], [], [], []
    for part in parts:
        rendered = re.search(r"(?m)^\*\*(原文节选|教学改写)[^\n]*\*\*\n+([^\n]+)", part)
        if rendered:
            passage = rendered[2]
        elif "原文选段" in part:
            passage = "".join(re.findall(r"(?m)^>[ \t]*(.*)$", part))
        elif "阅读文段" in part and re.search(r"(?m)^\*{0,2}阅读文段", part):
            passage = re.split(r"(?m)^\*{0,2}解析", part.split("阅读文段", 1)[1])[0]
        else:
            continue
        citation = rendered[0].splitlines()[0] if rendered else part
        page = re.search(r"PDF\s*第?\s*([\d、—–\-至 ]+)\s*页", citation)
        numbers = [int(n) for n in re.findall(r"\d+", page[1])] if page else []
        pages.append(numbers)
        if "原文选段" in part or rendered and rendered[1] == "原文节选":
            quotes.append((numbers, passage))
        lengths.append(len(re.findall(r"[\u3400-\u9fff]", passage)))
        quizzes = re.findall(r"(?ms)^```quiz\n(.+?)^```$", part)
        if quizzes:
            groups.append(len(quizzes) >= 3 and any("开放题" in q for q in quizzes)
                          and any(re.search(r"(?m)^A\. .+\nB\. ", q) for q in quizzes)
                          and all(re.search(r"(?m)^答案[：:]\s*\S", q) for q in quizzes))
        else:
            questions = re.findall(r"(?m)^\s*\d+[.、．](.+)$", part)
            groups.append(len(questions) >= 3 and any(re.search("单选|选择题", q) for q in questions)
                          and any("开放" in q for q in questions))
    types = "混合" if quotes and len(quotes) < len(lengths) else "引文" if quotes else "改写"
    evidence.update(cjk=lengths, questions_ok=sum(groups), answers=answers(text), cited_pages=pages,
                    source_type=types if quotes or re.search("改写|编写|非逐字", text) else "待核对")
    counts = evidence["answers"]
    if sum(counts.values()) >= 4:
        evidence["concentrated"] = max(counts.values()) * 3 >= sum(counts.values()) * 2
    checks.update(
        two_lessons=matching_spans(text, 60, 2),
        length_tiers=sum(n >= 300 for n in lengths) >= 3 and sum(n >= 150 for n in lengths) >= 9,
        question_groups=len(groups) >= 9 and all(groups),
        pages_in_book=len(pages) >= 9 and all(p and 11 <= min(p) <= max(p) <= 124 for p in pages),
        labelled=evidence["source_type"] != "待核对",
    )
    if quotes and source:
        with pdf.open(source) as doc:
            def matches(numbers, quote):
                if not (numbers and 1 <= numbers[0] <= numbers[-1] <= min(124, len(doc))
                        and (len(numbers) <= 2 or numbers == list(range(numbers[0], numbers[-1] + 1)))):
                    return False
                excerpt = "".join(doc[n - 1].get_text() for n in range(numbers[0], numbers[-1] + 1))
                return bool(quote) and compact(quote).replace("*", "") in compact(excerpt).replace("*", "")
            evidence["matched_quotes"] = sum(matches(*pair) for pair in quotes)
            checks["quotes_on_page"] = evidence["matched_quotes"] == len(quotes)


def readable_document(path):
    """Return extracted text per page/slide, leaving all formatting to reviewers."""
    if path.suffix.lower() == ".pdf":
        with pdf.open(path) as book:
            if len(book) > 100:
                raise ValueError
            return [p.get_text() for p in book], {}
    with zipfile.ZipFile(path) as book:
        if path.suffix.lower() == ".docx":
            parts = ["word/document.xml"]
        elif path.suffix.lower() == ".pptx":
            parts = sorted((f for f in book.namelist() if re.fullmatch(r"ppt/slides/slide\d+.xml", f)),
                           key=lambda f: int(re.search(r"\d+", f)[0]))
        else:
            parts = [f for f in book.namelist() if re.fullmatch(r"xl/(?:sharedStrings|worksheets/sheet\d+).xml", f)]
        nodes = [ElementTree.fromstring(book.read(name), forbid_dtd=True) for name in parts]
        lines = ["".join(n.text or "" for n in tree.iter() if n.tag.split("}")[-1] in ("t", "v")) for tree in nodes]
        return lines, {
            "table": any(tree.find(".//{*}tbl") is not None for tree in nodes),
            "totals": [cell.findtext("{*}v") for tree in nodes for cell in tree.iterfind(".//{*}c")
                       if re.fullmatch(r"SUM\(\$?[A-Z]+\$?\d+:\$?[A-Z]+\$?\d+\)", cell.findtext("{*}f") or "", re.I)],
            "editable": all(line.strip() for line in lines),
        }


def evaluate(case, text, files=()):
    """Assess a locally collected reply and file list. Return no private excerpts."""
    checks, evidence = {}, {}
    images, pngs, docs, formats, texts = [], [], [], set(), []
    for file in files:
        path = Path(file)
        ext = path.suffix.lower().lstrip(".")
        try:
            if not path.is_file() or path.is_symlink() or not 0 < path.stat().st_size <= 105 * 1024**2:
                raise ValueError
            inspect_file(path, preview=False)
            if ext in IMAGES:
                with Image.open(path) as image:
                    images.append(image.size)
                    if ext == "png":
                        pngs.append(image.size)
            elif ext in OFFICE or ext == "pdf":
                pages, props = readable_document(path)
                docs.append((ext, pages, props))
            elif ext in ("md", "txt") and path.stat().st_size <= 2 * 1024**2:
                texts.append(path.read_text("utf-8-sig"))
            formats.add(ext)
        except Exception:
            checks["files_readable"] = False
    if files:
        checks.setdefault("files_readable", True)
    if case.get("outline"):
        text = max([text, *texts, *("\n".join(p) for _, p, _ in docs)], key=len)
        outline(text, case["files"][0] if case["files"] else None, checks, evidence)
        refs = re.findall(r"(?m)^!\[[^\]\n]*\]\(([^()\n]+)\)\s*$", text)
        if refs:
            evidence["pictures"] = len(refs)
            checks["image_files"] = set(refs) <= {Path(f).name for f in files if Path(f).suffix[1:].lower() in IMAGES}
    if images:
        evidence["pixels"] = images
    if case.get("portrait_4k"):
        checks["portrait_4k"] = any(w >= 2160 and h >= 3840 and h > w for w, h in images)
    if case.get("portrait"):
        checks["portrait"] = any(h > w for w, h in images)
    if "size" in case:
        checks["png_size"] = case["size"] in pngs
    if "formats" in case:
        checks["formats"] = formats.issuperset(case["formats"])
        for ext, pages, props in docs:
            if ext not in case["formats"]:
                continue
            body = compact("".join(pages))
            ok = (all(compact(w) in body for w in case.get("file_contains", ()))
                  and all(compact(w) not in body for w in case.get("file_excludes", ())))
            for prop in ("table", "editable"):
                if prop in case:
                    ok &= props.get(prop, False)
            if "expected_sum" in case:
                ok &= str(case["expected_sum"]) in props.get("totals", [])
            if "replacements" in case:
                ok &= all(body.count(token) == count for token, count in case["replacements"].items())
            if "answer_page" in case:
                ok &= len(pages) == 2 and all(n in pages[1] and n not in pages[0] for n in case["answer_page"])
            for key in ("pages", "slides"):
                if key in case:
                    ok &= len(pages) == case[key]
            checks[ext] = checks.get(ext, True) and ok
    normalized = compact(text)
    if case["anchors"]:
        checks["anchors"] = all(re.search(p, normalized, re.I) for p in case["anchors"])
    if "exclude" in case:
        checks["excluded"] = not any(re.search(p, normalized, re.I) for p in case["exclude"])
    if "ordered" in case:
        checks["order"] = bool(re.search(".*?".join(map(re.escape, case["ordered"])), normalized))
    if "max_chars" in case:
        checks["concise"] = len(normalized) <= case["max_chars"]
    if "exact" in case:
        checks["exact"] = text.strip() == case["exact"]
    if "questions" in case:
        numbers = re.findall(r"(?m)^\s*(?:\*\*)?(\d+)[.、．]", text)
        checks["numbered"] = list(map(int, numbers)) == list(range(1, case["questions"] + 1))
    if "choices" in case:
        evidence["answers"] = answers(text)
        checks["distribution"] = evidence["answers"] == case["choices"]
    if "minutes" in case:
        checks["minutes"] = matching_spans(text, case["minutes"])
    if case.get("interactive"):
        quizzes = re.findall(r"(?ms)^```quiz\n(.+?)^```$", text)
        checks["interactive"] = any(re.search(r"(?m)^答案[：:]\s*\S", q) and not re.search(r"(?m)^A[.、]", q)
                                    for q in quizzes)
    return {"checks": checks, "evidence": evidence}
