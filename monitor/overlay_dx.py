# -*- coding: utf-8 -*-
"""DirectComposition 全屏悬浮窗（overlay_dx）。

接口与 overlay.py 的 Overlay 保持一致（on_pick / on_manual / on_force /
on_exit / on_toggle、post、run、toggle、root.destroy），app.py 可无感切换。

实现要点：
- Win32 WS_POPUP + WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOREDIRECTIONBITMAP | 0x08000000
  窗口，独立线程跑消息循环；
- D3D11 device 本地创建 -> CreateSwapChainForComposition（FLIP_SEQUENTIAL，
  B8G8R8A8_UNORM，双缓冲）；pDevice 必须是 ID3D11Device 本身，
  IDXGIDevice1 仅用于取 factory2 和 DCompositionCreateDevice；
- DCompositionCreateDevice -> CreateTargetForHwnd -> CreateVisual ->
  SetContent(swapchain) -> SetRoot -> Commit；
- PIL 渲染 380x460 BGRA 帧，每帧重新 GetBuffer(0)，UpdateSubresource 上传，
  Present(1, 0) 后 DComp Commit；
- 全部 COM 通过 ctypes 调用，不引入新依赖；不注入、不读内存、不自动点击。

布局 / 命中 / 尺寸函数是纯逻辑，可在没有窗口的环境下单测。
"""
from __future__ import annotations

import ctypes
import os
import queue
import threading
import time
from functools import lru_cache
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from PIL import Image, ImageDraw, ImageFont

from overlay import HotkeyManager, clamp_to_screen, enable_dpi_awareness

# ---------------------------------------------------------------- 配色
BG = "#12151c"
PANEL = "#1c2230"
TITLE_BG = "#0d1016"
TEXT = "#e8edf5"
SUBTEXT = "#9aa6b8"
STATUS_COLOR = "#7fd1ff"
GOLD = "#ffe08a"
PICK_BG = "#2f6fed"

# ---------------------------------------------------------------- 布局常量
WINDOW_W = 380
WINDOW_H = 460          # 固定 swapchain 尺寸；内容不足时下方用背景色填充
MARGIN_X = 12
TITLE_H = 30
STATUS_H = 30
CHAMPION_H = 36
CARD_H = 78
CARD_GAP = 6
CARD_X = 8
CHOSEN_H = 40
MANUAL_H = 44
BOTTOM_PAD = 10
MIN_CONTENT_H = 120
MAX_CARDS = 3

# ---------------------------------------------------------------- Win32
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOREDIRECTIONBITMAP = 0x00200000
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SW_SHOW = 5
SM_CXSCREEN = 0
SM_CYSCREEN = 1

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_NCHITTEST = 0x0084
PM_REMOVE = 0x0001
HTCLIENT = 1
TOPMOST_INTERVAL_MS = 3600000

# ---------------------------------------------------------------- DXGI / D3D
DXGI_FORMAT_B8G8R8A8_UNORM = 87
DXGI_USAGE_RENDER_TARGET_OUTPUT = 0x20
DXGI_SCALING_STRETCH = 0
DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL = 4
DXGI_ALPHA_MODE_PREMULTIPLIED = 2
DXGI_ALPHA_MODE_IGNORE = 3
D3D11_CREATE_DEVICE_BGRA_SUPPORT = 0x20
D3D_DRIVER_TYPE_HARDWARE = 1
D3D_DRIVER_TYPE_WARP = 5
D3D11_SDK_VERSION = 7

# 显式枚举 feature levels（11_1 / 11_0 / 10_1 / 10_0 / 9_1）；
# 传 None 时部分机器 HARDWARE 会返回 DXGI_ERROR_UNSUPPORTED。
D3D_FEATURE_LEVELS = (0xB100, 0xB000, 0xA100, 0xA000, 0x9100)
_D3D_DRIVER_NAMES = {
    D3D_DRIVER_TYPE_HARDWARE: "HARDWARE",
    D3D_DRIVER_TYPE_WARP: "WARP",
}
_FEATURE_LEVEL_NAMES = {
    0xB100: "11_1", 0xB000: "11_0", 0xA100: "10_1",
    0xA000: "10_0", 0x9100: "9_1",
}

# COM vtable 索引（Windows SDK 头文件顺序）
VT_QI = 0
VT_RELEASE = 2
IDXGIOBJECT_GET_PARENT = 6
IDXGIDEVICE_GET_PARENT = 6
IDXGISWAPCHAIN_PRESENT = 8
IDXGISWAPCHAIN_GET_BUFFER = 9
IDXGIFACTORY2_CREATE_SWAPCHAIN_FOR_COMPOSITION = 24
ID3D11CONTEXT_UPDATE_SUBRESOURCE = 48
IDCOMPOSITIONDEVICE_COMMIT = 3
IDCOMPOSITIONDEVICE_CREATE_TARGET_FOR_HWND = 6
IDCOMPOSITIONDEVICE_CREATE_VISUAL = 7
IDCOMPOSITIONTARGET_SET_ROOT = 3
IDCOMPOSITIONVISUAL_SET_CONTENT = 15

HRESULT = ctypes.c_long
PTR = ctypes.c_void_p


class DXUnavailable(RuntimeError):
    """DirectComposition 初始化失败；调用方应回退到 tkinter。"""


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _iid(text: str) -> GUID:
    parts = text.strip("{}").split("-")
    tail = bytes.fromhex(parts[3] + parts[4])
    return GUID(
        int(parts[0], 16), int(parts[1], 16), int(parts[2], 16),
        (ctypes.c_ubyte * 8)(*tail),
    )


