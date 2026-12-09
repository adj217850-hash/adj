# -*- coding: utf-8 -*-
"""推荐算法：全部为纯函数，给定英雄 + 三候选 + 已选 + 装备即可稳定产出排序与中文理由。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from data_loader import RARITY_ZH

# 基础分：全局天梯评级映射
GRADE_BASE: Dict[str, float] = {
    "S+": 100.0, "S": 92.0, "S-": 86.0,
    "A+": 80.0, "A": 74.0, "A-": 68.0,
    "B+": 62.0, "B": 56.0, "B-": 50.0,
    "C+": 44.0, "C": 38.0, "C-": 32.0,
    "D": 24.0,
}

# 英雄适配排名加分
CHAMP_RANK_BONUS: Dict[int, float] = {
    1: 25.0, 2: 21.0, 3: 18.0, 4: 15.0, 5: 12.0, 6: 10.0,
}

# 标签 -> 出装倾向
TAG_TENDENCY: Dict[str, str] = {
    "普攻": "AD", "攻速": "AD", "暴击": "AD", "物理": "AD", "攻击": "AD", "穿甲": "AD",
    "法术": "AP", "法强": "AP", "技能": "AP", "法师": "AP", "魔法": "AP",
    "生命": "TANK", "护甲": "TANK", "魔抗": "TANK", "坦克": "TANK", "减伤": "TANK", "防御": "TANK",
}

# 常见装备 id 粗判 AD / AP / 坦克 倾向（Live API 只给 itemID）
ITEM_TENDENCY: Dict[str, set] = {
    "AD": {3031, 3036, 3072, 3053, 6672, 6877, 6694, 6634},
    "AP": {3157, 3135, 3020, 3165, 6655, 6642, 3116, 6633},
    "TANK": {3065, 3083, 3075, 3193, 3143, 3068, 3742, 6653},
}

TENDENCY_ZH = {"AD": "攻击", "AP": "法术", "TANK": "坦克"}

# 等级徽章颜色
GRADE_COLOR: Dict[str, str] = {
    "S+": "#ff4d6d", "S": "#ff7a45", "S-": "#ffa940",
    "A+": "#ffd666", "A": "#95de64", "A-": "#73d13d",
    "B+": "#36cfc9", "B": "#40a9ff", "B-": "#597ef7",
    "C+": "#9254de", "C": "#b37feb", "C-": "#d3adf7",
    "D": "#8c8c8c",
}


def grade_value(grade: str) -> float:
    """评级转分数；未知评级按最低档处理。"""
    return GRADE_BASE.get(str(grade or "").strip(), 24.0)


def grade_color(grade: str) -> str:
    return GRADE_COLOR.get(str(grade or "").strip(), "#8c8c8c")


def pick_rate_adjust(pick_rate: float) -> float:
    """登场率小幅修正，限制在 ±5 内。"""
    try:
        rate = float(pick_rate)
    except (TypeError, ValueError):
        rate = 0.0
    return max(-5.0, min(5.0, (rate - 50.0) / 10.0))


def item_tendency(items: Sequence[int]) -> Optional[str]:
    """根据装备 id 粗判倾向，数量最多者胜；无匹配返回 None。"""
    counts = {"AD": 0, "AP": 0, "TANK": 0}
    for item_id in items or []:
        try:
            value = int(item_id)
        except (TypeError, ValueError):
            continue
        for tendency, ids in ITEM_TENDENCY.items():
            if value in ids:
                counts[tendency] += 1
    best = max(counts, key=lambda key: counts[key])
    return best if counts[best] > 0 else None


def champ_rank_bonus(rank) -> float:
    """#1 +25 ... #6 +10，列表外 0。"""
    try:
        value = int(rank)
    except (TypeError, ValueError):
        return 0.0
    return CHAMP_RANK_BONUS.get(value, 0.0)


def champion_match(champion: Optional[dict], augment: dict) -> Optional[dict]:
    """在该英雄对应稀有度列表中查找候选符文，返回适配条目或 None。"""
    if not champion:
        return None
    buckets = champion.get("augments", {}) or {}
    rarity = augment.get("rarity", "")
    for entry in buckets.get(rarity, []) or []:
        if entry.get("name_zh") == augment.get("name_zh"):
            return entry
    return None


def tag_tendency(tags: Sequence[str]) -> Optional[str]:
    """取第一个能识别的标签倾向。"""
    for tag in tags or []:
        text = str(tag)
        for keyword, tendency in TAG_TENDENCY.items():
            if keyword in text:
                return tendency
    return None


