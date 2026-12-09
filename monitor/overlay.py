# -*- coding: utf-8 -*-
"""悬浮窗：tkinter 置顶、无边框、可拖动、默认停靠右上角。

F8（手动识别一次）与 F9（显示/隐藏）通过 Windows RegisterHotKey 实现全局热键；
后台线程只把回调放入队列，由主线程 after 循环执行，避免跨线程操作 tkinter。
"""
from __future__ import annotations

import ctypes
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Callable, Dict, List, Optional, Sequence

VK_F8 = 0x77
VK_F9 = 0x78
WM_QUIT = 0x0012
PM_REMOVE = 0x0001

# Win32 置顶相关常量
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
TOPMOST_INTERVAL_MS = 2000

BG = "#12151c"
PANEL = "#1c2230"
TEXT = "#e8edf5"
SUBTEXT = "#9aa6b8"


def enable_dpi_awareness() -> bool:
    """进程启动时声明 DPI 感知，避免高 DPI 缩放下窗口坐标错位。

    必须在创建任何窗口（tk.Tk()）之前调用。Windows 10 1607+ 使用
    SetProcessDpiAwareness(2)（PER_MONITOR_AWARE），老系统回退到
    SetProcessDPIAware()。非 Windows 平台直接跳过。
    """
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False
    try:
        user32 = windll.user32
        user32.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        user32.SetProcessDpiAwareness.restype = ctypes.c_long
        return user32.SetProcessDpiAwareness(2) == 0
    except (AttributeError, OSError, ValueError):
        try:
            windll.user32.SetProcessDPIAware()
            return True
        except Exception:
            return False


def clamp_to_screen(x, y, width, height, screen_w, screen_h):
    """把窗口左上角 clamp 到主屏内，返回 (x, y)。"""
    if width > screen_w:
        width = screen_w
    if height > screen_h:
        height = screen_h
    x = max(0, min(int(x), screen_w - width))
    y = max(0, min(int(y), screen_h - height))
    return x, y


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_size_t),
        ("time", ctypes.c_ulong),
        ("pt", ctypes.c_long * 2),
    ]


class HotkeyManager:
    """Windows 全局热键管理；非 Windows 平台自动跳过。"""

    def __init__(self, dispatch: Callable[[Callable[[], None]], None]):
        self.dispatch = dispatch
        self.user32 = getattr(ctypes, "windll", None)
        self.user32 = self.user32.user32 if self.user32 else None
        self._thread: Optional[threading.Thread] = None
        self._running = False

    def start(self) -> None:
        if self.user32 is None or self._thread is not None:
            return
        u = self.user32
        u.RegisterHotKey.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_uint
        ]
        u.RegisterHotKey.restype = ctypes.c_bool
        u.PeekMessageW.argtypes = [
            ctypes.POINTER(_MSG), ctypes.c_void_p, ctypes.c_uint,
            ctypes.c_uint, ctypes.c_uint,
        ]
        u.PeekMessageW.restype = ctypes.c_bool
        u.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self.user32 is not None:
            try:
                self.user32.UnregisterHotKey(None, 1)
                self.user32.UnregisterHotKey(None, 2)
            except Exception:
                pass

    def _loop(self) -> None:
        u = self.user32
        try:
            u.RegisterHotKey(None, 1, 0, VK_F8)
            u.RegisterHotKey(None, 2, 0, VK_F9)
            msg = _MSG()
            while self._running:
                if u.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    if msg.message == WM_QUIT:
                        break
                    if msg.message == 0x0312:  # WM_HOTKEY
                        callback = self._f8 if msg.wParam == 1 else self._f9 if msg.wParam == 2 else None
                        if callback is not None:
                            self.dispatch(callback)
                    u.TranslateMessage(ctypes.byref(msg))
                    u.DispatchMessageW(ctypes.byref(msg))
                else:
                    time.sleep(0.03)
        except Exception:
            pass  # 热键注册失败不影响主功能

    def _f8(self) -> None:
        pass

    def _f9(self) -> None:
        pass


