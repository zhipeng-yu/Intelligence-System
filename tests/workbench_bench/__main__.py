"""Run with python -B -X utf8 -m tests.workbench_bench."""
import argparse
import json
from pathlib import Path

from .runner import blind, export, paired, probe, save, score


def main():
    parser = argparse.ArgumentParser(description="本机离线评测工具")
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("export", help="生成无答案任务清单")
    create.add_argument("folder", type=Path)
    create.add_argument("--duel", type=Path)
    plan = sub.add_parser("probe", help="只观察本机任务识别是否产生指引")
    plan.add_argument("--duel", type=Path)
    plan.add_argument("--out", type=Path, required=True)
    collect = sub.add_parser("score", help="统计已完成的本机记录")
    collect.add_argument("folder", type=Path)
    collect.add_argument("--source", choices=["baseline", "optimized", "codex", "web", "fixture"], required=True)
    collect.add_argument("--environment", choices=["local", "production", "official"], default="local")
    collect.add_argument("--out", type=Path, required=True)
    collect.add_argument("--duel", type=Path)
    review = sub.add_parser("blind", help="复制共同完成项到本机匿名评审目录")
    review.add_argument("folders", type=Path, nargs="+")
    review.add_argument("--out", type=Path, required=True)
    review.add_argument("--duel", type=Path)
    compare = sub.add_parser("compare", help="逐题比较同档同环境原版与优化版")
    compare.add_argument("baseline", type=Path)
    compare.add_argument("optimized", type=Path)
    compare.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "export":
        print("题目数", len(export(args.folder, args.duel)))
    elif args.action == "probe":
        result = probe(args.duel)
        save(args.out, result)
        print("指引非空题号", [row["id"] for row in result["rows"] if row["brief"]])
    elif args.action == "score":
        if (args.source == "web") != (args.environment == "official"):
            parser.error("官网要同时指定 --source web --environment official")
        result = score(args.folder, args.source, args.environment, args.duel)
        args.out.mkdir(parents=True, exist_ok=True)
        save(args.out / f"{args.source}.json", result)
        print("覆盖题目数", result["covered"])
    elif args.action == "compare":
        result = paired(json.loads(args.baseline.read_text("utf-8")), json.loads(args.optimized.read_text("utf-8")))
        save(args.out, result)
        print("可比题目数", sum("excluded" not in row for row in result))
    else:
        blind(args.folders, args.out, args.duel)
        print("评分表已生成。来源映射单独保存在 review 目录外。")


if __name__ == "__main__":
    main()
