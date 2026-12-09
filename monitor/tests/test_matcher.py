# -*- coding: utf-8 -*-
"""符文名模糊匹配的离线单元测试（不依赖 OCR / 网络）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from matcher import detect_three, edit_distance, match_name, name_candidates, normalize, three_choice_names  # noqa: E402

NAMES = [
    "珠光护手", "珠光手镯", "命运之武器", "小蜜蜂！！！", "质变：棱彩阶", "攻速",
]


def box(x1, y1, x2, y2):
    return [[x1, y1], [x2, y1], [x2, y2], [x1, y2]]


class TestMatcher(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("质变：棱彩阶"), "质变棱彩阶")
        self.assertEqual(normalize("质变:棱彩阶"), "质变棱彩阶")
        self.assertEqual(normalize(" 小蜜蜂！！！ "), "小蜜蜂")

    def test_edit_distance(self):
        self.assertEqual(edit_distance("珠光护手", "珠光护手", 1), 0)
        self.assertEqual(edit_distance("珠光护手", "珠光护首", 1), 1)
        self.assertEqual(edit_distance("珠光护手", "珠光手镯", 1), 2)
        self.assertEqual(edit_distance("珠光护手", "完全不同", 1), 2)

    def test_exact_match(self):
        self.assertEqual(match_name("珠光护手", NAMES), ("珠光护手", 0))
        self.assertEqual(match_name("小蜜蜂!!!", NAMES), ("小蜜蜂！！！", 0))

    def test_one_typo(self):
        self.assertEqual(match_name("珠光护首", NAMES), ("珠光护手", 1))

    def test_ambiguous_names_are_not_guessed(self):
        # 同时距离 1 的「珠光护手 / 珠光手镯」不应被猜测
        self.assertIsNone(match_name("珠光手", NAMES))

    def test_name_candidates_keeps_ambiguous(self):
        # 图标兜底需要保留同分候选，不能像 match_name 那样直接丢弃
        candidates = name_candidates("珠光手", NAMES)
        self.assertIn("珠光护手", candidates)
        self.assertIn("珠光手镯", candidates)
        self.assertEqual(name_candidates("珠光护手", NAMES), ["珠光护手"])

    def test_sliding_window(self):
        self.assertEqual(match_name("获得珠光护手后", NAMES), ("珠光护手", 0))

    def test_detect_three_columns(self):
        items = [
            ("珠光护手", box(100, 100, 200, 150), 0.95),
            ("珠光手镯", box(450, 100, 550, 150), 0.94),
            ("命运之武器", box(800, 100, 950, 150), 0.93),
            ("获得10%攻速效果", box(100, 350, 300, 390), 0.90),  # 正文区，应被过滤
        ]
        detected = detect_three(items, NAMES, (1200, 520))
        self.assertEqual(sorted(detected.keys()), [0, 1, 2])
        self.assertEqual(
            [detected[col][0] for col in sorted(detected)],
            ["珠光护手", "珠光手镯", "命运之武器"],
        )
        self.assertEqual(
            three_choice_names(detected), ["珠光护手", "珠光手镯", "命运之武器"]
        )

    def test_requires_two_distinct_names(self):
        items = [("珠光护手", box(100, 100, 200, 150), 0.95)]
        detected = detect_three(items, NAMES, (1200, 520))
        self.assertEqual(three_choice_names(detected), [])
        self.assertEqual(three_choice_names({}), [])


if __name__ == "__main__":
    unittest.main()
