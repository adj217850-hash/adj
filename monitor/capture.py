# -*- coding: utf-8 -*-
"""屏幕截图：mss 抓取屏幕中央区域（横向 20%-80%，纵向 25%-75%）。"""
from __future__ import annotations

from typing import Optional, Tuple

from PIL import Image

X_RATIO_DEFAULT = (0.20, 0.80)
Y_RATIO_DEFAULT = (0.25, 0.75)


def crop_central(image, x_ratio=X_RATIO_DEFAULT, y_ratio=Y_RATIO_DEFAULT):
    """把全屏图裁成与运行时 ScreenCapture 一致的中央区域（selftest 用）。"""
    width, height = image.size
    return image.crop(
        (
            int(width * x_ratio[0]),
            int(height * y_ratio[0]),
            int(width * x_ratio[1]),
            int(height * y_ratio[1]),
        )
    )


class ScreenCapture:
    """只读屏幕像素，不触碰游戏进程。"""

    def __init__(
        self, x_ratio: Tuple[float, float] = X_RATIO_DEFAULT,
        y_ratio: Tuple[float, float] = Y_RATIO_DEFAULT,
    ):
        self.x_ratio = x_ratio
        self.y_ratio = y_ratio
        self._sct = None

    def screen_height(self) -> Optional[int]:
        """屏幕像素高度，供 OCR 放大倍数分档；拿不到返回 None。"""
        try:
            return int(self._get_capture().monitors[0]["height"])
        except Exception:
            return None

    def _get_capture(self):
        if self._sct is None:
            import mss

            self._sct = mss.mss()
        return self._sct

    def grab(self) -> Image.Image:
        """返回中央区域的 PIL RGB 图像。"""
        sct = self._get_capture()
        monitor = sct.monitors[0]  # 所有显示器拼接区域
        width = monitor["width"]
        height = monitor["height"]
        left = monitor["left"]
        top = monitor["top"]
        x0 = left + int(width * self.x_ratio[0])
        x1 = left + int(width * self.x_ratio[1])
        y0 = top + int(height * self.y_ratio[0])
        y1 = top + int(height * self.y_ratio[1])
        raw = sct.grab(
            {
                "left": x0,
                "top": y0,
                "width": max(1, x1 - x0),
                "height": max(1, y1 - y0),
            }
        )
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")

    def close(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None
