# -*- coding: utf-8 -*-
"""图标模板匹配兜底：OCR 低置信度或易混淆候选时，用符文图标裁决。

- 模板来自 icons/ 下 227 个 webp（文件名是 slug），按 0.7/0.85/1.0/1.15/1.3
  五档预存灰度 NCC 模板，并同时预存灰度/彩色直方图。
- 打分 = W_NCC * ((NCC+1)/2) + W_HIST * 直方图交集。NCC 负责形状，直方图负责
  颜色分布；每个模板保留「原图」与「alpha 合成到深色卡面」两种变体，兼容
  透明背景 webp 被贴到测试合成图/游戏截图深色卡片上的情况（此时原图的空白
  区域是白色，直接 convert("L") 会与截图深浅相反，导致 NCC 选反）。
- webp 解码失败（Pillow / cv2 均不可用）时回退 icons_png/*.png；仍失败时记录
  warning 并用占位灰度图建模板，保证模板库完整而不是静默丢图标。
- 只在 OCR 低置信 / 候选互相混淆 / 无唯一候选时才触发匹配，避免常态开销。
- 冲突时按「图标分 + OCR 分」加权裁决；候选含易混淆对（如珠光护手/珠光手镯）
  时提高图标分权重。裁决过程与两名候选的分差写入 debug 日志。
"""
from __future__ import annotations

import json
import logging
from itertools import combinations
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from layout import card_boxes, icon_box
from matcher import _box_center, name_candidates

logger = logging.getLogger(__name__)

try:  # OpenCV 可选，作为 Pillow 之外的第二解码器
    import cv2 as _cv2
except Exception:  # pragma: no cover - 环境未装 cv2 时走 Pillow / 占位图
    _cv2 = None

BASE_DIR = Path(__file__).resolve().parent
ICONS_DIR = BASE_DIR / "icons"
PNG_DIR = BASE_DIR / "icons_png"
DATA_FILE = BASE_DIR / "data.json"

ICON_SCALES = (0.7, 0.85, 1.0, 1.15, 1.3)
BASE_SIZE = 64

# 触发阈值：低于此 OCR 置信度或候选互相混淆才做图标匹配
OCR_CONF_THRESHOLD = 0.75
MIN_ICON_SCORE = 0.55

# 打分权重：NCC 映射自 [-1,1] 到 [0,1]，直方图交集本身在 [0,1]
W_NCC = 0.6
W_HIST = 0.4

# 加权裁决权重；候选含易混淆对时更信任图标
W_ICON = 0.7
W_OCR = 0.3
W_ICON_CONFUSABLE = 0.9
W_OCR_CONFUSABLE = 0.1

# alpha 合成背景：与 make_test_images.draw_card 的卡片底色一致
DARK_BG = (32, 38, 50)
VARIANTS = ("raw", "dark")
HIST_GRAY_BINS = 32
HIST_COLOR_BITS = 3  # 每通道 8 档 -> 512 个 bin


