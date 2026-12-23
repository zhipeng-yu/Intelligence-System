"""Exercise the poster contract through the same renderer and delivery gate as the worker."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from automation import workbench_design as design
from automation import workbench_tools as tools
from automation.workbench_poster import check_dimensions


class PosterDimensions(unittest.TestCase):
    def test_exact_single_request_is_independent_of_the_model_spec(self):
        for request in ("请制作1080×1920海报。", "招生图宽度为1080像素，高度为1920像素", "poster 1080px X 1920px.",
                        "宣传图尺寸１０８０＊１９２０", "旧版海报800×900，改为1080 x 1920；右下码位200×200像素",
                        "海报 1080×1920，放入320×320的二维码"):
            with self.subTest(request=request):
                self.assertEqual(check_dimensions(request, [1080, 1920]), {})
                result = check_dimensions(request, (1920, 1080))
                self.assertIn("1080×1920", result["error"])

    def test_dont_block_references_ranges_physical_units_alternatives_or_maths(self):
        for request in ("300×800等于多少", "做海报，原图是300×600", "海报二维码300x300", "海报300×600毫米",
                        "海报分辨率不低于300x600", "海报设计，300×600 或 600×900", "海报改成竖向9×16",
                        "旧版300×400的海报，尺寸随意", "海报1080×1920以上", "海报不用4K"):
            with self.subTest(request=request):
                self.assertEqual(check_dimensions(request, [800, 1200]), {})

    def test_4k_is_only_advisory(self):
        self.assertIn("3840", check_dimensions("海报 4 k", [2160, 3500])["warning"])
        self.assertEqual(check_dimensions("海报4K", [3840, 2160]), {})
        self.assertEqual(check_dimensions("海报4K", [2160, 4300]), {})
        self.assertEqual(check_dimensions("海报用4K纸", [1600, 900]), {})
        self.assertEqual(check_dimensions("海报1080x1920", None), {})


class PosterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name in ("in", "out", "work"):
            (self.root / name).mkdir()
        src = Image.new("RGBA", (400, 200), "#EFE9CB")
        src.paste("#AED1EE", (200, 0, 400, 200))
        src.paste("#812743", (20, 30, 80, 65))
        src.save(self.root / "in/source.png")
        self.photo = {"type": "image", "src": "in/source.png", "fit": "cover", "focus": [1, 0]}
        self.mark = {"type": "image", "src": "in/source.png", "role": "brand", "crop": [20, 30, 60, 35],
                     "x": 30, "y": 30, "w": 60, "h": 35}
        self.qr = {"type": "qr_space", "x": 280, "y": 400, "w": 80}
        self.heading = {"text": "家长开放日", "x": 40, "y": 100, "w": 300, "h": 90,
                        "size": 120, "min_size": 36, "align": "center", "valign": "center"}
        self.date = {"text": "11月18日", "x": 40, "y": 205, "size": 34}
        self.contract = {"brand_count": 1, "required": ["家长开放日", "11月18日"], "forbidden": ["11月17日"],
                         "qr": "bottom_right", "min_mobile_px": 12}
        self.spec = {"name": "开放日.png", "width": 390, "height": 520, "poster": self.contract,
                     "layers": [self.photo, self.heading, self.date, self.mark, self.qr]}

    def render(self, *layers, **changes):
        return design.render(self.root, {**self.spec, "layers": [*self.spec["layers"], *layers], **changes})

    def test_full_bleed_crop_brand_ink_and_actual_white_space(self):
        report = self.render()
        self.assertFalse(report.get("errors"), report)
        audit = report["poster_audit"]
        self.assertEqual(audit["pixels"], [390, 520])
        self.assertEqual(audit["smallest_px_at_390"], 34)
        self.assertEqual(audit["brands"], [[30, 30, 60, 35]])
        self.assertEqual(audit["qr_spaces"], [[280, 400, 80, 80]])
        with Image.open(self.root / "out" / report["name"]) as img:
            self.assertEqual(img.size, (390, 520))
            self.assertEqual(img.getpixel((0, 0)), (174, 209, 238))
            self.assertEqual(img.crop((30, 30, 90, 65)).getcolors(), [(60*35, (129, 39, 67))])
            self.assertEqual(img.crop((280, 400, 360, 480)).getcolors(), [(80*80, (255, 255, 255))])
            self.assertGreater(len(set(img.crop((40, 100, 340, 190)).getdata())), 1)

    def test_opaque_crop_with_mismatched_corners_prompts_review(self):
        report = self.render()
        self.assertIn("异色底块", str(report["warnings"]))
        self.assertFalse(report.get("errors"))

    def test_copy_location_and_mark_count_are_checked(self):
        for extra, marker in (({"required": ["校内开放日"]}, "缺少指定文案"),
                              ({"forbidden": ["11月18日"]}, "禁用文案"),
                              ({"brand_count": 2}, "2个品牌角标"),
                              ({"qr": "none"}, "不应保留"),
                              ({"min_mobile_px": 36}, "390像素宽")):
            with self.subTest(marker=marker):
                report = self.render(poster={**self.contract, **extra})
                self.assertIn(marker, str(report["errors"]))
        for change, marker in (({"x": 50}, "右下角"), ({"h": 50}, "正方形"), ({"x": 330}, "超出画布"),
                               ({"x": 40, "y": 45}, "保留区域"), ({"x": 60, "y": 190}, "冲突")):
            with self.subTest(marker=marker):
                report = self.render(layers=[*self.spec["layers"][:-1], {**self.qr, **change}])
                self.assertIn(marker, str(report["errors"]))

    def test_feather_blends_at_edges_and_preserves_alpha_and_center(self):
        src = Image.new("RGBA", (100, 100), (255, 0, 0, 128))
        src.save(self.root / "in/art.png")
        layer = {"type": "image", "src": "in/art.png", "w": 100, "h": 100, "feather": [20]*4}
        report = self.render(poster={}, layers=[layer], background="#000000")
        with Image.open(self.root / "out" / report["name"]) as img:
            self.assertEqual(img.getpixel((50, 50)), (128, 0, 0))
            for point in [(0, 50), (99, 50), (50, 0), (50, 99)]:
                self.assertLess(img.getpixel(point)[0], 5)
            self.assertLess(img.getpixel((10, 10))[0], img.getpixel((10, 50))[0])
        for margins in ([0, 0, -1, 0], [50, 10, 51, 0], [0, True, 0, 0]):
            with self.assertRaises(ValueError):
                self.render(poster={}, layers=[{**layer, "feather": margins}])

    def test_revision_checks_each_region_not_just_outer_bounds(self):
        spec = {"name": "调整版.png", "base": "in/source.png",
                "poster": {"change_regions": [[0, 0, 40, 60], [300, 0, 40, 60]]},
                "layers": [{"type": "rect", "x": x, "w": 40, "h": 60} for x in (0, 300)]}
        report = design.render(self.root, spec)
        self.assertEqual(report["changed_box"], [0, 0, 340, 60])
        self.assertFalse(report.get("errors"))
        spec["layers"].append({"type": "rect", "x": 130, "w": 1, "h": 1})
        report = design.render(self.root, spec)
        self.assertIn("改动超出允许范围", str(report["errors"]))
        spec["poster"]["change_regions"] = [[399, 0, 2, 2]]
        with self.assertRaises(ValueError):
            design.render(self.root, spec)

    def test_clear_samples_only_selected_background_next_to_an_ornament(self):
        for sample, pixel in (("top", (239, 233, 203)), ("bottom", (129, 39, 67))):
            spec = {"name": "调整版.png", "base": "in/source.png",
                    "layers": [{"type": "clear", "sample": sample, "x": 20, "y": 15, "w": 60, "h": 40}]}
            report = design.render(self.root, spec)
            with Image.open(self.root / "out" / report["name"]) as im:
                self.assertEqual(im.convert("RGB").crop((20, 15, 80, 55)).getcolors(), [(60*40, pixel)])

    def test_explicit_sizes_wrap_without_shrinking_below_limit(self):
        fit = design.fit_size("开学", {"min_size": 10}, "yahei", False, 100, 100, 64)
        self.assertEqual(fit, 50)
        self.assertEqual(design.fit_size("开学", {"min_size": 55}, "yahei", False, 100, 100, 64), 55)
        heading = {"text": "开学", "size": 114, "min_size": 80, "x": 0, "y": 0,
                   "font": "kai", "bold": True, "w": 224, "h": 168}
        report = self.render(poster={}, layers=[heading])
        self.assertFalse(report.get("errors"), report)
        self.assertEqual(report["poster_audit"]["smallest_px_at_390"], 110)
        for change, marker in (({"w": 20, "h": 20}, "越界"), ({"color": "#FFA400"}, "明暗对比")):
            with self.subTest(marker=marker):
                report = self.render(layers=[self.photo, {**self.heading, **change}, self.date, self.mark, self.qr])
                self.assertIn(marker, str(report["errors"]))
        report = self.render({"text": "补充", "size": 10, "x": 20, "y": 360}, poster={})
        self.assertIn("390像素宽", str(report["warnings"]))
        self.assertFalse(report.get("errors"))

    def test_protected_regions_cannot_be_repainted_or_distorted(self):
        for x, y, marker in ((35, 31, "品牌角标"), (345, 472, "二维码留白")):
            with self.subTest(marker=marker):
                report = self.render({"type": "rect", "x": x, "y": y, "w": 1, "h": 1})
                self.assertIn(marker + "被后续", str(report["errors"]))
        for change in ({"fit": "cover"}, {"fit": "stretch"}, {"radius": 6}, {"opacity": .6}):
            with self.subTest(change=change):
                report = self.render(layers=[{**self.mark, **change}])
                self.assertIn("完整边缘", str(report["errors"]))

    def test_reject_invalid_parameters_including_attempted_paths(self):
        for params in ({"poster": {"required": "x"}}, {"poster": {"min_mobile_px": True}},
                       {"poster": {"brand_count": 17}}, {"poster": {"unknown": []}},
                       {"name": "开放.jpg"}, {"poster": {"qr": "left"}},
                       {"layers": [{**self.mark, "src": "in/../private.png"}]},
                       {"layers": [{**self.qr, "src": "in/source.png"}]},
                       {"layers": [{**self.photo, "focus": [True, .5]}]},
                       {"layers": [{**self.heading, "min_size": 150}]}):
            with self.subTest(case=params), self.assertRaises((ValueError, tools.TaskError)):
                self.render(**params)

    @patch.object(tools, "recognize", return_value=[])
    def test_real_dispatch_rejects_stale_revision_and_allows_repair(self, _):
        worker = tools.Tools(self.root, lambda: False)
        request = {"names": [self.spec["name"]]}
        def submit():
            return worker.dispatch("design", {"spec": json.dumps(self.spec)})
        self.assertTrue(submit()["success"])
        self.assertTrue(worker.dispatch("deliver", request)["success"])
        self.date["text"] = "11月17日"
        reply = submit()
        self.assertFalse(reply["success"])
        self.assertIn("禁用文案", reply["contentItems"][0]["text"])
        self.assertFalse(worker.dispatch("deliver", request)["success"])
        self.date["text"] = "11月18日"
        self.assertTrue(submit()["success"])
        self.assertTrue(worker.dispatch("deliver", request)["success"])
        self.assertEqual(worker.result("已核对")["files"], request["names"])

    @patch.object(tools, "recognize", return_value=[])
    def test_delivery_checks_saved_pixels_against_request_without_a_poster_spec(self, _):
        worker = tools.Tools(self.root, lambda: False)
        spec = {key: self.spec[key] for key in ("name", "width", "height")}
        spec["layers"] = [self.photo, self.heading]
        request = {"names": [spec["name"]]}
        worker.request = "活动海报尺寸520×390"
        self.assertTrue(worker.dispatch("design", {"spec": json.dumps(spec)})["success"])
        reply = worker.dispatch("deliver", request)
        self.assertFalse(reply["success"])
        self.assertIn("390×520", reply["contentItems"][0]["text"])
        self.assertEqual(worker.result("尺寸待改")["files"], [])
        worker.request = "活动海报，尽量4K"
        reply = worker.dispatch("deliver", request)
        self.assertTrue(reply["success"])
        self.assertIn("3840", reply["contentItems"][0]["text"])
        self.assertEqual(worker.result("已标明尺寸")["files"], request["names"])
