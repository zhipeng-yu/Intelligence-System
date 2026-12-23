"""Eight hand-authored local tool calls/recipes. Never starts a model or an API."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import tempfile
import time
from pathlib import Path

from automation.workbench_execution import FORMATS, collect, helper
from automation.workbench_tools import History, Tools
from .cases import cases
from .checks import evaluate
from .runner import export, save


INK = "#133E3B"
GREEN = "#14624E"
PAPER = "#FAF8F0"


def text(value, x, y, size, width, color=INK, *, bold=False, center=False):
    return {"type": "text", "text": value, "x": x, "y": y, "w": width, "size": size, "bold": bold,
            "color": color, "wrap": False, "align": "center" if center else "left"}


def box(x, y, w, h, color, radius=0, *, oval=False):
    return dict(type="ellipse" if oval else "rect", x=x, y=y, w=w, h=h, fill=color, radius=radius)


def slides():
    """The workbook renderer writes editable text on top of composed drawings."""
    def page(n, chapter, title, layers):
        return dict(background=PAPER, layers=[
            box(80, 74, 30, 30, "#F6BF50", oval=True),
            text(f"校园生活  /  垃圾分类     {chapter}", 132, 64, 32, 990, GREEN, bold=True),
            text(f"0{n}    /    04", 1338, 64, 31, 220, GREEN),
            text(title, 76, 149, 77, 1480, bold=True), *layers])

    def bin_icon(x, y, c):
        return [box(x - 9, y + 205, 258, 28, "#DDDCCA", oval=True),
                box(x + 63, y, 114, 54, c, 15), box(x + 81, y + 15, 78, 32, PAPER, 8),
                box(x - 9, y + 32, 258, 25, c, 10),
                dict(type="polygon", points=[[x+5, y+67], [x+235, y+67], [x+213, y+218], [x+27, y+218]], fill=c),
                *[box(x + k, y + 91, 12, 94, "#FFFFFF", 6) for k in [70, 114, 158]]]

    kinds = [("可回收物", "干净的旧报纸", "#1457A9"), ("厨余垃圾", "吃剩的苹果核", "#14764D"),
             ("有害垃圾", "过期药片", "#BA392C"), ("其他垃圾", "用过的纸巾", "#4F5863")]
    opening = page(1, "观察", "吃完午餐，桌上还剩什么？", [
        box(67, 338, 703, 393, "#EDBD6F", 86), box(90, 360, 657, 349, "#FFE4AB", 70),
        box(123, 392, 288, 288, "#FFFDF8", oval=True), box(147, 416, 240, 240, "#E6F0E9", oval=True),
        dict(type="polygon", fill="#DF760E", points=[
            [161, 524], [202, 521], [196, 462], [241, 498], [274, 435],
            [292, 509], [361, 471], [331, 540], [380, 559], [318, 572],
            [311, 625], [264, 592], [213, 642], [220, 565]]),
        dict(type="polygon", fill="#FDBA45", points=[
            [180, 531], [224, 532], [207, 482], [245, 510], [272, 456],
            [284, 520], [345, 487], [319, 541], [360, 555], [310, 562],
            [304, 611], [263, 579], [221, 623], [237, 562]]),
        box(238, 511, 54, 53, "#FFE9B9", oval=True),
        *[box(x, y, 8, 7, "#A35513", oval=True) for x, y in [(227, 536), (268, 493), (302, 546), (253, 575)]],
        box(510, 390, 72, 48, "#144F91", 8), box(517, 438, 57, 30, "#B2DBD7"),
        box(459, 461, 172, 210, "#B2DBD7", 42), box(459, 514, 172, 94, "#387DB7"),
        box(484, 484, 18, 147, "#FAF8F0", 8),
        text("一片橘子皮", 843, 351, 62, 660, bold=True),
        text("一个空塑料瓶", 843, 454, 62, 660, bold=True),
        text("要投进同一个桶吗？", 843, 626, 51, 700, GREEN),
        text("先说说你看到了什么，再和同桌讲讲理由。", 82, 783, 35, 1440)])
    sorting = []
    for i, (kind, example, c) in enumerate(kinds):
        x = 78 + i * 365
        sorting.extend([*bin_icon(x + 52, 345, c), text(kind, x, 603, 51, 350, c, bold=True, center=True),
                        text(example, x, 690, 38, 350, center=True)])
    reference = page(2, "认识", "看桶上的名字，找对去处", [
        *sorting, text("有害物品请大人处理。投放前，先看当地的分类标志。", 82, 790, 34, 1430)])
    examples = [("橘子皮", 1, "果皮是易腐的食物残余。"), ("空塑料饮料瓶", 0, "倒空瓶子，塑料可以再利用。"),
                ("擦嘴的纸巾", 3, "沾了油污，不能混进废纸。"), ("过期药片", 2, "请大人按当地要求安全处理。")]
    prompts, review = [], []
    for i, (obj, index, reason) in enumerate(examples):
        kind, _, c = kinds[index]
        y = 298 + i * 119
        prompts.extend([text(f"0{i+1}", 89, y+3, 42, 115, GREEN),
                        text(obj, 232, y, 48, 600, bold=True),
                        box(970, y+60, 484, 3, "#819E8E")])
        review.extend([text(obj, 80, y, 47, 405, bold=True),
                       text(kind, 516, y, 45, 325, c, bold=True),
                       text(reason, 890, y+7, 40, 682)])
    return [opening, reference,
            page(3, "同桌挑战", "四件物品，你会怎么分？", [
                *prompts, text("一人读物品，一人说桶名和理由。两题后交换。", 80, 789, 36, 1460, GREEN)]),
            page(4, "核对答案", "为什么纸巾不能跟报纸放一起？", [
                *review, text("离开前想一想，你的课桌旁还有什么可以分类？", 80, 789, 36, 1460, GREEN)])]


def lesson():
    return dict(title="一把伞，两个人", targets={"questions": 2},
                lessons=[{"sections": [{"minutes": 4,
                    "activity": "默读老师给出的原句，圈出两个动作。“妈妈把伞递给我，自己跑进雨里。”",
                    "questions": [
                        {"ask": "从原句能确定哪一件事？", "choices": ["妈妈把伞给了我。", "雨已经停了。", "我拒绝了伞。"],
                         "answer": "A", "reason": "“把伞递给我”直接写出了妈妈的动作。"},
                        {"ask": "看到妈妈跑进雨里，你会对她说什么？请用原句的动作说明理由。",
                         "open": True, "answer": "示例：“妈妈，等等我，我们一起撑！”她把伞递给我，自己却跑进雨里，我担心她淋湿。",
                         "reason": "能回应妈妈的动作，说清自己的理由，就可以有不同答案。"}]}]}])


def print_pages():
    questions = [("18 × 4", "72"), ("52 − 17", "35")]
    pages = []
    for show in (False, True):
        layers = [text("参考答案", 115, 144, 56, 900, GREEN, bold=True)] if show else []
        for i, (exercise, answer) in enumerate(questions):
            y = 332 + i * 650
            layers.append(text(exercise + "  =  " + (answer if show else ""), 115, y, 64, 1000, bold=True))
            if not show:
                layers.append(box(506, y + 78, 455, 3, INK))
        pages.append({"layers": layers})
    return pages


class Run:
    def __init__(self, root, previous):
        self.events = []
        self.origin = time.monotonic()
        history = None
        if previous:
            meta = {"name": previous.name, "size": previous.stat().st_size, "mime": FORMATS["docx"]}
            history = History([{"role": "assistant", "content": "本版通知", "files": [meta]}], None, None,
                              lambda _, stream: stream.write(previous.read_bytes()))
        self.tools = Tools(root, lambda: False, history=history)
        self.tools.options = {"budget": "local"}

    def call(self, tool, **args):
        start = time.monotonic()
        response = self.tools.dispatch(tool, args)
        self.events.append(dict(event="tool_done", name=tool, ok=response["success"],
                                elapsed=round((time.monotonic() - start) * 1000)))
        value = response["contentItems"][0]["text"]
        if not response["success"]:
            raise ValueError(tool, value[:300])
        return json.loads(value)

    def create(self, filename, **spec):
        result = self.call("design", spec=json.dumps(dict(name=filename, **spec), ensure_ascii=False))
        if result["warnings"]:
            raise ValueError(result["warnings"])
        return result

    def restored(self):
        page = json.loads(self.call("history", page=1)["history"])
        return self.call("restore_file", handle=page[-1]["files"][0]["handle"])["path"]

    def execute(self, n, fixture):
        if n == 28:
            name = "一把伞的两道精读题.md"
            self.call("audit_lesson", name=name, spec=json.dumps(lesson(), ensure_ascii=False))
            content = "读完再展开答案，看看你找到了哪个动作。"
        elif n == 40:
            counts = []
            for page in (2, 53, 104):
                data = self.call("pdf_text", path=fixture, start=page, count=1)
                if data["page_count"] != 104 or data["start"] != page or data["end"] != page:
                    raise ValueError("未读到指定页")
                count = re.search(r"本班登记数(\d+)人", re.sub(r"\s", "", data["text"]))
                counts.append(int(count[1]))
            content = "、".join(f"第{p}页{v}人" for p, v in zip((2, 53, 104), counts)) + f"，本班合计{sum(counts)}人。"
            return self.tools.result(content)
        elif n in (43, 48):
            path = fixture if n == 43 else self.restored()
            old, new = ("东门", "西门") if n == 43 else ("6月8日", "6月9日")
            name = "读书社集合通知.docx"
            self.call("read_file", path=path)
            revised = self.create(name, revise=path, replace=[{"from": old, "to": new}])
            if old in revised["saved_text"] or new not in revised["saved_text"]:
                raise ValueError("正文或表格修改不完整")
            content = f"已将“{old}”改为“{new}”，保留原表格。"
        elif n == 44:
            name = "两道口算练习.pdf"
            self.create(name, pages=print_pages())
            self.call("read_file", path="out/" + name, page=2)
            content = "请先发第一页，学生完成后再发第二页核对。"
        elif n == 45:
            name = "三季人数汇总.xlsx"
            self.create(name, accent=GREEN, sheets=[{"name": "人数", "widths": [24, 16], "rows": [
                ["季节", "人数"], ["春季", 12], ["夏季", 19], ["秋季", 15],
                ["合计", {"op": "SUM", "range": "B2:B4"}]]}])
            content = "三季共 46 人。在 B2 到 B4 修改人数后，合计会随公式更新。"
        elif n == 46:
            name = "午餐后的垃圾分类.pptx"
            self.create(name, pages=slides(), preview_page=2)
            self.call("read_file", path="out/" + name)
            content = "第 3 页让同桌轮流回答，翻到第 4 页核对分类和理由。"
        elif n == 49:
            name = "读书社集合通知.pdf"
            draft = self.call("read_file", path=self.restored())["text"]
            sentence = re.search(r"\d+月\d+日请在([东西南北]门)集合。", draft)
            self.create(name, layers=[box(90, 372, 1060, 4, GREEN), box(90, 785, 1060, 140, "#E4F1E9"),
                                      text("读书社集合通知", 90, 190, 82, 1060, bold=True),
                                      text(sentence[0], 90, 510, 58, 1060),
                                      text("地点", 127, 822, 44, 340, GREEN),
                                      text(sentence[1], 570, 822, 44, 360, bold=True)])
            content = "按第二版日期和地点重排成一页 A4，文字可以选取。"
        else:
            raise ValueError("未配置此题")
        self.call("deliver", names=[name])
        return self.tools.result(content)


def run(destination):
    destination.mkdir(parents=True, exist_ok=False)
    outputs = {}
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        export(folder / "input-set")
        for case in cases():
            n = case["id"]
            if n not in (28, 40, 43, 44, 45, 46, 48, 49):
                continue
            root = folder / str(n)
            (root / "in").mkdir(parents=True)
            (root / "out").mkdir()
            fixture = ""
            if "fixture" in case:
                fixture = "in/" + case["fixture"]
                shutil.copyfile(folder / "input-set" / "input" / case["fixture"], root / fixture)
                helper(root, {"action": "inspect", "paths": [fixture]}, lambda: False)
            run = Run(root, outputs[case["previous"]] if "previous" in case else None)
            result = run.execute(n, fixture)
            content, files = collect(root, result, lambda: False)
            elapsed = round((time.monotonic() - run.origin) * 1000)
            row = dict(id=n, source="fixture", status="completed", events=run.events, files=[],
                       localToolsAndCollectMs=elapsed)
            dest = destination / str(n)
            dest.mkdir()
            (dest / "回复.md").write_text(content, encoding="utf-8")
            for file in files:
                copied = dest / file.path.name
                shutil.copyfile(file.path, copied)
                outputs[n] = copied
                row["files"].append(dict(name=copied.name, size=file.size))
            if "previous" in case:
                row["previous"] = case["previous"]
            save(dest / "done.json", row)
            checks = evaluate(case, content, [dest / f["name"] for f in row["files"]])["checks"]
            print(n, checks, elapsed, flush=True)
            if not all(checks.values()):
                raise ValueError("复核未通过")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    run(parser.parse_args().folder)