def square_resize(image: Image.Image, size: int) -> Image.Image:
    """保宽高比地把任意尺寸图像归一化到 size×size 正方形。

    先 letterbox 补边成正方形再等比缩放，避免把非正方形的裁剪框直接拉成正方形
    造成畸变；补边色取四角均值，尽量与图标所在的卡片底色一致，不给直方图引入
    额外色块。模板构建与 match() 的裁剪共用这一条路径，保证两边畸变方式一致。
    放大统一用 LANCZOS，小图（如 64x64 的手镯）放大到 83x83 也能保留细节。
    """
    width, height = image.size
    if width == height:
        return image.resize((size, size), Image.LANCZOS)
    side = max(width, height)
    corners = [
        image.getpixel((0, 0)),
        image.getpixel((width - 1, 0)),
        image.getpixel((0, height - 1)),
        image.getpixel((width - 1, height - 1)),
    ]
    if isinstance(corners[0], (int, float)):
        fill = int(round(sum(corners) / len(corners)))
    else:
        fill = tuple(
            int(round(sum(pixel[channel] for pixel in corners) / len(corners)))
            for channel in range(len(corners[0]))
        )
    canvas = Image.new(image.mode, (side, side), fill)
    canvas.paste(image, ((side - width) // 2, (side - height) // 2))
    return canvas.resize((size, size), Image.LANCZOS)


def _normalized(arr) -> np.ndarray:
    """转成零均值单位范数向量，点积即归一化互相关（NCC）。"""
    value = np.asarray(arr, dtype=np.float32).reshape(-1)
    value = value - value.mean()
    norm = float(np.linalg.norm(value))
    if norm < 1e-6:
        return np.zeros_like(value)
    return value / norm


def normalized_cross_correlation(a, b) -> float:
    """两幅同尺寸灰度图的归一化互相关，范围 [-1, 1]；尺寸不同返回 -1。

    两个向量已各自零均值、单位范数，点积就是 NCC。不能用 np.mean：
    那会把点积再除以元素个数 N，相同图像只能得到 1/N（5 个元素时即 0.2）。
    """
    va, vb = _normalized(a), _normalized(b)
    if va.size != vb.size:
        return -1.0
    return float(np.dot(va, vb))


def _histogram(image: Image.Image, mode: str) -> np.ndarray:
    """L1 归一化的直方图；mode=gray 用 32 档亮度，mode=color 用 RGB 各 8 档。"""
    if mode == "gray":
        arr = np.asarray(image.convert("L"), dtype=np.uint8).reshape(-1)
        hist = np.bincount(arr, minlength=256).astype(np.float32)
        hist = hist.reshape(256 // HIST_GRAY_BINS, HIST_GRAY_BINS).sum(axis=1)
    else:
        arr = np.asarray(image.convert("RGB"), dtype=np.uint8).reshape(-1, 3)
        shift = 8 - HIST_COLOR_BITS
        bins = 1 << HIST_COLOR_BITS
        index = (
            (arr[:, 0].astype(np.int64) >> shift) * bins * bins
            + (arr[:, 1].astype(np.int64) >> shift) * bins
            + (arr[:, 2].astype(np.int64) >> shift)
        )
        hist = np.bincount(index, minlength=bins ** 3).astype(np.float32)
    total = float(hist.sum())
    if total <= 0.0:
        return np.zeros_like(hist)
    return hist / total


def _hist_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """直方图交集，取值范围 [0, 1]；两个分布都归一化过。"""
    if a.size != b.size:
        return 0.0
    return float(np.minimum(a, b).sum())


def _composite_dark(rgba: Image.Image) -> Image.Image:
    """把带 alpha 的图标贴到深色卡面底色上，模拟截图中的实际观感。"""
    background = Image.new("RGBA", rgba.size, DARK_BG + (255,))
    return Image.alpha_composite(background, rgba.convert("RGBA"))


def is_confusable(a: str, b: str) -> bool:
    """判断两个候选名是否容易互相误认（同长度且仅差少量字）。"""
    na, nb = str(a or ""), str(b or "")
    if not na or not nb or na == nb or len(na) != len(nb):
        return False
    same = sum(1 for x, y in zip(na, nb) if x == y)
    return same >= max(1, len(na) - 2)


def needs_icon(
    ocr_name: Optional[str],
    ocr_confidence: float,
    candidates: Sequence[str],
    threshold: float = OCR_CONF_THRESHOLD,
) -> bool:
    """是否需要图标兜底：无唯一 OCR 名 / 置信度低 / 候选互相混淆。"""
    if not ocr_name or float(ocr_confidence or 0.0) < threshold:
        return True
    return any(
        is_confusable(a, b) for a, b in combinations(list(candidates), 2)
    )


def decide_column(
    ocr_name: Optional[str],
    ocr_confidence: float,
    ocr_candidates: Sequence[str],
    icon_scores: Dict[str, float],
    need_icon: Optional[bool] = None,
    min_icon_score: float = MIN_ICON_SCORE,
) -> Tuple[Optional[str], dict]:
    """单张卡片的图标/OCR 裁决，返回 (最终符文名, 裁决详情)。

    icon_scores 的键已限制在 OCR 候选集合内，即「与 OCR 候选一致者」。
    冲突时按图标分 + OCR 分加权；候选含易混淆对时图标权重升到 0.9。
    全过程（含前两名图标分差）记入 detail 供 debug 日志使用。
    """
    candidates = sorted(set(str(c) for c in ocr_candidates if c))
    conf = float(ocr_confidence or 0.0)
    confusable = any(is_confusable(a, b) for a, b in combinations(candidates, 2))
    w_icon = W_ICON_CONFUSABLE if confusable else W_ICON
    w_ocr = W_OCR_CONFUSABLE if confusable else W_OCR
    detail: dict = {
        "ocr_name": ocr_name,
        "ocr_confidence": round(conf, 3),
        "ocr_candidates": candidates,
        "confusable": confusable,
        "icon_weight": round(w_icon, 3),
        "icon_scores": {},
        "icon_top": None,
        "icon_top_score": 0.0,
        "icon_second": None,
        "icon_second_score": 0.0,
        "icon_margin": 0.0,
        "need_icon": bool(need_icon) if need_icon is not None else needs_icon(ocr_name, conf, candidates),
        "action": "ocr_only",
        "chosen": ocr_name,
    }
    if not icon_scores:
        detail["action"] = "no_icon_template"
        return ocr_name, detail
    detail["icon_scores"] = {name: round(float(score), 3) for name, score in icon_scores.items()}
    ranked_icons = sorted(icon_scores.items(), key=lambda pair: (-pair[1], pair[0]))
    top_name, top_score = ranked_icons[0]
    detail["icon_top"] = top_name
    detail["icon_top_score"] = round(float(top_score), 3)
    if len(ranked_icons) >= 2:
        detail["icon_second"] = ranked_icons[1][0]
        detail["icon_second_score"] = round(float(ranked_icons[1][1]), 3)
        detail["icon_margin"] = round(float(top_score) - float(ranked_icons[1][1]), 3)

    if not detail["need_icon"]:
        detail["action"] = "ocr_only"
        return ocr_name, detail
    if top_score < min_icon_score:
        detail["action"] = "icon_low_keep_ocr"
        return ocr_name, detail
    if not ocr_name:
        detail["action"] = "icon_only"
        detail["chosen"] = top_name
        return top_name, detail
    if top_name == ocr_name:
        detail["action"] = "icon_confirms"
        detail["chosen"] = ocr_name
        return ocr_name, detail

    # 图标与 OCR 唯一候选冲突：加权裁决
    ranked = []
    for name in set(candidates) | {top_name}:
        icon_score = float(icon_scores.get(name, 0.0))
        if name == ocr_name:
            ocr_score = conf
        elif name in candidates:
            ocr_score = conf * 0.5
        else:
            ocr_score = 0.0
        ranked.append((w_icon * icon_score + w_ocr * ocr_score, name))
    ranked.sort(key=lambda pair: (-pair[0], pair[1]))
    detail["action"] = "weighted"
    detail["weighted"] = [(name, round(score, 3)) for score, name in ranked]
    if len(ranked) >= 2:
        detail["weighted_margin"] = round(ranked[0][0] - ranked[1][0], 3)
    detail["chosen"] = ranked[0][1]
    return ranked[0][1], detail


def assign_unique_names(columns: Sequence[Tuple[int, Dict[str, float]]]) -> Dict[int, str]:
    """三列唯一性分配：同一符文只能被一列选中，返回总分最大的 {列号: 符文名}。

    列数与候选数都很小（<=3 列，每列通常 2~3 个候选），直接枚举互不相同的
    组合取总分最大，等价于匈牙利算法的最优解；同分按列号/名字顺序取第一个，
    保证结果确定。某列候选全被占用时保留其首选，避免丢列。
    """
    options = [
        (col, sorted(table.items(), key=lambda pair: (-pair[1], pair[0])))
        for col, table in columns
        if table
    ]
    if not options:
        return {}
    best_total = -float("inf")
    best_picks: Dict[int, str] = {}

    def search(index: int, used: set, picks: Dict[int, str], total: float) -> None:
        nonlocal best_total, best_picks
        if index == len(options):
            if total > best_total:
                best_total = total
                best_picks = dict(picks)
            return
        col, candidates = options[index]
        placed = False
        for name, score in candidates:
            if name in used:
                continue
            used.add(name)
            picks[col] = name
            search(index + 1, used, picks, total + float(score))
            del picks[col]
            used.remove(name)
            placed = True
        if not placed:
            fallback, fallback_score = candidates[0]
            used.add(fallback)
            picks[col] = fallback
            search(index + 1, used, picks, total + float(fallback_score))
            used.remove(fallback)
            del picks[col]

    search(0, set(), {}, 0.0)
    return best_picks


class IconMatcher:
    """227 个符文图标的模板库；提供 match() 与 resolve() 两个入口。"""

    def __init__(
        self,
        icons_dir: Path = ICONS_DIR,
        png_dir: Path = PNG_DIR,
        data_file: Path = DATA_FILE,
        scales: Sequence[float] = ICON_SCALES,
        base_size: int = BASE_SIZE,
    ):
        self.icons_dir = Path(icons_dir)
        self.png_dir = Path(png_dir)
        self.data_file = Path(data_file)
        self.scales = tuple(float(s) for s in scales)
        self.base_size = int(base_size)
        self.slug_to_name: Dict[str, str] = {}
        self.name_to_slug: Dict[str, str] = {}
        self.templates: Dict[str, Dict[float, np.ndarray]] = {}
        self.dark_templates: Dict[str, Dict[float, np.ndarray]] = {}
        self.hists: Dict[str, Dict[str, Dict[str, np.ndarray]]] = {}
        self.ready = False
        self._init_error: Optional[str] = None
        self.last_decisions: List[dict] = []
        self.failed_icons: List[dict] = []
        self._open_errors: List[str] = []
        self._load()

    # ---------- 模板加载 ----------
    def _open_icon(self, path: Path) -> Optional[Image.Image]:
        """先试 Pillow 解码 webp，再试 cv2，最后回退同名 PNG，返回 RGBA。

        解码失败的具体原因保存在 self._open_errors 中，由 _load() 写日志。
        """
        candidates = (path, self.png_dir / (path.stem + ".png"))
        errors: List[str] = []
        for candidate in candidates:
            try:
                with Image.open(candidate) as img:
                    img.load()
                    return img.convert("RGBA")
            except Exception as exc:
                errors.append("{}: {}".format(candidate.name, exc))
        if _cv2 is not None:
            for candidate in candidates:
                try:
                    arr = _cv2.imread(str(candidate), _cv2.IMREAD_UNCHANGED)
                    if arr is None:
                        errors.append("{}: cv2 解码返回空".format(candidate.name))
                        continue
                    if arr.ndim == 2:
                        return Image.fromarray(arr).convert("RGBA")
                    if arr.shape[2] == 4:
                        return Image.fromarray(arr[:, :, [2, 1, 0, 3]], "RGBA")
                    return Image.fromarray(arr[:, :, [2, 1, 0]], "RGB").convert("RGBA")
                except Exception as exc:
                    errors.append("{}: {}".format(candidate.name, exc))
        self._open_errors = errors
        return None

    @staticmethod
    def _placeholder_gray() -> Image.Image:
        """解码失败图标的占位灰度图。

        与 make_test_images.draw_card 的 fallback 同形：亮底 + 白边 + 深色「?」，
        这样既让模板库完整，又能和合成图/线上截图中的占位图标正确匹配。
        """
        size = 64
        image = Image.new("L", (size, size), 200)
        draw = ImageDraw.Draw(image)
        draw.rectangle([0, 0, size - 1, size - 1], outline=255, width=2)
        font = None
        for path in (
            "C:/Windows/Fonts/msyhbd.ttc",
            "C:/Windows/Fonts/simhei.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ):
            try:
                font = ImageFont.truetype(path, 26)
                break
            except Exception:
                continue
        if font is None:
            font = ImageFont.load_default()
        try:
            draw.text((size // 2, size // 2), "?", font=font, fill=20, anchor="mm")
        except Exception:
            draw.text((size // 2 - 6, size // 2 - 10), "?", font=font, fill=20)
        return image

    def _add_template(self, slug: str, rgba: Image.Image) -> None:
        """建原始/深色底两套多尺度灰度模板与两套直方图。"""
        rgba = rgba.convert("RGBA")
        dark = _composite_dark(rgba)
        grays = {"raw": rgba.convert("L"), "dark": dark.convert("L")}
        # 直方图也基于同一套正方形归一化，保证与 match() 的裁剪侧可比
        norm = {
            "raw_gray": square_resize(grays["raw"], self.base_size),
            "dark_gray": square_resize(grays["dark"], self.base_size),
            "raw_rgba": square_resize(rgba, self.base_size),
            "dark_rgba": square_resize(dark, self.base_size),
        }
        by_scale: Dict[float, np.ndarray] = {}
        dark_by_scale: Dict[float, np.ndarray] = {}
        for scale in self.scales:
            size = max(8, int(round(self.base_size * scale)))
            by_scale[scale] = _normalized(
                np.asarray(square_resize(grays["raw"], size), dtype=np.float32)
            )
            dark_by_scale[scale] = _normalized(
                np.asarray(square_resize(grays["dark"], size), dtype=np.float32)
            )
        self.templates[slug] = by_scale
        self.dark_templates[slug] = dark_by_scale
        self.hists[slug] = {
            "gray": {
                "raw": _histogram(norm["raw_gray"], "gray"),
                "dark": _histogram(norm["dark_gray"], "gray"),
            },
            "color": {
                "raw": _histogram(norm["raw_rgba"], "color"),
                "dark": _histogram(norm["dark_rgba"], "color"),
            },
        }

    def _load(self) -> None:
        try:
            with self.data_file.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            for item in data.get("augments", []):
                slug = str(item.get("slug", ""))
                name = str(item.get("name_zh", ""))
                if slug and name:
                    self.slug_to_name[slug] = name
                    self.name_to_slug[name] = slug

            for path in sorted(self.icons_dir.glob("*.webp")):
                rgba = self._open_icon(path)
                if rgba is not None:
                    self._add_template(path.stem, rgba)
                    continue
                reason = "; ".join(self._open_errors) or "未知解码错误"
                logger.warning("图标解码失败，改用占位模板：%s (%s)", path.name, reason)
                self.failed_icons.append({"icon": path.name, "reason": reason})
                self._add_template(path.stem, self._placeholder_gray().convert("RGBA"))
            if not self.templates:
                for path in sorted(self.png_dir.glob("*.png")):
                    try:
                        with Image.open(path) as img:
                            img.load()
                            self._add_template(path.stem, img.convert("RGBA"))
                    except Exception as exc:
                        logger.warning("PNG 模板加载失败：%s (%s)", path.name, exc)
                        continue
            logger.info(
                "图标模板加载完成：成功 %d 个，解码失败 %d 个，多尺度 %s",
                len(self.templates), len(self.failed_icons),
                "/".join(str(scale) for scale in self.scales),
            )
            self.ready = bool(self.templates)
        except Exception as exc:
            self._init_error = str(exc)
            self.ready = False

    # ---------- 匹配 ----------
    def match(
        self,
        crop_image: Image.Image,
        candidates: Optional[Sequence[str]] = None,
    ) -> List[Tuple[str, float]]:
        """返回 [(符文名, 综合分数), ...] 按分数降序；candidates 为候选名白名单。

        综合分 = 0.6 * ((NCC+1)/2) + 0.4 * 直方图交集；每个模板取原图/深色底
        两种变体中的最高分，再取五个尺度中的最高分。
        """
        if not self.ready:
            return []
        wanted = None
        if candidates is not None:
            wanted = set(str(name) for name in candidates)
            if not wanted:
                return []

        gray = crop_image.convert("L")
        # 单测直接喂灰度图时只用灰度直方图，避免与彩色图标模板的直方图不可比
        hist_mode = "gray" if crop_image.mode == "L" else "color"
        norm_hist = (
            square_resize(gray, self.base_size)
            if hist_mode == "gray"
            else square_resize(crop_image.convert("RGB"), self.base_size)
        )
        crop_hist = _histogram(norm_hist, hist_mode)
        crops: Dict[float, np.ndarray] = {}
        for scale in self.scales:
            size = max(8, int(round(self.base_size * scale)))
            crops[scale] = _normalized(
                np.asarray(square_resize(gray, size), dtype=np.float32)
            )

        scores: Dict[str, float] = {}
        for slug, by_scale in self.templates.items():
            name = self.slug_to_name.get(slug, slug)
            if wanted is not None and name not in wanted:
                continue
            best = -1.0
            for variant in VARIANTS:
                templates = by_scale if variant == "raw" else self.dark_templates[slug]
                hist_sim = _hist_similarity(crop_hist, self.hists[slug][hist_mode][variant])
                for scale in self.scales:
                    ncc = float(np.dot(crops[scale], templates[scale]))
                    score = W_NCC * ((ncc + 1.0) / 2.0) + W_HIST * hist_sim
                    if score > best:
                        best = score
            scores[name] = max(scores.get(name, -1.0), best)
        return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))

    # ---------- 与 OCR 融合 ----------
    def resolve(
        self,
        detected: Dict[int, Tuple[str, str, float]],
        ocr_items: Sequence[Tuple[str, object, float]],
        image: Image.Image,
        names: Sequence[str],
        image_size: Tuple[int, int],
        log=None,
        save_crop=None,
    ) -> Dict[int, Tuple[str, str, float]]:
        """对每列做图标兜底裁决，返回更新后的 detected；详情存入 last_decisions。"""
        self.last_decisions = []
        result = dict(detected or {})
        if not self.ready:
            return result

        source_w, source_h = image.size
        scaled_w, scaled_h = image_size
        boxes = card_boxes(source_w, source_h)
        col_width = max(1.0, scaled_w / 3.0)
        title_limit = scaled_h * 0.5

        entries: List[dict] = []
        for col in range(3):
            # 裁剪框与 make_test_images.draw_card 的粘贴框同为 icon_box(box)，
            # 位置与尺寸严格一致，不需要额外内缩/外扩。
            crop = image.crop(icon_box(boxes[col]))
            if save_crop is not None:
                try:
                    save_crop(col, crop)
                except Exception:
                    pass

            col_names = set()
            ocr_conf = 0.0
            ocr_name = None
            if col in result:
                ocr_name = result[col][0]
                try:
                    ocr_conf = float(result[col][2] or 0.0)
                except (TypeError, ValueError):
                    ocr_conf = 0.0
                col_names.add(ocr_name)

            for text, box, score in ocr_items or []:
                cx, cy = _box_center(box)
                if cy > title_limit:
                    continue
                if min(2, max(0, int(cx / col_width))) != col:
                    continue
                for candidate in name_candidates(str(text), names):
                    col_names.add(candidate)
                try:
                    ocr_conf = max(ocr_conf, float(score or 0.0))
                except (TypeError, ValueError):
                    pass

            if not col_names:
                continue

            candidates = sorted(col_names)
            need = needs_icon(ocr_name, ocr_conf, candidates)
            icon_scores: Dict[str, float] = {}
            if need:
                icon_scores = dict(self.match(crop, candidates=candidates))

            choice, detail = decide_column(
                ocr_name, ocr_conf, candidates, icon_scores, need_icon=need
            )
            detail["column"] = col
            # 全局唯一性分配用的分数：有图标匹配时用图标分，否则用 OCR 置信度。
            score_table = {
                name: (
                    float(icon_scores.get(name, 0.0)) if icon_scores
                    else (ocr_conf if name == ocr_name else 0.0)
                )
                for name in candidates
            }
            entries.append({
                "col": col,
                "choice": choice,
                "detail": detail,
                "scores": score_table,
                "ocr_conf": ocr_conf,
            })

        # 三张卡必是三个不同符文；仅在出现重复选择时做总分最优的唯一性重分配。
        chosen = [entry["choice"] for entry in entries if entry["choice"]]
        if len(chosen) != len(set(chosen)):
            picks = assign_unique_names(
                [(entry["col"], entry["scores"]) for entry in entries if entry["choice"]]
            )
            for entry in entries:
                new_choice = picks.get(entry["col"], entry["choice"])
                if new_choice != entry["choice"]:
                    detail = entry["detail"]
                    detail["reassigned_from"] = entry["choice"]
                    detail["action"] = "unique_reassigned"
                    detail["chosen"] = new_choice
                    entry["choice"] = new_choice

        for entry in entries:
            col = entry["col"]
            choice = entry["choice"]
            detail = entry["detail"]
            self.last_decisions.append(detail)
            if log is not None:
                log.debug(
                    "图标裁决 列%d OCR=%s(%.2f) 候选=%s 图标TOP=%s(%.3f) "
                    "次选=%s(%.3f) 分差=%.3f 易混=%s 图标权重=%.2f need=%s 动作=%s 最终=%s",
                    col, detail["ocr_name"], detail["ocr_confidence"],
                    detail["ocr_candidates"], detail["icon_top"],
                    detail["icon_top_score"], detail["icon_second"],
                    detail["icon_second_score"], detail["icon_margin"],
                    detail["confusable"], detail["icon_weight"],
                    detail["need_icon"], detail["action"], choice,
                )

            if choice and (col not in result or result[col][0] != choice):
                raw_text = result[col][1] if col in result else ""
                result[col] = (
                    choice,
                    raw_text,
                    max(
                        entry["ocr_conf"],
                        entry["scores"].get(choice, detail["icon_top_score"]),
                    ),
                )
        return result