@dataclass
class ScoreBreakdown:
    """单个候选的分数拆解与理由。"""

    name: str
    grade: str
    rarity: str
    base: float
    pick_adj: float
    champ_bonus: float
    synergy_bonus: float
    item_bonus: float
    score: float
    reason: str
    champ_entry: Optional[dict] = None
    matched_tags: List[str] = field(default_factory=list)


def build_reason(
    augment: dict,
    champion: Optional[dict],
    entry: Optional[dict],
    overlap: Sequence[str],
    item_tag: Optional[str],
) -> str:
    """生成一句话中文理由：英雄位次、等级差异、命中标签与装备契合。"""
    grade = str(augment.get("grade", "") or "")
    rarity = RARITY_ZH.get(augment.get("rarity", ""), "")
    parts: List[str] = []

    if champion and entry:
        champion_name = champion.get("name_zh", "你的英雄")
        rank = entry.get("champ_rank")
        if rank:
            parts.append("{}的{}符文里排第 {}".format(champion_name, rarity, rank))
        champ_grade = str(entry.get("champ_grade", "") or "")
        if champ_grade and grade:
            delta = grade_value(champ_grade) - grade_value(grade)
            if abs(delta) >= 12:
                if delta < 0:
                    parts.append("总榜{}但你的英雄适配一般".format(grade))
                else:
                    parts.append("你的英雄适配高于总榜{}".format(grade))
    else:
        parts.append("总榜{}".format(grade) if grade else "综合表现稳定")

    if overlap:
        parts.append("、".join(list(overlap)[:2]) + "流核心")
    if item_tag:
        parts.append("{}契合当前出装".format(item_tag))

    return "，".join(parts) + "。"


def score_candidate(
    augment: dict,
    champion: Optional[dict],
    chosen: Sequence[dict],
    tendency: Optional[str] = None,
) -> ScoreBreakdown:
    """纯函数：基础分 + 登场率修正 + 英雄适配 + 已选协同 + 装备契合。"""
    base = grade_value(augment.get("grade"))
    pick_adj = pick_rate_adjust(augment.get("pick_rate", 0))

    entry = champion_match(champion, augment)
    champ_bonus = champ_rank_bonus(entry.get("champ_rank")) if entry else 0.0

    augment_tags = list(augment.get("tags") or [])
    chosen_tags = set()
    for chosen_augment in chosen or []:
        for tag in (chosen_augment.get("tags") or []):
            chosen_tags.add(tag)
    overlap = [tag for tag in augment_tags if tag in chosen_tags]
    synergy = min(12.0, 4.0 * len(overlap))

    item_bonus = 0.0
    item_tag = None
    if tendency:
        for tag in augment_tags:
            if tag_tendency([tag]) == tendency:
                item_bonus = 5.0
                item_tag = tag
                break

    total = base + pick_adj + champ_bonus + synergy + item_bonus
    reason = build_reason(augment, champion, entry, overlap, item_tag)
    return ScoreBreakdown(
        name=str(augment.get("name_zh", "")),
        grade=str(augment.get("grade", "")),
        rarity=str(augment.get("rarity", "")),
        base=base,
        pick_adj=pick_adj,
        champ_bonus=champ_bonus,
        synergy_bonus=synergy,
        item_bonus=item_bonus,
        score=total,
        reason=reason,
        champ_entry=entry,
        matched_tags=overlap,
    )


def rank_candidates(
    candidates: Sequence[dict],
    champion: Optional[dict],
    chosen: Sequence[dict] = (),
    tendency: Optional[str] = None,
) -> List[dict]:
    """稳定排序：分数降序，同分保持屏幕从左到右的原始顺序。"""
    if tendency is None:
        tendency = item_tendency([])
    scored = []
    for index, augment in enumerate(candidates):
        if not augment:
            continue
        scored.append((index, score_candidate(augment, champion, chosen, tendency)))
    scored.sort(key=lambda pair: (-pair[1].score, pair[0]))

    result = []
    for rank, (index, breakdown) in enumerate(scored, 1):
        result.append(
            {
                "rank": rank,
                "name": breakdown.name,
                "grade": breakdown.grade,
                "rarity": breakdown.rarity,
                "score": round(breakdown.score, 2),
                "reason": breakdown.reason,
                "recommended": rank == 1,
                "badge_color": grade_color(breakdown.grade),
                "augment": candidates[index],
                "breakdown": breakdown,
            }
        )
    return result
