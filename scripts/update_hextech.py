#!/usr/bin/env python3
"""从 arammayhem.com 抓取海克斯大乱斗强化符文数据，更新速查页。

数据源（2026-12-09 实测结构）：
  - 列表页 https://arammayhem.com/zh-cn/augments/
      每行 <a class="augment-rank-row"> 带 data-name / data-rarity /
      data-all-rank，内含等级、登场率、图标；<h1> 含当前版本号。
  - 详情页 https://arammayhem.com/zh-cn/augments/<slug>/
      效果文本（分段 span）、可选的机制提示（data-augment-mechanic-tip）、
      「最适配英雄」表格（data-champion-row）、dateModified。

输出（与仓库 cheatsheet/ 现有格式一致）：
  - cheatsheet/data.json：{patch, source, updated, augments:[...]}
  - cheatsheet/index.html：同步内嵌的 RAW / ICON_URLS 数据块与页眉版本、日期
    （页面功能不变，仅数据刷新）

tags 为本地分类层（站点无此字段）：已知 slug 沿用现有 data.json 的 tags，
新 slug 按效果关键词规则推导。

行为：
  - 数据与现有 data.json 相同（忽略 updated 字段）→ 打印 NO_CHANGE，退出 0，不写文件。
  - 数据有变化 → 写文件，打印 CHANGED 及变更摘要，退出 0。
  - 抓取/校验失败 → 打印错误，退出 1（workflow 失败告警，不提交坏数据）。

校验：符文数 >= 200、patch 非空、rank 为 1..N 连续、关键字段非空。
仅用标准库，无需 pip 安装。
"""

import html
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

BASE = "https://arammayhem.com"
LIST_URL = f"{BASE}/zh-cn/augments/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "cheatsheet" / "data.json"
INDEX_PATH = ROOT / "cheatsheet" / "index.html"

# 新 slug 的标签推导规则（关键词 → 标签），与速查页 TAG_ORDER 对齐
TAG_RULES = [
    ("攻速", ["攻击速度", "攻速"]),
    ("暴击", ["暴击"]),
    ("法强", ["法术强度", "法强", " AP"]),
    ("技能急速", ["技能急速", "冷却时间缩减", "冷却缩减"]),
    ("大招", ["终极技能"]),
    ("坦克", ["最大生命值", "护甲", "魔法抗性", "体型变大", "生命值"]),
    ("治疗护盾", ["治疗", "护盾"]),
    ("吸血", ["生命偷取", "全能吸血", "吸血"]),
    ("雪球", ["雪球"]),
    ("移速", ["移动速度", "移速"]),
    ("穿透", ["穿甲", "法术穿透", "护甲穿透", "穿透"]),
    ("真实伤害", ["真实伤害"]),
    ("普攻", ["普攻", "普通攻击", "攻击时"]),
    ("召唤师技能", ["召唤师技能"]),
    ("任务", ["任务：", "需求："]),
]


def fetch(url: str, retries: int = 3) -> str:
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception as e:  # noqa: BLE001 - 抓取失败统一重试后上报
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"fetch failed: {url}: {last}")


class _Node:
    def __init__(self, tag):
        self.tag = tag
        self.children = []  # _Node 或 str

    def text(self):
        return "".join(c.text() if isinstance(c, _Node) else c for c in self.children)


class _TreeParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag)
        self.stack[-1].children.append(node)
        self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_Node(tag))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _leaf_texts(node, out):
    for c in node.children:
        if isinstance(c, _Node):
            _leaf_texts(c, out)
        elif c.strip():
            out.append(c.strip())


def segment_text(fragment: str) -> str:
    """效果文本拼接：每个叶子文本节点以空格连接。

    站点把关键词/数值包在独立 span 里，现有 data.json 的效果文本正是
    按叶子节点以空格拼接的（如「获得 30%攻击力 、 30%生命值」）。
    """
    p = _TreeParser()
    p.feed(fragment)
    out = []
    _leaf_texts(p.root, out)
    return " ".join(out)


