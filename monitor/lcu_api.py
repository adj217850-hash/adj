# -*- coding: utf-8 -*-
"""LCU 选人阶段认英雄（只读 GET）。

通过 LeagueClientUx 进程命令行参数或安装目录 lockfile 拿到端口与 token，
轮询 /lol-champ-select/v1/session 读取本方当前英雄；进入对局后以 Live Client 为准。
客户端不可用时静默降级为仅 Live Client，不打印错误刷屏。
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence, Set, Tuple

import requests
from requests.auth import HTTPBasicAuth
from urllib3.exceptions import InsecureRequestWarning

from data_loader import BASE_DIR

BASE_DIR = Path(BASE_DIR)
IDS_FILE = BASE_DIR / "champion_ids.json"
SESSION_PATH = "/lol-champ-select/v1/session"

log = logging.getLogger("hextech.lcu")
warnings.filterwarnings("ignore", category=InsecureRequestWarning)


@dataclass
class LcuCredentials:
    port: int
    token: str


@dataclass
class ChampSelectState:
    """选人阶段快照；in_select=False 时其他字段无意义。"""

    in_select: bool = False
    champion_id: int = 0
    dd_key: str = ""
    champion: Optional[dict] = None
    cell_id: int = -1
    known_id: bool = False


def parse_lockfile(text: str) -> Optional[LcuCredentials]:
    """解析 lockfile：name:pid:port:password:protocol。"""
    parts = str(text or "").strip().split(":")
    if len(parts) < 5:
        return None
    try:
        port = int(parts[2])
    except (TypeError, ValueError):
        return None
    token = parts[3].strip()
    if port <= 0 or not token:
        return None
    return LcuCredentials(port=port, token=token)


def parse_command_line(text: str) -> Optional[dict]:
    """从 LeagueClientUx 命令行提取 app-port / remoting-auth-token / install-directory。"""
    if not text:
        return None
    port = re.search(r"--app-port[= ]+(\d+)", text)
    token = re.search(r"--remoting-auth-token[= ]+([^\s\"]+)", text)
    if not port or not token:
        return None
    install = re.search(r"--install-directory[= ]+([^\s\"]+)", text)
    return {
        "port": int(port.group(1)),
        "token": token.group(1),
        "install_dir": install.group(1) if install else None,
    }


def _windows_command_lines() -> str:
    """只读查询进程命令行；wmic 不可用时退到 PowerShell CIM。"""
    commands = [
        ["wmic", "process", "where", "name='LeagueClientUx.exe'",
         "get", "commandline", "/format:list"],
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process -Filter \"name='LeagueClientUx.exe'\" "
         "| Select-Object -ExpandProperty CommandLine"],
    ]
    for command in commands:
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=2.0
            )
            if result.returncode == 0 and result.stdout and "app-port" in result.stdout:
                return result.stdout
        except Exception:
            continue
    return ""


def lockfile_candidates(install_dir: Optional[str] = None) -> list:
    """按可能性列出 lockfile 路径（只读，不存在的会被忽略）。"""
    paths = []
    if install_dir:
        paths.append(Path(install_dir) / "lockfile")
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        paths.append(Path(local_app_data) / "League of Legends" / "lockfile")
    paths.extend(
        [
            Path("C:/Riot Games/League of Legends/lockfile"),
            Path("D:/Riot Games/League of Legends/lockfile"),
        ]
    )
    seen = set()
    unique = []
    for path in paths:
        key = str(path).lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def find_credentials(
    command_lines_fn: Callable[[], str] = _windows_command_lines,
) -> Optional[LcuCredentials]:
    """先试进程命令行，再试安装目录 lockfile；全部失败返回 None。"""
    try:
        info = parse_command_line(command_lines_fn())
        if info:
            return LcuCredentials(port=info["port"], token=info["token"])
    except Exception:
        info = None

    install_dir = info.get("install_dir") if isinstance(info, dict) else None
    for path in lockfile_candidates(install_dir):
        try:
            credentials = parse_lockfile(
                path.read_text(encoding="utf-8", errors="ignore")
            )
            if credentials:
                return credentials
        except Exception:
            continue
    return None


def load_champion_ids(path: Path = IDS_FILE) -> Tuple[Set[str], Dict[str, str]]:
    """读取离线 id 表，返回 (合法 id 集合, championId -> dd_key 映射)。"""
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        ids = [str(value) for value in data.get("champion_ids", [])]
        mapping = {value: value for value in ids}  # dd_key 在本数据集中就是数字 key
        return set(ids), mapping
    except Exception:
        return set(), {}


class LcuClient:
    """轮询 LCU 选人会话；注入 session_getter / finder 便于离线单测。"""

    def __init__(
        self,
        champion_db,
        ids_file: Path = IDS_FILE,
        timeout: float = 0.6,
        retry_interval: float = 5.0,
        session_getter: Optional[Callable[[dict, str], Optional[dict]]] = None,
        credentials_finder: Optional[Callable[[], Optional[LcuCredentials]]] = None,
    ):
        self.champion_db = champion_db
        self.timeout = float(timeout)
        self.retry_interval = float(retry_interval)
        self.valid_ids, self.id_to_ddkey = load_champion_ids(ids_file)
        self.session = requests.Session()
        self._credentials: Optional[LcuCredentials] = None
        self._last_attempt = 0.0
        self._last_champion_id = 0
        self.session_getter = session_getter
        self.credentials_finder = credentials_finder or find_credentials

    def _get(self, path: str):
        credentials = self._credentials
        if credentials is None:
            return None
        if self.session_getter is not None:
            try:
                return self.session_getter({"port": credentials.port}, path)
            except Exception:
                return None
        url = "https://127.0.0.1:{}{}".format(credentials.port, path)
        try:
            response = self.session.get(
                url,
                auth=HTTPBasicAuth("riot", credentials.token),
                timeout=self.timeout,
                verify=False,
            )
            if response.status_code == 200:
                return response.json()
        except Exception:
            return None
        return None

    def poll(self) -> ChampSelectState:
        """返回选人阶段状态；LCU 不可用时静默返回 in_select=False。"""
        now = time.monotonic()
        if self._credentials is None and now - self._last_attempt < self.retry_interval:
            return ChampSelectState()
        if self._credentials is None:
            self._last_attempt = now
            try:
                self._credentials = self.credentials_finder()
            except Exception:
                self._credentials = None
            if self._credentials is None:
                log.debug("LCU 不可用，降级为仅 Live Client")
                return ChampSelectState()

        session = self._get(SESSION_PATH)
        if not isinstance(session, dict) or not session.get("myTeam"):
            if self._last_champion_id:
                self._last_champion_id = 0
            return ChampSelectState()
        return self.parse_session(session)

    def parse_session(self, session: dict) -> ChampSelectState:
        """从 session JSON 解析本方英雄；championId 变化时记日志（重随/交换）。"""
        my_team = session.get("myTeam")
        if not isinstance(my_team, list) or not my_team:
            return ChampSelectState()

        cell_id = session.get("localPlayerCellId")
        me = None
        for member in my_team:
            if cell_id is not None and member.get("cellId") == cell_id:
                me = member
                break
        if me is None:
            with_champion = [
                member for member in my_team
                if int(member.get("championId") or 0) > 0
            ]
            if len(with_champion) == 1:
                me = with_champion[0]
        if me is None:
            return ChampSelectState(in_select=True)

        try:
            champion_id = int(me.get("championId") or 0)
        except (TypeError, ValueError):
            champion_id = 0

        state = ChampSelectState(
            in_select=True,
            champion_id=champion_id,
            cell_id=int(cell_id) if cell_id is not None else -1,
        )
        if champion_id and champion_id != self._last_champion_id:
            if self._last_champion_id:
                log.info(
                    "LCU 选人英雄变化（重随/交换）：%s -> %s",
                    self._last_champion_id, champion_id,
                )
            self._last_champion_id = champion_id

        if champion_id:
            key = str(champion_id)
            state.dd_key = self.id_to_ddkey.get(key, key)
            state.known_id = key in self.valid_ids
            state.champion = self.champion_db.find(state.dd_key)
            if not state.known_id:
                log.debug("LCU championId %s 不在离线 id 表中，仍尝试英雄索引", champion_id)
        return state
