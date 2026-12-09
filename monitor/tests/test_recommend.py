# -*- coding: utf-8 -*-
"""推荐评分纯函数的离线单元测试（不依赖 GUI / OCR / 网络）。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from recommend import (  # noqa: E402
    champ_rank_bonus,
    champion_match,
    grade_value,
    item_tendency,
    pick_rate_adjust,
    rank_candidates,
    score_candidate,
)


def augment(name, grade="A", rarity="gold", pick_rate=50.0, tags=None, rank=99):
    return {
        "name_zh": name,
        "slug": name,
        "grade": grade,
        "rarity": rarity,
        "pick_rate": pick_rate,
        "tags": tags or [],
        "rank": rank,
    }


CHAMPION = {
    "slug": "lee",
    "name_zh": "盲僧",
    "augments": {
        "gold": [
            {"name_zh": "珠光护手", "champ_grade": "A", "champ_rank": 2, "pick_rate": 10.0},
        ]
    },
}


class TestRecommend(unittest.TestCase):
    def test_grade_values(self):
        self.assertEqual(grade_value("S+"), 100)
        self.assertEqual(grade_value("S"), 92)
        self.assertEqual(grade_value("A-"), 68)
        self.assertEqual(grade_value("D"), 24)
        self.assertEqual(grade_value("?"), 24)

    def test_pick_rate_adjust_is_small_and_clamped(self):
        self.assertEqual(pick_rate_adjust(70), 2.0)
        self.assertEqual(pick_rate_adjust(50), 0.0)
        self.assertEqual(pick_rate_adjust(0), -5.0)
        self.assertEqual(pick_rate_adjust(1000), 5.0)

    def test_champion_rank_bonus(self):
        self.assertEqual(champ_rank_bonus(1), 25)
        self.assertEqual(champ_rank_bonus(3), 18)
        self.assertEqual(champ_rank_bonus(6), 10)
        self.assertEqual(champ_rank_bonus(7), 0)
        self.assertEqual(champ_rank_bonus("bad"), 0)

    def test_item_tendency(self):
        self.assertEqual(item_tendency([3031]), "AD")
        self.assertEqual(item_tendency([3157, 3135]), "AP")
        self.assertEqual(item_tendency([3065]), "TANK")
        self.assertIsNone(item_tendency([]))

    def test_champion_match(self):
        entry = champion_match(CHAMPION, augment("珠光护手"))
        self.assertEqual(entry["champ_rank"], 2)
        self.assertIsNone(champion_match(CHAMPION, augment("未知符文")))

    def test_score_breakdown(self):
        candidate = augment("珠光护手", "S+", "gold", 50.0, ["攻速", "普攻"])
        chosen = [augment("已选符文", tags=["攻速"])]
        result = score_candidate(candidate, CHAMPION, chosen, "AD")
        self.assertEqual(result.base, 100.0)
        self.assertEqual(result.pick_adj, 0.0)
        self.assertEqual(result.champ_bonus, 21.0)
        self.assertEqual(result.synergy_bonus, 4.0)
        self.assertEqual(result.item_bonus, 5.0)
        self.assertEqual(result.score, 130.0)
        self.assertIn("盲僧", result.reason)
        self.assertIn("攻速", result.reason)
        self.assertIn("总榜S+但你的英雄适配一般", result.reason)

    def test_synergy_cap(self):
        candidate = augment("四标签符文", "C", "gold", 50.0, ["甲", "乙", "丙", "丁"])
        chosen = [augment("已选", tags=["甲", "乙", "丙", "丁"])]
        result = score_candidate(candidate, None, chosen)
        self.assertEqual(result.synergy_bonus, 12.0)
        self.assertEqual(result.score, 50.0)

    def test_rank_candidates_is_stable_and_chinese(self):
        candidates = [
            augment("低阶符文", "B", "silver", 50.0),
            augment("高阶符文", "S+", "gold", 50.0),
            augment("中阶符文", "A", "gold", 50.0),
        ]
        rows = rank_candidates(candidates, None, [], None)
        self.assertEqual([row["name"] for row in rows], ["高阶符文", "中阶符文", "低阶符文"])
        self.assertEqual([row["rank"] for row in rows], [1, 2, 3])
        self.assertTrue(rows[0]["recommended"])
        self.assertEqual(rows[0]["score"], 100.0)
        self.assertIn("总榜", rows[0]["reason"])

        # 同分保持屏幕从左到右顺序
        tied = [augment("左", "A"), augment("右", "A")]
        tied_rows = rank_candidates(tied, None, [], None)
        self.assertEqual([row["name"] for row in tied_rows], ["左", "右"])

    def test_repeatable(self):
        candidates = [augment("甲", "S"), augment("乙", "A+"), augment("丙", "B-")]
        first = rank_candidates(candidates, CHAMPION, [], "AD")
        second = rank_candidates(candidates, CHAMPION, [], "AD")
        self.assertEqual(
            [(row["name"], row["score"], row["reason"]) for row in first],
            [(row["name"], row["score"], row["reason"]) for row in second],
        )


if __name__ == "__main__":
    unittest.main()
