"""Short-lived, offline document reader and test PDF writer for the workbench.

Invoked by workbench_worker with -I in a fresh directory. No transport, shell,
office automation, network fetches or extraction of user-supplied file names.
"""
from __future__ import annotations

import io
import json
import re
import stat
import sys
import zipfile
from pathlib import Path

import pymupdf as pdf
from defusedxml import ElementTree
from PIL import Image, ImageOps, features


IMAGES = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}
MEDIA = {"mp4", "mov", "webm", "m4a", "mp3", "wav", "ogg", "flac"}
OFFICE = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
MAX_EXPANDED = 100 * 1024 * 1024


def excerpt(value, limit=65):
    return " ".join(value.split())[:limit]


def picture(path, ext, preview):
    # WebP decoders buffer the entire compressed stream before checking pixels.
    if preview and ext == "webp" and path.stat().st_size > 100 * 1024 * 1024:
        raise ValueError
    with Image.open(path, formats=[IMAGES[ext]]) as source:
        if preview and source.width * source.height > 32_000_000:
            raise ValueError
        label = f"图片 {source.width} × {source.height} 像素"
        if not preview:
            source.load()
            return label, None
        source.thumbnail((1280, 960))
        image = ImageOps.exif_transpose(source).convert("RGBA")
        white = Image.new("RGB", image.size, "white")
        white.paste(image, mask=image.getchannel("A"))
        data = io.BytesIO()
        white.save(data, format="PNG")
        return label, data.getvalue()


def document(path, preview):
    with pdf.open(path, filetype="pdf") as doc:
        if doc.needs_pass or doc.is_repaired or not doc.page_count or not doc.is_pdf:
            raise ValueError
        page = doc[0]
        if page.rect.is_empty or page.rect.is_infinite:
            raise ValueError
        if not preview:
            return f"PDF 共 {doc.page_count} 页", None
        zoom = min(1280 / page.rect.width, 960 / page.rect.height)
        preview = page.get_pixmap(matrix=pdf.Matrix(zoom, zoom), alpha=False, annots=False)
        return f"PDF 共 {doc.page_count} 页　{excerpt(page.get_text(), 40)}", preview.tobytes("png")


def archive(path, ext, budget=None):
    """Check all member sizes and CRCs, keeping only the OOXML parts we read."""
    if budget is None:
        budget = {"entries": 1024, "bytes": MAX_EXPANDED}
    with zipfile.ZipFile(path) as book:
        entries = book.infolist()
        budget["entries"] -= len(entries)
        if not entries or budget["entries"] < 0:
            raise ValueError
        names = set()
        files = []
        for info in entries:
            name = info.filename
            if (not name or name != info.orig_filename or re.search(r"[\\:\x00-\x1f]", name)
                    or any(part in {"", ".", ".."} for part in name.rstrip("/").split("/"))
                    or name.casefold() in names or info.flag_bits & ~0x80e
                    or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR)
                    or name.lower().endswith((".zip", ".7z", ".rar", ".gz", ".tar", ".docm",
                                               ".xlsm", ".pptm", "vbaproject.bin"))):
                raise ValueError
            names.add(name.casefold())
            if info.is_dir():
                continue
            if info.file_size > budget["bytes"]:
                raise ValueError
            files.append(name)
            inner = Path(name).suffix[1:].lower()
            if ext == "zip" and inner in OFFICE:
                budget["bytes"] -= info.file_size
                archive(io.BytesIO(book.read(info)), inner, budget)
                continue
            if ext != "zip" and re.search(r"(?:^|/)(?:activex|embeddings|macrosheets|vba[^/]*)(?:/|$)", name, re.I):
                raise ValueError
            with book.open(info) as member:
                first = member.read(8)
                if first.startswith((b"PK\x03\x04", b"PK\x05\x06", b"7z\xbc\xaf", b"Rar!", b"\x1f\x8b")):
                    raise ValueError
                count = len(first)
                while chunk := member.read(65536):
                    count += len(chunk)
                    if count > budget["bytes"]:
                        raise ValueError
                if count != info.file_size:
                    raise ValueError
                budget["bytes"] -= count
        if not files:
            raise ValueError
        if ext == "zip":
            return f"ZIP 含 {len(files)} 个文件　{excerpt('、'.join(files), 45)}", None

        def xml(name):
            if book.getinfo(name).file_size > 16 * 1024 * 1024:
                raise ValueError
            return ElementTree.fromstring(book.read(name), forbid_dtd=True)

        types = xml("[Content_Types].xml")
        if any("macroenabled" in node.get("ContentType", "").lower() for node in types):
            raise ValueError
        root = xml(OFFICE[ext])
        if ext == "docx":
            if not root.tag.endswith("}document"):
                raise ValueError
            return "Word　" + excerpt(" ".join(n.text or "" for n in root.iterfind(".//{*}t"))), None
        if ext == "pptx":
            slides = [n for n in files if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
            if not slides or not root.tag.endswith("}presentation"):
                raise ValueError
            first_slide = xml(min(slides, key=lambda n: int(re.search(r"\d+", n).group())))
            title = " ".join(n.text or "" for n in first_slide.iterfind(".//{*}t"))
            return f"PowerPoint 共 {len(slides)} 页　{excerpt(title, 42)}", None
        sheets = root.findall(".//{*}sheet")
        if not sheets or not root.tag.endswith("}workbook"):
            raise ValueError
        worksheet = xml(next(n for n in files if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)))
        shared = xml("xl/sharedStrings.xml") if "xl/sharedStrings.xml" in files else []
        cells = []
        for cell in worksheet.iterfind(".//{*}c"):
            value = cell.findtext("{*}v") or cell.findtext("{*}is/{*}t") or ""
            if value and cell.get("t") == "s":
                value = "".join(shared[int(value)].itertext())
            if value:
                cells.append(value)
            if len(cells) == 8:
                break
        return f"Excel 共 {len(sheets)} 张表　{excerpt(' / '.join(cells), 45)}", None


