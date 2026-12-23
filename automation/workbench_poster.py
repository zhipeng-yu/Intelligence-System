"""Checks for the structured PNG compositor. Never trust claims about text inside artwork."""
from __future__ import annotations

import hashlib
import re
import unicodedata


_SIDE = r"([1-9]\d{2,4})(?:\s{0,4}(?:px|像素))?"
_SIZE = re.compile(
    r"(?<![\d.])" + _SIDE +
    r"\s{0,8}(?:[x×✕*]\s{0,8}(?:高(?:度)?\s{0,4}[:=为]?\s{0,4})?|,?\s{0,4}高(?:度)?\s{0,4}[:=为]?\s{0,4})" +
    _SIDE + r"(?!\d|\.\d)", re.I)


def check_dimensions(request: str, pixels) -> dict:
    """Compare one poster proof to the teacher's current request, independently of design specs."""
    if not pixels or not re.search(r"海报|招贴|宣传图|招生图|poster", request, re.I):
        return {}
    text = unicodedata.normalize("NFKC", request)
    targets = set()
    for match in _SIZE.finditer(text):
        # A reference's size, an inlay, a physical print size or a range is not an exact canvas target.
        prefix = text[max(0, match.start()-48):match.start()]
        before = re.split(r"[\n,。;!?]|改成|改为|输出|交付|导出|调整到|设为", prefix)[-1]
        after = text[match.end():match.end()+32].lstrip()
        if (re.search(r"旧|原图|参考|示例|样[稿图]|角标|二维码|码位|图标|logo|照片|头像|插图|底图|"
                      r"至少|最[大小低高]|以上|不[要用超低高]|大于|小于|约|建议|例如|比如|可选", before, re.I)
                or re.match(r"(?:的)?(?:毫米|厘米|英寸|mm|cm|inches|dpi|[及以][上下]|左右|"
                            r"二维码|码位|角标|logo|图标|照片|头像|原图|参考图|底图|插图)", after, re.I)):
            continue
        targets.add(tuple(map(int, match.groups())))
    if len(targets) > 1:
        return {}
    w, h = pixels
    if targets:
        tw, th = targets.pop()
        if (w, h) != (tw, th):
            return {"error": f"海报实际为{w}×{h}像素，要求为{tw}×{th}。请按指定宽高重新排版并检查原图。"}
    elif (max(w, h) < 3840 and re.search(r"(?<![A-Za-z0-9])4\s*k(?![a-z0-9纸])", text, re.I)
          and not re.search(r"(?:不用|不要|无需|不要求|原图|旧版|参考).{0,8}4\s*k", text, re.I)):
        return {"warning": f"海报长边为{max(w, h)}像素，低于常见4K长边3840至4096像素。请核对原图清晰度，避免只放大像素。"}
    return {}


def _phrases(items):
    if not isinstance(items, list) or len(items) > 100:
        raise ValueError
    for text in items:
        if not isinstance(text, str) or not text.strip() or len(text) > 512:
            raise ValueError
    return items


def _digest(canvas, box):
    return hashlib.sha256(canvas.crop(box).tobytes()).digest()


def _luminance(rgb):
    r, g, b = (n/255 for n in rgb)
    r, g, b = (s/12.92 if s <= .04045 else ((s+.055)/1.055)**2.4 for s in (r, g, b))
    return .2126*r + .7152*g + .0722*b


