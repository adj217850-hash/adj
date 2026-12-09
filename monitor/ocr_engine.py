# -*- coding: utf-8 -*-
"""OCR 引擎封装：独立模块，统一接口 recognize(image) -> [(text, box, score)]。

当前实现为 RapidOCR（rapidocr-onnxruntime 中文模型）。
以后替换 WinRT OCR 时，只需实现同样的 recognize 接口并赋给 engine.override。
"""
from __future__ import annotations

from typing import Any, List, Optional, Tuple

# (识别文字, 四点框坐标, 置信度)
OCRItem = Tuple[str, Any, float]


def ocr_scale_for_height(height: int) -> float:
    """按屏幕高度分档：<=1080 用 2.0，1440 用 1.5，>=2160 用 1.0。"""
    try:
        value = float(height)
    except (TypeError, ValueError):
        value = 1080.0
    if value <= 1080:
        return 2.0
    if value <= 1440:
        return 1.5
    return 1.0


class OCREngine:
    """可替换的 OCR 接口；放大倍数默认按屏幕高度自动分档。"""

    def __init__(
        self,
        scale: Optional[float] = None,
        min_score: float = 0.3,
        screen_height: Optional[int] = None,
    ):
        self.scale = float(scale) if scale is not None else None
        self.min_score = float(min_score)
        self.screen_height = screen_height
        self._engine = None
        self._init_error: Optional[str] = None
        # 测试 / 将来替换 WinRT OCR 时注入的对象，也需实现 recognize(image)
        self.override = None

    def effective_scale(self, image) -> float:
        """当前图像实际使用的放大倍数。"""
        if self.scale is not None:
            return self.scale
        height = self.screen_height
        if height is None:
            height = self._source_size(image)[1]
        return ocr_scale_for_height(height)

    def _get_engine(self):
        if self._engine is None and self._init_error is None:
            try:
                from rapidocr_onnxruntime import RapidOCR

                self._engine = RapidOCR()
            except Exception as exc:  # 依赖未安装时给出清晰错误，不静默失败
                self._init_error = "RapidOCR 初始化失败：{}".format(exc)
        return self._engine

    def scaled_size(self, image) -> Tuple[int, int]:
        """返回放大后图像的 (宽, 高)，供坐标归一化使用。"""
        width, height = self._source_size(image)
        scale = self.effective_scale(image)
        return (int(width * scale), int(height * scale))

    @staticmethod
    def _source_size(image) -> Tuple[int, int]:
        try:
            from PIL import Image

            if isinstance(image, Image.Image):
                return image.size
        except ImportError:
            pass
        try:
            import numpy as np

            arr = np.asarray(image)
            return (int(arr.shape[1]), int(arr.shape[0]))
        except Exception:
            return (1, 1)

    def _prepare(self, image):
        """统一转成放大后的 RGB numpy 数组，RapidOCR 接受 HWC BGR/RGB 均可。"""
        from PIL import Image
        import numpy as np

        if isinstance(image, Image.Image):
            img = image.convert("RGB")
        else:
            arr = np.asarray(image)
            if arr.ndim == 2:
                img = Image.fromarray(arr).convert("RGB")
            else:
                img = Image.fromarray(arr[:, :, :3]).convert("RGB")
        scale = self.effective_scale(image)
        if scale != 1.0:
            width, height = img.size
            img = img.resize(
                (int(width * scale), int(height * scale)), Image.LANCZOS
            )
        return np.array(img)

    def recognize(self, image) -> List[OCRItem]:
        """识别图片，返回 (text, box, score) 列表；box 为放大图坐标系的四点。"""
        ocr = self.override if self.override is not None else self._get_engine()
        if ocr is None:
            raise RuntimeError(self._init_error or "OCR 引擎不可用")
        if self.override is not None:
            return list(ocr.recognize(image))

        result, _ = ocr(self._prepare(image))
        items: List[OCRItem] = []
        for entry in result or []:
            box, text, score = entry[0], entry[1], entry[2]
            value = float(score or 0.0)
            if value < self.min_score:
                continue
            items.append((str(text), box, value))
        return items