def inspect_file(path, preview=True):
    ext = path.suffix.lower()[1:]
    if ext in IMAGES:
        return picture(path, ext, preview)
    if ext == "svg":
        root = ElementTree.parse(path).getroot()
        if root.tag not in ("svg", "{http://www.w3.org/2000/svg}svg"):
            raise ValueError
        return "SVG", None
    if ext == "pdf":
        return document(path, preview)
    if ext in MEDIA:
        # Pages checks the container signature on both upload paths. Leave
        # decoding to the local tools selected for the actual task.
        return f"{ext.upper()} 媒体文件　{path.stat().st_size} 字节", None
    if ext in OFFICE or ext == "zip":
        if path.stat().st_size > MAX_EXPANDED + 4 * 1024 * 1024:
            raise ValueError
        return archive(path, ext)
    sample = ""
    with path.open("r", encoding="utf-8-sig") as text:
        while chunk := text.read(128 * 1024):
            if "\0" in chunk:
                raise ValueError
            if len(sample) < 45:
                sample = excerpt(sample + chunk, 45)
    if not sample:
        raise ValueError
    # Large JSON is received as UTF-8 text, never materialized as a Python tree.
    if ext == "json" and path.stat().st_size <= 1024 * 1024:
        json.loads(path.read_text(encoding="utf-8-sig"))
    return f"{ext.upper()} 文本　{sample}", None


