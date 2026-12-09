# -*- coding: utf-8 -*-
"""LCU 只读解析单测：伪造 lockfile / 命令行 / session 样本，不依赖真实客户端。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from data_loader import ChampionDB  # noqa: E402
from lcu_api import (  # noqa: E402
    LcuClient,
    LcuCredentials,
    load_champion_ids,
    parse_command_line,
    parse_lockfile,
)

CHAMPIONS = {
    "aatrox": {
        "slug": "aatrox", "dd_key": "266", "name_zh": "暗裔剑魔",
        "name_en": "Aatrox", "augments": {},
    },
    "olaf": {
        "slug": "olaf", "dd_key": "2", "name_zh": "奥拉夫",
        "name_en": "Olaf", "augments": {},
    },
}


def session(champion_id, cell_id=0):
    return {
        "myTeam": [
            {"cellId": 0, "championId": champion_id, "summonerId": "me"},
            {"cellId": 1, "championId": 103, "summonerId": "other"},
        ],
        "localPlayerCellId": cell_id,
        "actions": [],
        "timer": {"timeLeft": 30.0},
    }


class TestParsing(unittest.TestCase):
    def test_parse_lockfile(self):
        creds = parse_lockfile("LeagueClient:1234:5678:secret-token:https")
        self.assertEqual(creds.port, 5678)
        self.assertEqual(creds.token, "secret-token")

    def test_parse_lockfile_invalid(self):
        self.assertIsNone(parse_lockfile("garbage"))
        self.assertIsNone(parse_lockfile("LeagueClient:1:0::https"))

    def test_parse_command_line(self):
        info = parse_command_line(
            "--remoting-auth-token=abc123 --app-port=5678 "
            "--install-directory=C:/RiotGames/League"
        )
        self.assertEqual(info["port"], 5678)
        self.assertEqual(info["token"], "abc123")
        self.assertEqual(info["install_dir"], "C:/RiotGames/League")
        self.assertIsNone(parse_command_line("no lcu here"))

    def test_champion_ids_table(self):
        ids, mapping = load_champion_ids()
        self.assertIn("266", ids)
        self.assertEqual(mapping["266"], "266")


class TestLcuClient(unittest.TestCase):
    def setUp(self):
        self.db = ChampionDB(CHAMPIONS)

    def test_silent_when_no_credentials(self):
        calls = []

        def finder():
            calls.append(1)
            return None

        client = LcuClient(self.db, credentials_finder=finder)
        self.assertFalse(client.poll().in_select)
        self.assertFalse(client.poll().in_select)  # 重试间隔内不再探测
        self.assertEqual(len(calls), 1)

    def test_poll_maps_champion(self):
        client = LcuClient(
            self.db,
            credentials_finder=lambda: LcuCredentials(5678, "tok"),
            session_getter=lambda creds, path: session(266),
        )
        state = client.poll()
        self.assertTrue(state.in_select)
        self.assertEqual(state.champion_id, 266)
        self.assertEqual(state.dd_key, "266")
        self.assertEqual(state.champion["name_zh"], "暗裔剑魔")
        self.assertTrue(state.known_id)

    def test_reroll_refreshes_champion(self):
        sessions = [session(266), session(2)]
        client = LcuClient(
            self.db,
            credentials_finder=lambda: LcuCredentials(5678, "tok"),
            session_getter=lambda creds, path: sessions.pop(0),
        )
        client.poll()
        with self.assertLogs("hextech.lcu", level="INFO") as captured:
            state = client.poll()
        self.assertEqual(state.champion_id, 2)
        self.assertEqual(state.champion["name_zh"], "奥拉夫")
        self.assertTrue(any("英雄变化" in line for line in captured.output))

    def test_empty_session(self):
        client = LcuClient(
            self.db,
            credentials_finder=lambda: LcuCredentials(5678, "tok"),
            session_getter=lambda creds, path: {"localPlayerCellId": 0},
        )
        self.assertFalse(client.poll().in_select)


if __name__ == "__main__":
    unittest.main()
