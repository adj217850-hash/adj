# -*- coding: utf-8 -*-
"""图标模板匹配与 OCR 裁决的离线单测（不依赖 OCR / 网络 / GUI）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from icon_match import (  # noqa: E402
    ICONS_DIR,
    IconMatcher,
    decide_column,
    is_confusable,
    needs_icon,
    normalized_cross_correlation,
)
from layout import card_boxes, icon_box  # noqa: E402


def box(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


class TestNCC(unittest.TestCase):
    def test_identical_is_one(self):
        a = [1, 2, 3, 4, 5]
        self.assertAlmostEqual(normalized_cross_correlation(a, a), 1.0, places=5)

    def test_inverted_is_minus_one(self):
        a = [1, 2, 3, 4, 5]
        self.assertAlmostEqual(
            normalized_cross_correlation(a, [5 - v for v in a]), -1.0, places=5
        )

    def test_size_mismatch(self):
        self.assertEqual(normalized_cross_correlation([1, 2], [1, 2, 3]), -1.0)


class TestDecision(unittest.TestCase):
    def test_is_confusable(self):
        self.assertTrue(is_confusable("珠光护手", "珠光手镯"))
        self.assertFalse(is_confusable("珠光护手", "命运之武器"))
        self.assertFalse(is_confusable("珠光护手", "珠光护手"))

    def test_needs_icon(self):
        self.assertTrue(needs_icon(None, 0.95, ["珠光护手", "珠光手镯"]))
        self.assertTrue(needs_icon("珠光护手", 0.50, ["珠光护手"]))
        self.assertTrue(needs_icon("珠光护手", 0.95, ["珠光护手", "珠光手镯"]))
        self.assertFalse(needs_icon("珠光护手", 0.95, ["珠光护手"]))

    def test_icon_only_disambiguates(self):
        scores = {"珠光护手": 0.93, "珠光手镯": 0.21}
        choice, detail = decide_column(
            None, 0.95, ["珠光护手", "珠光手镯"], scores
        )
        self.assertEqual(choice, "珠光护手")
        self.assertEqual(detail["action"], "icon_only")

    def test_icon_confirms_ocr(self):
        scores = {"珠光护手": 0.91, "珠光手镯": 0.25}
        choice, detail = decide_column(
            "珠光护手", 0.94, ["珠光护手", "珠光手镯"], scores
        )
        self.assertEqual(choice, "珠光护手")
        self.assertEqual(detail["action"], "icon_confirms")

    def test_weighted_conflict(self):
        scores = {"珠光手镯": 0.95, "珠光护手": 0.30}
        choice, detail = decide_column(
            "珠光护手", 0.90, ["珠光护手", "珠光手镯"], scores
        )
        self.assertEqual(choice, "珠光手镯")
        self.assertEqual(detail["action"], "weighted")
        self.assertTrue(detail["weighted"])

    def test_low_icon_score_keeps_ocr(self):
        scores = {"珠光护手": 0.12, "珠光手镯": 0.10}
        choice, detail = decide_column(
            "珠光护手", 0.95, ["珠光护手", "珠光手镯"], scores
        )
        self.assertEqual(choice, "珠光护手")
        self.assertEqual(detail["action"], "icon_low_keep_ocr")


class TestIconMatcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.matcher = IconMatcher()
        cls.gauntlet = ICONS_DIR / "jeweled-gauntlet.webp"
        cls.bracelet = ICONS_DIR / "jeweled-bracelet.webp"

    def test_templates_loaded(self):
        self.assertTrue(self.matcher.ready, getattr(self.matcher, "_init_error", ""))
        self.assertGreaterEqual(len(self.matcher.templates), 200)
        self.assertEqual(self.matcher.slug_to_name.get("jeweled-gauntlet"), "珠光护手")
        self.assertEqual(self.matcher.slug_to_name.get("jeweled-bracelet"), "珠光手镯")

    def test_match_real_icon(self):
        if not self.matcher.ready or not self.gauntlet.exists():
            self.skipTest("图标模板不可用")
        try:
            with Image.open(self.gauntlet) as image:
                image.load()
                crop = image.convert("L").resize((64, 64))
        except Exception as exc:
            self.skipTest("webp 解码不可用：{}".format(exc))
        ranked = self.matcher.match(crop, candidates=["珠光护手", "珠光手镯"])
        self.assertEqual(ranked[0][0], "珠光护手")
        self.assertGreater(ranked[0][1], 0.85)

    def test_resolve_disambiguates_two_columns(self):
        if not self.matcher.ready:
            self.skipTest("图标模板不可用")
        try:
            icons = []
            for path in (self.gauntlet, self.bracelet):
                with Image.open(path) as image:
                    image.load()
                    icons.append(image.convert("RGBA"))
        except Exception as exc:
            self.skipTest("webp 解码不可用：{}".format(exc))

        image = Image.new("RGB", (600, 300), (16, 19, 26))
        boxes = card_boxes(*image.size)
        for column, icon in enumerate(icons):
            ix0, iy0, ix1, iy1 = icon_box(boxes[column])
            resized = icon.resize((max(1, ix1 - ix0), max(1, iy1 - iy0)))
            image.paste(resized, (ix0, iy0), resized)

        items = [
            ("珠光手", box(50, 80, 150, 120), 0.95),
            ("珠光手", box(250, 80, 350, 120), 0.95),
        ]
        detected = self.matcher.resolve(
            {}, items, image, ["珠光护手", "珠光手镯"], image.size
        )
        self.assertEqual(detected[0][0], "珠光护手")
        self.assertEqual(detected[1][0], "珠光手镯")
        self.assertEqual(len(self.matcher.last_decisions), 2)


if __name__ == "__main__":
    unittest.main()