def demo_pdf(path, request, details, preview, answer_page):
    """Use an embedded CJK font and an actual source thumbnail, never fake OCR."""
    font = pdf.Font("cjk")
    ink = (0.10, 0.17, 0.26)
    accent = (0.12, 0.34, 0.57)
    muted = (0.32, 0.39, 0.47)
    with pdf.open() as doc:
        def line(y, text, size=12, color=ink, *, right=False):
            while font.text_length(text, size) > 498:
                text = text[:-2] + "…"
            x = 547 - font.text_length(text, size) if right else 48
            page.insert_text((x, y), text, fontsize=size, fontname="Droid", color=color)

        for number in range(1, 3 if answer_page else 2):
            page = doc.new_page(width=595, height=842)
            page.insert_font(fontname="Droid", fontbuffer=font.buffer)
            line(51, "乐读    /    AI 工作台", 12, accent)
            line(51, "测试样例    ·    未调用模型", 12, accent, right=True)
            page.draw_line((48, 68), (547, 68), color=accent, width=1.3)
            line(114, "课堂练习" if number == 1 else "参考答案", 27)
            line(143, "本轮要求　" + excerpt(request, 75), 12, muted)
            if number == 1:
                line(188, "01    阅读材料", 16, accent)
                for i, detail in enumerate(details):
                    line(214 + i * 17, detail, 10, muted)
                if preview:
                    page.insert_image(pdf.Rect(48, 301, 547, 536), stream=preview)
                else:
                    line(338, "写下你从材料中发现的数学问题。", 13)
                    for y in (392, 446, 500):
                        page.draw_line((48, y), (547, y), color=(0.75, 0.80, 0.85), width=0.5)
                line(576, "02    口算练习", 16, accent)
                line(627, "1.    36 + 28  =  ______                 2.    72 - 19  =  ______", 15)
                line(684, "3.    18 × 4   =  ______                 4.    63 ÷ 7    =  ______", 15)
                if not answer_page:
                    line(745, "参考答案　1. 64　　 2. 53　　 3. 72　　 4. 9", 12, muted)
            else:
                line(193, "口算练习", 16, accent)
                for i, item in enumerate(("36 + 28  =  64", "72 - 19  =  53", "18 × 4   =  72", "63 ÷ 7    =  9")):
                    line(251 + i * 63, f"{i + 1}.    {item}", 17)
            page.draw_line((48, 774), (547, 774), color=muted, width=0.5)
            line(799, "题目与答案为固定示例，仅用于检查收发和排版。", 10, muted)
            line(799, f"第 {number} 页", 10, muted, right=True)
        doc.subset_fonts()
        doc.save(path, deflate=True, garbage=4)
    with pdf.open(path) as check:
        if check.page_count != (2 if answer_page else 1):
            raise ValueError
        for page in check:
            if "测试样例" not in page.get_text():
                raise ValueError
            page.get_pixmap(matrix=pdf.Matrix(0.5, 0.5))


def demo(job):
    messages = job["messages"]
    request = messages[-1]["content"]
    last = next((m for m in reversed(messages) if m["role"] == "user" and m["files"]), None)
    details, preview = [], None
    if last:
        for item in last["files"][:4]:
            summary, image = inspect_file(Path(item["path"]))
            details.append(summary)
            preview = preview or image
    omitted = len(last["files"]) - len(details) if last else 0
    notice = f"另有 {omitted} 个附件未展开。" if omitted else ""
    separate = bool(re.search("答案|另起一页|最后一页|末页", request))
    name = "课堂练习（答案另页）.pdf" if separate else "课堂练习.pdf"
    lines = details + ([notice] if notice else [])
    demo_pdf(Path("out", name), request, lines or ["本轮没有可预览的附件。"], preview, separate)
    text = "测试样例 · 未调用模型。\n"
    if details:
        text += "\n- **已读取**　" + "、".join(details) + "。" + notice
    text += "\n- **文档内容**　" + ("固定口算题的答案已移至最后一页。" if separate else "已生成包含固定口算题和答案的练习样张。")
    text += f"\n- **PDF**　{name}，共 {2 if separate else 1} 页。"
    outputs = [name]
    if re.search(r"png|(?:导出|保存|转成|生成)(?:成|为)?图片", request, re.I):
        with pdf.open(Path("out", name)) as doc:
            for page in doc:
                filename = f"课堂练习-第{page.number + 1}页.png"
                image = page.get_pixmap(matrix=pdf.Matrix(2, 2), alpha=False)
                image.save(Path("out", filename))
                outputs.append(filename)
        text += f"\n- **PNG**　另附每页的 PNG 图片。每页 {image.width} × {image.height} 像素。"
    return {"content": text, "files": outputs}


if __name__ == "__main__":
    # Errors are deliberately reported by stage only, without filenames or content.
    pdf.TOOLS.mupdf_display_errors(False)
    pdf.TOOLS.mupdf_display_warnings(False)
    try:
        payload = json.load(sys.stdin.buffer)
        if payload["action"] == "check":
            if not features.check("webp") or not pdf.Font("cjk").has_glyph(ord("读")):
                raise ValueError
            result = {"ok": True}
        elif payload["action"] in ("inspect", "inspect_outputs"):
            invalid = []
            for filename in payload["paths"]:
                try:
                    inspect_file(Path(filename), preview=False)
                except Exception:
                    if payload["action"] == "inspect":
                        raise
                    invalid.append(filename)
                pdf.TOOLS.store_shrink(90)
            result = {"invalid": invalid} if payload["action"] == "inspect_outputs" else {"ok": True}
        else:
            result = demo(payload)
        sys.stdout.buffer.write(json.dumps(result).encode("utf-8"))
    except Exception:
        sys.exit(2)
