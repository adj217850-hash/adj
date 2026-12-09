# -*- coding: utf-8 -*-
"""数据加载：读取本地 data.json / champions.json，建立索引与英雄名归一化映射。"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

BASE_DIR = Path(__file__).resolve().parent

# 稀有度中文名，用于理由模板与测试图边框色
RARITY_ZH = {"prismatic": "棱彩", "gold": "金色", "silver": "银色"}


def normalize_key(value: str) -> str:
    """英雄名归一化：小写、去空白与常见分隔符，便于 championName 模糊匹配。"""
    return re.sub(r"[\s_\-'.]", "", str(value or "")).lower()


class AugmentDB:
    """符文索引：按中文名与 slug 查询，all_names() 供模糊匹配使用。"""

    def __init__(self, augments: List[dict]):
        self.augments = list(augments or [])
        self.by_name: Dict[str, dict] = {}
        self.by_slug: Dict[str, dict] = {}
        for item in self.augments:
            self.by_name[item["name_zh"]] = item
            self.by_slug[item["slug"]] = item
        self.names: List[str] = list(self.by_name.keys())

    def get(self, name: str) -> Optional[dict]:
        return self.by_name.get(name)

    def all_names(self) -> List[str]:
        return list(self.names)


class ChampionDB:
    """英雄索引：slug / dd_key / 中英文名统一归一化后查询。"""

    def __init__(self, champions: Dict[str, dict]):
        self.champions = dict(champions or {})
        self._index: Dict[str, dict] = {}
        for slug, champ in self.champions.items():
            candidates = (
                slug,
                champ.get("slug"),
                champ.get("name_en"),
                champ.get("name_zh"),
                champ.get("title_zh"),
                champ.get("dd_key"),
            )
            for key in candidates:
                if key:
                    self._index[normalize_key(key)] = champ

    def find(self, name: str) -> Optional[dict]:
        """按 Live API 的 championName（可能是英文 id）找英雄。"""
        key = normalize_key(name)
        if not key:
            return None
        champ = self._index.get(key)
        if champ is not None:
            return champ
        # 兜底：championName 带后缀或大小写差异时做包含匹配
        for stored, candidate in self._index.items():
            if len(stored) >= 3 and (stored in key or key in stored):
                return candidate
        return None


def load_databases(base_dir: Union[Path, str] = BASE_DIR) -> Tuple[AugmentDB, ChampionDB]:
    """从项目目录读取两份 JSON 数据（只读，不修改内容）。"""
    base = Path(base_dir)
    with (base / "data.json").open("r", encoding="utf-8") as f:
        augment_data = json.load(f)
    with (base / "champions.json").open("r", encoding="utf-8") as f:
        champion_data = json.load(f)
    return AugmentDB(augment_data["augments"]), ChampionDB(champion_data["champions"])
