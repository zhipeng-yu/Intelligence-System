"""Offline structured layout for isolated workbench jobs. No HTML, scripts, URLs or Office automation."""
from __future__ import annotations

import io
import json
import math
import os
import re
import stat
import sys
import tempfile
from functools import lru_cache
from pathlib import Path


TOOLS_HELP = (
    '生成可交付文件，同名重绘替换。spec 是 JSON 对象。'
    '图片叠字或局部改稿用 {"name":"成品.png","base":"work/原画.png","layers":[{"type":"text",'
    '"text":"准确文案","font":"yahei","size":48,"color":"#143D32","x":60,"y":1050,'
    '"w":900,"h":80,"align":"center","valign":"center"}]}。base 保留整图原像素尺寸，仅 PNG。'
    '坐标以原图 pixels 为准，原点左上，颜色 #RRGGBB。只改字时先读图定位，在平缓底色上用'
    '{"type":"clear","x":...,"y":...,"w":...,"h":...} 取上下窄带纹理抹掉旧字再叠字，切勿覆盖插画。'
    '仅上方或下方是干净底色时给 clear 加 sample:"top" 或 "bottom"，避免把花纹带进字里。'
    '仅改一处图案可在 base 上叠改绘的 image 图层，crop:[x,y,w,h] 指定源图裁取区域。'
    'changed_box 返回新旧 PNG 全部变化像素的外接框 [x,y,w,h]，框外像素相同。'
    '从空画布开始可设 width,height,background。'
    '海报推荐用 PNG，设成品实际 width,height。按构图先铺整幅 image（fit:cover，focus:[0.5,0.5] 控制裁切偏向），'
    'image 可用 feather:[左,上,右,下] 像素淡化边缘以衔接背景。再加精确文字和角标。'
    '顶层加 "poster":{"required":["逐字文案"],"forbidden":["旧文案"],'
    '"brand_count":2,"qr":"bottom_right","min_mobile_px":12}，各项可选。'
    '文案检查只认排字层，不识别底图。缩到390宽后字号不足12px会提示，显式 min_mobile_px 为硬下限。'
    '指定保留的角标用 image 加 role:"brand"，只从 in/ 原件按 crop 裁出，等比完整保留，勿重画。旧稿仅供参考时，不要粘贴其带底角标。'
    '预留纯白码位用 {"type":"qr_space","x":...,"y":...,"w":...}，qr 可为 required、bottom_right、none。'
    '角标、码位禁止后续覆盖。文字可设 min_size 自动在下限与 size 间适配文本框，无法适配时调整版面。'
    '局部修订用 base，可设 poster.change_regions:[[x,y,w,h],...] 限制允许改动的范围，框外像素不可变化。'
    '支持 png/jpg/webp/pdf/pptx。多页 PDF、可编辑文字 PPTX 用 pages:[{background,layers},...] '
    '代替 layers，preview_page 从1开始。默认 PDF 1240×1754（A4，150dpi，可设 dpi），PPTX 1600×900。'
    '课件中每个 image 单独可替换，需独立移动的非文字图层另加 separate:true。'
    '图层从后向前，x,y,w,h 定位。text 支持 text,size,bold,font（yahei/song/kai/hei/fang/arial/xingkai/zhongsong/deng），'
    'align（left/center/right），valign（top/center/bottom），line_height（像素），wrap（默认自动换行）。'
    'image 的 src 仅限本任务 in/、work/、out/ 下的 PNG/JPG/WebP，fit 为 contain/cover/stretch。'
    'rect、ellipse 支持 fill,outline,stroke（边宽），rect 和 image 可用 radius。'
    'line、polygon 用绝对坐标 points:[[x,y],...] 和 fill,stroke。非文字图层 opacity 为0至1。'
    'background 和 rect.fill 可用两色数组表示上下渐变。按预览和 warnings 修订，errors 必须修复。'
    '只替换普通 Word 正文或表格中的原文优先用 {"name":"新版.docx","revise":"in/原件.docx",'
    '"replace":[{"from":"旧文","to":"新文"}]}，同段内全部匹配，保留其他内容和格式。'
    'Word 用 {"name":"教案.docx","blocks":[{"type":"title","text":"标题"},{"type":"heading","text":"目标"},'
    '{"type":"text","text":"正文"},{"type":"image","src":"in/user-1.png","width_mm":95},'
    '{"type":"table","rows":[["列名","列名"],["甲",1]]},{"type":"pagebreak"}]}，'
    '文字支持 size（磅）,font,color,bold,align。Excel 用 {"name":"成绩.xlsx","sheets":'
    '[{"name":"统计","rows":[["班级","人数"],["一班",32],["二班",30]],"widths":[20,14],'
    '"chart":{"type":"column","category":1,"value":2}}]}。图表可选，列号从1开始，'
    '支持 column/line/bar/pie。首行为列名，数字传数值，字符串按纯文字保存。'
    '自动汇总用单元格对象 {"op":"SUM","range":"B2:B10"}，支持 SUM/AVERAGE/MIN/MAX/COUNT，'
    '仅限同表一列或一行原始数据。Office 可设 accent 色。'
)
FONTS = {
    "yahei": ("微软雅黑", "msyh.ttc", "msyhbd.ttc"),
    "song": ("宋体", "simsun.ttc", "simsun.ttc"),
    "kai": ("楷体", "simkai.ttf", "simkai.ttf"),
    "hei": ("黑体", "simhei.ttf", "simhei.ttf"),
    "fang": ("仿宋", "simfang.ttf", "simfang.ttf"),
    "arial": ("Arial", "arial.ttf", "arialbd.ttf"),
    "xingkai": ("华文行楷", "STXINGKA.TTF", "STXINGKA.TTF"),
    "zhongsong": ("华文中宋", "STZHONGS.TTF", "STZHONGS.TTF"),
    "deng": ("等线", "Deng.ttf", "Dengb.ttf"),
}
IMAGE_TYPES = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG", "webp": "WEBP"}
MAX_SPEC = 4 * 1024 * 1024
MAX_PIXELS = 16_000_000