def strip_tags(fragment: str) -> str:
    text = re.sub(r"<[^>]+>", " ", fragment)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_list(page: str):
    m = re.search(r"<h1[^>]*>[^<]*[（(](\d+\.\d+)版本[）)]", page)
    if not m:
        raise RuntimeError("list page: patch not found in <h1>")
    patch = m.group(1)

    rows = re.findall(
        r'<a href="/zh-cn/augments/([a-z0-9-]+)/" class="augment-rank-row[^"]*" '
        r'data-name="([^"]*)" data-rarity="([^"]*)" data-availability="[^"]*" '
        r'data-live-rank="[^"]*" data-all-rank="(\d+)">(.*?)</a>',
        page,
        flags=re.S,
    )
    if not rows:
        raise RuntimeError("list page: no augment rows parsed")

    augments = []
    for slug, data_name, rarity, rank, body in rows:
        name_m = re.search(r'<span class="truncate[^"]*">([^<]+)</span>', body)
        grade_m = re.search(r'text-tier-[a-z]">([^<]+)</div>', body)
        pick_m = re.search(r'font-data text-sm text-muted-foreground sm:block">([\d.]+)%</div>', body)
        icon_m = re.search(r'<img src="(/augments/[^"]+\.webp)"', body)
        if not (name_m and grade_m and pick_m and icon_m):
            raise RuntimeError(f"list page: incomplete row for {slug}")
        name_zh = html.unescape(name_m.group(1)).strip()
        full_name = html.unescape(data_name).strip()
        # data-name = "<中文名> <英文名>"；中文名大小写可能与标题 span 不一致，按长度切
        if full_name[: len(name_zh)].lower() == name_zh.lower():
            name_en = full_name[len(name_zh):].strip()
        else:
            name_en = full_name
        augments.append(
            {
                "slug": slug,
                "name_zh": name_zh,
                "name_en": name_en,
                "rarity": rarity,
                "rank": int(rank),
                "grade": grade_m.group(1).strip(),
                "pick_rate": float(pick_m.group(1)),
                "icon": BASE + icon_m.group(1),
            }
        )
    augments.sort(key=lambda a: a["rank"])
    return patch, augments


def parse_detail(page: str, slug: str):
    eff_m = re.search(
        r'<div class="text-base md:text-lg text-muted-foreground">(.*?)</div>', page, flags=re.S
    )
    if not eff_m:
        raise RuntimeError(f"detail {slug}: effect block not found")
    effect = segment_text(eff_m.group(1))

    tip_m = re.search(r"data-augment-mechanic-tip[^>]*>(.*?)</div>", page, flags=re.S)
    if tip_m:
        tip = strip_tags(tip_m.group(1))
        if tip:
            effect = f"{effect} {tip}" if effect else tip

    champs = re.findall(
        r'data-champion-row="[^"]*".*?<span class="font-medium">([^<]+)</span>',
        page,
        flags=re.S,
    )
    top_champions = [html.unescape(c).strip() for c in champs[:5]]

    mod_m = re.search(r'"dateModified":"(\d{4}-\d{2}-\d{2})', page)
    modified = mod_m.group(1) if mod_m else None
    return effect, top_champions, modified


def derive_tags(effect: str):
    return [tag for tag, kws in TAG_RULES if any(k in effect for k in kws)]


def validate(patch: str, augments: list):
    if not patch:
        raise RuntimeError("validate: empty patch")
    if len(augments) < 200:
        raise RuntimeError(f"validate: only {len(augments)} augments (<200)")
    ranks = sorted(a["rank"] for a in augments)
    if ranks != list(range(1, len(augments) + 1)):
        raise RuntimeError("validate: ranks not contiguous 1..N")
    for a in augments:
        for key in ("slug", "name_zh", "name_en", "rarity", "grade", "icon", "effect"):
            if not a.get(key):
                raise RuntimeError(f"validate: {a.get('slug')} missing {key}")
        if a["rarity"] not in ("silver", "gold", "prismatic"):
            raise RuntimeError(f"validate: {a['slug']} bad rarity {a['rarity']}")
        if "|" in a["effect"] or "\n" in a["effect"]:
            raise RuntimeError(f"validate: {a['slug']} effect contains separator chars")


def fmt_rate(v: float) -> str:
    return str(v)


