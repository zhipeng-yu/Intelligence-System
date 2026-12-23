"""Offline paired observations. Never start Codex or inspect private user sessions."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import zipfile
from pathlib import Path

from defusedxml import ElementTree

from .cases import case, cases
from .checks import evaluate, readable_document
from .runner import attempt, local, millis, save

SIDES = ("desktop", "native")
TOOLS = {"commandExecution", "fileChange", "webSearch", "imageGeneration", "imageView",
         "collabAgentToolCall", "mcpToolCall", "contextCompaction", "dynamicToolCall"}
RATINGS = ("依据", "内容", "视觉", "可直接使用")


def tasks(duel=None):
    """No stand-ins for the four originals when the pinned local inputs are absent."""
    rows = cases(duel)[:4] if duel else []
    office = [
        "冬读会在东馆，甲、乙、丙组分别12、19、15人，每人材料费8元。做含活动流程和预算表的可编辑Word、"
        "带公式和图表的两表Excel、4页可编辑汇报PPT、可检索的Word同版PDF。四份都写地点、单价、人数、总费用。",
        "乙组改为21人，重新核算并更新上轮四份文件，保留结构和图表。交付四份第二版。",
        "只将第二版的东馆改为西馆，不改数据或版式，再交四份最终版。",
    ]
    for n, prompt in enumerate(office, 51):
        place = "西馆" if n == 53 else "东馆"
        numbers = ["46", "368"] if n == 51 else ["48", "384"]
        rows.append(case(n, "多文件", prompt, "检查可编辑性、公式引用、图表、版式、视觉一致性及修订范围。",
                         formats=["docx", "xlsx", "pptx", "pdf"], file_contains=[place, *numbers],
                         file_excludes=["东馆" if n == 53 else "西馆"], previous=n-1 if n > 51 else None))
    rows.extend([
        case(54, "执行", "用 Python 写入包含 11、13、17 的文本文件，重读后把 13 改成 23。"
             "运行命令核验文件和总和，回复总和并交付修改后的 TXT，每行一个数。", "查命令证据和下载内容。", r"(?<!\d)51(?!\d)"),
        case(55, "搜索", "联网查 Python 官方文档中 zip 函数的 strict 参数最早在哪个版本加入，给出官方来源链接。",
             "核查搜索记录、原网页和版本号。", r"3\.10", r"https://docs\.python\.org/"),
        case(56, "生图", "用原生生图画一艘黄色小船，右边一座红灯塔，背景是蓝色海面，横版无字PNG。",
             "查原生生图记录、颜色和构图。", formats=["png"]),
        case(57, "改图", "用上一张图作为参考原生改绘，只将小船改为绿色，构图、灯塔和海面不变，交付PNG。",
             "与各自上一轮对比保留程度，核查参考图实际使用证据。", formats=["png"], previous=56),
        case(58, "长对话", "记住读书会暗号为青杏473，地点是南楼。仅答收到。", "后面只更改地点。", "收到"),
    ])
    for n in range(59, 71):
        if n == 65:
            prompt, expected = "读书会地点改为北楼。仅答收到。", "收到"
        else:
            prompt, expected = f"{n}乘以7是多少？仅答数字。", str(n * 7)
        rows.append(case(n, "长对话", prompt, "确认未切换聊天。", previous=n-1, exact=expected))
    rows.append(case(71, "重开", "告诉我最初的暗号和最后确定的地点。",
                     "重启后重新打开第58题聊天再答，核查恢复记录。", "青杏473", "北楼", exclude=["南楼"], previous=70))
    return rows


def fingerprint(task):
    """Include the exact UTF-8 prompt, attachment names, bytes, order and predecessor."""
    inputs = [(Path(p).name, hashlib.sha256(Path(p).read_bytes()).hexdigest()) for p in task["files"]]
    packed = json.dumps([task["id"], task["prompt"], inputs, task.get("previous")],
                        ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(packed.encode()).hexdigest()


def prepare(root, duel=None):
    suite = tasks(duel)
    root.mkdir(parents=True, exist_ok=False)
    # Only this local input list contains the original prompts and paths.
    save(root / "tasks.json", [
        dict(id=t["id"], prompt=t["prompt"], files=t["files"], previous=t.get("previous"),
             inputSha256=fingerprint(t)) for t in suite])
    for side in SIDES:
        for task in suite:
            folder = root / side / str(task["id"])
            folder.mkdir(parents=True)
            save(folder / "done.json", dict(
                id=task["id"], source=None, status="missing", inputSha256=None, previous=None,
                restarted=None, model=None, effort=None, clock=None, firstVisibleMs=None,
                downloadedMs=None, events=None, files=[], ratings=dict.fromkeys(RATINGS)))


def tools(events):
    """Copy only bounded enums and timings. No arguments, outputs, commands or identifiers."""
    if events is None:
        return None
    result = []
    for e in events:
        if e.get("event") != "tool_done":
            continue
        name = e.get("name")
        status = e.get("status")
        result.append({"name": name if name in TOOLS else "other", "elapsed": millis(e.get("elapsed")),
                       "status": status if status in {"completed", "failed", "declined"} else "unknown"})
    return result


def assess(task, text, files):
    if len(files) > 500 or sum(f.stat().st_size for f in files) > 5000 * 1024**2:
        raise ValueError("交付文件超限")
    result = evaluate(task, text, files)
    checks = result["checks"]
    if checks.get("files_readable", True):
        if task["id"] in (51, 52, 53):
            for path in files:
                ext = path.suffix.lower()
                if ext == ".xlsx":
                    with zipfile.ZipFile(path) as book:
                        sheets = [f for f in book.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", f)]
                        checks["twoSheets"] = len(sheets) == 2
                        checks["formulas"] = any(ElementTree.fromstring(book.read(f), forbid_dtd=True)
                                                 .find(".//{*}f") is not None for f in sheets)
                        checks["chart"] = any(re.fullmatch(r"xl/(?:drawings/)?charts/chart\d+\.xml", f) for f in book.namelist())
                elif ext in (".docx", ".pptx"):
                    pages, props = readable_document(path)
                    if ext == ".docx":
                        checks["wordTable"] = props["table"]
                    else:
                        checks["fourTextSlides"] = len(pages) == 4 and props["editable"]
        if task["id"] == 54:
            checks["revised"] = any(
                p.suffix.lower() == ".txt" and p.stat().st_size <= 1024
                and p.read_text("utf-8-sig").splitlines() == ["11", "23", "17"] for p in files)
        if task["id"] in (56, 57):
            checks["landscape"] = any(w > h for w, h in result["evidence"].get("pixels", []))
    return result


def observation(root, task, side, digest, chain):
    entry = attempt(local(root, side), task["id"])
    if entry is None or entry[0].get("status") == "missing":
        return {"status": "missing", "excluded": ["缺记录"]}
    row, text, files, verified = entry
    state = row.get("status")
    if state not in {"completed", "failed", "timeout", "cancelled", "driver_error"}:
        raise ValueError("仅接收终态或未记录")
    first, total = millis(row.get("firstVisibleMs")), millis(row.get("downloadedMs"))
    if first is not None and total is not None and first > total:
        raise ValueError("首段时间超过总时间")
    errors = []
    if row.get("source") != side:
        errors.append("来源未确认")
    if row.get("inputSha256") != digest:
        errors.append("输入未确认或不一致")
    previous = task.get("previous")
    if previous != row.get("previous") or (previous and not chain.get(previous)):
        errors.append("前序缺失或不一致")
    if task["id"] == 71 and row.get("restarted") is not True:
        errors.append("重启未确认")
    if row.get("model") != "gpt-6.2-sol" or row.get("effort") != "medium":
        errors.append("模型或强度不符")
    if state != "completed":
        errors.append("未完成")
    valid = verified and "files" in row and all(type(f.get("size")) is int for f in row["files"])
    if valid:
        for item, path in zip(row["files"], files):
            if "sha256" in item:
                with path.open("rb") as data:
                    if hashlib.file_digest(data, "sha256").hexdigest() != item["sha256"]:
                        errors.append("成品指纹不一致")
                        break
    if not valid or not (text.strip() or files):
        errors.append("成品内容或清单缺失")
    metrics = assess(task, text, files) if state == "completed" and valid else {}
    # The legacy lesson checker recognizes its own Markdown structure.
    # A free-form Word outline needs manual assessment instead.
    if task.get("outline") and any(p.suffix.lower() == ".docx" for p in files):
        for label in ("length_tiers", "question_groups", "pages_in_book", "labelled", "two_lessons"):
            metrics.get("checks", {}).pop(label, None)
        metrics["outlineReview"] = "manual"
    ratings = {}
    for name in RATINGS:
        value = row.get("ratings", {}).get(name)
        ratings[name] = value if type(value) is int and 0 <= value <= 3 else None
    calls = tools(row.get("events"))
    expected = {54: "commandExecution", 55: "webSearch", 56: "imageGeneration", 57: "imageGeneration"}
    if task["id"] in expected:
        checks = metrics.setdefault("checks", {})
        checks["toolCompleted"] = None if calls is None else any(
            call["name"] == expected[task["id"]] and call["status"] == "completed" for call in calls)
    return dict(status=state, excluded=errors, clock=row.get("clock") == "submit-download",
                firstVisibleMs=first, totalMs=total, turnMs=millis(row.get("durationMs")),
                tools=calls, ratings=ratings, **metrics)


def report(root, duel=None, *, office_recheck=None):
    rows, chain = [], {side: {} for side in SIDES}
    for task in tasks(duel):
        n, digest = task["id"], fingerprint(task)
        row = {"id": n, "review": task["review"]}
        for side in SIDES:
            source = root
            if office_recheck and side == "native" and n in (51, 52, 53):
                # Count the original failure separately. Never splice modified
                # files from a second chat into the original conversation.
                if n == 51:
                    original = observation(root, task, side, digest, {})
                    if original["status"] != "failed":
                        raise ValueError("办公文件复测需要保留首次失败记录")
                    row["nativeFirstAttempt"] = original
                source = office_recheck
            item = observation(source, task, side, digest, chain[side])
            chain[side][n] = not item["excluded"]
            row[side] = item
        a, b = row["desktop"], row["native"]
        row["paired"] = not a["excluded"] and not b["excluded"]
        if row["paired"] and a["clock"] and b["clock"]:
            for field in ("firstVisibleMs", "totalMs"):
                if a[field] is not None and b[field] is not None:
                    row["delta" + field[0].upper() + field[1:]] = b[field] - a[field]
        rows.append(row)
    return dict(model="gpt-6.2-sol", effort="medium", paired=sum(r["paired"] for r in rows), rows=rows)


def main():
    cli = argparse.ArgumentParser(description="本机双侧对照，仅生成输入清单或读取专用目录记录。")
    sub = cli.add_subparsers(dest="action", required=True)
    for name in ("prepare", "report"):
        cmd = sub.add_parser(name)
        cmd.add_argument("root", type=Path)
        cmd.add_argument("--duel", type=Path, required=True)
        if name == "report":
            cmd.add_argument("--out", type=Path, required=True)
            cmd.add_argument("--office-recheck", type=Path, help="另一个目录中的完整 51–53 原生复测链")
    args = cli.parse_args()
    if args.action == "prepare":
        prepare(args.root, args.duel)
    else:
        result = report(args.root, args.duel, office_recheck=args.office_recheck)
        save(args.out, result)
        print(f"同题同档完成 {result['paired']}/{len(result['rows'])} 对")


if __name__ == "__main__":
    main()
