"""Decode only task-local pixels. Model previews and edit sources have different budgets."""
import base64
import io
import json
from pathlib import Path
import sys

from PIL import Image


def encode(image, lossless=True):
    buf = io.BytesIO()
    if lossless:
        image.save(buf, "PNG", compress_level=3)
        kind = "png"
    else:
        image.save(buf, "JPEG", quality=96, subsampling=0)
        kind = "jpeg"
    data = buf.getvalue()
    return len(data), f"data:image/{kind};base64," + base64.b64encode(data).decode("ascii")


def region(bounds, width, height):
    x, y, w, h = bounds
    if (not all(type(n) is int for n in bounds) or min(x, y) < 0 or min(w, h) < 1
            or x + w > width or y + h > height):
        raise ValueError
    return x, y, x+w, y+h


def feather(image, edges):
    """Fade only the requested margins of a composited illustration, preserving source alpha."""
    from PIL import ImageChops

    left, top, right, bottom = edges
    w, h = image.size
    if (not all(type(n) is int and n >= 0 for n in edges) or left + right > w or top + bottom > h):
        raise ValueError
    alpha = image.getchannel("A")
    ramp = Image.linear_gradient("L")
    for depth, box, turn in (
            (left, (0, 0, left, h), Image.Transpose.ROTATE_90),
            (right, (w-right, 0, w, h), Image.Transpose.ROTATE_270),
            (top, (0, 0, w, top), None),
            (bottom, (0, h-bottom, w, h), Image.Transpose.ROTATE_180)):
        if depth:
            strip = alpha.crop(box)
            gradient = ramp if turn is None else ramp.transpose(turn)
            alpha.paste(ImageChops.multiply(strip, gradient.resize(strip.size)), box)
    image.putalpha(alpha)


def decode(root, payload):
    from automation.workbench_design import picture
    paths = payload["paths"]
    edit = payload["references"]
    if not isinstance(paths, list) or not 1 <= len(paths) <= (8 if edit else 1):
        raise ValueError
    results = []
    budget = 32 * 1024 * 1024
    for i, path in enumerate(paths):
        image = picture(root, path)
        original = image.size
        if not edit and payload.get("region") is not None:
            image = image.crop(region(payload["region"], *original))
        if image.getextrema()[3][0] == 255:
            image = image.convert("RGB")
        if edit:
            # Never send paths, EXIF or other ancillary chunks. Keep every
            # pixel when possible, including alpha and thin line work.
            limit = budget // (len(paths) - i)
            size, data = encode(image)
            if size > limit and image.mode == "RGB":
                size, data = encode(image, False)
            while size > limit:
                ratio = min(.9, (limit / size) ** .5)
                image.thumbnail(tuple(max(1, int(n * ratio)) for n in image.size), Image.Resampling.LANCZOS)
                size, data = encode(image, image.mode != "RGB")
            budget -= size
        else:
            image.thumbnail((1800, 1800), Image.Resampling.LANCZOS)
            size, data = encode(image)
        results.append({"pixels": original, "sent": image.size, "image": data})
    return results


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        print(json.dumps(decode(Path.cwd(), json.load(sys.stdin.buffer))))
    except Exception:
        sys.exit(2)
