"""Read-only secondary check for task 2. Never changes historical scores."""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from .checks import outline
from .runner import attempt


UNKNOWN = "未知"
LABEL = re.compile(r"^(原文节选|原文选段|原文摘录|原文|教学改写|课堂改写|改写文段|改写|原创文段|阅读文段|精读文段)"
                   r"(?:[（(][^）)]{1,100}[）)])?(?:[：:](.*))?$")
NUMBER = re.compile(r"^(?:[（(]\d+[）)]|\d+[.．、)）])\s*(.+)")
QUIZ = re.compile(r"(?ms)^```quiz[ \t]*\n(.+?)^```[ \t]*$")
ANSWER = re.compile(r"(?:正确选项|答案|参考答案|正确答案)\s*[:：为是]?\s*([A-H])(?![a-zA-Z])")
OPTIONS = re.compile(r"(?:^|[\s？?，,。；;：:])([A-H])[.．、)）]", re.M)
DUPLICATE = re.compile(r"(?m)^([A-H])[.．、)）][ \t]*\1[.．、)）][ \t]+")
MINUTES = re.compile(r"(\d{1,2})\s*[-—–~～至]\s*(\d{1,2})\s*分")


def timetable(text):
    """Use one span per marked section. Conflicting repeats are not trustworthy."""
    durations, repeats = [], 0
    for part in re.split(r"(?m)^##\s+", text):
        headings = re.findall(r"(?m)^###\s+(.+)$", part)
        spans = [MINUTES.findall(h) for h in headings if MINUTES.match(h)]
        if not spans:
            continue
        end = 0
        for matches in spans:
            start, stop = map(int, matches[0])
            if len(set(matches)) > 1 or start != end or stop <= start:
                return UNKNOWN, UNKNOWN
            repeats += len(matches) - 1
            end = stop
        durations.append(end)
    return (durations, repeats) if durations else (UNKNOWN, UNKNOWN)


def question(block):
    """Never count an answer letter outside the corresponding choice question."""
    # An exported choice may already have a letter. Collapse identical prefixes
    # for counting only, while reporting them as defects on the original text.
    block = DUPLICATE.sub(r"\1. ", block.replace("**", ""))
    opts = OPTIONS.findall(block)
    if opts or re.search(r"单选|选择题", block):
        keys = ANSWER.findall(block)
        valid = len(opts) >= 2 and "".join(opts) == "ABCDEFGH"[:len(opts)]
        return "单选", keys[0] if valid and len(keys) == 1 and keys[0] in opts else None
    return ("开放" if re.search("开放|自由作答", block) else "其他"), None


def questions(part):
    fenced = QUIZ.findall(part)
    bare = QUIZ.sub("", part).replace("**", "")
    if "```quiz" in bare or any(not q.strip() for q in fenced):
        return None
    found = [question(q) for q in fenced if q.strip()]
    # Other Markdown formats may wrap choices/answers onto following lines.
    numbered = []
    for line in bare.splitlines():
        value = line.strip()
        item = NUMBER.fullmatch(value)
        if item and re.search(r"单选|选择题|开放|提问|[？?]|找依据|排序|辨析|补句|找细节|找关键|找证据|复述|写作|比较|配对", item[1]):
            numbered.append(item[1])
        elif numbered and (OPTIONS.match(value) or re.match(r"参考|答案|正确", value)):
            numbered[-1] += "\n" + value
    found.extend(question(q) for q in numbered)
    return found or None


def segments(text):
    rows = []
    for line in text.splitlines():
        plain = re.sub(r"^[#\s]+", "", line).replace("**", "").replace("【", "").replace("】", "").strip()
        label = LABEL.fullmatch(plain)
        if label:
            first, inline = label.groups()
            source = ("引文" if first.startswith("原文") else "改写" if "改写" in first else
                      "原创" if first == "原创文段" else UNKNOWN)
            rows.append([source, [inline] if inline else [], []])
        elif rows:
            if re.match(r"^#{1,3}\s+", line):
                rows[-1][2].append("#")
            elif rows[-1][2] and rows[-1][2][-1] == "#":
                continue
            elif (rows[-1][2] or line.startswith(("```", "![", "|")) or NUMBER.match(plain)
                  or re.match(r"精讲|解析|课堂对话|互动|问题|提问|教学提示", plain)):
                rows[-1][2].append(line)
            elif plain:
                rows[-1][1].append(plain.lstrip("> "))
    return rows


