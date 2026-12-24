"""Generate local Office fixtures and check actual Windows Office print layouts."""
from pathlib import Path
import sys
import time

from docx import Document
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from pptx import Presentation

from automation.workbench_print_preview import print_pages


def examples(root):
    doc = Document()
    doc.add_heading("乐读工作台", 0)
    doc.add_paragraph("Word · Page 1")
    doc.add_page_break()
    doc.add_heading("第二页", 1)
    doc.add_paragraph("Word · Page 2")
    doc.save(root / "report.docx")
    book = Workbook()
    sheet = book.active
    sheet.title = "人数"
    for r in [["课程", "人数"], ["语文", 15], ["数学", 31], ["英语", 22]]:
        sheet.append(r)
    chart = BarChart()
    chart.title = "各学科报名人数"
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=4), titles_from_data=True)
    chart.set_categories(Reference(sheet, min_col=1, min_row=2, max_row=4))
    sheet.add_chart(chart, "A7")
    book.create_sheet("合计")["A1"] = "=SUM(人数!B2:B4)"
    book.save(root / "chart.xlsx")
    slides = Presentation()
    for title in ["乐读工作台", "第二张幻灯片"]:
        slide = slides.slides.add_slide(slides.slide_layouts[0])
        slide.shapes.title.text = title
    slides.save(root / "show.pptx")


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    examples(root)
    if "--generate" not in sys.argv:
        for name in ("report.docx", "chart.xlsx", "show.pptx"):
            start = time.monotonic()
            pages = list(print_pages(root / name))
            print(name, len(pages), "pages", round(time.monotonic() - start, 2), "s", flush=True)
            assert len(pages) == 2
            for number, page in enumerate(pages, 1):
                (root / f"{name}-{number}.png").write_bytes(page)