def render_index(index_html: str, data: dict) -> str:
    raw_lines = []
    icon_lines = []
    for a in data["augments"]:
        raw_lines.append(
            "|".join(
                [
                    a["slug"],
                    a["name_zh"],
                    a["name_en"],
                    a["rarity"],
                    str(a["rank"]),
                    a["grade"],
                    fmt_rate(a["pick_rate"]),
                    a["effect"],
                    ",".join(a["top_champions"]),
                    ",".join(a["tags"]),
                ]
            )
        )
        icon_lines.append(a["icon"])

    out, n = re.subn(
        r"(const RAW = `).*?(`;)",
        lambda m: m.group(1) + "\n".join(raw_lines) + m.group(2),
        index_html,
        count=1,
        flags=re.S,
    )
    if n != 1:
        raise RuntimeError("index.html: RAW block not found")
    out, n = re.subn(
        r"(const ICON_URLS = `).*?(`\.trim\(\))",
        lambda m: m.group(1) + "\n".join(icon_lines) + m.group(2),
        out,
        count=1,
        flags=re.S,
    )
    if n != 1:
        raise RuntimeError("index.html: ICON_URLS block not found")
    out, n = re.subn(
        r"(<title>[^<]*· )\d+\.\d+(</title>)", rf"\g<1>{data['patch']}\g<2>", out, count=1
    )
    if n != 1:
        raise RuntimeError("index.html: title patch not found")
    out, n = re.subn(r"(版本 <b>)\d+\.\d+(</b>)", rf"\g<1>{data['patch']}\g<2>", out, count=1)
    if n != 1:
        raise RuntimeError("index.html: header patch not found")
    out, n = re.subn(
        r"(更新日期 <b>)\d{4}-\d{2}-\d{2}(</b>)", rf"\g<1>{data['updated']}\g<2>", out, count=1
    )
    if n != 1:
        raise RuntimeError("index.html: header date not found")
    return out


def comparable(data: dict) -> dict:
    return {"patch": data.get("patch"), "augments": data.get("augments")}


def main() -> int:
    existing = None
    if DATA_PATH.exists():
        existing = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    old_tags = {}
    if existing:
        old_tags = {a["slug"]: a.get("tags", []) for a in existing.get("augments", [])}

    patch, augments = parse_list(fetch(LIST_URL))
    print(f"list: patch={patch} augments={len(augments)}")

    modified_dates = []
    for i, a in enumerate(augments):
        effect, champs, modified = parse_detail(
            fetch(f"{BASE}/zh-cn/augments/{a['slug']}/"), a["slug"]
        )
        a["effect"] = effect.replace("|", "/").replace("\n", " ")
        a["top_champions"] = champs
        a["tags"] = old_tags[a["slug"]] if a["slug"] in old_tags else derive_tags(effect)
        if modified:
            modified_dates.append(modified)
        if (i + 1) % 50 == 0:
            print(f"  details {i + 1}/{len(augments)}")
        time.sleep(0.25)

    validate(patch, augments)
    updated = max(modified_dates) if modified_dates else datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data = {"patch": patch, "source": "arammayhem.com", "updated": updated, "augments": augments}

    if existing and comparable(existing) == comparable(data):
        print("NO_CHANGE")
        return 0

    if existing:
        old_by_slug = {a["slug"]: a for a in existing.get("augments", [])}
        new_slugs = [a["slug"] for a in augments if a["slug"] not in old_by_slug]
        changed = [
            a["slug"]
            for a in augments
            if a["slug"] in old_by_slug and old_by_slug[a["slug"]] != a
        ]
        print(
            f"CHANGED patch {existing.get('patch')}->{patch}, "
            f"new={len(new_slugs)} changed={len(changed)} total={len(augments)}"
        )
        if new_slugs:
            print("  new slugs:", ", ".join(new_slugs[:20]))
    else:
        print(f"CHANGED (initial) patch={patch} total={len(augments)}")

    # 先全部渲染成功再落盘，避免写一半失败留下不一致状态
    new_index = render_index(INDEX_PATH.read_text(encoding="utf-8"), data)
    DATA_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    INDEX_PATH.write_text(new_index, encoding="utf-8")
    print("WROTE", DATA_PATH, "and", INDEX_PATH)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 - 失败必须让 workflow 红掉
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