def number(value, lo, hi):
    if type(value) not in (int, float) or not lo <= value <= hi:
        raise ValueError
    return value


def items(rows, max_count):
    if not isinstance(rows, list) or not 1 <= len(rows) <= max_count:
        raise ValueError
    return rows


def color(value):
    if not isinstance(value, str) or not re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        raise ValueError
    return "#" + value.lstrip("#").upper()


def regular(path, directory=False):
    props = path.lstat()
    if (path.is_symlink() or getattr(props, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or path.resolve() != path
            or (not stat.S_ISDIR(props.st_mode) if directory else
                not stat.S_ISREG(props.st_mode) or props.st_nlink != 1)):
        raise ValueError
    return props


def file_type(name):
    from automation.workbench_execution import extension

    ext = extension(name)
    if (getattr(os.path, "isreserved", lambda _: False)(name)
            or len(name.encode("utf-16-le")) > 510
            or re.match(r"^(?:CONIN|CONOUT|CLOCK)\$ *(?:\.|$)", name, re.I)):
        raise ValueError
    return ext


def picture(root, ref):
    from PIL import Image, ImageOps

    area, name = ref.split("/", 1)
    if area not in ("in", "out", "work"):
        raise ValueError
    fmt = IMAGE_TYPES[file_type(name)]
    folder = root / area
    regular(folder, directory=True)
    path = folder / name
    if regular(path).st_size > 100 * 1024 * 1024:
        raise ValueError
    with Image.open(path, formats=[fmt]) as source:
        if source.width * source.height > 32_000_000 or getattr(source, "is_animated", False):
            raise ValueError
        # Decode and re-encode the pixels so metadata never travels into a document.
        img = ImageOps.exif_transpose(source).convert("RGBA")
        img.info.clear()
        return img


def png(image):
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    buf.seek(0)
    return buf


def paint(size, fill):
    from PIL import Image, ImageOps

    if isinstance(fill, list):
        first, last = fill
        ramp = Image.linear_gradient("L").resize(size)
        return ImageOps.colorize(ramp, color(first), color(last)).convert("RGBA")
    return Image.new("RGBA", size, color(fill))


def font_path(key, bold):
    name = FONTS[key][2 if bold else 1]
    path = Path(os.environ["SystemRoot"]) / "Fonts" / name
    if not path.is_absolute() or not path.is_file():
        raise ValueError
    return str(path)


@lru_cache(maxsize=24)
def typeface(key, size, bold):
    from PIL import ImageFont
    return ImageFont.truetype(font_path(key, bold), size)


@lru_cache(maxsize=8)
def coverage(key, bold):
    import pymupdf as pdf
    return pdf.Font(fontfile=font_path(key, bold))


def missing(key, bold, chars):
    font = coverage(key, bold)
    return {ch for ch in chars if not ch.isspace() and not font.has_glyph(ord(ch))}


def wrap(text, font, width):
    # Keep Latin words together where possible and respect explicit line breaks.
    for paragraph in text.replace("\r\n", "\n").expandtabs(4).split("\n"):
        line, used = "", 0
        for token in re.findall(r"[A-Za-z0-9.,%:/_-]+|.", paragraph):
            for chunk in ([token] if font.getlength(token) <= width else token):
                advance = font.getlength(chunk)
                if line and used + advance > width:
                    # Carry a character with its punctuation rather than
                    # leaving a closing mark on a line of its own.
                    carry = ""
                    if (len(line) > 1 and (line[-1] in "“‘《（【〈「" or chunk[0] in "，。！？：；、）】》〉”’」")
                            and font.getlength(line[-1] + chunk) <= width):
                        line, carry = line[:-1], line[-1]
                    yield line.rstrip()
                    line, used = carry, font.getlength(carry)
                    if chunk.isspace():
                        continue
                line, used = line + chunk, used + advance
        yield line.rstrip()


def fit_size(text, layer, key, bold, width, height, size, *, outline=False):
    """Pick the largest fitting face without silently crossing the requested minimum."""
    minimum = round(number(layer["min_size"], 4, size))
    lo, hi = minimum, size
    while lo <= hi:
        mid = (lo + hi) // 2
        face = typeface(key, mid, bold)
        usable = width - 2 * max(1, round(mid * .022)) if outline else width
        step = round(number(layer.get("line_height", mid * 1.35), 1, 4096))
        rows = wrap(text, face, usable) if layer.get("wrap", True) else text.split("\n")
        if all(n*step <= height and face.getlength(row) <= usable for n, row in enumerate(rows, 1)):
            lo = mid + 1
        else:
            hi = mid - 1
    return max(minimum, hi)


def add_ppt_text(slide, rows, x, top, w, step, key, size, bold, ink, align, scale):
    from pptx.dml.color import RGBColor
    from pptx.enum.text import MSO_AUTO_SIZE, PP_ALIGN
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Pt

    box = slide.shapes.add_textbox(*(Pt(n * scale) for n in (x, top, w, step * len(rows))))
    frame = box.text_frame
    frame.auto_size, frame.word_wrap = MSO_AUTO_SIZE.NONE, False
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    for i, row in enumerate(rows):
        para = frame.add_paragraph() if i else frame.paragraphs[0]
        para.alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}[align]
        para.space_after = para.space_before = 0
        para.line_spacing = Pt(step * scale)
        run = para.add_run()
        run.text = row
        run.font.name, run.font.size, run.font.bold = FONTS[key][0], Pt(size * scale), bold
        run.font.color.rgb = RGBColor.from_string(ink[1:])
        east = OxmlElement("a:ea")
        east.set("typeface", FONTS[key][0])
        run._r.get_or_add_rPr().append(east)


