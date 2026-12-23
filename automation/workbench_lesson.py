"""Review the actual lesson draft, then render that same data as classroom Markdown."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
import sys


LESSON_HELP = """核对教案、精读或互动练习。spec 传 JSON 字符串，按老师要求填 targets，不降低目标。
{title,source?,targets,lessons:[{title?,sections:[{minutes,title?,activity?,kind?,text?,page?,end?,evidence?,chronological?,explain?,dialogue?,questions?,timeline?,compare?,image?}],summary?}],closing?}。
targets 按需填 minutes 每课分钟数组、lengths 各文段最低汉字数数组（每段只算一次）、per_passage 每段最少题数、questions 总题数、mixed 每段均需单选和开放题、summaries 每课小结、closing 全课总结（后三项布尔）。每个环节写正整数 minutes。课时序号、起止分钟、题号和选项字母自动排版，标题、题干和选项只填内容。长文用空行分段。
阅读文段用 text 全文和 kind：quote 逐字原文附 page（跨页加 end），retell 教学改写，original 原创。source 只用 in/ 下的 PDF，页码从文件第1页起算。长引文优先用 kind:quote 加 edges:["原文起句","原文末句"] 代替 text，首末各 6 至 100 字且分别在起止页唯一，自动截取含首尾的连续原文并核字数，避免誊写。勿跨页眉、页脚。改写附 evidence:[{page,quote:原书连续短句,claim:对应改写片段}]，按原文顺序叙述可加 chronological:true 核先后。提取文字吻合仅能证明出处，仍须复查人物、因果、数字和答案。
questions 数组每题 {ask,answer,reason?}，单选另加 choices 字符串数组，answer 用单个大写字母。允许多种合理答案的开放题加 open:true 和评价要点。查找事实、排序等答案唯一的题不标开放。reason 题解、explain 精讲、dialogue 逐行台词均用字符串。timeline、compare 各为 2 至 24 行的 [[标签,内容],...]，image 为 {name:已制作并预览的图片文件名,caption:说明}。正文用纯文本，按报告修正后再核。"""

_HAN = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f\U00030000-\U000323af]")
_MARKUP = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
                     r"|`|~~~|!\[|\]\s*\(|<(?:[/!?]|[a-z][^<>]*>)|https?://|\*\*", re.I)


class _Invalid(ValueError):
    pass


def _object(value, keys, label):
    if not isinstance(value, dict) or value.keys() - set(keys.split()):
        raise _Invalid(f"{label}字段不符合要求，请检查拼写。")


def _list(value, limit, label, minimum=0):
    if not isinstance(value, list) or not minimum <= len(value) <= limit:
        raise _Invalid(f"{label}需为含 {minimum} 到 {limit} 项的数组。")
    return value


def _number(value, label, limit=1440):
    if type(value) is not int or not 1 <= value <= limit:
        raise _Invalid(f"{label}需为 1 到 {limit} 的整数。")
    return value


def _text(value, label):
    if not isinstance(value, str) or not value.strip() or _MARKUP.search(value):
        raise _Invalid(f"{label}需为非空纯文本，不含链接、标签或排版指令。")
    return " ".join(value.split())


def _fields(obj, keys, label):
    for key in keys.split():
        if key in obj:
            obj[key] = _text(obj[key], f"{label} {key}")


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise _Invalid("同一个字段重复出现，请合并后重新核对。")
    return obj


_OPTION = re.compile(r"^(?:[（(]([A-H])[）)]|([A-H])(?:[．、:：)）]|\.(?![a-zA-Z0-9])))\s*")
_SPAN = re.compile(r"(\d{1,5})\s*[-－—–~～至到]\s*(\d{1,5})\s*分钟")
_DURATION = re.compile(r"(?:共|总计)?\s*(\d{1,5})\s*分钟")
_SUMMARY = re.compile(r"(?:^|[｜|·、：: ])(?:第[一二三四五六七八九十\d]+(?:节课?|课时?)|本课|[前后]半部(?:分)?)?小结(?=$|[：:—· ])")
_CLOSING = re.compile(r"(?:^|[｜|·、：: ])(?:全课|全书|全文|整课|整本书|课程)总结(?=$|[：:—· ])")


def _choices(values, where):
    options = [_text(c, where + "选项") for c in _list(values, 8, "choices", 2)]
    labels = [_OPTION.match(value) for value in options]
    if not any(labels):
        return options
    # Never silently reorder options or change which one the answer names.
    if any(not label or (label[1] or label[2]) != letter for letter, label in zip("ABCDEFGH", labels)):
        raise _Invalid(f"{where}的选项编号不全或顺序错误，请只填选项正文，再核对答案。")
    return [_text(value[label.end():], where + "选项") for value, label in zip(options, labels)]


def _title(title, expected, lesson=None):
    """Strip only redundant schedule metadata, preserving references and topic numbers."""
    if lesson is not None:
        digits = "一二三四五六七八九十"
        cn = digits[lesson-1] if lesson <= 10 else ("十" + digits[lesson-11] if lesson < 20 else "二十")
        title = re.sub(rf"^第\s*(?:{lesson}|{cn})\s*(?:节课?|课时?)(?=$|[（(：:｜|·、 —-])", "", title)
    pattern = _DURATION if lesson is not None else _SPAN

    def trim(block):
        parts = re.split(r"([，,；;｜|])", block[2])
        for i in range(0, len(parts), 2):
            match = pattern.fullmatch(parts[i].strip())
            if match and tuple(map(int, match.groups())) == expected:
                if len(parts) == 1:
                    return ""
                del parts[max(0, i-1):i+1 if i else 2]
                return block[1] + "".join(parts).strip() + block[3]
        return block[0]

    title = re.sub(r"([（(])([^()（）]+)([）)])", trim, title).strip(" ：:｜|·、—")
    prefix = pattern.match(title)
    if (prefix and tuple(map(int, prefix.groups())) == expected
            and (prefix.end() == len(title) or title[prefix.end()] in " ：:｜|·、—")):
        title = title[prefix.end():].lstrip(" ：:｜|·、—")
    return title


def _parse(spec):
    if not isinstance(spec, str) or len(spec) > 180_000:
        raise _Invalid("请用不超过 18 万字符的 JSON 字符串提交教案。")
    try:
        data = json.loads(spec, object_pairs_hook=_unique)
    except _Invalid:
        raise
    except (ValueError, RecursionError):
        raise _Invalid("教案 JSON 结构无法解析，请检查括号、引号和转义。") from None
    _object(data, "title source targets lessons closing", "教案")
    _fields(data, "title closing", "教案")
    if "source" in data and (not isinstance(data["source"], str)
                             or not re.fullmatch(r"in/[^/\\:]+\.pdf", data["source"], re.I)):
        raise _Invalid("原书仅支持本任务 in/ 下的 PDF。")
    targets = data.get("targets")
    _object(targets, "minutes lengths per_passage mixed questions summaries closing", "targets")
    if not targets:
        raise _Invalid("请先在 targets 中列出老师的课时、文段或题量等要求。")
    for key in ("minutes", "lengths"):
        if key in targets:
            for n in _list(targets[key], 80, key, 1):
                _number(n, key, 1440 if key == "minutes" else 100_000)
    for key in ("mixed", "summaries", "closing"):
        if key in targets and type(targets[key]) is not bool:
            raise _Invalid(f"{key} 必须是布尔值。")
    for key in ("per_passage", "questions"):
        if key in targets:
            _number(targets[key], key, 300)
    for i, lesson in enumerate(_list(data.get("lessons"), 20, "lessons", 1), 1):
        _object(lesson, "title sections summary", "课时")
        _fields(lesson, "title summary", "课时")
        start = 0
        for j, section in enumerate(_list(lesson.get("sections"), 80, "sections", 1), 1):
            label = f"第{i}课第{j}环节"
            _object(section, "title activity minutes kind text edges page end evidence chronological explain dialogue "
                             "questions timeline compare image", "环节")
            _number(section.get("minutes"), label + "分钟数")
            _fields(section, "title activity explain", label)
            end = start + section["minutes"]
            if "title" in section:
                section["title"] = _title(section["title"], (start, end))
            start = end
            if "text" in section:
                _text(section["text"], label + "正文")
                parts = re.split(r"\n[ \t\r]*\n", section["text"])
                if any(re.match(r"^\s*#{1,6}\s", p) for p in parts):
                    raise _Invalid(label + "正文不得插入 Markdown 标题。")
                section["text"] = "\n\n".join(" ".join(p.split()) for p in parts if p.strip())
            if "dialogue" in section:
                _text(section["dialogue"], "课堂台词")
                section["dialogue"] = [" ".join(line.split()) for line in section["dialogue"].splitlines() if line.strip()]
            if "edges" in section:
                if "text" in section or section.get("kind") != "quote":
                    raise _Invalid(label + "仅逐字原文可用 edges 代替 text。")
                section["edges"] = [_compact(_text(e, label + "原句"))
                                    for e in _list(section["edges"], 2, "edges", 2)]
                if not all(6 <= len(e) <= 100 for e in section["edges"]):
                    raise _Invalid(label + "请分别提供 6 至 100 字的原文起止片段。")
            if not any(section.get(k) for k in ("activity", "text", "edges", "explain", "questions", "timeline",
                                                "compare", "dialogue", "image")):
                raise _Invalid("空环节须补充活动、文段、讲解或练习。")
            if "text" in section or "edges" in section:
                if section.get("kind") not in ("quote", "retell", "original"):
                    raise _Invalid(label + "阅读文段须按实际来源标注 quote、retell 或 original。")
            elif "kind" in section:
                raise _Invalid("声明了文段类型，请补上 text。")
            if section.get("kind") == "quote":
                _range(section)
            elif "page" in section or "end" in section:
                raise _Invalid("改写的页码与原书短句应放在 evidence 中。")
            if type(section.get("chronological", False)) is not bool:
                raise _Invalid("chronological 必须是布尔值。")
            for ref in _list(section.get("evidence", []), 32, "evidence"):
                _object(ref, "page end quote claim", "evidence")
                _range(ref)
                ref["quote"] = _text(ref.get("quote"), "依据中的原书短句")
                _fields(ref, "claim", "改写片段")
            for key in ("timeline", "compare"):
                if key in section:
                    for pair in _list(section[key], 24, key, 2):
                        _list(pair, 2, key, 2)
                        pair[:] = [_text(cell, key) for cell in pair]
                        if any("|" in cell for cell in pair):
                            raise _Invalid(f"{key} 的单元格不能含竖线。")
            if "image" in section:
                pic = section["image"]
                _object(pic, "name caption", "插图")
                if not isinstance(pic.get("name"), str) or not re.fullmatch(
                        r"[\w·（）-]{1,120}\.(?:png|jpe?g|webp)", pic["name"], re.I):
                    raise _Invalid("插图只填本轮交付的普通图片文件名。")
                pic["caption"] = _text(pic.get("caption"), "图片说明")
                if "]" in pic["caption"] or len(pic["caption"].encode("utf-16-le")) > 500:
                    raise _Invalid("图片说明不能含右方括号，请控制在 250 个字符以内。")
            for k, q in enumerate(_list(section.get("questions", []), 300, "questions"), 1):
                where = f"{label}第{k}题"
                _object(q, "ask answer choices open reason", where)
                _fields(q, "reason", where + "题解")
                ask = _text(q.get("ask"), where + "题干")
                ask = re.sub(rf"^(?:{k}(?:\.(?!\d)|[．、)）])|[（(]{k}[）)])\s*", "", ask)
                if q.get("open"):
                    ask = re.sub(r"^开放题\s*[：:·、]\s*", "", ask)
                q["ask"] = _text(ask, where + "题干")
                q["answer"] = _text(q.get("answer"), where + "答案或开放题评价要点")
                if type(q.get("open", False)) is not bool or q.get("open") and "choices" in q:
                    raise _Invalid("开放题用 open:true，不要附 choices。")
                if "choices" in q:
                    q["choices"] = _choices(q["choices"], where)
        if "title" in lesson:
            lesson["title"] = _title(lesson["title"], (start,), i)
    return data


def _range(item):
    first = _number(item.get("page"), "PDF 页码", 200_000)
    last = _number(item.get("end", first), "PDF 尾页", 200_000)
    if not first <= last < first + 32:
        raise _Invalid("引文页码需按从小到大排列，每次最多核对 32 个不同的原页。")
    return range(first, last + 1)


def _compact(value):
    # Ignore Chinese typesetting wraps, but never turn "1 0" into "10".
    return re.sub(r"(?<![A-Za-z0-9]) | (?![A-Za-z0-9])", "", " ".join(value.split()))


def _quantities(text):
    """Conservative hints for dates and classroom counts. Never infer their meaning."""
    values = {}
    for raw, unit in re.findall(r"([0-9零〇一二三四五六七八九十两]{1,8})(年|月|日|号|分钟|小时|天|人|题|次|页)", text):
        raw = raw.translate(str.maketrans("零〇一二三四五六七八九两", "001234567892"))
        if raw.isdigit():
            number = int(raw)
        elif re.fullmatch(r"\d?十\d?", raw):
            tens, ones = raw.split("十")
            number = int(tens or 1) * 10 + int(ones or 0)
        else:
            continue
        values.setdefault(unit, set()).add(number)
    return values


def _read_pages(source, pages):
    # In the isolated helper only. Reuse the same path checks and PDF reader as
    # pdf_text. Do not infer boundaries from possibly forged page headings.
    from automation.workbench_materials import open_pdf, pdf_page, task_file, PDF_BATCH_CHARS
    path, ext = task_file(source)
    if ext != "pdf" or not source.startswith("in/"):
        raise ValueError
    result = {}
    with open_pdf(path) as doc:
        for page in pages:
            if page <= doc.page_count:
                text = pdf_page(doc, page).get_text(sort=True)
                result[page] = _compact(text) if len(text) <= PDF_BATCH_CHARS else None
    return result


def _load(root, source, pages, cancelled):
    from .workbench_execution import clean_environment, communicate
    raw = communicate(root, [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve())],
                      clean_environment(root), json.dumps([source, sorted(pages)]).encode(), cancelled,
                      60, "无法核对原书，请先确认 PDF 可读且路径对应本轮附件。", max_bytes=6 * 1024 * 1024)
    return {int(n): text for n, text in json.loads(raw).items()}


def _source_pages(root, path, pages, cancelled, cache):
    """Only a caller-owned cache, bound to one job and one immutable input version."""
    from .workbench_tools import fingerprint, local_file
    if cache is None:
        return _load(root, path, pages, cancelled)
    try:
        source = local_file(root, path)
        # Do not scan a multi-gigabyte attachment just to accelerate a few page reads.
        if source.stat().st_size > 32 * 1024 * 1024:
            return _load(root, path, pages, cancelled)
        key = (source, fingerprint(source))
        found = cache.get(key, {})
        missing = pages - found.keys()
        if missing:
            found = {**found, **_load(root, path, missing, cancelled)}
            if fingerprint(local_file(root, path)) != key[1]:
                raise _Invalid("核对期间原书发生变化，请重新确认所用版本。")
        # Keep at most the current 32 pages, never previous versions or drafts.
        cache.clear()
        cache[key] = {p: found[p] for p in pages if p in found}
        return cache[key]
    except _Invalid:
        raise
    except (ValueError, OSError) as exc:
        raise _Invalid("无法核对原书，请确认附件和版本。") from exc


def _match(pages, ref, quote, label, errors):
    numbers = _range(ref)
    for page in numbers:
        if page not in pages:
            errors.append(f"{label}所引第{page}页超出附件，请改用 PDF 实际页码。")
            return
        if not pages[page]:
            errors.append(f"{label}第{page}页无可核对文字或单页过长，请查原图，不能标为已核实。")
            return
    quote = _compact(quote)
    # A multi-page citation must actually span the first and last pages.
    if len(numbers) == 1:
        source = pages[numbers[0]]
    else:
        if len(quote) < 2 + sum(len(pages[n]) for n in numbers[1:-1]):
            errors.append(f"{label}引文不足以跨越所标页码，请核对起止页。")
            return
        source = _compact(" ".join(pages[n] for n in numbers))
    start = source.find(quote, max(0, len(source) - len(pages[numbers[-1]]) - len(quote) + 1))
    if start < 0 or start >= len(pages[numbers[0]]):
        errors.append(f"{label}与标注的 PDF 原页不符，请核对页码、措辞和标点，改写须明确标注。")
        return
    return numbers[0], start, source.find(quote, start + 1) != -1


def _excerpt(section, pages, label):
    numbers = _range(section)
    if any(not pages.get(n) for n in numbers):
        raise _Invalid(label + "缺少可读取的原页，请检查页码和扫描件。")
    left, right = section.pop("edges")
    first, last = pages[numbers[0]], pages[numbers[-1]]
    begin, finish = first.find(left), last.find(right)
    if (begin < 0 or finish < 0 or first.find(left, begin+1) >= 0 or last.find(right, finish+1) >= 0
            or len(numbers) == 1 and begin + len(left) > finish):
        raise _Invalid(label + "起止原句不唯一、不匹配或顺序有误，请核对两端页码和标点。")
    lines = [pages[n] for n in numbers]
    lines[-1] = lines[-1][:finish+len(right)]
    lines[0] = lines[0][begin:]
    excerpt = _compact(" ".join(lines))
    if len(excerpt) > 4000 or re.match(r"^#{1,6}\s", excerpt):
        raise _Invalid(label + "自动选段过长或包含标题标记，请缩短引用。")
    # Some books use three or more literal asterisks as section breaks.
    # Preserve each mark with spaces to avoid creating emphasis delimiters.
    excerpt = re.sub(r"(?<!\*)\*{3,}(?!\*)", lambda m: " ".join(m[0]), excerpt)
    section["text"] = _text(excerpt, label + "自动选段")


def _check_evidence(section, label, pages, report):
    stats, errors = report["stats"], report["errors"]
    text = _compact(section.get("text", section.get("activity", "")))
    refs = section.get("evidence", [])
    if section.get("kind") == "quote" and _match(pages, section, text, label, errors):
        stats["quotes_matched"] += 1
    if section.get("kind") == "retell":
        if pages is not None and not refs:
            errors.append(f"{label}改写缺少依据，请附原页和对应短句。")
        note = ("改写的短句只核对位置和文字，须复查人物、数字、因果和措辞。"
                if refs else "未提供原书，改写内容待核。")
        if note not in report["warnings"]:
            report["warnings"].append(note)
    ordered = section.get("chronological")
    if ordered and len(refs) < 2:
        errors.append(f"{label}核先后至少需要两条事件依据。")
    matches = []
    for pos, ref in enumerate(refs, 1):
        name = f"{label}依据{pos}"
        match = _match(pages, ref, ref["quote"], name, errors)
        if not match:
            continue
        stats["evidence_matched"] += 1
        claim = _compact(ref.get("claim", ""))
        if claim and claim not in text:
            errors.append(f"{name}找不到对应改写，请从 text 中取连续片段。")
            continue
        if claim:
            observed, stated = _quantities(_compact(ref["quote"])), _quantities(claim)
            for unit in sorted(observed.keys() & stated.keys()):
                if stated[unit] - observed[unit]:
                    report["warnings"].append(f"{name}中“{unit}”前的数字有变化，请对照原文核实。")
        elif section.get("kind") == "retell" and not ordered:
            report["warnings"].append(f"{name}没有 claim，只核对了原书短句。")
        if ordered:
            if not claim or text.count(claim) != 1 or match[2]:
                errors.append(f"{name}无法唯一定位，请延长原文和改写片段。")
            else:
                matches.append((text.index(claim), match[:2], pos))
    if ordered and len(matches) == len(refs) and len(matches) >= 2:
        matches.sort()
        for a, b in zip(matches, matches[1:]):
            if a[0] == b[0] or a[1] >= b[1]:
                errors.append(f"{label}依据{a[2]}和{b[2]}的事件先后与原文不符或引用重叠，请调整。")
            else:
                stats["order_pairs"] += 1


def _check_questions(section, label, report):
    questions = section.get("questions", [])
    stats, errors = report["stats"], report["errors"]
    seen = set()
    choices = opened = 0
    for i, q in enumerate(questions, 1):
        where = f"{label}第{i}题"
        stem = _compact(q["ask"])
        if stem in seen:
            errors.append(f"{where}题干重复，请换一个提问角度。")
        seen.add(stem)
        if "choices" in q:
            choices += 1
            options = q["choices"]
            if len({_compact(c) for c in options}) != len(options):
                errors.append(f"{where}有重复选项，请更换。")
            if len(q["answer"]) != 1 or q["answer"] not in "ABCDEFGH"[:len(options)]:
                errors.append(f"{where}答案不对应单个选项，请核对字母与选项。")
            else:
                stats["answer_counts"][q["answer"]] += 1
        elif q.get("open"):
            opened += 1
    stats["open"] += opened
    stats["choices"] += choices
    stats["questions"] += len(questions)
    return choices, opened


def _review(root, data, cancelled, cache):
    from .workbench_execution import Cancelled
    goals = data["targets"]
    errors, warnings = [], []
    stats = {"minutes": [], "lengths": [], "questions": 0, "choices": 0, "open": 0, "answer_counts": Counter(),
             "quotes_matched": 0, "evidence_matched": 0, "order_pairs": 0, "images": []}
    report = {"errors": errors, "warnings": warnings, "stats": stats}
    pages, unique = set(), set()
    question_count = section_count = evidence_count = 0
    for lesson in data["lessons"]:
        for section in lesson["sections"]:
            section_count += 1
            question_count += len(section.get("questions", []))
            evidence_count += len(section.get("evidence", []))
            if section_count > 80 or question_count > 300 or evidence_count > 128:
                raise _Invalid("一次最多核对 80 个环节、300 道题和 128 处依据，请分课核对。")
            if section.get("kind") == "quote":
                pages.update(_range(section))
            for ref in section.get("evidence", []):
                pages.update(_range(ref))
    if len(pages) > 32:
        raise _Invalid("一次最多核对 32 个不同的 PDF 原页，请精简依据或分课核对。")
    if pages and not data.get("source"):
        raise _Invalid("逐字原文和页码依据必须提供本任务 PDF 的 source 路径。")
    source = {} if data.get("source") else None
    if pages:
        source = _source_pages(root, data["source"], pages, cancelled, cache)
    for i, lesson in enumerate(data["lessons"], 1):
        if cancelled():
            raise Cancelled
        stats["minutes"].append(sum(s["minutes"] for s in lesson["sections"]))
        if _DURATION.search(lesson.get("title", "")):
            warnings.append(f"第{i}课标题另含时长，请核对是否与环节总时长一致。")
        if goals.get("summaries") and "summary" not in lesson:
            errors.append(f"第{i}课缺少小结，请串联本课内容和所得。")
        for j, section in enumerate(lesson["sections"], 1):
            label = f"第{i}课第{j}环节"
            if _SPAN.search(section.get("title", "")):
                warnings.append(f"{label}标题另含时间范围，请核对是否与排程一致。")
            if "image" in section:
                stats["images"].append(section["image"]["name"])
            if "edges" in section:
                _excerpt(section, source, label)
            _check_evidence(section, label, source, report)
            choices, opened = _check_questions(section, label, report)
            if "text" not in section:
                continue
            key = _compact(section["text"])
            count = len(_HAN.findall(key))
            stats["lengths"].append(count)
            if key in unique:
                errors.append(f"{label}文段重复，请另选文段。")
            unique.add(key)
            if len(section.get("questions", [])) < goals.get("per_passage", 0):
                errors.append(f"{label}互动题不足，请补到至少{goals['per_passage']}题。")
            if goals.get("mixed") and not (choices and opened):
                errors.append(f"{label}需同时有单选和开放题。")
            if count > section["minutes"] * 130:
                warnings.append(f"{label}若全文朗读，按每分钟130字估计已超时，还需预留互动时间。")
    if "minutes" in goals and stats["minutes"] != goals["minutes"]:
        errors.append(f"各课合计{stats['minutes']}分钟，请按目标{goals['minutes']}调整课时与环节。")
    if goals.get("closing") and "closing" not in data:
        errors.append("缺少全课总结，请归纳各课的联系和迁移方法。")
    if not unique and (goals.get("per_passage") or goals.get("mixed")):
        errors.append("需要按段设计互动，请提供分段正文。")
    lengths = sorted(stats["lengths"], reverse=True)
    for i, minimum in enumerate(sorted(goals.get("lengths", []), reverse=True)):
        if i >= len(lengths) or lengths[i] < minimum:
            errors.append(f"至少要有{i+1}段各达{minimum}个汉字，请补足正文，标题、讲解和题目不计字数。")
            break
    if "questions" in goals and stats["questions"] != goals["questions"]:
        errors.append(f"共{stats['questions']}题，请按要求调整为{goals['questions']}题。")
    if len(set(stats["images"])) > 24:
        errors.append("每条回复最多展示 24 张不同的插图，请精简或分课交付。")
    elif len(set(stats["images"])) < len(stats["images"]):
        warnings.append("同一张插图只在第一次引用时展示，请检查后面的图注是否清楚。")
    counts = stats["answer_counts"]
    if counts.total() >= 4 and max(counts.values()) * 3 >= counts.total() * 2:
        answer, n = counts.most_common(1)[0]
        warnings.append(f"{counts.total()}道单选中有{n}道选{answer}，答案位置集中。建议调整选项后同步核对答案。")
    if counts:
        warnings.append("已核对选项范围，答案是否正确仍需结合题意和原始材料判断。")
    return {"ok": not errors, **report}


def audit_lesson(root, spec: str, cancelled, *, cache=None, include_body=False):
    """Check only the supplied draft and actual input pages, never logged-in services."""
    from .workbench_execution import Cancelled, TaskError
    if cancelled():
        raise Cancelled
    try:
        data = _parse(spec)
        report = _review(root, data, cancelled, cache)
        if include_body and report["ok"]:
            report["body"] = _render(data)
        return report
    except (_Invalid, TaskError) as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": [], "stats": {}}


def _citation(section):
    if "kind" not in section:
        return ""
    label = {"quote": "原文节选", "retell": "教学改写", "original": "原创文段"}[section["kind"]]
    refs = [section] if section["kind"] == "quote" else section.get("evidence", [])
    pages = sorted({p for ref in refs for p in _range(ref)})
    if pages:
        label += "（PDF 第" + "、".join(map(str, pages)) + "页）"
    return label


def render_lesson(spec: str) -> str:
    """Use only after a successful audit of the same immutable spec."""
    data = _parse(spec)
    if any("edges" in s for lesson in data["lessons"] for s in lesson["sections"]):
        raise _Invalid("自动选段须直接使用原页核验时的正文。")
    return _render(data)


def _render(data):
    lines = ["# " + data.get("title", "课堂讲稿")]
    closing = data.get("closing")
    for i, lesson in enumerate(data["lessons"], 1):
        sections = lesson["sections"]
        total = sum(s["minutes"] for s in sections)
        title = " · " + lesson["title"] if lesson.get("title") else ""
        lines.append(f"## 第{i}课{title}（{total}分钟）")
        # Keep an explicitly timed recap inside its slot, before the final synthesis.
        final_slot = closing and i == len(data["lessons"]) and _CLOSING.search(sections[-1].get("title", ""))
        recap_slot = len(sections) - (2 if final_slot else 1)
        summary = lesson.get("summary")
        start = 0
        for pos, section in enumerate(sections):
            end = start + section["minutes"]
            title = " · " + section["title"] if section.get("title") else ""
            lines.append(f"### {start:02d}–{end:02d} 分钟{title}")
            start = end
            if "activity" in section:
                lines.append(section["activity"])
            if "image" in section:
                pic = section["image"]
                lines.append(f"![{pic['caption']}]({pic['name']})")
            if "text" in section:
                lines.extend(["**" + _citation(section) + "**", section["text"]])
            for key in ("timeline", "compare"):
                if key in section:
                    rows = [" | ".join(pair) for pair in section[key]]
                    lines.append("\n".join(["```" + key, *rows, "```"]))
            if "explain" in section:
                lines.append("**精讲**　" + section["explain"])
            if "dialogue" in section:
                lines.append("**课堂对话**\n" + "\n".join("- " + line for line in section["dialogue"]))
            for n, q in enumerate(section.get("questions", []), 1):
                options = [f"{letter}. {value}" for letter, value in zip("ABCDEFGH", q.get("choices", []))]
                reason = "　" + q["reason"] if "reason" in q else ""
                prompt = ("开放题 · " if q.get("open") else "") + q["ask"]
                lines.append("\n".join(["```quiz", f"{n}. {prompt}", *options, "答案：" + q["answer"] + reason, "```"]))
            if summary and pos == recap_slot and _SUMMARY.search(section.get("title", "")):
                lines.append(_recap(summary, _SUMMARY))
                summary = None
        if summary:
            lines.append(f"### 第{i}课小结\n\n" + _recap(summary, _SUMMARY))
        if final_slot:
            lines.append(_recap(closing, _CLOSING))
            closing = None
    if closing:
        lines.append("## 全课总结\n\n" + _recap(closing, _CLOSING))
    return "\n\n".join(lines) + "\n"


def _recap(text, pattern):
    parts = re.split(r"[：:]", text, maxsplit=1)
    if len(parts) == 2 and pattern.fullmatch(parts[0].strip()) and parts[1].strip():
        return parts[1].strip()
    return text


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    payload = json.load(sys.stdin.buffer)
    sys.stdout.buffer.write(json.dumps(_read_pages(*payload), ensure_ascii=False).encode())