IID_IDXGIDEVICE = _iid("77db970f-6276-48ba-ba28-070143b4392c")  # IDXGIDevice1
IID_IDXGIADAPTER = _iid("2411e7e1-12ac-4ccf-bd14-9798e8534dc0")
IID_IDXGIFACTORY2 = _iid("50c83a1c-e072-4c48-87b0-3630fa36a6d0")
# 注意：GetBuffer 必须传 ID3D11Resource 的 IID；
# ID3D11Texture2D 的 6f15aaf2-d208-4e89-9ab4-535489d9bc91 会返回 E_NOINTERFACE。
IID_ID3D11RESOURCE = _iid("dc8e63f3-d12b-4952-b47b-5e45026a862d")
IID_IDCOMPOSITIONDEVICE = _iid("c37ea93a-e7aa-450d-b16f-9746cb0407f3")


class DXGI_SWAP_CHAIN_DESC1(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("Format", ctypes.c_uint),
        ("Stereo", ctypes.c_int),
        ("SampleCount", ctypes.c_uint),
        ("SampleQuality", ctypes.c_uint),
        ("BufferUsage", ctypes.c_uint),
        ("BufferCount", ctypes.c_uint),
        ("Scaling", ctypes.c_uint),
        ("SwapEffect", ctypes.c_uint),
        ("AlphaMode", ctypes.c_uint),
        ("Flags", ctypes.c_uint),
    ]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", PTR),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_size_t),
        ("time", ctypes.c_ulong),
        ("pt", ctypes.c_long * 2),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", ctypes.c_uint),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", PTR),
        ("hIcon", PTR),
        ("hCursor", PTR),
        ("hbrBackground", PTR),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
    ]


# ---------------------------------------------------------------- 纯逻辑
class Rect(NamedTuple):
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px < self.right and self.y <= py < self.bottom


def compute_layout(
    width: int = WINDOW_W,
    candidates: Optional[Sequence[dict]] = None,
    chosen: Optional[Sequence[str]] = None,
    manual_name: str = "",
    all_names: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """根据状态计算所有可绘制/可命中的矩形，不依赖任何窗口或图形 API。"""
    rows = list(candidates or [])[:MAX_CARDS]
    names = list(all_names or [])
    y = TITLE_H

    status = Rect(MARGIN_X, y + 8, width - 2 * MARGIN_X, 20)
    y += STATUS_H
    champion = Rect(MARGIN_X, y + 4, width - 2 * MARGIN_X, 26)
    y += CHAMPION_H

    cards: List[Dict[str, Any]] = []
    for index, row in enumerate(rows):
        card = Rect(CARD_X, y, width - 2 * CARD_X, CARD_H)
        pick = Rect(card.right - 96, card.y + 8, 88, 26)
        badge = Rect(card.right - 60, card.y + 42, 52, 22)
        reason = Rect(card.x + 10, card.y + 42, card.w - 80, 28)
        cards.append({
            "name": str(row.get("name", "")),
            "row": row,
            "card": card,
            "rank": Rect(card.x + 8, card.y + 8, 28, 24),
            "name_rect": Rect(card.x + 38, card.y + 8, card.w - 144, 24),
            "badge": badge,
            "pick": pick,
            "reason": reason,
        })
        y += CARD_H + CARD_GAP
    if cards:
        y -= CARD_GAP

    chosen_rect = Rect(MARGIN_X, y + 6, width - 2 * MARGIN_X, 28)
    y += CHOSEN_H
    manual_prev = Rect(MARGIN_X, y + 6, 28, 28)
    manual_value = Rect(manual_prev.right + 6, y + 6, width - 200, 28)
    manual_next = Rect(manual_value.right + 6, y + 6, 28, 28)
    manual_confirm = Rect(width - 96, y + 6, 84, 28)
    y += MANUAL_H

    return {
        "width": width,
        "title": Rect(0, 0, width, TITLE_H),
        "minimize": Rect(width - 72, 3, 28, 24),
        "close": Rect(width - 38, 3, 28, 24),
        "status": status,
        "champion": champion,
        "cards": cards,
        "chosen": chosen_rect,
        "manual_prev": manual_prev,
        "manual_value": manual_value,
        "manual_next": manual_next,
        "manual_confirm": manual_confirm,
        "manual_name": str(manual_name or (names[0] if names else "")),
        "chosen_names": list(chosen or []),
        "all_names": names,
        "content_bottom": y,
    }


def bitmap_size(layout: dict) -> Tuple[int, int]:
    """PIL 位图尺寸：由内容底边推导，限制在窗口范围内。"""
    width = int(layout["width"])
    bottom = max(
        layout["content_bottom"],
        layout["manual_confirm"].bottom,
        layout["chosen"].bottom,
    )
    height = max(MIN_CONTENT_H, bottom + BOTTOM_PAD)
    return width, min(WINDOW_H, height)


def hit_test(layout: dict, x: int, y: int) -> Optional[Tuple[str, Any]]:
    """把客户区坐标映射为动作；返回 (kind, payload) 或 None。"""
    if layout["close"].contains(x, y):
        return "close", None
    if layout["minimize"].contains(x, y):
        return "minimize", None
    if layout["manual_confirm"].contains(x, y):
        return "manual_confirm", layout["manual_name"]
    if layout["manual_next"].contains(x, y):
        return "manual_next", None
    if layout["manual_prev"].contains(x, y):
        return "manual_prev", None
    for card in layout["cards"]:
        if card["pick"].contains(x, y):
            return "pick", card["name"]
    if layout["title"].contains(x, y):
        return "title", None
    return None


# ---------------------------------------------------------------- PIL 渲染
@lru_cache(maxsize=None)
def _font(size: int, bold: bool = False):
    candidates = []
    if bold:
        candidates.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "msyhbd.ttc"))
    candidates.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "msyh.ttc"))
    candidates.append(os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "simhei.ttf"))
    for path in candidates:
        try:
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
        except Exception:
            continue
    raise DXUnavailable("找不到中文字体 msyh.ttc / simhei.ttf")