class Canvas:
    """Keep editable text in Office and searchable text in PDF. No browser rendering."""

    def __init__(self, root, spec, ext, result):
        self.root, self.spec, self.ext, self.result = root, spec, ext, result
        self.warnings = result["warnings"]
        self.base = None
        default = {"pdf": (1240, 1754), "pptx": (1600, 900)}.get(ext, (1080, 1620))
        if "base" in spec:
            if ext != "png" or "pages" in spec:
                raise ValueError
            self.base = picture(root, spec["base"])
            default = self.base.size
        self.w = round(number(spec.get("width", default[0]), 32, 8192))
        self.h = round(number(spec.get("height", default[1]), 32, 8192))
        if self.w * self.h > MAX_PIXELS or self.base is not None and (self.w, self.h) != default:
            raise ValueError
        self.pages = items(spec.get("pages", [spec]), 200)
        self.selected = number(spec.get("preview_page", 1), 1, len(self.pages))
        if type(self.selected) is not int:
            raise ValueError
        if ext in IMAGE_TYPES and len(self.pages) != 1:
            raise ValueError
        self.poster = None
        if "poster" in spec:
            from automation.workbench_poster import Poster
            self.poster = Poster(self, spec["poster"])
        self.doc = self.deck = self.preview = None
        self.fonts = {}
        if ext == "pdf":
            import pymupdf as pdf
            self.doc = pdf.open()
            self.scale = 72 / number(spec.get("dpi", 150), 36, 600)
        if ext == "pptx":
            from pptx import Presentation
            from pptx.util import Pt
            self.deck = Presentation()
            self.scale = 960 / max(self.w, self.h)
            self.deck.slide_width, self.deck.slide_height = Pt(self.w * self.scale), Pt(self.h * self.scale)

    def warn(self, message):
        if len(self.warnings) < 40:
            self.warnings.append(f"第{self.page_num}页第{self.layer_num}层{message}")

    def error(self, message):
        errors = self.result.setdefault("errors", [])
        if len(errors) < 20:
            errors.append(f"第{self.page_num}页第{self.layer_num}层{message}")

    def check_ink(self, rect, pos, row, face, ink, stroke):
        """Sample opaque glyph interiors, not the background of a text box."""
        from PIL import Image, ImageDraw
        l, t, r, b = rect
        if len(self.probes) >= 1024 or not (0 <= l < r <= self.w and 0 <= t < b <= self.h):
            return
        mask = Image.new("L", (r-l, b-t))
        ImageDraw.Draw(mask).text((pos[0]-l, pos[1]-t), row, font=face, anchor="ls", fill=255, stroke_width=stroke)
        step = max(1, math.isqrt((r-l)*(b-t)//1600))
        points = [(l+i, t+j) for j in range(0, b-t, step) for i in range(0, r-l, step)
                  if mask.getpixel((i, j)) >= 240]
        points = points[::max(1, len(points)//100)]
        if not points:
            return
        rgb = bytes.fromhex(ink[1:])
        def distance(point):
            pixel = self.canvas.getpixel(point)
            return max(abs(a-b) for a, b in zip(pixel, rgb)) if pixel[3] == 255 else 255
        contrast = sorted(distance(p) for p in points)
        if contrast[-1] < 5:
            self.error("文字与底色相同，换用反差更大的颜色")
        elif self.poster:
            self.poster.contrast(points, rgb)
        elif contrast[len(points)//2] < 65:
            self.warn("文字与背景反差偏小，请放大检查")
        if not self.probes:
            self.visibility = Image.new("L", (self.w, self.h))
        for point in points:
            self.visibility.putpixel(point, 255)
        self.probes.append((self.layer_num, points))

    def check_cover(self):
        last = self.layer_num
        for self.layer_num, points in self.probes:
            visible = sum(self.visibility.getpixel(p) >= 32 for p in points)
            if not visible:
                self.error("文字被后续图层遮住，请调整图层顺序")
            elif visible < len(points) * .85:
                (self.error if self.poster else self.warn)("部分文字可能被后续图层遮挡")
        self.layer_num = last

    def flush(self):
        from PIL import Image
        if self.doc is None and self.deck is None:
            return
        crop = self.overlay.getbbox()
        if not crop:
            return
        # Batch adjacent pictures and ornaments so native text stays in the intended z order.
        layer = self.overlay.crop(crop)
        if layer.getchannel("A").getextrema()[0] == 255:
            layer = layer.convert("RGB")
        buf = png(layer)
        rect = [v * self.scale for v in crop]
        if self.doc is not None:
            self.page.insert_image(rect, stream=buf.getvalue(), keep_proportion=False)
        else:
            from pptx.util import Pt
            x, y, x2, y2 = rect
            self.page.shapes.add_picture(buf, Pt(x), Pt(y), Pt(x2 - x), Pt(y2 - y))
        self.overlay = Image.new("RGBA", (self.w, self.h))

    def label(self, layer, x, y, w, h):
        from PIL import ImageDraw

        text = layer["text"]
        if not isinstance(text, str) or not 0 < len(text) <= 16000:
            raise ValueError
        key, bold = layer.get("font", "yahei"), bool(layer.get("bold"))
        size = round(number(layer.get("size", 42), 4, 1024))
        try:
            font_path(key, bold)
        except ValueError:
            key = "yahei"
            self.warn("所选字体未安装，改用微软雅黑")
        chars = set(text)
        absent = missing(key, bold, chars)
        if absent and key != "yahei" and not missing("yahei", bold, chars):
            key = "yahei"
            self.warn("所选字体不支持部分字符，已整层改用微软雅黑")
        elif absent:
            self.error("字体缺字，请换字或换字体：" + "".join(sorted(absent)[:12]))
        outline = self.ext in IMAGE_TYPES and bold and FONTS[key][1] == FONTS[key][2]
        if "min_size" in layer:
            size = fit_size(text, layer, key, bold, w, h, size, outline=outline)
        if self.poster and text.strip():
            self.poster.label(text, size)
        face = typeface(key, size, bold)
        stroke = max(1, round(size * .022)) if outline else 0
        inset = stroke if self.poster or "min_size" in layer else 0
        ink = color(layer.get("color", "#152B39"))
        step = round(number(layer.get("line_height", size * 1.35), 1, 4096))
        rows = list(wrap(text, face, w-2*inset)) if layer.get("wrap", True) else text.split("\n")
        align, valign = layer.get("align", "left"), layer.get("valign", "top")
        halign = {"left": 0, "center": .5, "right": 1}[align]
        valign = {"top": 0, "center": .5, "bottom": 1}[valign]
        top = round(y + (h - len(rows) * step) * valign)
        if len(rows) > 1024:
            raise ValueError
        self.flush()
        if self.deck is not None:
            add_ppt_text(self.page, rows, x, top, w, step, key, size, bold, ink, align, self.scale)
        if self.doc is not None:
            import pymupdf as pdf
            if (key, bold) not in self.fonts:
                self.fonts[key, bold] = pdf.Font(fontfile=font_path(key, bold))
            writer = pdf.TextWriter(self.page.rect)
        draw = ImageDraw.Draw(self.canvas)
        # Position by baseline instead of visual glyph height to align numbers and text.
        baseline = top + round(step / 2 + size * .36)
        overflow = False
        for i, row in enumerate(rows):
            if not row.strip():
                continue
            advance = face.getlength(row)
            if advance * size > MAX_PIXELS:
                raise ValueError
            left = round(x + inset + (w - 2*inset - advance) * halign)
            pos = left, baseline + i * step
            rect = draw.textbbox(pos, row, font=face, anchor="ls", stroke_width=stroke)
            l, t, r, b = rect
            if min(l, t, self.w-r, self.h-b) < -2:
                self.error("文字超出画布，请移动或缩小后重绘")
            if l < max(0, x) - 1 or t < max(0, y) - 1 or r > min(self.w, x+w) + 1 or b > min(self.h, y+h) + 1:
                overflow = True
            if len(self.bounds) < 1024:
                for a, c, d, e in self.bounds:
                    if min(r, d) - max(l, a) > 3 and min(b, e) - max(t, c) > 3:
                        (self.error if self.poster else self.warn)("文字与其他文字区域重叠，请检查预览")
                        break
                self.bounds.append(rect)
            elif self.poster:
                raise ValueError
            if self.doc is not None:
                writer.append(tuple(p * self.scale for p in pos), row, font=self.fonts[key, bold],
                              fontsize=size * self.scale)
            else:
                if self.ext in IMAGE_TYPES:
                    self.check_ink(rect, pos, row, face, ink, stroke)
                draw.text(pos, row, font=face, anchor="ls", fill=ink, stroke_width=stroke)
        if overflow:
            (self.error if self.poster else self.warn)(f"文字越界，已排成 {len(rows)} 行，建议扩大文本框或减小字号")
        if self.doc is not None and text.strip():
            writer.write_text(self.page, color=tuple(v / 255 for v in bytes.fromhex(ink[1:])))

    def layer(self, layer):
        from PIL import Image, ImageDraw, ImageOps

        kind = layer.get("type", "text")
        x, y = (round(number(layer.get(k, 0), -8192, 8192)) for k in ("x", "y"))
        w = round(number(layer.get("w", self.w - max(x, 0)), 1, 8192))
        default_h = w if kind == "qr_space" else self.h - max(y, 0)
        h = round(number(layer.get("h", default_h), 1, 8192))
        if w * h > MAX_PIXELS:
            raise ValueError
        brand = layer.get("role") == "brand"
        if (brand and (not self.poster or kind != "image")) or (kind == "qr_space" and not self.poster):
            raise ValueError
        if kind == "text":
            self.label(layer, x, y, w, h)
            return
        fill = layer.get("fill", "#142C39")
        stroke = round(number(layer.get("stroke", 2), 1, 512))
        radius = round(number(layer.get("radius", 0), 0, 8192))
        if kind == "qr_space":
            if set(layer) - {"type", "x", "y", "w", "h"} or "w" not in layer:
                raise ValueError
            part = Image.new("RGBA", (w, h), "white")
        elif kind == "clear":
            if self.base is None or x < 0 or x+w > self.w or y < 1 or y+h >= self.h:
                raise ValueError
            # Preserve the paper grain between strokes. Sample narrow bands
            # on both sides and replace only contrasting ink and its fringe.
            from PIL import ImageChops, ImageFilter
            pad = min(8, y, self.h-y-h)
            top = self.canvas.crop((x, y-pad, x+w, y))
            bottom = self.canvas.crop((x, y+h, x+w, y+h+pad))
            sample = layer.get("sample", "both")
            if sample == "top":
                bottom = top
            elif sample == "bottom":
                top = bottom
            elif sample != "both":
                raise ValueError
            original = self.canvas.crop((x, y, x+w, y+h))
            texture = Image.new("RGBA", (w, h))
            for row in range(0, h, pad):
                strip = Image.blend(top, bottom, (row+pad/2)/(h+pad))
                texture.paste(ImageChops.offset(strip, 11 * (row//pad), 0), (0, row))
            red, green, blue, alpha = ImageChops.difference(original, texture).split()
            mask = ImageChops.lighter(ImageChops.lighter(red, green), ImageChops.lighter(blue, alpha))
            mask = mask.point(lambda n: 255 if n > 24 else 0).filter(ImageFilter.MaxFilter(3))
            self.canvas.paste(texture, (x, y), mask)
            if self.probes:
                self.visibility.paste(0, (x, y, x+w, y+h), mask)
            return
        elif kind in ("line", "polygon"):
            points = [tuple(round(number(v, -8192, 8192)) for v in pair)
                      for pair in items(layer["points"], 4096)]
            if len(points) < 2 or any(len(pair) != 2 for pair in points):
                raise ValueError
            x = y = 0
            part = Image.new("RGBA", (self.w, self.h))
            if kind == "line":
                ImageDraw.Draw(part).line(points, fill=color(fill), width=stroke, joint="curve")
            else:
                ImageDraw.Draw(part).polygon(points, fill=color(fill))
        elif kind in ("rect", "image", "ellipse"):
            if kind == "image":
                src = picture(self.root, layer["src"])
                if "crop" in layer:
                    from automation.workbench_artwork import region
                    src = src.crop(region(layer["crop"], *src.size))
                method = layer.get("fit", "contain")
                resize = Image.Resampling.LANCZOS
                scale = (w / src.width, h / src.height)
                if self.poster and "crop" in layer and (brand or (y < self.h/5 and h < self.h/6)):
                    self.poster.check_inset(src, x, y, w, h)
                if brand:
                    if (not layer["src"].startswith("in/") or method != "contain" or radius
                            or layer.get("opacity", 1) != 1 or layer.get("outline") or "feather" in layer
                            or not src.getbbox()):
                        self.error("品牌角标须使用 in/ 原件的非空区域，保持 contain、原始透明度和完整边缘")
                    if min(scale) > 1.4:
                        self.warn(f"角标原件仅 {src.width}×{src.height} 像素，放大后请核对笔画")
                main_image = w*h >= self.w*self.h/2
                if main_image and (min(scale) if method == "contain" else max(scale)) > 1.4:
                    self.warn(f"原图只有 {src.width}×{src.height} 像素，放大不会增加细节")
                if main_image and method == "cover" and max(scale)/min(scale) > 1.1:
                    self.warn("铺满会裁去较多内容，检查人物、标志和边缘")
                if method == "cover":
                    fx, fy = layer.get("focus", (.5, .5))
                    part = ImageOps.fit(src, (w, h), resize, centering=(number(fx, 0, 1), number(fy, 0, 1)))
                elif method == "stretch":
                    part = src.resize((w, h), resize)
                elif method == "contain":
                    part = ImageOps.pad(src, (w, h), resize, color=(0, 0, 0, 0))
                else:
                    raise ValueError
                if "feather" in layer:
                    from automation.workbench_artwork import feather
                    feather(part, layer["feather"])
            else:
                part = paint((w, h), fill) if fill is not None else Image.new("RGBA", (w, h))
            if radius or kind == "ellipse":
                mask = Image.new("L", (w, h))
                if kind == "ellipse":
                    ImageDraw.Draw(mask).ellipse((0, 0, w-1, h-1), fill=255)
                else:
                    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w-1, h-1), radius, fill=255)
                part = Image.composite(part, Image.new("RGBA", (w, h)), mask)
            if layer.get("outline"):
                pen = ImageDraw.Draw(part)
                border = color(layer["outline"])
                if kind == "ellipse":
                    pen.ellipse((0, 0, w-1, h-1), outline=border, width=stroke)
                else:
                    pen.rounded_rectangle((0, 0, w-1, h-1), radius, outline=border, width=stroke)
        else:
            raise ValueError
        alpha = number(layer.get("opacity", 1), 0, 1)
        if alpha != 1:
            part.putalpha(part.getchannel("A").point(lambda v: round(v * alpha)))
        if self.probes:
            self.visibility.paste(0, (x, y, x+part.width, y+part.height), part.getchannel("A"))
        self.canvas.alpha_composite(part, (x, y))
        if brand or kind == "qr_space":
            self.poster.protect("品牌角标" if brand else "二维码留白", x, y, w, h)
        if self.doc is not None or self.deck is not None:
            separate = self.deck is not None and (kind == "image" or layer.get("separate") is True)
            if separate:
                self.flush()
            self.overlay.alpha_composite(part, (x, y))
            if separate:
                self.flush()

    def save(self, stream):
        for n, page in enumerate(self.pages, 1):
            self.bounds, self.page_num, self.probes = [], n, []
            bg = page.get("background", self.spec.get("background", "#FFFFFF"))
            self.canvas = self.base.copy() if self.base is not None else paint((self.w, self.h), bg)
            if self.doc is not None:
                self.page = self.doc.new_page(width=self.w * self.scale, height=self.h * self.scale)
            if self.deck is not None:
                self.page = self.deck.slides.add_slide(self.deck.slide_layouts[6])
            if self.doc is not None or self.deck is not None:
                self.overlay = self.canvas.copy()
            for self.layer_num, layer in enumerate(items(page["layers"], 2000), 1):
                self.layer(layer)
            self.check_cover()
            if self.poster:
                self.poster.finish()
            self.flush()
            if self.selected == n:
                if self.doc is None:
                    self.preview = self.canvas if self.base is not None else self.canvas.convert("RGB")
                else:
                    from PIL import Image
                    pix = self.page.get_pixmap(dpi=round(min(1440 / max(self.page.rect) * 72, 300)))
                    self.preview = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        if self.doc is not None:
            self.doc.subset_fonts()
            stream.write(self.doc.tobytes(garbage=4, deflate=True))
            self.doc.close()
        elif self.deck is not None:
            self.deck.save(stream)
        else:
            if self.base is not None:
                from PIL import ImageChops
                difference = ImageChops.difference(self.canvas, self.base)
                diff = difference.getbbox(alpha_only=False)
                if not diff:
                    self.error("成品与底图完全一致，请核对修改")
                else:
                    x, y, r, b = diff
                    self.result["changed_box"] = [x, y, r-x, b-y]
                    if self.poster:
                        self.poster.check_changes(difference)
            self.preview.save(stream, format=IMAGE_TYPES[self.ext], quality=96)
        if self.preview is None:
            raise ValueError
        self.preview.thumbnail((1440, 1440))
        return self.preview


def table_rows(data, *, allow_summary=False):
    rows = items(data, 50000)
    if any(not isinstance(r, list) or not 1 <= len(r) <= 256 for r in rows):
        raise ValueError
    if sum(map(len, rows)) > 250000:
        raise ValueError
    for row in rows:
        for value in row:
            if allow_summary and isinstance(value, dict):
                continue
            if isinstance(value, str) and len(value) > 32767:
                raise ValueError
            if value is not None and not isinstance(value, (str, int, float, bool)):
                raise ValueError
    return rows


def word(root, spec, stream):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    def style(run, name, size, bold, ink):
        run.font.name = name
        run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
        run.font.size, run.font.bold = Pt(size), bold
        run.font.color.rgb = RGBColor.from_string(ink[1:])

    accent = color(spec.get("accent", "#15584C"))
    doc = Document()
    page = doc.sections[0]
    page.page_width, page.page_height = Mm(210), Mm(297)
    page.left_margin = page.right_margin = Mm(22)
    page.top_margin = page.bottom_margin = Mm(20)
    alignments = {"left": WD_ALIGN_PARAGRAPH.LEFT, "center": WD_ALIGN_PARAGRAPH.CENTER,
                  "right": WD_ALIGN_PARAGRAPH.RIGHT, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}
    for block in items(spec["blocks"], 5000):
        kind = block.get("type", "text")
        if kind == "pagebreak":
            doc.add_page_break()
        elif kind == "table":
            rows = table_rows(block["rows"])
            columns = max(map(len, rows))
            if len(rows) * columns > 12000 or columns > 63:
                raise ValueError
            table = doc.add_table(rows=0, cols=columns)
            table.style = "Table Grid"
            widths = [max((len(str(row[c]).encode("utf-8")) for row in rows if c < len(row)), default=1)
                      for c in range(columns)]
            weights = [max(16, min(65, n)) for n in widths]
            for col, weight in zip(table.columns, weights):
                col.width = Mm(166 * weight / sum(weights))
            for i, row in enumerate(rows):
                cells = table.add_row().cells
                for j, value in enumerate(row):
                    cell = cells[j]
                    shade = OxmlElement("w:shd")
                    shade.set(qn("w:fill"), accent[1:] if not i else ("F1F6F5" if i % 2 else "FFFFFF"))
                    cell._tc.get_or_add_tcPr().append(shade)
                    p = cell.paragraphs[0]
                    p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(4)
                    style(p.add_run("" if value is None else str(value)), "微软雅黑", 10, not i,
                          "#FFFFFF" if not i else "#1F323D")
            doc.add_paragraph().paragraph_format.space_after = 0
        elif kind == "image":
            pic = picture(root, block["src"])
            width = min(number(block.get("width_mm", 146), 1, 166), 242 * pic.width / pic.height)
            pic.thumbnail((2200, 2400))
            p = doc.add_paragraph()
            p.alignment = alignments[block.get("align", "center")]
            p.add_run().add_picture(png(pic), width=Mm(width))
        elif kind in ("text", "title", "heading"):
            title = kind == "title"
            heading = kind != "text"
            p = doc.add_paragraph(style={"heading": "Heading 1", "title": "Title", "text": "Normal"}[kind])
            p.alignment = alignments[block.get("align", "center" if title else "left")]
            p.paragraph_format.line_spacing = 1.35
            p.paragraph_format.space_after = Pt(12 if heading else 6)
            p.paragraph_format.keep_with_next = heading
            style(p.add_run(block["text"]), FONTS[block.get("font", "yahei")][0],
                  number(block.get("size", 24 if title else 16 if heading else 11), 5, 150),
                  bool(block.get("bold", heading)), color(block.get("color", accent if heading else "#172E38")))
        else:
            raise ValueError
    doc.save(stream)


def summary(rows, columns, cell, budget):
    """Construct a local aggregate, never accept a formula string or an external reference."""
    from xlsxwriter.utility import xl_cell_to_rowcol

    op, ref = cell["op"], cell["range"]
    if (op not in ("SUM", "AVERAGE", "COUNT", "MIN", "MAX")
            or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,4}:[A-Z]{1,3}[1-9][0-9]{0,4}", ref)):
        raise ValueError
    (top, left), (bottom, right) = (xl_cell_to_rowcol(s) for s in ref.split(":"))
    count = (bottom - top + 1) * (right - left + 1)
    if (not 0 <= top <= bottom < len(rows) or not 0 <= left <= right < columns
            or (top != bottom and left != right) or count > budget):
        raise ValueError
    values = []
    for row in rows[top:bottom+1]:
        for value in row[left:right+1]:
            if isinstance(value, dict):  # Also rejects circular references.
                raise ValueError
            if type(value) in (float, int):
                values.append(value)
    if not values and op == "AVERAGE":
        raise ValueError
    calc = {"SUM": sum, "COUNT": len, "MIN": min, "MAX": max, "AVERAGE": lambda v: sum(v) / len(v)}
    cached = calc[op](values) if values else 0
    if not math.isfinite(cached):
        raise ValueError
    return f"={op}({ref})", cached, budget - count


def excel(spec, stream):
    import xlsxwriter

    accent = color(spec.get("accent", "#15584C"))
    options = {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
    budget = 2_000_000
    with xlsxwriter.Workbook(stream, options) as book:
        styles = [book.add_format({"font_name": "微软雅黑", "font_size": 11, "text_wrap": True,
                                  "valign": "vcenter", "bold": not i, "bg_color": bg,
                                  "font_color": "#FFFFFF" if not i else "#142F39"})
                  for i, bg in enumerate((accent, "#F1F6F5", "#FFFFFF"))]
        for i, sheet in enumerate(items(spec["sheets"], 64), 1):
            name = sheet.get("name", f"表{i}")
            if not re.fullmatch(r"[\w .()\u3000（）-]{1,31}", name) or not name.strip():
                raise ValueError
            page = book.add_worksheet(name)
            rows = table_rows(sheet["rows"], allow_summary=True)
            widths = sheet.get("widths", [])
            columns = max(map(len, rows))
            page.hide_gridlines(2)
            page.freeze_panes(1, 0)
            page.autofilter(0, 0, len(rows) - 1, columns - 1)
            for col in range(columns):
                values = [str(r[col]) for r in rows[:200] if len(r) > col and not isinstance(r[col], dict)]
                auto = max((len(v.encode("utf-8")) * .8 + 4 for v in values), default=16)
                width = number(widths[col], 3, 180) if col < len(widths) else min(48, max(12, auto))
                page.set_column(col, col, width)
            for r, row in enumerate(rows):
                page.set_row(r, 28 if not r else 23)
                fmt = styles[0 if r == 0 else 2 - r % 2]
                for col, value in enumerate(row):
                    if value is None:
                        page.write_blank(r, col, None, fmt)
                    elif isinstance(value, str):
                        page.write_string(r, col, value, fmt)
                    elif isinstance(value, bool):
                        page.write_boolean(r, col, value, fmt)
                    elif isinstance(value, dict):
                        formula, cached, budget = summary(rows, columns, value, budget)
                        page.write_formula(r, col, formula, fmt, cached)
                    else:
                        if not math.isfinite(value):
                            raise ValueError
                        page.write_number(r, col, value, fmt)
            if "chart" in sheet:
                chart = sheet["chart"]
                if chart["type"] not in ("column", "line", "bar", "pie") or len(rows) < 2:
                    raise ValueError
                category = number(chart.get("category", 1), 1, columns) - 1
                value = number(chart.get("value", 2), 1, columns) - 1
                graphic = book.add_chart({"type": chart["type"]})
                graphic.add_series({"categories": [name, 1, category, len(rows)-1, category],
                                    "values": [name, 1, value, len(rows)-1, value],
                                    "name": [name, 0, value]})
                graphic.set_style(10)
                page.insert_chart(1, columns + 1, graphic)


def render(root: Path, spec: dict) -> dict:
    """Install a completed revision atomically. Only flat task-local output names are accepted."""
    root = Path(root).absolute()
    regular(root, directory=True)
    out, work = root / "out", root / "work"
    regular(out, directory=True)
    if not work.exists(follow_symlinks=False):
        work.mkdir()
    regular(work, directory=True)
    name = spec["name"]
    ext = file_type(name)
    path = out / name
    if path.exists(follow_symlinks=False):
        regular(path)
    result = {"name": name, "warnings": []}
    temp = preview = None
    try:
        with tempfile.NamedTemporaryFile(dir=out, delete=False) as stream:
            temp = Path(stream.name)
            if "revise" in spec:
                from automation.workbench_revise import revise_word
                area, filename = spec["revise"].split("/")
                if (ext != "docx" or area != "in" or file_type(filename) != "docx"
                        or set(spec) != {"name", "revise", "replace"}):
                    raise ValueError
                regular(root / area, directory=True)
                source = root / area / filename
                regular(source)
                result["replaced"] = revise_word(source, spec["replace"], stream)
            elif ext == "docx":
                word(root, spec, stream)
            elif ext == "xlsx":
                excel(spec, stream)
            elif ext in IMAGE_TYPES or ext in ("pdf", "pptx"):
                doc = Canvas(root, spec, ext, result)
                image = doc.save(stream)
                with tempfile.NamedTemporaryFile(dir=work, suffix=".png", delete=False) as thumb:
                    preview = Path(thumb.name)
                    image.save(thumb, format="PNG")
                    result["preview"] = "work/" + preview.name
            else:
                raise ValueError
        if regular(temp).st_size > 100 * 1024 * 1024:
            raise ValueError
        temp.replace(path)
        return result
    except Exception:
        if temp:
            temp.unlink(missing_ok=True)
        if preview:
            preview.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    # -I ignores uploads and user site packages. Only add the trusted installation directory.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        data = sys.stdin.buffer.read(MAX_SPEC + 1)
        if len(data) > MAX_SPEC:
            raise ValueError
        reply = render(Path.cwd(), json.loads(data))
        print(json.dumps(reply, ensure_ascii=True))
    except Exception:
        sys.exit(2)
