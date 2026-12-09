# -*- coding: utf-8 -*-
"""下载海克斯大乱斗强化符文图标到 icons/ 目录。

图标是二进制文件，不随源码仓库分发；data.json 里有每个符文的真实图标 URL，
运行本脚本即可把 227 个图标补齐（图标匹配兜底功能需要它们）。

用法：python download_icons.py
"""
import json
import os
import sys
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    with open(os.path.join(BASE, "data.json"), encoding="utf-8") as f:
        data = json.load(f)
    icons_dir = os.path.join(BASE, "icons")
    os.makedirs(icons_dir, exist_ok=True)
    ok = 0
    failed = []
    for aug in data["augments"]:
        url = aug.get("icon") or ""
        if not url.startswith("http"):
            failed.append(aug.get("slug", "?"))
            continue
        name = url.rsplit("/", 1)[-1]
        path = os.path.join(icons_dir, name)
        if os.path.exists(path) and os.path.getsize(path) > 100:
            ok += 1
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                blob = r.read()
            if len(blob) < 100 or blob[:4] not in (b"RIFF", b"\x89PNG"):
                raise ValueError("not an image")
            with open(path, "wb") as f:
                f.write(blob)
            ok += 1
        except Exception as exc:  # noqa: BLE001
            failed.append("{}: {}".format(aug.get("slug", "?"), exc))
    print("图标下载完成：成功 {} 个，失败 {} 个".format(ok, len(failed)))
    for item in failed[:20]:
        print("  失败:", item)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