def _rgb(value: Any, default: str = "#8c8c8c") -> Tuple[int, int, int]:
    text = str(value or default)
    if not text.startswith("#"):
        text = default
    try:
        return tuple(int(text[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore
    except (ValueError, IndexError):
        return tuple(int(default[i:i + 2], 16) for i in (1, 3, 5))  # type: ignore


def _wrap(text: str, limit: int = 20) -> str:
    return "\n".join(text[i:i + limit] for i in range(0, len(text), limit)) or " "


def render_frame(state: dict, layout: dict) -> Image.Image:
    """用 PIL 渲染固定的 380x460 RGBA 帧；整幅背景不透明（alpha=255）。"""
    width = int(layout["width"])
    image = Image.new("RGBA", (width, WINDOW_H), _rgb(BG) + (255,))
    draw = ImageDraw.Draw(image)

    draw.rectangle([0, 0, width, TITLE_H], fill=_rgb(TITLE_BG) + (255,))
    draw.text(
        (10, 7), "海克斯大乱斗 · 识别助手",
        font=_font(13, True), fill=_rgb(TEXT) + (255,),
    )
    for rect, label, color in (
        (layout["minimize"], "—", SUBTEXT),
        (layout["close"], "×", "#ff7a7a"),
    ):
        draw.rounded_rectangle(
            [rect.x, rect.y, rect.right, rect.bottom], radius=4,
            fill=(42, 49, 64, 255),
        )
        fnt = _font(13)
        tw = draw.textlength(label, font=fnt)
        draw.text(
            (rect.x + (rect.w - tw) / 2, rect.y + 2), label,
            font=fnt, fill=_rgb(color) + (255,),
        )

    status = state.get("status") or "等待对局"
    draw.text(
        (layout["status"].x, layout["status"].y), str(status),
        font=_font(12), fill=_rgb(STATUS_COLOR) + (255,),
    )
    champion = state.get("champion") or "—"
    draw.text(
        (layout["champion"].x, layout["champion"].y),
        "当前英雄：{}".format(champion),
        font=_font(15, True), fill=_rgb(TEXT) + (255,),
    )

    for card in layout["cards"]:
        rect = card["card"]
        draw.rounded_rectangle(
            [rect.x, rect.y, rect.right, rect.bottom], radius=8,
            fill=_rgb(PANEL) + (255,), outline=(58, 68, 88, 255), width=1,
        )
        row = card["row"]
        draw.text(
            (card["rank"].x, card["rank"].y), "{}.".format(row.get("rank", 1)),
            font=_font(13, True), fill=_rgb(GOLD) + (255,),
        )
        draw.text(
            (card["name_rect"].x, card["name_rect"].y), card["name"],
            font=_font(14, True), fill=_rgb(TEXT) + (255,),
        )
        badge = card["badge"]
        draw.rounded_rectangle(
            [badge.x, badge.y, badge.right, badge.bottom], radius=4,
            fill=_rgb(row.get("badge_color")) + (255,),
        )
        grade = str(row.get("grade", ""))
        fnt = _font(12, True)
        draw.text(
            (badge.x + (badge.w - draw.textlength(grade, font=fnt)) / 2, badge.y + 2),
            grade, font=fnt, fill=(16, 19, 24, 255),
        )
        pick = card["pick"]
        draw.rounded_rectangle(
            [pick.x, pick.y, pick.right, pick.bottom], radius=5,
            fill=_rgb(PICK_BG) + (255,),
        )
        fnt = _font(12, True)
        label = "我选了这个"
        draw.text(
            (pick.x + (pick.w - draw.textlength(label, font=fnt)) / 2, pick.y + 3),
            label, font=fnt, fill=(255, 255, 255, 255),
        )
        reason = card["reason"]
        draw.multiline_text(
            (reason.x, reason.y), _wrap(str(row.get("reason", "")), 19),
            font=_font(11), fill=_rgb(SUBTEXT) + (255,), spacing=2,
        )

    chosen = layout["chosen_names"]
    draw.text(
        (layout["chosen"].x, layout["chosen"].y),
        "已选：" + ("、".join(chosen) if chosen else "无"),
        font=_font(12), fill=_rgb(SUBTEXT) + (255,),
    )
    for rect, label, color in (
        (layout["manual_prev"], "?", TEXT),
        (layout["manual_next"], "?", TEXT),
        (layout["manual_confirm"], "手动修正", TEXT),
    ):
        draw.rounded_rectangle(
            [rect.x, rect.y, rect.right, rect.bottom], radius=5,
            fill=(42, 49, 64, 255),
        )
        fnt = _font(12)
        draw.text(
            (rect.x + (rect.w - draw.textlength(label, font=fnt)) / 2, rect.y + 5),
            label, font=fnt, fill=_rgb(color) + (255,),
        )
    draw.text(
        (layout["manual_value"].x + 4, layout["manual_value"].y + 5),
        layout["manual_name"] or "—", font=_font(12), fill=_rgb(TEXT) + (255,),
    )
    return image


# ---------------------------------------------------------------- COM 工具
def _call(com_ptr, index: int, restype, argtypes: Sequence, *args):
    """调用 COM vtable 方法；空指针或空槽位立即抛 DXUnavailable。"""
    if not com_ptr:
        raise DXUnavailable("COM 对象指针为空（槽 {}）".format(index))
    vtable = ctypes.cast(com_ptr, ctypes.POINTER(ctypes.POINTER(PTR))).contents
    address = vtable[index]
    if not address:
        raise DXUnavailable("COM 方法槽 {} 为空".format(index))
    prototype = ctypes.WINFUNCTYPE(restype, PTR, *argtypes)
    return prototype(address)(com_ptr, *args)


def _check(hr: int, what: str) -> int:
    if hr < 0:
        raise DXUnavailable("{} 失败：HRESULT=0x{:08X}".format(what, hr & 0xFFFFFFFF))
    return hr


def _query(com_ptr, target_iid: GUID) -> PTR:
    out = PTR()
    hr = _call(com_ptr, VT_QI, HRESULT, [ctypes.POINTER(GUID), ctypes.POINTER(PTR)],
               ctypes.byref(target_iid), ctypes.byref(out))
    _check(hr, "QueryInterface")
    return out


def _release(com_ptr) -> None:
    if com_ptr:
        try:
            _call(com_ptr, VT_RELEASE, ctypes.c_ulong, [])
        except Exception:
            pass


def _user32():
    """返回已声明完整函数签名的 user32；64 位下避免 HWND/LPARAM 被截断。"""
    user32 = ctypes.windll.user32
    if getattr(user32, "_hextech_configured", False):
        return user32
    signatures = {
        "PostMessageW": ([PTR, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t], ctypes.c_bool),
        "PostQuitMessage": ([ctypes.c_int], None),
        "DestroyWindow": ([PTR], ctypes.c_bool),
        "ShowWindow": ([PTR, ctypes.c_int], ctypes.c_bool),
        "UpdateWindow": ([PTR], ctypes.c_bool),
        "SetCapture": ([PTR], PTR),
        "ReleaseCapture": ([], ctypes.c_bool),
        "GetWindowRect": ([PTR, ctypes.POINTER(RECT)], ctypes.c_bool),
        "SetWindowPos": ([PTR, PTR, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_uint], ctypes.c_bool),
        "PeekMessageW": ([ctypes.POINTER(MSG), PTR, ctypes.c_uint,
                          ctypes.c_uint, ctypes.c_uint], ctypes.c_bool),
        "TranslateMessage": ([ctypes.POINTER(MSG)], ctypes.c_int),
        "DispatchMessageW": ([ctypes.POINTER(MSG)], ctypes.c_ssize_t),
        "DefWindowProcW": ([PTR, ctypes.c_uint, ctypes.c_size_t,
                            ctypes.c_size_t], ctypes.c_ssize_t),
        "GetSystemMetrics": ([ctypes.c_int], ctypes.c_int),
        "RegisterClassW": ([ctypes.POINTER(WNDCLASSW)], ctypes.c_ushort),
        "CreateWindowExW": ([PTR, ctypes.c_wchar_p, ctypes.c_wchar_p, PTR,
                             ctypes.c_int, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, PTR, PTR, PTR, PTR], PTR),
    }
    for name, (argtypes, restype) in signatures.items():
        function = getattr(user32, name)
        function.argtypes = argtypes
        function.restype = restype
    user32._hextech_configured = True
    return user32


class Overlay:
    """DirectComposition 悬浮窗；接口与 overlay.py 的 Overlay 一致。"""

    def __init__(self, title: str = "海克斯大乱斗 · 识别助手"):
        if os.name != "nt":
            raise DXUnavailable("DirectComposition 仅支持 Windows")
        enable_dpi_awareness()  # 必须在创建窗口前调用

        self.title = title
        # app.py 的退出回调调用 overlay.root.destroy()；DX 无 tk root，自引用兼容。
        self.root = self

        self.updates: queue.Queue = queue.Queue()
        self.callbacks: queue.Queue = queue.Queue()
        self.visible = True
        self.stop_event = threading.Event()
        self._ready = threading.Event()
        self._first_present = threading.Event()
        self._dirty = threading.Event()
        self._dirty.set()
        self._start_event = threading.Event()
        self._lock = threading.Lock()
        self._state: Dict[str, Any] = {
            "status": "等待对局", "champion": "—", "candidates": [],
            "chosen": [], "all_names": [], "pending": [],
        }
        self._manual_index = -1
        self._pos: Optional[Tuple[int, int]] = None
        self._drag_origin: Optional[Tuple[int, int]] = None
        self._dragging = False

        # 由 app.py 注入，与 overlay.py 完全一致
        self.on_pick: Optional[Any] = None
        self.on_manual: Optional[Any] = None
        self.on_exit: Optional[Any] = None
        self.on_force: Optional[Any] = None
        self.on_toggle: Optional[Any] = None

        self.hwnd: Optional[int] = None
        self._gui_thread: Optional[threading.Thread] = None
        self._wndproc_ref = None
        self._com_objects: List[int] = []
        self._render_buffer = None
        self.init_report: Dict[str, Any] = {
            "window": False, "device": False, "swapchain": False,
            "dcomp": False, "present": False,
            "driver_type": None, "feature_level": None,
            "swapchain_factory": None, "swapchain_alpha_mode": None,
        }
        self.init_error: Optional[str] = None

        self.all_names: List[str] = []  # 与 overlay.py 的公开属性保持一致
        self.hotkeys = HotkeyManager(self.callbacks.put)
        self.hotkeys._f8 = self._force
        self.hotkeys._f9 = self.toggle

        # GUI 线程在构造中完成全部 COM 初始化；构造失败即由 app.py 回退 tk。
        self._gui_thread = threading.Thread(target=self._gui_loop, daemon=True)
        self._gui_thread.start()
        if not self._ready.wait(6.0):
            self.stop()
            raise DXUnavailable("DirectComposition 窗口初始化超时")
        if self.init_error:
            self.stop()
            raise DXUnavailable(self.init_error)

    # ---------- 对外接口（与 overlay.py 对齐）----------
    def post(self, payload: dict) -> None:
        self.updates.put(payload)

    def run(self) -> None:
        self.hotkeys.start()
        self._start_event.set()  # 放开 GUI 线程进入消息循环

        while not self.stop_event.is_set() and self._gui_thread.is_alive():
            try:
                while True:
                    self._apply(self.updates.get_nowait())
                    self._mark_dirty()
            except queue.Empty:
                pass
            try:
                while True:
                    callback = self.callbacks.get_nowait()
                    try:
                        callback()
                    except Exception:
                        pass
            except queue.Empty:
                pass
            self.stop_event.wait(0.05)

        if self._gui_thread is not None and self._gui_thread.is_alive():
            self._gui_thread.join(timeout=3.0)
        self.hotkeys.stop()

    def stop(self) -> None:
        self.stop_event.set()
        if self.hwnd:
            try:
                _user32().PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass

    def destroy(self) -> None:
        self.stop()

    def toggle(self) -> None:
        self.visible = not self.visible
        if self.hwnd:
            try:
                _user32().ShowWindow(self.hwnd, 4 if self.visible else 0)
            except Exception:
                pass
        if self.on_toggle:
            self.on_toggle()

    def _minimize(self) -> None:
        self.visible = False
        if self.hwnd:
            try:
                _user32().ShowWindow(self.hwnd, 0)
            except Exception:
                pass

    def _force(self) -> None:
        if self.on_force:
            self.on_force()

    def _pick(self, name: str) -> None:
        if self.on_pick:
            self.on_pick(name)

    def _exit(self) -> None:
        """关闭按钮：先通知 app.py 停掉 monitor，再退出消息循环。"""
        if self.on_exit:
            self.on_exit()
        else:
            self.stop()

    # ---------- 状态 ----------
    def _apply(self, payload: dict) -> None:
        with self._lock:
            if "status" in payload:
                self._state["status"] = str(payload["status"])
            if "champion" in payload:
                self._state["champion"] = str(payload["champion"] or "—")
            if "chosen" in payload:
                self._state["chosen"] = list(payload["chosen"] or [])
            if "all_names" in payload:
                names = list(payload["all_names"] or [])
                if names != self.all_names:
                    self.all_names = names
                    self._state["all_names"] = names
                    self._manual_index = -1
            if "candidates" in payload:
                self._state["candidates"] = list(payload["candidates"] or [])
            if "pending" in payload and payload["pending"]:
                self._state["status"] = "卡片已消失 · 请确认本轮所选：{}".format(payload["pending"])

    def _snapshot(self) -> Tuple[dict, dict]:
        with self._lock:
            state = {key: list(value) if isinstance(value, list) else value
                     for key, value in self._state.items()}
            names = state["all_names"]
            index = self._manual_index
        manual_name = names[index] if 0 <= index < len(names) else (names[0] if names else "")
        layout = compute_layout(
            WINDOW_W, state["candidates"], state["chosen"], manual_name, names
        )
        return state, layout

    def _cycle_manual(self, step: int) -> None:
        with self._lock:
            names = self._state["all_names"]
            if not names:
                return
            self._manual_index = (self._manual_index + step) % len(names)

    # ---------- GUI 线程 ----------
    def _gui_loop(self) -> None:
        interlocked = False
        try:
            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx.argtypes = [PTR, ctypes.c_uint]
            ole32.CoInitializeEx.restype = HRESULT
            _check(ole32.CoInitializeEx(None, 0x2), "CoInitializeEx")
            interlocked = True

            user32 = _user32()
            kernel32 = ctypes.windll.kernel32
            self._setup_wndproc(user32, kernel32)
            self._create_window(user32, kernel32)
            self.init_report["window"] = True

            d3d11 = ctypes.WinDLL("d3d11")
            dcomp = ctypes.WinDLL("dcomp")
            device, context, driver_type, feature_level = self._create_d3d_device(d3d11)
            self._com_objects.extend([device, context])
            self.init_report["device"] = True
            self.init_report["driver_type"] = driver_type
            self.init_report["feature_level"] = feature_level

            dxgi_device = _query(device, IID_IDXGIDEVICE)
            # IDXGIDevice1 -> IDXGIAdapter -> IDXGIFactory2 必须分两步 GetParent。
            # 直接向 device 要 factory 会返回 E_NOINTERFACE；两步的槽位都是 6。
            adapter = PTR()
            hr = _call(dxgi_device, IDXGIDEVICE_GET_PARENT, HRESULT,
                       [ctypes.POINTER(GUID), ctypes.POINTER(PTR)],
                       ctypes.byref(IID_IDXGIADAPTER), ctypes.byref(adapter))
            _check(hr, "IDXGIDevice1.GetParent(adapter)")
            factory = PTR()
            hr = _call(adapter, IDXGIOBJECT_GET_PARENT, HRESULT,
                       [ctypes.POINTER(GUID), ctypes.POINTER(PTR)],
                       ctypes.byref(IID_IDXGIFACTORY2), ctypes.byref(factory))
            _check(hr, "IDXGIAdapter.GetParent(factory2)")
            self._com_objects.extend([dxgi_device, adapter, factory])

            try:
                # pDevice 必须是 D3D11 device 本身；传 IDXGIDevice1 会触发
                # CreateSwapChainForComposition 的 DXGI_ERROR_INVALID_CALL。
                swapchain = self._create_swapchain(factory, device)
                self.init_report["swapchain_factory"] = "device_parent"
            except DXUnavailable:
                # 回退：用 CreateDXGIFactory2 直接新建 factory，再重试一次。
                fallback_factory = self._create_factory2_direct()
                self._com_objects.append(fallback_factory)
                swapchain = self._create_swapchain(fallback_factory, device)
                self.init_report["swapchain_factory"] = "direct_factory2"
            self._com_objects.append(swapchain)
            self.init_report["swapchain"] = True

            visual, target, dcomp_device = self._create_composition(dcomp, swapchain, dxgi_device)
            self._com_objects.extend([visual, target, dcomp_device])
            self.init_report["dcomp"] = True

            user32.ShowWindow(self.hwnd, 4)
            user32.UpdateWindow(self.hwnd)
            self._ready.set()

            while not self._start_event.is_set() and not self.stop_event.is_set():
                time.sleep(0.02)
            if not self.stop_event.is_set():
                self._message_loop(user32, context, swapchain, dcomp_device)
        except Exception as exc:
            self.init_error = "{}: {}".format(type(exc).__name__, exc)
            self._ready.set()
        finally:
            if self.hwnd:
                try:
                    _user32().DestroyWindow(self.hwnd)
                except Exception:
                    pass
            for com_ptr in reversed(self._com_objects):
                _release(com_ptr)
            self._com_objects.clear()
            if interlocked:
                try:
                    ctypes.windll.ole32.CoUninitialize()
                except Exception:
                    pass

    def _setup_wndproc(self, user32, kernel32) -> None:
        wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, PTR, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t
        )

        def wndproc(hwnd, message, wparam, lparam):
            if message == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            if message == WM_CLOSE:
                self.callbacks.put(self._exit)
                return 0
            if message == WM_NCHITTEST:
                return HTCLIENT
            if message == WM_LBUTTONDOWN:
                x = ctypes.c_short(lparam & 0xFFFF).value
                y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                _, layout = self._snapshot()
                action = hit_test(layout, x, y)
                if action:
                    kind, payload = action
                    if kind == "title":
                        self._dragging = True
                        self._drag_origin = (x, y)
                        user32.SetCapture(hwnd)
                    elif kind == "close":
                        self.callbacks.put(self._exit)
                    elif kind == "minimize":
                        self._minimize()
                    elif kind == "pick":
                        self.callbacks.put(lambda name=payload: self._pick(name))
                    elif kind in ("manual_prev", "manual_next"):
                        self._cycle_manual(-1 if kind == "manual_prev" else 1)
                    elif kind == "manual_confirm":
                        self.callbacks.put(
                            lambda name=payload: self.on_manual(name) if self.on_manual else None
                        )
                return 0
            if message == WM_MOUSEMOVE and self._dragging and self._drag_origin:
                x = ctypes.c_short(lparam & 0xFFFF).value
                y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                ox, oy = self._drag_origin
                rect = RECT()
                user32.GetWindowRect.argtypes = [PTR, ctypes.POINTER(RECT)]
                user32.GetWindowRect(hwnd, ctypes.byref(rect))
                new_x, new_y = rect.left + x - ox, rect.top + y - oy
                user32.SetWindowPos(hwnd, None, new_x, new_y, 0, 0,
                                    SWP_NOSIZE | SWP_NOACTIVATE)
                self._pos = (new_x, new_y)
                return 0
            if message == WM_LBUTTONUP and self._dragging:
                self._dragging = False
                user32.ReleaseCapture()
                return 0
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        self._wndproc_ref = wndproc_type(wndproc)  # 保持回调存活
        kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetModuleHandleW.restype = PTR
        hinstance = kernel32.GetModuleHandleW(None)
        user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
        user32.RegisterClassW.restype = ctypes.c_ushort
        wc = WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, PTR)
        wc.hInstance = hinstance
        wc.lpszClassName = "HexTechOverlayDX"
        # 类已注册时 RegisterClassW 返回 0；CreateWindowExW 仍可用该类创建窗口。
        user32.RegisterClassW(ctypes.byref(wc))

    def _create_window(self, user32, kernel32) -> None:
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        screen_w = user32.GetSystemMetrics(SM_CXSCREEN)
        screen_h = user32.GetSystemMetrics(SM_CYSCREEN)
        x, y = clamp_to_screen(screen_w - WINDOW_W - 12, 12, WINDOW_W, WINDOW_H,
                               screen_w, screen_h)
        self._pos = (x, y)
        user32.CreateWindowExW.argtypes = [
            PTR, ctypes.c_wchar_p, ctypes.c_wchar_p, PTR,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            PTR, PTR, PTR, PTR,
        ]
        user32.CreateWindowExW.restype = PTR
        exstyle = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOREDIRECTIONBITMAP | 0x08000000
        hwnd = None
        try:
            cib = user32.CreateWindowInBand
            cib.argtypes = [PTR, ctypes.c_wchar_p, ctypes.c_wchar_p, PTR,
                            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            PTR, PTR, PTR, PTR, ctypes.c_uint]
            cib.restype = PTR
            hwnd = cib(exstyle, "HexTechOverlayDX", self.title, WS_POPUP,
                       x, y, WINDOW_W, WINDOW_H, None, None,
                       kernel32.GetModuleHandleW(None), None, 1)
        except Exception:
            hwnd = None
        if not hwnd:
            hwnd = user32.CreateWindowExW(
                exstyle, "HexTechOverlayDX", self.title, WS_POPUP,
                x, y, WINDOW_W, WINDOW_H, None, None,
                kernel32.GetModuleHandleW(None), None,
            )
        if not hwnd:
            raise DXUnavailable("CreateWindowExW 失败")
        self.hwnd = hwnd

    def _create_d3d_device(self, d3d11):
        """返回 (device, context, driver_type, feature_level)。

        显式枚举 feature levels，先 HARDWARE 失败再 WARP；两者都失败抛 DXUnavailable。
        Flags 只带 BGRA_SUPPORT(0x20)，绝不附带 DEBUGGABLE(0x40)。
        """
        create = d3d11.D3D11CreateDevice
        create.argtypes = [
            PTR, ctypes.c_int, PTR, ctypes.c_uint,
            ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_uint,
            ctypes.POINTER(PTR), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(PTR),
        ]
        create.restype = HRESULT
        levels = (ctypes.c_int * len(D3D_FEATURE_LEVELS))(*D3D_FEATURE_LEVELS)
        failures = []
        for driver_type in (D3D_DRIVER_TYPE_HARDWARE, D3D_DRIVER_TYPE_WARP):
            device, context, level = PTR(), PTR(), ctypes.c_int()
            hr = create(None, driver_type, None,
                        D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                        levels, len(D3D_FEATURE_LEVELS),
                        D3D11_SDK_VERSION,
                        ctypes.byref(device), ctypes.byref(level), ctypes.byref(context))
            if hr >= 0:
                return device, context, driver_type, level.value
            failures.append("{} 0x{:08X}".format(
                _D3D_DRIVER_NAMES[driver_type], hr & 0xFFFFFFFF))
        raise DXUnavailable("D3D11CreateDevice 全部失败：" + "; ".join(failures))

    def _create_factory2_direct(self) -> PTR:
        """用 CreateDXGIFactory2 直接创建 IDXGIFactory2，作为 swapchain 回退工厂。"""
        dxgi = ctypes.WinDLL("dxgi")
        create = dxgi.CreateDXGIFactory2
        create.argtypes = [ctypes.c_uint, ctypes.POINTER(GUID), ctypes.POINTER(PTR)]
        create.restype = HRESULT
        factory = PTR()
        _check(create(0, ctypes.byref(IID_IDXGIFACTORY2), ctypes.byref(factory)),
               "CreateDXGIFactory2")
        return factory

    def _create_swapchain(self, factory, device) -> PTR:
        """创建 composition swapchain；AlphaMode 先 PREMULTIPLIED 再 IGNORE。"""
        desc = DXGI_SWAP_CHAIN_DESC1()
        desc.Width, desc.Height = WINDOW_W, WINDOW_H
        desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM
        desc.SampleCount = 1
        desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT
        desc.BufferCount = 2
        desc.Scaling = DXGI_SCALING_STRETCH
        desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL
        # WARP 设备（feature level 11_1）下 CreateSwapChainForComposition 只接受
        # IGNORE(3)，PREMULTIPLIED(2) 会返回 DXGI_ERROR_INVALID_CALL；先试 PREMULTIPLIED。
        swapchain = PTR()
        for alpha_mode in (DXGI_ALPHA_MODE_PREMULTIPLIED, DXGI_ALPHA_MODE_IGNORE):
            desc.AlphaMode = alpha_mode
            hr = _call(factory, IDXGIFACTORY2_CREATE_SWAPCHAIN_FOR_COMPOSITION, HRESULT,
                       [PTR, ctypes.POINTER(DXGI_SWAP_CHAIN_DESC1), PTR, ctypes.POINTER(PTR)],
                       device, ctypes.byref(desc), None, ctypes.byref(swapchain))
            if hr >= 0:
                self.init_report["swapchain_alpha_mode"] = alpha_mode
                break
        else:
            _check(hr, "CreateSwapChainForComposition")
        return swapchain

    def _create_composition(self, dcomp, swapchain, dxgi_device):
        create = dcomp.DCompositionCreateDevice
        create.argtypes = [PTR, ctypes.POINTER(GUID), ctypes.POINTER(PTR)]
        create.restype = HRESULT
        device = PTR()
        # 必须与创建 swapchain 的 DXGI 设备一致，否则 SetContent(swapchain) 可能被拒绝。
        _check(create(dxgi_device, ctypes.byref(IID_IDCOMPOSITIONDEVICE), ctypes.byref(device)),
               "DCompositionCreateDevice")
        target = PTR()
        hr = _call(device, IDCOMPOSITIONDEVICE_CREATE_TARGET_FOR_HWND, HRESULT,
                   [PTR, ctypes.c_int, ctypes.POINTER(PTR)],
                   self.hwnd, 1, ctypes.byref(target))
        _check(hr, "CreateTargetForHwnd")
        visual = PTR()
        hr = _call(device, IDCOMPOSITIONDEVICE_CREATE_VISUAL, HRESULT,
                   [ctypes.POINTER(PTR)], ctypes.byref(visual))
        _check(hr, "CreateVisual")
        _check(_call(visual, IDCOMPOSITIONVISUAL_SET_CONTENT, HRESULT, [PTR], swapchain),
               "IDCompositionVisual.SetContent")
        hr = _call(target, IDCOMPOSITIONTARGET_SET_ROOT, HRESULT, [PTR], visual)
        _check(hr, "IDCompositionTarget.SetRoot")
        _check(_call(device, IDCOMPOSITIONDEVICE_COMMIT, HRESULT, []), "Commit")
        return visual, target, device

    def _message_loop(self, user32, context, swapchain, dcomp_device) -> None:
        user32.PeekMessageW.argtypes = [ctypes.POINTER(MSG), PTR, ctypes.c_uint,
                                        ctypes.c_uint, ctypes.c_uint]
        user32.PeekMessageW.restype = ctypes.c_bool
        user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        user32.SetWindowPos.argtypes = [PTR, PTR, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_uint]

        msg = MSG()
        next_topmost = time.monotonic() + TOPMOST_INTERVAL_MS / 1000.0
        dirty = True
        while not self.stop_event.is_set():
            if user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == WM_QUIT:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
                if msg.message in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP):
                    dirty = True
                continue

            now = time.monotonic()
            if now >= next_topmost:
                # 每 2 秒重新置顶，只置顶、不抢焦点。
                user32.SetWindowPos(self.hwnd, PTR(HWND_TOPMOST), 0, 0, 0, 0,
                                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
                next_topmost = now + TOPMOST_INTERVAL_MS / 1000.0

            # 主线程 post 的状态变化通过 _dirty 通知渲染。
            if self._take_dirty():
                dirty = True
            if dirty and self.visible:
                try:
                    self._render(context, swapchain, dcomp_device)
                    dirty = False
                except Exception as exc:
                    # 渲染失败不能终止消息循环，否则窗口会卡死；记录到 init_error。
                    self.init_error = "{}: {}".format(type(exc).__name__, exc)
                    time.sleep(0.1)
            else:
                time.sleep(0.01)

    def _take_dirty(self) -> bool:
        if self._dirty.is_set():
            self._dirty.clear()
            return True
        return False

    def _mark_dirty(self) -> None:
        self._dirty.set()

    def _render(self, context, swapchain, dcomp_device) -> None:
        state, layout = self._snapshot()
        image = render_frame(state, layout)
        # Pillow 不支持直接 convert("BGRA")：先转 RGBA，再重排为 (B,G,R,A)。
        r, g, b, a = image.convert("RGBA").split()
        bgra = Image.merge("RGBA", (b, g, r, a))
        buffer = ctypes.create_string_buffer(bgra.tobytes())
        self._render_buffer = buffer  # 保留引用到下一帧，避免异步读取时内存回收

        # flip-sequential 双缓冲会交换后台缓冲，必须每帧重新 GetBuffer(0)。
        backbuffer = PTR()
        hr = _call(swapchain, IDXGISWAPCHAIN_GET_BUFFER, HRESULT,
                   [ctypes.c_uint, ctypes.POINTER(GUID), ctypes.POINTER(PTR)],
                   0, ctypes.byref(IID_ID3D11RESOURCE), ctypes.byref(backbuffer))
        _check(hr, "IDXGISwapChain.GetBuffer(0)")
        try:
            _call(context, ID3D11CONTEXT_UPDATE_SUBRESOURCE, None,
                  [PTR, ctypes.c_uint, PTR, PTR, ctypes.c_uint, ctypes.c_uint],
                  backbuffer, 0, None, ctypes.cast(buffer, PTR), image.width * 4, 0)
            _check(_call(swapchain, IDXGISWAPCHAIN_PRESENT, HRESULT,
                         [ctypes.c_uint, ctypes.c_uint], 1, 0), "Present")
            _call(dcomp_device, IDCOMPOSITIONDEVICE_COMMIT, HRESULT, [])
            if not self._first_present.is_set():
                self._first_present.set()
                self.init_report["present"] = True
        finally:
            _release(backbuffer)


def _demo() -> int:
    """独立演示：显示三选一示例窗 10 秒后自动关闭，并汇报 COM 初始化结果。"""
    overlay = Overlay()
    overlay.post({
        "status": "已识别三选一",
        "champion": "盲僧",
        "candidates": [
            {"rank": 1, "name": "珠光护手", "grade": "S+", "score": 130.0,
             "reason": "盲僧适配 S+，前期强势，可配合进攻与爆发流",
             "badge_color": "#e5c158", "recommended": True},
            {"rank": 2, "name": "巨龙冲击", "grade": "A", "score": 96.0,
             "reason": "前期作战能力提升，适合强势开团",
             "badge_color": "#d4af37", "recommended": False},
            {"rank": 3, "name": "小蜜蜂！！！", "grade": "B", "score": 78.0,
             "reason": "偏娱乐向，收益不稳定",
             "badge_color": "#b0b0b0", "recommended": False},
        ],
        "chosen": ["质变：棱彩阶"],
        "all_names": ["珠光护手", "巨龙冲击", "小蜜蜂！！！", "质变：棱彩阶"],
        "pending": [],
    })
    threading.Timer(10.0, overlay.stop).start()
    try:
        overlay.run()
    except Exception as exc:
        print("[demo] 启动失败：{}".format(exc))
        return 1
    print("[demo] Win32 窗口：{}".format("成功" if overlay.init_report["window"] else "失败"))
    print("[demo] D3D11 设备：{}".format("成功" if overlay.init_report["device"] else "失败"))
    driver = overlay.init_report.get("driver_type")
    level = overlay.init_report.get("feature_level")
    print("[demo] D3D11 驱动类型：{}".format(
        "{} ({})".format(_D3D_DRIVER_NAMES[driver], driver)
        if driver in _D3D_DRIVER_NAMES else driver))
    print("[demo] D3D11 feature level：{}".format(
        "{} (0x{:04X})".format(_FEATURE_LEVEL_NAMES[level], level)
        if level in _FEATURE_LEVEL_NAMES else level))
    print("[demo] DXGI composition swapchain：{}".format(
        "成功 ({}x{}, 2 buffers)".format(WINDOW_W, WINDOW_H)
        if overlay.init_report["swapchain"] else "失败"))
    print("[demo] swapchain factory：{}".format(
        overlay.init_report.get("swapchain_factory") or "未创建"))
    alpha_mode = overlay.init_report.get("swapchain_alpha_mode")
    print("[demo] swapchain AlphaMode：{}".format(
        {DXGI_ALPHA_MODE_PREMULTIPLIED: "PREMULTIPLIED (2)",
         DXGI_ALPHA_MODE_IGNORE: "IGNORE (3)"}.get(alpha_mode, alpha_mode)))
    print("[demo] DirectComposition visual：{}".format(
        "成功" if overlay.init_report["dcomp"] else "失败"))
    print("[demo] 首帧 Present：{}".format("成功" if overlay.init_report["present"] else "失败"))
    if overlay.init_error:
        print("[demo] 错误信息：{}".format(overlay.init_error))
    ok = all(overlay.init_report.values())
    print("[demo] 结论：{}".format("全部创建成功" if ok else "存在失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    if "--demo" in sys.argv:
        raise SystemExit(_demo())
    print("用法：python overlay_dx.py --demo")