def inspect_text(text):
    checks, old = {}, {}
    text = text.replace("\r\n", "\n")
    outline(text, None, checks, old)
    parts = segments(text)
    lengths, labels, counts = [], [], []
    found, keys = [], Counter()
    unknown_questions = False
    for label, passage, body in parts:
        labels.append(label)
        lengths.append(len(re.findall(r"[\u3400-\u9fff]", "".join(passage))) or UNKNOWN)
        qs = questions("\n".join(body))
        counts.append(len(qs) if qs else UNKNOWN)
        unknown_questions |= qs is None
        found.extend(qs or [])
    if not parts:
        found = questions(text) or []
    elif sum("\n".join(body).count("```quiz") for _, _, body in parts) != text.count("```quiz"):
        unknown_questions = True
    keys.update(key for kind, key in found if kind == "单选" and key)
    choices = sum(kind == "单选" for kind, _ in found)
    distribution = dict(keys) if choices and sum(keys.values()) == choices and not unknown_questions else UNKNOWN
    distinct = set(labels)
    source = (UNKNOWN if not labels or UNKNOWN in labels else
              labels[0] if len(distinct) == 1 else "混合")
    minutes, duplicate_spans = timetable(text)
    return {
        "分段标注": labels or UNKNOWN, "来源标注": source,
        "原文逐页吻合": UNKNOWN, "分段汉字数": lengths or UNKNOWN,
        "各课分钟": minutes, "重复标注时段": duplicate_spans,
        "每段可识别题量": counts or UNKNOWN, "可识别题数": len(found) or UNKNOWN,
        "九段均有至少三题": True if len(parts) >= 9 and not unknown_questions and min(counts) >= 3 else UNKNOWN,
        "可识别单选": choices or UNKNOWN,
        "明示开放题": sum(kind == "开放" for kind, _ in found) or UNKNOWN,
        "单选分布": distribution,
        "按题序单选答案": "".join(k for _, k in found if k) if distribution != UNKNOWN else UNKNOWN,
        "重复选项前缀行数": len(DUPLICATE.findall(text)) if choices else UNKNOWN,
        "旧检查与独立结果一致": {
            "来源": old["source_type"] == source if source != UNKNOWN else UNKNOWN,
            "字数": old["cjk"] == lengths if lengths and UNKNOWN not in lengths else UNKNOWN,
            "单选分布": old["answers"] == distribution if distribution != UNKNOWN else UNKNOWN,
        },
    }


def inspect_folder(folder):
    if folder.name != "2":
        raise ValueError("请指定第 2 题目录")
    record = attempt(folder.parent, 2)
    if not record:
        return {"状态": "待完成"}
    data, reply, files, valid = record
    if not valid or data.get("status") != "completed":
        return {"状态": "未完成或交付清单不匹配", "结果": UNKNOWN}
    results = {"网页正文": inspect_text(reply) if reply else UNKNOWN}
    for i, path in enumerate(files, 1):
        if path.suffix.lower() in {".md", ".txt"} and path.stat().st_size <= 2 * 1024**2:
            results[f"附件{i}"] = inspect_text(path.read_text("utf-8-sig"))
        elif path.suffix.lower() not in {".png", ".jpeg", ".jpg", ".webp"}:
            results[f"附件{i}"] = UNKNOWN
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="仅核对第 2 题已交付的文字结构，不读取模型过程")
    parser.add_argument("folder", type=Path)
    print(json.dumps(inspect_folder(parser.parse_args().folder), ensure_ascii=False, indent=2))