class Overlay:
    """置顶悬浮窗；外部通过 post(payload) 推送状态更新。"""

    def __init__(self, title: str = "海克斯大乱斗 · 识别助手"):
        enable_dpi_awareness()  # 必须在 tk.Tk() 之前，保证坐标单位一致
        self.root = tk.Tk()
        self.root.title(title)
        self.root.configure(bg=BG)
        self.root.overrideredirect(True)  # 无边框
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", 0.94)  # 深色半透明
        except Exception:
            pass

        self.updates: queue.Queue = queue.Queue()
        self.callbacks: queue.Queue = queue.Queue()
        self.visible = True
        self._drag_x = 0
        self._drag_y = 0

        # 由 app.py 注入
        self.on_pick: Optional[Callable[[str], None]] = None
        self.on_manual: Optional[Callable[[str], None]] = None
        self.on_exit: Optional[Callable[[], None]] = None
        self.on_force: Optional[Callable[[], None]] = None
        self.on_toggle: Optional[Callable[[], None]] = None

        self.all_names: List[str] = []
        self._build_ui()
        self._place_top_right()
        self.hotkeys = HotkeyManager(self.callbacks.put)
        self.hotkeys._f8 = self._force
        self.hotkeys._f9 = self.toggle

    # ---------- UI 构建 ----------
    def _build_ui(self) -> None:
        title_bar = tk.Frame(self.root, bg="#0d1016", height=30)
        title_bar.pack(fill="x", side="top")
        title_bar.pack_propagate(False)
        label = tk.Label(
            title_bar, text="海克斯大乱斗 · 识别助手", fg=TEXT, bg="#0d1016",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        label.pack(side="left", padx=10)
        tk.Button(
            title_bar, text="—", width=3, bg="#0d1016", fg=SUBTEXT,
            bd=0, activebackground="#2a3140", activeforeground=TEXT,
            command=self._minimize,
        ).pack(side="right", padx=2)
        tk.Button(
            title_bar, text="×", width=3, bg="#0d1016", fg="#ff7a7a",
            bd=0, activebackground="#2a3140", activeforeground="#ff4d4d",
            command=self._exit,
        ).pack(side="right", padx=4)
        for widget in (title_bar, label):
            widget.bind("<ButtonPress-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)

        self.status_var = tk.StringVar(value="等待对局")
        tk.Label(
            self.root, textvariable=self.status_var, fg="#7fd1ff", bg=BG,
            font=("Microsoft YaHei UI", 9), anchor="w",
        ).pack(fill="x", padx=12, pady=(8, 0))

        self.champion_var = tk.StringVar(value="当前英雄：—")
        tk.Label(
            self.root, textvariable=self.champion_var, fg=TEXT, bg=BG,
            font=("Microsoft YaHei UI", 12, "bold"), anchor="w",
        ).pack(fill="x", padx=12, pady=(4, 6))

        self.candidate_frame = tk.Frame(self.root, bg=BG)
        self.candidate_frame.pack(fill="x", padx=10)

        self.chosen_var = tk.StringVar(value="已选：无")
        tk.Label(
            self.root, textvariable=self.chosen_var, fg=SUBTEXT, bg=BG,
            font=("Microsoft YaHei UI", 9), anchor="w", wraplength=340, justify="left",
        ).pack(fill="x", padx=12, pady=(8, 2))

        manual_frame = tk.Frame(self.root, bg=BG)
        manual_frame.pack(fill="x", padx=10, pady=(2, 10))
        self.manual_var = tk.StringVar()
        self.manual_combo = ttk.Combobox(
            manual_frame, textvariable=self.manual_var, state="readonly", width=18
        )
        self.manual_combo.pack(side="left")
        tk.Button(
            manual_frame, text="手动修正", bg="#2a3140", fg=TEXT, bd=0,
            activebackground="#3a4356", activeforeground=TEXT,
            command=self._manual,
        ).pack(side="left", padx=6)

    def _place_top_right(self) -> None:
        # 先让窗口真正创建并完成布局，winfo_width/height 才是实际窗口宽高，
        # 否则会拿到默认值 1，导致按错误的宽度算出越界坐标。
        self.root.update_idletasks()
        self.root.update()
        width = self.root.winfo_width()
        height = self.root.winfo_height()
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        if width <= 1:
            width = 380
        if height <= 1:
            height = 300
        # x = 屏幕宽 - 实际窗口宽 - 12；y = 12；再 clamp 到屏幕内
        x, y = clamp_to_screen(
            screen_w - width - 12, 12, width, height, screen_w, screen_h
        )
        self.root.geometry("+{}+{}".format(x, y))

    def _reassert_topmost(self) -> None:
        """每 2 秒重新置顶一次，防止被游戏窗口压住；只置顶、不抢焦点。"""
        windll = getattr(ctypes, "windll", None)
        if windll is not None:
            try:
                user32 = windll.user32
                user32.SetWindowPos.argtypes = [
                    ctypes.c_void_p, ctypes.c_void_p,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_uint,
                ]
                user32.SetWindowPos.restype = ctypes.c_bool
                user32.SetWindowPos(
                    ctypes.c_void_p(self.root.winfo_id()),
                    ctypes.c_void_p(HWND_TOPMOST),
                    0, 0, 0, 0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                )
            except Exception:
                pass  # 置顶失败不影响主功能
        self.root.after(TOPMOST_INTERVAL_MS, self._reassert_topmost)

    # ---------- 拖动 / 按钮 ----------
    def _drag_start(self, event) -> None:
        self._drag_x = event.x
        self._drag_y = event.y

    def _drag_move(self, event) -> None:
        x = self.root.winfo_x() + event.x - self._drag_x
        y = self.root.winfo_y() + event.y - self._drag_y
        self.root.geometry("+{}+{}".format(x, y))

    def _minimize(self) -> None:
        self.visible = False
        self.root.withdraw()

    def _exit(self) -> None:
        if self.on_exit:
            self.on_exit()
        else:
            self.root.destroy()

    def toggle(self) -> None:
        self.visible = not self.visible
        if self.visible:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
        else:
            self.root.withdraw()
        if self.on_toggle:
            self.on_toggle()

    def _force(self) -> None:
        if self.on_force:
            self.on_force()

    def _pick(self, name: str) -> None:
        if self.on_pick:
            self.on_pick(name)

    def _manual(self) -> None:
        name = self.manual_var.get()
        if name and self.on_manual:
            self.on_manual(name)

    # ---------- 数据更新 ----------
    def post(self, payload: dict) -> None:
        self.updates.put(payload)

    def run(self) -> None:
        self.hotkeys.start()
        self._pump()
        self._reassert_topmost()  # 立即置顶一次，之后每 2 秒重复
        self.root.mainloop()

    def _pump(self) -> None:
        try:
            while True:
                self._apply(self.updates.get_nowait())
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
        self.root.after(120, self._pump)

    def _apply(self, payload: dict) -> None:
        if "status" in payload:
            self.status_var.set(str(payload["status"]))
        if "champion" in payload:
            self.champion_var.set("当前英雄：{}".format(payload["champion"] or "—"))
        if "chosen" in payload:
            chosen = list(payload["chosen"] or [])
            self.chosen_var.set("已选：" + ("、".join(chosen) if chosen else "无"))
        if "all_names" in payload:
            names = list(payload["all_names"] or [])
            if names != self.all_names:
                self.all_names = names
                self.manual_combo["values"] = names
        if "candidates" in payload:
            self._render_candidates(list(payload["candidates"] or []))
        if "pending" in payload and payload["pending"]:
            self.status_var.set("卡片已消失 · 请确认本轮所选：{}".format(payload["pending"]))

    def _render_candidates(self, rows: Sequence[dict]) -> None:
        for child in list(self.candidate_frame.winfo_children()):
            child.destroy()
        for row in rows:
            frame = tk.Frame(self.candidate_frame, bg=PANEL)
            frame.pack(fill="x", pady=3, padx=2)
            header = tk.Frame(frame, bg=PANEL)
            header.pack(fill="x")
            tk.Label(
                header, text="{}.".format(row.get("rank", 1)), fg="#ffe08a", bg=PANEL,
                font=("Microsoft YaHei UI", 10, "bold"), width=3,
            ).pack(side="left")
            tk.Label(
                header, text=row.get("name", ""), fg=TEXT, bg=PANEL,
                font=("Microsoft YaHei UI", 11, "bold"), anchor="w",
            ).pack(side="left", fill="x", expand=True)
            badge = tk.Label(
                header, text=row.get("grade", ""), bg=row.get("badge_color", "#8c8c8c"),
                fg="#101318", font=("Microsoft YaHei UI", 9, "bold"), padx=5,
            )
            badge.pack(side="left", padx=4)
            tk.Button(
                header, text="我选了这个", bg="#2f6fed", fg="#ffffff", bd=0,
                activebackground="#4b86ff", activeforeground="#ffffff",
                command=lambda name=row.get("name", ""): self._pick(name),
            ).pack(side="right", padx=4)
            tk.Label(
                frame, text=row.get("reason", ""), fg=SUBTEXT, bg=PANEL,
                font=("Microsoft YaHei UI", 9), anchor="w", justify="left",
                wraplength=330,
            ).pack(fill="x", padx=8, pady=(0, 5))
