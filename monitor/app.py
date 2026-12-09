# -*- coding: utf-8 -*-
"""海克斯大乱斗实时识别助手（自动监测版 v2）主程序。

数据来源仅限 Riot 官方本地 Live Client / LCU（只读 GET）与屏幕 OCR + 图标模板匹配；
不读内存、不注入、不自动点击。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from capture import ScreenCapture, crop_central  # noqa: E402
from data_loader import load_databases  # noqa: E402
from icon_match import IconMatcher  # noqa: E402
from live_api import GameState, LiveClient  # noqa: E402
from lcu_api import LcuClient  # noqa: E402
from matcher import detect_three, three_choice_names  # noqa: E402
from ocr_engine import OCREngine  # noqa: E402
from overlay import Overlay  # noqa: E402
from recommend import item_tendency, rank_candidates  # noqa: E402
from trigger import CardTrigger  # noqa: E402

SESSION_FILE = BASE_DIR / "session.json"
DEBUG_DIR = BASE_DIR / "debug"

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger("hextech")


def _box_to_list(box) -> list:
    """把 OCR 框转成可 JSON 序列化的普通列表。"""
    try:
        return [[float(point[0]), float(point[1])] for point in box]
    except Exception:
        return []


class Monitor:
    """主状态机：对局/选人感知 -> 廉价触发 -> OCR -> 图标兜底 -> 推荐 -> 已选记录。"""

    def __init__(self, augment_db, champion_db, overlay, debug: bool = False):
        self.augments = augment_db
        self.champions = champion_db
        self.overlay = overlay
        self.debug = debug
        self.live = LiveClient(champion_db)
        self.lcu = LcuClient(champion_db)
        self.capture = ScreenCapture()
        self.ocr = OCREngine(screen_height=self.capture.screen_height())
        self.icon_matcher = IconMatcher()
        self.trigger = CardTrigger()

        self.state = GameState()
        self.select_champion: Optional[dict] = None
        self._select_champion_id = 0
        self.chosen: List[str] = []
        self._load_session()

        self.last_detected: List[str] = []
        self.confirm_count = 0
        self.empty_count = 0
        self.current: List[str] = []
        self.active = False
        self.pending: List[str] = []
        self.stop_event = threading.Event()

    # ---------- 本地 session ----------
    def _load_session(self) -> None:
        try:
            if SESSION_FILE.exists():
                data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
                self.chosen = [str(name) for name in data.get("chosen", [])]
        except Exception as exc:
            log.warning("读取 session.json 失败：%s", exc)

    def _save_session(self) -> None:
        try:
            SESSION_FILE.write_text(
                json.dumps({"chosen": self.chosen}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            log.warning("写入 session.json 失败：%s", exc)

    # ---------- 玩家操作 ----------
    def pick(self, name: str) -> None:
        """「我选了这个」：只记录玩家确认的选择，不替玩家点击。"""
        if name and name not in self.chosen:
            self.chosen.append(name)
            self._save_session()
        self.pending = []
        self._refresh()

    def manual_pick(self, name: str) -> None:
        """「手动修正」：从 227 个符文中选择并写入 session。"""
        if name and self.augments.get(name):
            self.pick(name)

    def force_recognize(self) -> None:
        """F8：立即识别一次，绕过低成本触发检测。"""
        names, _ = self._recognize_once(force=True)
        if len(names) >= 2:
            self.current = list(names)
            self.active = True
            self.pending = []
            self.last_detected = list(names)
            self.confirm_count = 2
            self._refresh()
        else:
            log.info("F8 手动识别：未发现三选一卡片")

    # ---------- 识别 ----------
    def _recognize_once(self, force: bool = False) -> Tuple[List[str], dict]:
        """截屏 -> 廉价触发 -> OCR -> 图标裁决；返回 (符文名, 分段耗时)。"""
        timings: Dict[str, float] = {}
        started = time.perf_counter()
        image = self.capture.grab()
        timings["capture_ms"] = (time.perf_counter() - started) * 1000.0

        if self.ocr.screen_height is None:
            self.ocr.screen_height = self.capture.screen_height()

        started = time.perf_counter()
        ratios = self.trigger.ratios(image)
        present = self.trigger.count_from_ratios(ratios) >= self.trigger.min_cards
        timings["detect_ms"] = (time.perf_counter() - started) * 1000.0

        if not present and not force:
            timings["total_ms"] = timings["capture_ms"] + timings["detect_ms"]
            log.debug(
                "帧耗时 检测=%.1fms 触发=否(命中率%s) 跳过OCR",
                timings["detect_ms"], [round(value, 2) for value in ratios],
            )
            return [], timings

        started = time.perf_counter()
        items = self.ocr.recognize(image)
        size = self.ocr.scaled_size(image)
        timings["ocr_ms"] = (time.perf_counter() - started) * 1000.0

        detected = detect_three(items, self.augments.all_names(), size)

        started = time.perf_counter()
        crops: List[Tuple[int, object]] = []

        def _save_crop(column: int, crop) -> None:
            crops.append((column, crop))

        detected = self.icon_matcher.resolve(
            detected, items, image, self.augments.all_names(), size,
            log=log, save_crop=_save_crop,
        )
        timings["match_ms"] = (time.perf_counter() - started) * 1000.0
        timings["total_ms"] = sum(timings.values())

        names = three_choice_names(detected)
        log.debug(
            "帧耗时 检测=%.1fms OCR=%.1fms 匹配=%.1fms 合计=%.1fms 结果=%s",
            timings["detect_ms"], timings["ocr_ms"], timings["match_ms"],
            timings["total_ms"], names,
        )
        if self.debug:
            self._save_debug(
                image, items, detected, timings, ratios,
                list(self.icon_matcher.last_decisions), crops,
            )
        return names, timings

    def _save_debug(self, image, items, detected, timings, ratios, decisions, crops) -> None:
        try:
            DEBUG_DIR.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%d_%H%M%S") + "_{:03d}".format(
                int(time.time() * 1000) % 1000
            )
            image.save(DEBUG_DIR / (stamp + ".png"))
            if crops:
                crop_dir = DEBUG_DIR / (stamp + "_icons")
                crop_dir.mkdir(parents=True, exist_ok=True)
                for column, crop in crops:
                    crop.save(crop_dir / "icon_{}.png".format(column))
            payload = {
                "timestamp": stamp,
                "timings_ms": {key: round(value, 1) for key, value in timings.items()},
                "trigger_ratios": [round(value, 3) for value in ratios],
                "ocr": [
                    {"text": text, "box": _box_to_list(box), "score": score}
                    for text, box, score in items
                ],
                "detected": {
                    str(column): value[0] for column, value in detected.items()
                },
                "icon_decisions": decisions,
            }
            (DEBUG_DIR / (stamp + ".json")).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception as exc:
            log.warning("保存调试信息失败：%s", exc)

    # ---------- 主循环 ----------
    def _tick_detection(self) -> None:
        names, _ = self._recognize_once()
        if names:
            if names == self.last_detected:
                self.confirm_count += 1
            else:
                self.last_detected = list(names)
                self.confirm_count = 1
            if self.confirm_count >= 2 and (not self.active or names != self.current):
                self.current = list(names)
                self.active = True
                self.pending = []
                log.info("识别到三选一：%s", " / ".join(names))
                self._refresh()
        else:
            self.last_detected = []
            self.confirm_count = 0
            if self.active:
                self.empty_count += 1
                if self.empty_count >= 2:
                    self.active = False
                    self.pending = list(self.current)
                    log.info("卡片消失，待确认已选：%s", self.pending)
                    self._refresh()
            else:
                self.empty_count = 0

    def _poll_lcu(self) -> None:
        """选人阶段提前认英雄；进入对局后以 Live Client 为准。"""
        if self.state.in_game:
            if self.select_champion is not None:
                live = self.state.champion
                if live and live.get("slug") != self.select_champion.get("slug"):
                    log.warning(
                        "LCU 选人英雄(%s)与 Live Client(%s)不一致，以 Live Client 为准",
                        self.select_champion.get("name_zh"),
                        live.get("name_zh") or self.state.champion_name,
                    )
                self.select_champion = None
            return

        try:
            session = self.lcu.poll()
        except Exception:
            return  # LCU 不可用静默降级
        if session.in_select and session.champion:
            if self._select_champion_id != session.champion_id:
                self._select_champion_id = session.champion_id
                log.info(
                    "LCU 选人阶段识别英雄：%s",
                    session.champion.get("name_zh") or session.dd_key,
                )
                self._refresh()
            self.select_champion = session.champion
        elif self.select_champion is not None:
            self.select_champion = None
            self._select_champion_id = 0
            self._refresh()

    def run(self) -> None:
        next_poll = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now >= next_poll:
                previous = self.state.in_game
                self.state = self.live.poll()
                next_poll = now + (1.0 if self.state.in_game else 5.0)
                if previous != self.state.in_game:
                    if self.state.in_game:
                        log.info(
                            "进入对局：%s",
                            self.state.champion_name or self.state.player_name,
                        )
                    else:
                        self.active = False
                        self.current = []
                        self.pending = []
                        self._push_idle()
            self._poll_lcu()
            if self.state.in_game:
                self._tick_detection()
            self.stop_event.wait(0.5)

    def stop(self) -> None:
        self.stop_event.set()
        self.capture.close()

    # ---------- 推送到悬浮窗 ----------
    def _push_idle(self) -> None:
        self.overlay.post(
            {
                "status": "等待对局",
                "champion": "—",
                "candidates": [],
                "chosen": list(self.chosen),
                "all_names": self.augments.all_names(),
                "pending": [],
            }
        )

    def _refresh(self) -> None:
        candidates = [
            augment
            for name in self.current
            for augment in [self.augments.get(name)]
            if augment is not None
        ]
        chosen = [
            augment
            for name in self.chosen
            for augment in [self.augments.get(name)]
            if augment is not None
        ]
        champion = self.state.champion or self.select_champion
        rows = rank_candidates(
            candidates, champion, chosen, item_tendency(self.state.items)
        )
        if self.active:
            status = "已识别三选一"
        elif self.pending:
            status = "卡片已消失 · 请确认本轮所选"
        elif self.select_champion:
            status = "选人阶段 · 已认英雄"
        else:
            status = "监测中" if self.state.in_game else "等待对局"
        self.overlay.post(
            {
                "status": status,
                "champion": (
                    champion.get("name_zh")
                    if champion
                    else (self.state.champion_name or "—")
                ),
                "candidates": rows,
                "chosen": list(self.chosen),
                "all_names": self.augments.all_names(),
                "pending": list(self.pending),
            }
        )


class _ConsoleOverlay:
    """无窗口模式下的占位输出，便于命令行验证。"""

    def __init__(self):
        self.last_status = None

    def post(self, payload: dict) -> None:
        status = payload.get("status")
        if status != self.last_status:
            log.info("状态：%s / 英雄：%s", status, payload.get("champion"))
            self.last_status = status
        for row in payload.get("candidates", []):
            log.info(
                "%d. %s [%s] %s · %s",
                row["rank"], row["name"], row["grade"],
                row["score"], row["reason"],
            )


def run_selftest() -> int:
    """离线合成图识别测试：1080p / 1440p 两档、每档 6 组必须全部识别正确。"""
    from PIL import Image

    from make_test_images import TEST_IMAGE_DIR, generate_all, load_manifest

    manifest = load_manifest()
    if any(not (TEST_IMAGE_DIR / case["file"]).exists() for case in manifest):
        manifest = generate_all()
    augment_db, _ = load_databases()
    names = augment_db.all_names()
    icon_matcher = IconMatcher()

    passed = 0
    by_resolution: Dict[str, List[int]] = {}
    for case in manifest:
        path = BASE_DIR / "tests" / "images" / case["file"]
        image = Image.open(path).convert("RGB")
        crop = crop_central(image)
        ocr = OCREngine(screen_height=case.get("screen_height"))
        started = time.perf_counter()
        try:
            items = ocr.recognize(crop)
            size = ocr.scaled_size(crop)
            detected = detect_three(items, names, size)
            detected = icon_matcher.resolve(
                detected, items, crop, names, size, log=log
            )
            got = [detected[column][0] for column in sorted(detected)]
        except Exception as exc:
            got = []
            log.error("%s 识别异常：%s", case["file"], exc)
        cost_ms = (time.perf_counter() - started) * 1000.0
        expected = list(case["expected"])
        ok = got == expected
        passed += int(ok)
        label = case.get("resolution", "默认")
        by_resolution.setdefault(label, [0, 0])
        by_resolution[label][0] += int(ok)
        by_resolution[label][1] += 1
        log.info(
            "%s [%s] %s 期望=%s 实际=%s (%.0f ms)",
            "PASS" if ok else "FAIL", label, case["file"], expected, got, cost_ms,
        )

    total = len(manifest)
    for label, (ok_count, total_count) in sorted(by_resolution.items()):
        log.info("%s：%d/%d 组通过", label, ok_count, total_count)
    log.info("合成图识别：%d/%d 组通过", passed, total)
    return 0 if total > 0 and passed == total else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="海克斯大乱斗实时识别助手")
    parser.add_argument("--debug", action="store_true", help="保存截图、OCR 与图标裁决到 debug/")
    parser.add_argument("--selftest", action="store_true", help="运行离线合成图识别测试")
    parser.add_argument(
        "--no-overlay", action="store_true", help="不显示悬浮窗（命令行模式）"
    )
    parser.add_argument(
        "--overlay", choices=("dx", "tk"), default=None,
        help="悬浮窗实现：dx=DirectComposition（Windows 默认），tk=tkinter",
    )
    args = parser.parse_args(argv)

    if args.selftest:
        return run_selftest()

    augment_db, champion_db = load_databases()
    log.info(
        "数据已加载：%d 个符文，%d 个英雄",
        len(augment_db.augments), len(champion_db.champions),
    )

    if args.no_overlay:
        overlay = _ConsoleOverlay()
        monitor = Monitor(augment_db, champion_db, overlay, debug=args.debug)
        monitor._push_idle()
        try:
            monitor.run()
        except KeyboardInterrupt:
            monitor.stop()
        return 0

    kind = args.overlay or ("dx" if os.name == "nt" else "tk")
    overlay = None
    dx_failed = False
    if kind == "dx":
        try:
            from overlay_dx import Overlay as DxOverlay
            overlay = DxOverlay()
        except Exception as exc:
            log.warning("DirectComposition 悬浮窗初始化失败，回退 tkinter：%s", exc)
            dx_failed = True
            kind = "tk"
    if overlay is None:
        overlay = Overlay()

    monitor = Monitor(augment_db, champion_db, overlay, debug=args.debug)
    overlay.on_pick = monitor.pick
    overlay.on_manual = monitor.manual_pick
    overlay.on_force = monitor.force_recognize
    overlay.on_exit = lambda: (monitor.stop(), overlay.root.destroy())
    if dx_failed:
        overlay.post({"status": "DirectComposition 不可用 · 已回退 tkinter"})
    threading.Thread(target=monitor.run, daemon=True).start()
    overlay.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
