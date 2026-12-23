"""Explicitly opt in to one or three real, isolated poster jobs. Only numbers leave the jobs."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BRIEFS = (
    "小学春季读书节，标题“把春天读给你听”。两个小朋友坐在打开的大书上，书页长出花树，远处能看到校园。"
    "手绘绘本风。写清楚 4月23日 15:30—16:30、图书馆一楼、三至五年级、自带一本喜欢的书。",
    "四年级科学活动，标题“纸桥挑战”。桥梁模型、垫圈和纸张，蓝橙撞色版画风。"
    "写清楚 5月16日 14:00—14:45、科学教室、四人一组、材料由老师提供。",
    "校园运动会，标题“奔跑吧，少年”。阳光下小学生在跑道接力，明快的水粉插画。"
    "写清楚 10月18日 9:00、学校操场、请穿运动鞋并自带水杯。",
)
MODEL, EFFORT = "gpt-6.1-sol", "medium"


def run(count):
    from PIL import Image
    from automation import workbench_desktop as desktop, workbench_native
    from automation.workbench_execution import collect, resolve_options
    from automation.workbench_tools import History, answer
    from automation.workbench_usage import Usage

    calls = {}

    class CountedTools(desktop.Tools):
        def dispatch(self, name, args):
            counters = calls[self.root]
            counters[name] += 1
            if name == "generate_image" and counters[name] > 1:
                return answer("本轮只能原生生图一次，请使用已有画面。", success=False)
            if name in ("web_search", "consult"):
                return answer("本轮只依据给定材料独立完成。", success=False)
            return super().dispatch(name, args)

    def sample(index):
        task = root / str(index)
        task.mkdir(mode=0o700)
        for sub in ("in", "out"):
            (task / sub).mkdir(mode=0o700)
        calls[task] = Counter()
        prompt = ("请为班级群制作一张 1024×1536 竖版中文海报，只用一次原生生图，精确信息可另行排版，"
                  "不添加校名、二维码或其他信息，不搜索、不委托助手。检查后交付一张高清 PNG。" + BRIEFS[index])
        messages = [{"role": "user", "content": prompt, "files": []}]
        usage = Usage()
        row = {"sample": index + 1, "delivered": False}
        try:
            reply = app.execute(task, messages, lambda: False, model=MODEL, effort=EFFORT,
                                history=History(messages, None, None, None), usage=usage)
            _, files = collect(task, reply, lambda: False)
            if len(files) == 1 and files[0].mime == "image/png":
                with Image.open(files[0].path) as image:
                    row["width"], row["height"] = image.size
                    image.verify()
                row["delivered"] = True
        except Exception:
            row["failed"] = True
        data = usage.snapshot()
        row.update({k: data[k] for k in ("tokens", "images", "complete")})
        row["tools"] = dict(calls[task])
        return row

    with tempfile.TemporaryDirectory(prefix="quota-samples-") as temp:
        root = Path(temp).resolve()
        app = desktop.Desktop()
        if not workbench_native.available():
            raise RuntimeError
        app.refresh_models(root, lambda: False)
        resolve_options(app.catalog, MODEL, EFFORT)
        print(json.dumps({"ready": True, "count": count}), flush=True)
        rows = []
        with patch.object(desktop, "Tools", CountedTools), ThreadPoolExecutor(max_workers=count) as pool:
            for future in as_completed([pool.submit(sample, i) for i in range(count)]):
                row = future.result()
                rows.append(row)
                print(json.dumps(row, sort_keys=True), flush=True)
        if all(r["delivered"] and r["images"] == 1 and r["tokens"] > 0 and r["complete"] for r in rows):
            print(json.dumps({"average_tokens": round(sum(r["tokens"] for r in rows) / count, 2)}))
            return 0
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true", required=True, help="consume actual Codex usage")
    parser.add_argument("--count", type=int, choices=(1, 3), default=1)
    args = parser.parse_args()
    try:
        sys.exit(run(args.count))
    except Exception:
        print(json.dumps({"failed": True}))
        sys.exit(2)