class Poster:
    """Measure the rendered type and guard source marks and blank QR squares until export."""

    def __init__(self, canvas, spec):
        if (canvas.ext != "png" or not isinstance(spec, dict) or
                set(spec) - {"required", "forbidden", "qr", "brand_count", "min_mobile_px", "change_regions"}):
            raise ValueError
        self.allowed = []
        if "change_regions" in spec:
            from automation.workbench_artwork import region
            regions = spec["change_regions"]
            if canvas.base is None or not isinstance(regions, list) or not 1 <= len(regions) <= 32:
                raise ValueError
            self.allowed = [region(box, canvas.w, canvas.h) for box in regions]
        self.required = _phrases(spec.get("required", []))
        self.forbidden = _phrases(spec.get("forbidden", []))
        self.qr = spec.get("qr")
        self.brand_count = spec.get("brand_count")
        self.minimum = spec.get("min_mobile_px")
        if self.qr not in (None, "required", "bottom_right", "none"):
            raise ValueError
        if self.brand_count is not None and (type(self.brand_count) is not int or not 0 <= self.brand_count <= 16):
            raise ValueError
        if self.minimum is not None and (type(self.minimum) not in (int, float) or not 1 <= self.minimum <= 100):
            raise ValueError
        self.canvas = canvas
        self.protected = []
        self.copy = []
        self.audit = canvas.result["poster_audit"] = {
            "pixels": [canvas.w, canvas.h], "brands": [], "qr_spaces": [], "smallest_px_at_390": None,
            "scope": "文案仅核对排字层。请放大原图另查插画内文字、角标内容及旧码。",
        }

    def check_changes(self, difference):
        if self.allowed:
            for box in self.allowed:
                difference.paste((0, 0, 0, 0), box)
            outside = difference.getbbox(alpha_only=False)
            if outside:
                self.canvas.error(f"改动超出允许范围，额外变动的左上和右下坐标为{outside}")

    def check_inset(self, source, x, y, w, h):
        """Flag pasted opaque corners that strongly contrast with the artwork."""
        mismatches = 0
        for dx, dy in ((0, 0), (0, 1), (1, 0), (1, 1)):
            px, py = x+dx*(w-1), y+dy*(h-1)
            if 0 <= px < self.canvas.w and 0 <= py < self.canvas.h:
                pixel = source.getpixel((dx*(source.width-1), dy*(source.height-1)))
                under = self.canvas.canvas.getpixel((px, py))
                if pixel[3] == 255 and sum(abs(pixel[k]-under[k]) for k in range(3)) > 170:
                    mismatches += 1
        if mismatches >= 3:
            self.canvas.warn("裁图带有明显异色底块。请查原件透明边缘，若仅作风格参考请勿复用旧图角标")

    def label(self, text, size):
        canvas = self.canvas
        self.copy.append(text)
        mobile = size * 390 / canvas.w
        smallest = self.audit["smallest_px_at_390"]
        if smallest is None or mobile < smallest:
            self.audit["smallest_px_at_390"] = round(mobile, 2)
        if mobile < (self.minimum or 12):
            report = canvas.error if self.minimum else canvas.warn
            report(f"缩到390像素宽时字号约{mobile:.1f}px，建议加大字号或减少文字")

    def contrast(self, points, rgb):
        canvas = self.canvas
        ink = _luminance(rgb) + .05
        ratios = []
        for p in points:
            r, g, b, alpha = canvas.canvas.getpixel(p)
            if alpha == 255:
                bg = _luminance((r, g, b)) + .05
                ratios.append(max(bg/ink, ink/bg))
        if ratios:
            median = sorted(ratios)[len(ratios)//2]
            if median < 3:
                report = canvas.error if median < 1.5 else canvas.warn
                report(f"笔画处明暗对比约{median:.1f}比1，请调整文字颜色或背景")
            elif len(ratios) >= 10 and sum(r < 2 for r in ratios) >= len(ratios) * .1:
                canvas.warn("局部笔画与底图反差不足，请查看明暗交界处是否看得清")

    def protect(self, role, x, y, w, h):
        canvas = self.canvas
        if min(x, y, canvas.w-x-w, canvas.h-y-h) < 0:
            canvas.error(f"{role}超出画布")
            return
        if len(self.protected) >= 32:
            raise ValueError
        box = (x, y, x+w, y+h)
        for _, _, (l, t, r, b), _ in self.protected:
            if x < r and l < x+w and y < b and t < y+h:
                canvas.error("码位与角标等保留区域不能重叠")
                return
        if any(x < r and l < x+w and y < b and t < y+h for l, t, r, b in canvas.bounds):
            canvas.error(f"{role}与已排文字冲突，请移动保留区域或文字")
        if role == "二维码留白":
            if w != h:
                canvas.error("二维码留白必须是正方形")
            if w * 390 / canvas.w < 54:
                canvas.warn("二维码留白偏小，请确认扫码尺寸")
            self.audit["qr_spaces"].append([x, y, w, h])
        else:
            self.audit["brands"].append([x, y, w, h])
        self.protected.append((role, canvas.layer_num, box, _digest(canvas.canvas, box)))

    def finish(self):
        canvas = self.canvas
        for role, index, box, digest in self.protected:
            if _digest(canvas.canvas, box) != digest:
                canvas.error(f"第{index}层{role}被后续图层覆盖，请调整位置")
        if self.brand_count is not None and len(self.audit["brands"]) != self.brand_count:
            canvas.error(f"应从原始素材放置{self.brand_count}个品牌角标")
        spaces = self.audit["qr_spaces"]
        if self.qr == "none" and spaces:
            canvas.error("不应保留二维码位置")
        if self.qr == "required" and not spaces:
            canvas.error("缺少二维码留白")
        if self.qr == "bottom_right" and not any(
                x+w/2 >= canvas.w*2/3 and y+h/2 >= canvas.h*2/3 for x, y, w, h in spaces):
            canvas.error("请在右下角预留二维码位置")
        # A heading may span lines or text layers. Spaces and punctuation remain significant.
        copy = "".join(self.copy).replace("\n", "").replace("\r", "")
        for phrases, must in ((self.required, True), (self.forbidden, False)):
            for phrase in phrases:
                present = phrase.replace("\n", "").replace("\r", "") in copy
                if present != must:
                    canvas.error(("排字层缺少指定文案" if must else "排字层含禁用文案") + "「" + phrase[:80] + "」")
