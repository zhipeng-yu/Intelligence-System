"""Create a clean source or runtime ZIP from the working tree, without local state."""
import argparse
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]


def files(runtime):
    names = {".assetsignore", "wrangler.toml"}
    names.update(line[1:] for line in (ROOT / ".assetsignore").read_text("utf-8").splitlines()
                 if line.startswith("!"))
    patterns = ["automation/*.py", "automation/*.ps1", "functions/**/*.js", "migrations/*.sql"]
    if not runtime:
        # Keep the examples read by the grading preview, conversation and lesson tests.
        names.update({
            ".gitignore", "AGENTS.md", "readme.md", "handoff.md", "new-window-prompt.md",
            "wrangler.toml.example", "启动乐读批改工作台.cmd", "启动乐读AI工作台演示.cmd",
            "artifacts/grading-ark-2026-12-02/chinese-composition.png",
            "artifacts/grading-ark-2026-12-02/english-answer.png",
            "artifacts/workbench-host/sheet-390.png", "artifacts/workbench-host/pdf-390.png",
            "artifacts/workbench-host/ux-ba51179/390-show.pptx.png",
            "artifacts/workbench-upgrade/lesson/example.json",
        })
        patterns += ["tests/**/*.py", "tests/**/*.mjs", "tests/**/*.ps1", "tests/**/*.md", "artifacts/**/*.md"]
    for pattern in patterns:
        names.update(p.relative_to(ROOT).as_posix() for p in ROOT.glob(pattern) if p.is_file())
    return sorted(names)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("--runtime", action="store_true", help="Pages, Functions, migrations and host scripts only")
    args = parser.parse_args()
    sources = {name: (ROOT / name).read_bytes() for name in files(args.runtime)}
    with ZipFile(args.zip, "x") as archive:
        for name, data in sources.items():
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(args.zip) as archive:
        for name, data in sources.items():
            if archive.read(name) != data:
                raise ValueError(name)
    print(len(sources), "files,", sum(map(len, sources.values())), "bytes ->", args.zip.stat().st_size)
