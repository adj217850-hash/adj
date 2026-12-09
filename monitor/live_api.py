# -*- coding: utf-8 -*-
"""Live Client Data API：只读 Riot 官方本地接口，自签名证书跳过验证。

不读取游戏内存、不注入、不上传数据；连接失败时安全返回「不在对局」。
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import requests
from urllib3.exceptions import InsecureRequestWarning

BASE_URL = "https://127.0.0.1:2999/liveclientdata"


@dataclass
class GameState:
    """对局快照；in_game=False 时其他字段无意义。"""

    in_game: bool = False
    player_name: str = ""
    champion_name: str = ""
    champion: Optional[dict] = None
    level: int = 0
    items: List[int] = field(default_factory=list)
    is_dead: bool = False
    game_mode: str = ""
    game_time: float = 0.0


class LiveClient:
    """轮询 activeplayername / playerlist / gamestats。"""

    def __init__(self, champion_db, timeout: float = 0.6):
        self.champion_db = champion_db
        self.timeout = float(timeout)
        self.session = requests.Session()
        warnings.filterwarnings("ignore", category=InsecureRequestWarning)

    def _get(self, path: str):
        try:
            response = self.session.get(
                BASE_URL + path, timeout=self.timeout, verify=False
            )
            if response.status_code == 200:
                return response.json()
        except Exception:
            return None
        return None

    def poll(self) -> GameState:
        """返回当前对局状态；无游戏/接口报错时返回 in_game=False。"""
        stats = self._get("/gamestats")
        name_data = self._get("/activeplayername")
        players = self._get("/playerlist")
        if not stats or not isinstance(players, list):
            return GameState()

        player_name = ""
        if isinstance(name_data, dict):
            player_name = str(name_data.get("name", "") or "")
        elif isinstance(name_data, str):
            player_name = name_data

        me = None
        if player_name:
            for player in players:
                if str(player.get("summonerName", "")).lower() == player_name.lower():
                    me = player
                    break
        if me is None:
            for player in players:
                if player.get("isLocalPlayer"):
                    me = player
                    break
        if me is None:
            return GameState()

        champion_name = str(me.get("championName", "") or "")
        items: List[int] = []
        for item in me.get("items", []) or []:
            if isinstance(item, dict):
                item_id = item.get("itemID", 0)
            else:
                item_id = item
            try:
                value = int(item_id or 0)
            except (TypeError, ValueError):
                value = 0
            if value:
                items.append(value)

        try:
            game_time = float(stats.get("gameTime", 0.0) or 0.0)
        except (TypeError, ValueError):
            game_time = 0.0

        return GameState(
            in_game=True,
            player_name=player_name or str(me.get("summonerName", "") or ""),
            champion_name=champion_name,
            champion=self.champion_db.find(champion_name),
            level=int(me.get("level", 0) or 0),
            items=items,
            is_dead=bool(me.get("isDead", False)),
            game_mode=str(stats.get("gameMode", "") or ""),
            game_time=game_time,
        )
