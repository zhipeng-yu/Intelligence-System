"""Tools scoped to a single ephemeral workbench job. No ambient desktop access."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import stat
import sys
from pathlib import Path

from .workbench_execution import (
    FORMATS, LIMIT, MAX_FILES, OUTPUT_ERROR, Cancelled, TaskError, clean_environment,
    collect, communicate, extension, helper,
)
from .workbench_lesson import LESSON_HELP, audit_lesson

DESIGN = Path(__file__).with_name("workbench_design.py").resolve()
ARTWORK = DESIGN.with_name("workbench_artwork.py")
OCR = DESIGN.with_name("workbench_ocr.ps1")
PICTURES = {"png", "jpg", "jpeg", "webp"}


def tool(name, description, fields, required=()):
    return {"type": "function", "name": name, "description": description,
            "inputSchema": {"type": "object", "properties": fields,
                            "required": list(required), "additionalProperties": False}}


STRING = {"type": "string"}
STRINGS = {"type": "array", "items": STRING}
NUMBER = {"type": "integer", "minimum": 1}


def local_file(root, relative):
    parts = relative.split("/")
    if len(parts) != 2 or parts[0] not in ("in", "out", "work"):
        raise ValueError
    extension(parts[1])
    path = root.joinpath(*parts)
    attr = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(attr.st_mode) or attr.st_nlink != 1
            or getattr(attr, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError
    return path


class History:
    """Resolve private message pages and handles. Never give the model a lease or a storage key."""
    def __init__(self, messages, cursor, earlier, load):
        self.pages = [messages]
        self.cursor = cursor
        self.earlier = earlier
        self.load = load
        self.files = {}
        self.loaded = {}
        self.size = 0

    def describe(self, messages):
        """Bind only file names and local handles to the matching history page."""
        if len(messages) != len(self.pages[0]):
            return
        # Limit the automatic file index. Everything else remains available
        # with the paginated history tool. Never send storage keys or file IDs.
        budget = 6000
        for index in reversed(range(len(messages)-1)):
            msg = messages[index]
            if not msg.get("omitted_files"):
                continue
            for n, data in enumerate(self.pages[0][index]["files"], 1):
                handle = f"1-{index+1}-{n}"
                budget -= len(data["name"]) + len(handle) + 32
                if budget < 0:
                    return
                self.files[handle] = data
                msg.setdefault("prior_files", []).append({"handle": handle, "name": data["name"]})

    def page(self, page, offset=0):
        if type(page) is not int or not 1 <= page <= len(self.pages) + 1 or offset < 0:
            raise ValueError
        if page > len(self.pages):
            if not self.cursor:
                return {"end": True}
            result = self.earlier(self.cursor)
            self.cursor = result["next_cursor"]
            self.pages.append(result["messages"])
        items = []
        for index, msg in enumerate(self.pages[page-1]):
            files = []
            for n, data in enumerate(msg["files"]):
                handle = f"{page}-{index+1}-{n+1}"
                self.files[handle] = data
                files.append({"handle": handle, "name": data["name"]})
            items.append({"role": msg["role"], "content": msg["content"], "files": files})
        content = json.dumps(items, ensure_ascii=False)
        return {"page": page, "history": content[offset:offset+40000],
                "next_offset": offset+40000 if len(content) > offset+40000 else None,
                "earlier": page < len(self.pages) or bool(self.cursor)}

    def open(self, root, handle, cancelled):
        if handle in self.loaded:
            return self.loaded[handle]
        item = self.files[handle]
        ext = extension(item["name"])
        if (item["mime"] != FORMATS[ext] or not 0 < item["size"] <= LIMIT - self.size
                or len(self.loaded) >= MAX_FILES or cancelled()):
            raise ValueError
        rel = f"in/version-{secrets.token_hex(8)}.{ext}"
        with (root / rel).open("xb") as stream:
            self.load(item, stream)
            if stream.tell() != item["size"]:
                raise ValueError
        helper(root, {"action": "inspect", "paths": [rel]}, cancelled)
        self.size += item["size"]
        self.loaded[handle] = rel
        return rel


def answer(text, images=(), success=True):
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False)
    items = [{"type": "inputText", "text": text[:100000]}]
    for image in images:
        if not image.startswith(("data:image/jpeg;base64,", "data:image/png;base64,")):
            raise ValueError
        items.append({"type": "inputImage", "imageUrl": image})
    return {"success": success, "contentItems": items}


def fingerprint(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def recognize(root, preview, cancelled):
    """Optional local reading aid. Only sanitized pixels reach the fixed OCR script."""
    if os.name != "nt" or not OCR.is_file():
        return []
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    data = base64.b64decode(preview["image"].split(",", 1)[1], validate=True)
    try:
        raw = communicate(root, [str(shell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                                "-File", str(OCR)], clean_environment(root), data, cancelled, 12, OUTPUT_ERROR)
        lines = json.loads(raw)
        sx, sy = (a/b for a, b in zip(preview["pixels"], preview["sent"]))
        for line in lines:
            line["box"] = [round(v*s) for v, s in zip(line["box"], (sx, sy, sx, sy))]
        return lines
    except (TaskError, ValueError, OSError, TypeError, KeyError):
        return []


class Tools:
    def __init__(self, root, cancelled, *, history=None, consult=None, native=None):
        self.root = root
        self.cancelled = cancelled
        self.history = history
        self.consult = consult
        self.native = native
        self.delivery = None
        self.generated = {}
        self.proofs = {}
        self.dimensions = {}
        self.request = ""
        self.selected = {}
        self.pending = set()
        self.written = set()
        self.lessons = {}
        self.lesson_pages = {}
        self.failed_audits = 0
        self.drafts = {}
        self.options = {}
        self.only_files = False
        self.python = None
        (root / "work").mkdir(mode=0o700, exist_ok=True)
        if (root / "work").resolve() != root / "work":
            raise ValueError
        self.specs = [
            tool("revise_draft", "局部修正本任务最近一次 design 或带 name 的 audit_lesson 参数并重新制作校验，避免重写长稿。name 为原文件名。edits 为 JSON 数组序列化后的字符串，例 [{\"path\":[\"layers\",2,\"y\"],\"value\":70}] 或 [{\"path\":[\"lessons\",0,\"sections\",1,\"text\"],\"value\":\"修订正文\"}]。序号从 0 起，可补充缺失字段，不能改文件名或放宽审核条件。连续最多修两次，再 deliver。",
                 {"name": STRING, "edits": STRING}, ["name", "edits"]),
            tool("audit_lesson", LESSON_HELP + " 可选 name 如 课堂讲稿.md，通过后自动写出可交付讲稿并在交付时展示全文。",
                 {"spec": STRING, "name": STRING}, ["spec"]),
            tool("pdf_figure", "从本轮或已恢复的 in/ PDF 指定页裁出最大可见插图，或用 box=[左,上,宽,高] 按页面千分比截取。返回真实预览，确认内容再用 deliver 交付 PNG，图注标页码。",
                 {"path": STRING, "page": NUMBER, "name": STRING,
                  "box": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4}},
                 ["path", "page", "name"]),
            tool("pdf_text", "批量提取 PDF 指定页起的正文和页码。每批至多50页、3万字，扫描页或截断处可用 read_file 查看原页。",
                 {"path": STRING, "start": NUMBER, "count": {"type": "integer", "minimum": 1, "maximum": 50},
                  "offset": {"type": "integer", "minimum": 0, "description": "续读时用 next_page 和 next_offset"}},
                 ["path", "start", "count"]),
            tool("read_file", "打开任务文件或成品。图片可传 region:[x,y,w,h] 核对原图局部。PDF 可按页查看，长文本每页 3 万字符。",
                 {"path": STRING, "page": NUMBER, "region": {"type":"array","items":{"type":"integer"},
                                                            "minItems":4,"maxItems":4}}, ["path"]),
            tool("write_file", "将完整 UTF-8 文本、Markdown、源代码、HTML 或数据表保存到 out/，同名替换。仅提供文件名。",
                 {"name": STRING, "body": STRING}, ["name", "body"]),
            tool("deliver", "验证并选定本轮全部成品文件名（不带目录）。如预览有误或改写成品，修正后重新调用，确认 verified 与需求一致。",
                 {"names": STRINGS}, ["names"]),
        ]
        if DESIGN.is_file():
            from .workbench_design import TOOLS_HELP
            self.specs.append(tool("design", "制作图文海报、PDF、Word、PPTX 或 Excel。spec 传完整 JSON 字符串。"
                                   + TOOLS_HELP, {"spec": STRING}, ["spec"]))
        if history:
            self.specs.extend([
                tool("history", "按需找回本对话早期要求和各版本附件。第1页为最近12轮，页码递增向前查找，按 next_offset 续读。",
                     {"page": NUMBER, "offset": {"type": "integer", "minimum": 0}}, ["page"]),
                tool("restore_file", "用 prior_files 或 history 中的 handle 取回本次对话中的文件。返回可直接用于编辑的 in/ 路径和图片预览。",
                     {"handle": STRING}, ["handle"]),
            ])
        if consult:
            self.specs.append(tool("consult", "并行委托同型号独立助手分析问题、复核解法或审稿。每项需写清资料和目标，助手只见子任务文字。",
                                   {"tasks": STRINGS}, ["tasks"]))
        if native:
            self.specs.extend([
                tool("web_search", "用 Codex 联网检索公开信息并核验来源。仅提交公开检索问题，切勿附带私人资料。",
                     {"query": STRING}, ["query"]),
                tool("generate_image", "原生创作、海报设计或参考图改绘。prompt 描述画面、比例、风格、构图和保留区域。lettering 逐项填写这张图应画出的全部原文，无字传 []。references 按顺序列本任务的图片路径。查看原图和文字提示后用 export_image 交付原图或 design 的 base 叠加精确文案。",
                     {"prompt": STRING, "references": STRINGS, "lettering": STRINGS}, ["prompt"]),
                tool("export_image", "将生成的 PNG 原图无损复制到 out/ 作为成品。path 为 work/ 下的生成图，name 为新文件名（含 .png）。",
                     {"path": STRING, "name": STRING}, ["path", "name"]),
            ])
        from . import workbench_sandbox
        if workbench_sandbox.available():
            self.python = workbench_sandbox.run
            self.specs.append(tool("python", "在隔离 Python 3 WASI 环境运行自编代码，支持计算、数据处理和文件生成。只读 /in，读写 /work 和 /out，使用绝对路径。每次新进程，文件保留，不联网。仅部分标准库，无 numpy、PIL、zlib；如需 ZIP 用 ZIP_STORED。图文和 Office 请优先用 design。",
                                   {"code": STRING}, ["code"]))
        self.names = {s["name"] for s in self.specs}

    def read(self, path, page=1):
        from .workbench_desktop import material
        local_file(self.root, path)
        if type(page) is not int or not 1 <= page <= 200000:
            raise ValueError
        return material(self.root, "inspect", self.cancelled, path=path, page=page)

    def pixels(self, paths, *, references=False, region=None):
        for path in paths:
            if extension(local_file(self.root, path).name) not in PICTURES:
                raise ValueError
        data = json.dumps({"paths": paths, "references": references, "region": region}).encode()
        raw = communicate(self.root, [sys.executable, "-I", "-B", "-X", "utf8", str(ARTWORK)],
                          clean_environment(self.root), data, self.cancelled, 120,
                          "请检查图片格式、像素数或局部坐标。", max_bytes=46 * 1024 * 1024)
        return json.loads(raw)

    def proof(self, path, result, region=None, **kwargs):
        preview, = self.pixels([path], region=region)
        result["pixels"] = preview["pixels"]
        if region is None:
            lines = recognize(self.root, preview, self.cancelled)
            if lines:
                result["ocr_hint"] = lines
            if path.startswith("out/"):
                key = Path(path).name.casefold()
                digest = fingerprint(local_file(self.root, path))
                self.proofs[key] = digest
                self.dimensions[digest] = tuple(preview["pixels"])
        return answer(result, [preview["image"]], **kwargs)

    def design(self, spec):
        if not isinstance(spec, dict):
            raise ValueError
        data = json.dumps(spec, ensure_ascii=False).encode("utf-8")
        raw = communicate(self.root, [sys.executable, "-I", "-B", "-X", "utf8", str(DESIGN)],
                          clean_environment(self.root), data, self.cancelled, 180, OUTPUT_ERROR)
        result = json.loads(raw)
        path = "out/" + result["name"]
        ext = extension(local_file(self.root, path).name)
        if ext in PICTURES:
            result.pop("preview", None)
            return self.proof(path, result, success=not result.get("errors"))
        if ext in {"docx", "xlsx"}:
            # Read the saved package instead of echoing the source specification.
            check = self.read(path)
            result["saved_text"] = check["text"][:6000]
            result["partial"] = check["more"] or len(check["text"]) > 6000
        preview = result.get("preview")
        return answer(result, self.read(preview)["images"] if preview else [], success=not result.get("errors"))

    def deliver(self, names):
        # A failed selection never falls back to a previous revision or all drafts.
        self.delivery = []
        self.selected = {}
        _, files = collect(self.root, {"content": "校验", "files": names}, self.cancelled)
        single_image = sum(extension(f.path.name) in PICTURES for f in files) == 1
        warnings = []
        for file in files:
            key = file.path.name.casefold()
            if key in self.lessons:
                digest, images = self.lessons[key]
                if digest != fingerprint(file.path) or any(
                        pic not in names or self.proofs.get(pic.casefold()) != version for pic, version in images.items()):
                    return answer("讲稿发生变化或缺少其中引用的图片，请复核并把引用图片一同交付。", success=False)
            if key in self.pending:
                return answer({"name": file.path.name, "note": "同名成品的最近一次制作没有通过检查，请修正后重新制作。"},
                              success=False)
            if extension(file.path.name) not in PICTURES:
                continue
            proof = self.proofs.get(key)
            if not proof or proof != fingerprint(file.path):
                path = "out/" + file.path.name
                return self.proof(path, {"path": path, "note": "这是尚未核对的新版本。请检查实际成品，确认后重新 deliver。"},
                                  success=False)
            if single_image and self.request:
                from .workbench_poster import check_dimensions
                pixels = self.dimensions.get(proof) or self.pixels(["out/" + file.path.name])[0]["pixels"]
                result = check_dimensions(self.request, pixels)
                if result.get("error"):
                    return answer(result, success=False)
                if result.get("warning"):
                    warnings.append(result["warning"])
        self.delivery = [f.path.name for f in files]
        self.selected = {f.path.name: f.path.stat() for f in files}
        return answer({"verified": self.delivery, **({"warnings": warnings} if warnings else {})})

    def execute(self, name, args):
        if self.cancelled():
            raise Cancelled
        if name not in self.names or not isinstance(args, dict):
            raise ValueError
        if name in ("consult", "web_search", "generate_image") and self.options.get("budget") == "local":
            return answer("本轮仅限本地工具。", success=False)
        if name == "pdf_figure":
            from .workbench_desktop import material
            filename = args["name"]
            source = local_file(self.root, args["path"])
            if source.parent != self.root / "in" or source.suffix.lower() != ".pdf" or extension(filename) != "png":
                raise ValueError
            fields = {k: args[k] for k in ("page", "path", "box") if k in args}
            result = material(self.root, "pdf_figure", self.cancelled, **fields)
            image = result.pop("image")
            path = self.store(filename, base64.b64decode(image.split(",", 1)[1], validate=True))
            self.proofs[filename.casefold()] = fingerprint(path)
            self.dimensions[self.proofs[filename.casefold()]] = tuple(result["pixels"])
            return answer({**result, "path": "out/" + filename}, [image])
        if name == "audit_lesson":
            if self.failed_audits >= 3:
                return answer("本轮讲稿校验已连续失败三次，请说明仍需核对的部分。", success=False)
            report = audit_lesson(self.root, args["spec"], self.cancelled, cache=self.lesson_pages,
                                  include_body="name" in args)
            if not report["ok"]:
                self.failed_audits += 1
                return answer(report, success=False)
            self.failed_audits = 0
            if "name" in args:
                filename = args["name"]
                if extension(filename) != "md":
                    return answer("请使用 .md 文件名。", success=False)
                body = report.pop("body")
                images = {pic: self.proofs.get(pic.casefold()) for pic in report["stats"]["images"]}
                if not all(images.values()):
                    return answer("请先制作并预览讲稿引用的每张图片，再保存讲稿。", success=False)
                path = self.store(filename, body.encode("utf-8"))
                self.lessons[filename.casefold()] = fingerprint(path), images
                report["saved"] = filename
            return answer(report)
        if name == "pdf_text":
            from .workbench_desktop import material
            if local_file(self.root, args["path"]).suffix.lower() != ".pdf":
                raise ValueError
            return answer(material(self.root, "pdf_text", self.cancelled,
                                   path=args["path"], start=args["start"], count=args["count"],
                                   offset=args.get("offset", 0)))
        if name == "read_file":
            if extension(local_file(self.root, args["path"]).name) in PICTURES:
                return self.proof(args["path"], {"path": args["path"]}, args.get("region"))
            result = self.read(args["path"], args.get("page", 1))
            images = result.pop("images")
            return answer(result, images)
        if name == "design":
            return self.design(json.loads(args["spec"]))
        if name == "write_file":
            filename = args["name"]
            ext = extension(filename)
            if FORMATS[ext].startswith("image/") or ext in ("docx", "pptx", "xlsx", "zip", "pdf"):
                return answer("二进制格式请使用 design、图片工具或 python。", success=False)
            body = args["body"]
            if not isinstance(body, str) or not body.strip() or "\0" in body:
                raise ValueError
            target = self.store(filename, body.encode("utf-8"))
            return answer({"path": "out/" + filename, "bytes": target.stat().st_size})
        if name == "deliver":
            return self.deliver(args.get("names"))
        if name == "history":
            return answer(self.history.page(args["page"], args.get("offset", 0)))
        if name == "restore_file":
            path = self.history.open(self.root, args["handle"], self.cancelled)
            if extension(Path(path).name) in PICTURES:
                return self.proof(path, {"path": path})
            return answer({"path": path})
        if name == "python":
            return answer(self.python(self.root, args["code"], self.cancelled))
        if name == "consult":
            tasks = args["tasks"]
            if not isinstance(tasks, list) or not 1 <= len(tasks) <= 4 or not all(
                    isinstance(t, str) and 0 < len(t) <= 60000 for t in tasks):
                return answer("每次可同时提交 1 到 4 个子任务。", success=False)
            return answer(self.consult(tasks))
        if name == "web_search":
            return answer(self.native("search", args["query"], [])["text"])
        if name == "generate_image":
            refs = args.get("references", [])
            if not isinstance(refs, list) or len(refs) > 8:
                raise ValueError
            prompt = args["prompt"]
            if "lettering" in args:
                words = args["lettering"]
                if not isinstance(words, list) or not all(isinstance(s, str) and s.strip() for s in words):
                    raise ValueError
                prompt = json.dumps({"prompt": prompt, "lettering": words}, ensure_ascii=False)
            sources = self.pixels(refs, references=True) if refs else []
            result = self.native("image", prompt, [p.pop("image") for p in sources])
            if not result.get("path"):
                return answer(result.get("text") or "图片生成未完成。", success=False)
            path = result["path"]
            if sources:
                result["references"] = sources
            self.generated[path] = fingerprint(local_file(self.root, path))
            response = self.proof(path, result)
            self.dimensions[self.generated[path]] = tuple(result["pixels"])
            return response
        if name == "export_image":
            source = local_file(self.root, args["path"])
            filename = args["name"]
            if (source.parent != self.root / "work" or source.suffix.lower() != ".png"
                    or extension(filename) != "png" or source.stat().st_size > 100 * 1024 * 1024
                    or self.generated.get(args["path"]) != fingerprint(source)):
                raise ValueError
            dest = self.root / "out" / filename
            if dest.exists():
                local_file(self.root, "out/" + filename)
            if dest.resolve() != dest:
                raise ValueError
            temp = self.root / "work" / (secrets.token_hex(12) + ".tmp")
            try:
                with source.open("rb") as src, temp.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(temp, dest)
            finally:
                temp.unlink(missing_ok=True)
            self.proofs[filename.casefold()] = self.generated[args["path"]]
            return answer({"path": "out/" + filename, "bytes": dest.stat().st_size})
        raise ValueError

    def store(self, filename, data):
        extension(filename)
        target = self.root / "out" / filename
        if target.exists():
            local_file(self.root, "out/" + filename)
        if target.resolve() != target:
            raise ValueError
        temp = self.root / "work" / (secrets.token_hex(12) + ".tmp")
        with temp.open("xb") as fp:
            fp.write(data)
        os.replace(temp, target)
        return target

    def revise(self, args):
        key = args["name"].casefold()
        original, raw, count = self.drafts[key]
        if count >= 2:
            return answer("已用完两次局部修正，请核实剩余问题。", success=False)
        spec = json.loads(raw)
        edits = json.loads(args["edits"])
        if not isinstance(edits, list) or not 1 <= len(edits) <= 48:
            raise ValueError
        for change in edits:
            path = change["path"]
            if (not isinstance(path, list) or not 1 <= len(path) <= 12 or
                    path[0] in ("name", "poster", "source", "targets", "revise", "base")):
                raise ValueError
            current = spec
            for index, field in enumerate(path):
                if isinstance(current, list):
                    if type(field) is not int or not 0 <= field < len(current):
                        raise ValueError
                elif (not isinstance(current, dict) or not isinstance(field, str)
                      or (field not in current and index != len(path)-1)):
                    raise ValueError
                if index == len(path)-1:
                    current[field] = change["value"]
                else:
                    current = current[field]
        updated = json.dumps(spec, ensure_ascii=False, allow_nan=False)
        if len(updated) > 240000:
            raise ValueError
        self.drafts[key] = (original, updated, count + 1)
        return self.execute(original, {"name": args["name"], "spec": updated})

    def dispatch(self, name, args):
        try:
            if name not in ("design", "write_file", "export_image", "pdf_figure", "revise_draft") and not (
                    name == "audit_lesson" and "name" in args):
                return self.execute(name, args)
            if self.cancelled():
                raise Cancelled
            values = json.loads(args["spec"]) if name == "design" else args
            key = values["name"].casefold()
            # A failed redraw must not leave an older file available by name.
            self.pending.add(key)
            if name != "revise_draft":
                self.drafts.pop(key, None)
                if name in ("design", "audit_lesson") and len(args["spec"]) <= 240000:
                    if len(self.drafts) >= 4:
                        del self.drafts[next(iter(self.drafts))]
                    self.drafts[key] = (name, args["spec"], 0)
            response = self.revise(args) if name == "revise_draft" else self.execute(name, args)
            if response["success"]:
                self.pending.discard(key)
                if name == "write_file":
                    self.written.add(values["name"])
            elif key in self.drafts:
                _, raw, attempts = self.drafts[key]
                if attempts < 2 and isinstance(raw, str):
                    try:
                        json.loads(raw)
                    except (ValueError, RecursionError):
                        return response
                    response["contentItems"].append({"type": "inputText", "text":
                        f"已暂存本次规格。请优先用 revise_draft 局部修正 {values['name']}，"
                        f"还可修 {2-attempts} 次，无需重写整稿。路径数组下标从 0 开始。"})
            return response
        except Cancelled:
            raise
        except TaskError as error:
            return answer(str(error), success=False)
        except Exception:
            return answer("工具未完成。请检查参数、文件格式、路径、页码、可用性或容量后调整。未验证的结果请勿当作已完成。", success=False)

    def result(self, content):
        names = self.delivery
        if names is None:
            # Legacy single text replies can omit deliver. Never sweep a
            # directory of intermediate versions into the teacher's chat.
            names = list(self.written) if len(self.written) == 1 and not self.pending else []
        for name in names:
            if name.casefold() in self.pending:
                raise TaskError(OUTPUT_ERROR)
            path = local_file(self.root, "out/" + name)
            if name in self.selected:
                previous, current = self.selected[name], path.stat()
                if any(getattr(previous, k) != getattr(current, k) for k in ("st_ino", "st_mtime_ns", "st_size")):
                    raise TaskError(OUTPUT_ERROR)
            if extension(name) in PICTURES and self.proofs.get(name.casefold()) != fingerprint(path):
                raise TaskError(OUTPUT_ERROR)
            if name.casefold() in self.lessons:
                digest, images = self.lessons[name.casefold()]
                if digest != fingerprint(path) or any(
                        pic not in names or self.proofs.get(pic.casefold()) != version for pic, version in images.items()):
                    raise TaskError(OUTPUT_ERROR)
                if self.delivery and len(content) < 1200 and not self.only_files:
                    lesson = path.read_text(encoding="utf-8").strip()
                    if len((lesson + content).encode("utf-16-le")) < 118000:
                        content = lesson + "\n\n" + content
        return {"content": content, "files": names}
