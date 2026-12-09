# -*- coding: utf-8 -*-
"""overlay_dx 纯逻辑单测：布局矩形、命中测试、位图尺寸（不依赖真实窗口/COM）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from overlay_dx import (  # noqa: E402
    MIN_CONTENT_H,
    WINDOW_H,
    WINDOW_W,
    bitmap_size,
    compute_layout,
    hit_test,
)


def candidates(count=3):
    return [
        {
            "rank": index + 1,
            "name": "符文{}".format(index + 1),
            "grade": "A",
            "reason": "测试理由",
            "badge_color": "#d4af37",
        }
        for index in range(count)
    ]


class TestLayout(unittest.TestCase):
    def test_all_rects_within_window(self):
        layout = compute_layout(candidates=candidates())
        self.assertEqual(layout["width"], WINDOW_W)
        self.assertLessEqual(layout["content_bottom"], WINDOW_H)
        for key in ("title", "minimize", "close", "status", "champion",
                    "chosen", "manual_prev", "manual_value", "manual_next",
                    "manual_confirm"):
            rect = layout[key]
            self.assertGreaterEqual(rect.x, 0, key)
            self.assertGreaterEqual(rect.y, 0, key)
            self.assertGreater(rect.w, 0, key)
            self.assertGreater(rect.h, 0, key)
            self.assertLessEqual(rect.right, WINDOW_W, key)
            self.assertLessEqual(rect.bottom, WINDOW_H, key)

    def test_cards_are_ordered_and_buttons_inside_card(self):
        layout = compute_layout(candidates=candidates())
        cards = layout["cards"]
        self.assertEqual(len(cards), 3)
        self.assertEqual([card["name"] for card in cards],
                         ["符文1", "符文2", "符文3"])
        for previous, current in zip(cards, cards[1:]):
            self.assertGreater(current["card"].y, previous["card"].bottom)
        for card in cards:
            self.assertTrue(card["card"].contains(*_center(card["pick"])))
            self.assertTrue(card["card"].contains(*_center(card["badge"])))

    def test_candidates_are_capped_at_three(self):
        layout = compute_layout(candidates=candidates(5))
        self.assertEqual(len(layout["cards"]), 3)


class TestHitTest(unittest.TestCase):
    def test_buttons_and_cards(self):
        layout = compute_layout(candidates=candidates(), manual_name="珠光护手")
        self.assertEqual(hit_test(layout, *_center(layout["close"]))[0], "close")
        self.assertEqual(hit_test(layout, *_center(layout["minimize"]))[0], "minimize")
        self.assertEqual(hit_test(layout, *_center(layout["title"]))[0], "title")
        self.assertEqual(hit_test(layout, *_center(layout["cards"][1]["pick"])),
                         ("pick", "符文2"))
        self.assertEqual(hit_test(layout, *_center(layout["manual_prev"]))[0],
                         "manual_prev")
        self.assertEqual(hit_test(layout, *_center(layout["manual_next"]))[0],
                         "manual_next")
        self.assertEqual(hit_test(layout, *_center(layout["manual_confirm"])),
                         ("manual_confirm", "珠光护手"))

    def test_outside_and_empty_area_return_none(self):
        layout = compute_layout(candidates=[])
        self.assertIsNone(hit_test(layout, -1, -1))
        self.assertIsNone(hit_test(layout, WINDOW_W + 10, 5))
        self.assertIsNone(hit_test(layout, *_center(layout["status"])))


class TestBitmapSize(unittest.TestCase):
    def test_size_scales_with_cards_and_clamps(self):
        empty = bitmap_size(compute_layout(candidates=[]))
        full = bitmap_size(compute_layout(candidates=candidates()))
        self.assertEqual(empty[0], WINDOW_W)
        self.assertEqual(full[0], WINDOW_W)
        self.assertGreaterEqual(empty[1], MIN_CONTENT_H)
        self.assertGreater(full[1], empty[1])
        self.assertLessEqual(full[1], WINDOW_H)


def _center(rect):
    return rect.x + rect.w // 2, rect.y + rect.h // 2


if __name__ == "__main__":
    unittest.main()
