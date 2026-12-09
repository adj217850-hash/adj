# -*- coding: utf-8 -*-
"""符文名模糊匹配：容忍 1 个 OCR 错字，并把 OCR 结果按卡片标题的横向三等分列归类。"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

# 标点/空白统一去掉，避免 OCR 把「质变：棱彩阶」识别成「质变:棱彩阶」
_PUNCT = re.compile(r"[\s，。！？：:；;·、,.!?\-—_'\"（）()\[\]【】/\\|+]")


def normalize(text: str) -> str:
    """规范化 OCR 文本：去标点空白，全角字符转半角。"""
    value = str(text or "").strip()
    value = _PUNCT.sub("", value)
    value = "".join(
        chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch for ch in value
    )
    return value


def edit_distance(a: str, b: str, limit: int = 1) -> int:
    """受限 Levenshtein 距离；超过 limit 立即返回 limit+1。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > limit:
        return limit + 1
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        row_min = cur[0]
        for j in range(1, lb + 1):
            value = min(
                prev[j] + 1,
                cur[j - 1] + 1,
                prev[j - 1] + (1 if a[i - 1] != b[j - 1] else 0),
            )
            cur[j] = value
            if value < row_min:
                row_min = value
        if row_min > limit:
            return limit + 1
        prev = cur
    return prev[lb]


def _candidate_distances(
    text: str, names: Sequence[str], max_errors: int = 1
) -> Dict[str, int]:
    """计算所有候选名与其最小编辑距离（含滑动窗口兜底）。"""
    target = normalize(text)
    if not target or len(target) < 2:
        return {}
    exact = {normalize(name): name for name in names}
    if target in exact:
        return {exact[target]: 0}

    candidates: Dict[str, int] = {}
    for name in names:
        norm = normalize(name)
        if not norm or abs(len(norm) - len(target)) > max_errors:
            continue
        distance = edit_distance(target, norm, max_errors)
        if distance <= max_errors:
            candidates[name] = distance

    if not candidates:
        # OCR 常把序号/前缀与标题连在一行，尝试长度相近的滑动窗口
        for name in names:
            norm = normalize(name)
            if len(norm) < 2:
                continue
            best = max_errors + 1
            for window in (len(norm) - 1, len(norm), len(norm) + 1):
                if window < 2:
                    continue
                for start in range(0, max(0, len(target) - window) + 1):
                    distance = edit_distance(
                        target[start : start + window], norm, max_errors
                    )
                    if distance < best:
                        best = distance
            if best <= max_errors:
                candidates[name] = best
    return candidates


def name_candidates(
    text: str, names: Sequence[str], max_errors: int = 1
) -> List[str]:
    """返回所有可能的符文名候选（按编辑距离升序），供图标匹配在候选间裁决。

    与 match_name 的区别：这里保留同分的易混淆名，不再因「不唯一」而丢弃。
    """
    candidates = _candidate_distances(text, names, max_errors)
    return [name for name, _ in sorted(candidates.items(), key=lambda pair: (pair[1], pair[0]))]


def match_name(
    text: str, names: Sequence[str], max_errors: int = 1
) -> Optional[Tuple[str, int]]:
    """返回 (规范符文名, 编辑距离) 或 None。

    规则：精确匹配优先；错字候选必须唯一，避免把「珠光护手」误判成「珠光手镯」。
    """
    if not normalize(text):
        return None
    candidates = _candidate_distances(text, names, max_errors)
    best_distance = min(candidates.values()) if candidates else None
    winners = [name for name, distance in candidates.items() if distance == best_distance]
    if best_distance is not None and len(winners) == 1:
        return winners[0], best_distance
    return None  # 同分候选（珠光护手/珠光手镯）不猜，交给图标兜底


def _box_center(box) -> Tuple[float, float]:
    """兼容 RapidOCR 四点框、(x1,y1,x2,y2) 与 dict 三种格式。"""
    if isinstance(box, dict):
        xs = [float(box.get("x0", box.get("left", 0))), float(box.get("x2", box.get("right", 0)))]
        ys = [float(box.get("y0", box.get("top", 0))), float(box.get("y2", box.get("bottom", 0)))]
        return sum(xs) / len(xs), sum(ys) / len(ys)
    points = list(box or [])
    if not points:
        return 0.0, 0.0
    if isinstance(points[0], (int, float)):
        xs = [float(points[0]), float(points[2])]
        ys = [float(points[1]), float(points[3])]
    else:
        xs = [float(p[0]) for p in points]
        ys = [float(p[1]) for p in points]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def detect_three(
    ocr_items: Sequence[Tuple[str, object, float]],
    names: Sequence[str],
    image_size: Tuple[int, int],
    title_y_max: float = 0.50,
    min_score: float = 0.3,
) -> Dict[int, Tuple[str, str, float]]:
    """把 OCR 结果归入三张卡片的标题列。

    返回 {列号 0/1/2: (符文名, 原始识别文本, 置信度)}。
    """
    width, height = image_size
    col_width = max(1.0, width / 3.0)
    limit_y = height * title_y_max
    best: Dict[int, Tuple[Tuple, str, str, float]] = {}

    for text, box, score in ocr_items:
        try:
            confidence = float(score or 0.0)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < min_score:
            continue
        cx, cy = _box_center(box)
        if cy > limit_y:
            continue  # 效果说明等正文不参与标题匹配
        column = min(2, max(0, int(cx / col_width)))
        matched = match_name(text, names, 1)
        if not matched:
            continue
        name, distance = matched
        priority = (0 if distance == 0 else 1, -confidence, distance)
        if column not in best or priority < best[column][0]:
            best[column] = (priority, name, str(text), confidence)

    return {col: (value[1], value[2], value[3]) for col, value in best.items()}


def three_choice_names(detected: Dict[int, Tuple[str, str, float]]) -> List[str]:
    """同一帧内至少两个不同符文名才视为三选一，按列从左到右返回。"""
    names = [detected[col][0] for col in sorted(detected)]
    unique = list(dict.fromkeys(names))
    return unique if len(unique) >= 2 else []
