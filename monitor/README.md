# 海克斯大乱斗实时识别助手（自动监测版）

Windows 本地运行的辅助工具：对局中自动识别「三选一强化符文」界面弹出的 3 个符文，结合当前英雄与已选符文给出推荐排序和一句话理由，显示在置顶悬浮窗中。

## 红线声明

- 数据来源只有两类：Riot 官方本地 Live Client Data API（`https://127.0.0.1:2999/liveclientdata/...`，自签名证书跳过验证）与屏幕截图 + OCR。
- **不读取游戏进程内存、不注入、不修改游戏文件、不自动点击/自动按键**。助手只给建议，选择永远由玩家自己点。
- 不联网上传任何对局数据；所有数据来自本地 `data.json` 与 `champions.json`。

## 启动

1. 安装 Python 3.9 / 3.10 / 3.11 / 3.12 之一（安装时勾选 Add Python to PATH）。
   `rapidocr-onnxruntime` 仅支持 3.9~3.12，3.13 及以上无法安装。
   `run.bat` 会按 `py -3.12`、`-3.11`、`-3.10`、`-3.9` 的顺序探测并创建 `.venv`；都找不到时给出明确提示。
2. 双击 `run.bat`。首次运行会自动创建 `.venv` 并安装依赖；以后直接启动。
3. 手动方式：

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

无游戏运行时不会报错，状态栏显示「等待对局」，每 5 秒低频轮询；进入对局后每秒轮询一次 Live API，每 500ms 截屏 OCR 一次。

## 无边框窗口模式要求

游戏必须运行在**无边框窗口模式**（或窗口化），不要使用「独占全屏」：

- 独占全屏会盖住所有置顶窗口，悬浮窗无法显示；
- 若在全屏模式下截屏得到黑屏，请切换为无边框窗口模式；
- 客户端设置：视频 → 窗口模式 → 无边框。

## 热键

| 热键 | 功能 |
| --- | --- |
| F8 | 立即截屏识别一次（不等 500ms 轮询） |
| F9 | 显示 / 隐藏悬浮窗 |

悬浮窗可拖动标题栏移动，默认停靠屏幕右上角；提供最小化与退出按钮。

**热键权限说明**：F8/F9 通过 Windows `RegisterHotKey` 注册全局热键。当游戏或其他程序以管理员权限运行时，
普通权限的助手可能无法注册或接收全局热键。此时**不会报错退出**，只是热键失效；
悬浮窗上的「我选了这个」「手动修正」按钮以及最小化/退出按钮仍然可用。
如果需要热键生效，可用管理员身份运行 `run.bat`（右键 → 以管理员身份运行）。
若当前环境注册失败，也可在命令行用 `app.py --no-overlay` 验证识别逻辑。

## 使用流程

1. 三选一界面出现并连续 2 帧识别结果一致后，悬浮窗显示三候选的推荐排序。
2. 玩家自己点击游戏内卡片做选择。
3. 卡片消失后进入「待确认已选」状态；在悬浮窗点击对应候选的「我选了这个」写入本地 `session.json`，后续推荐会考虑该已选符文的标签协同。
4. 若识别错了，用「手动修正」下拉从 227 个符文中选出正确的那个。不会自动猜测已选。

## 调试与测试

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -v
.venv\Scripts\python.exe make_test_images.py
.venv\Scripts\python.exe app.py --selftest
.venv\Scripts\python.exe app.py --debug
```

- `--selftest`：对 `tests/images/` 下 **1080p 与 1440p 各 6 组**合成卡片图跑离线识别，必须全部识别正确才返回 0。合成图由 `make_test_images.py` 用 Pillow 按相对比例生成，卡片上贴有 `icons/` 下的真实符文图标；含棱彩/金/银混合与易混淆名（珠光护手 / 珠光手镯）。易混淆组的标题故意做成「珠光手」，必须靠图标模板匹配才能分开。
- `--debug`：每次触发识别时把截图、图标裁剪、OCR 结果、图标裁决详情与分段耗时（检测/OCR/匹配）保存到 `debug/`，日志记录裁决过程。
- `--no-overlay`：不显示悬浮窗的命令行模式，便于验证。

OCR 引擎封装在 `ocr_engine.py`，接口 `recognize(image) -> list[(text, box, score)]`；当前用 RapidOCR 中文模型，放大倍数按屏幕高度自动分档：≤1080 用 2.0，1440 用 1.5，≥2160 用 1.0。以后要换 WinRT OCR，只需实现同样接口并赋值给 `OCREngine.override`。

## v2 识别与数据来源补充

- **图标模板匹配兜底**：`icon_match.py` 把 `icons/` 下 227 个 webp 图标转成灰度模板（0.8/1.0/1.25 三档缩放），用 numpy 归一化互相关匹配。OCR 低置信、候选互相混淆（如珠光护手/珠光手镯）或无唯一候选时才触发；冲突时按「图标分 + OCR 分」加权裁决，过程写入 debug 日志。若 Pillow 不支持 webp，先运行 `python convert_icons.py` 生成 `icons_png/*.png`，模块会自动回退。
- **LCU 选人阶段提前认英雄**：`lcu_api.py` 只读扫描 LeagueClientUx 命令行或 lockfile 获取端口/token，轮询 `/lol-champ-select/v1/session`；骰子重随或交换英雄会自动刷新。进入对局后以 Live Client 为准，冲突记日志；LCU 不可用时静默降级为仅 Live Client。
- **低成本触发检测**：每 500ms 先采样三张卡片的棱彩/金/银边框色带，不存在则跳过 OCR；F8 手动识别不受限制。

红线仍为：只用官方本地 Live Client / LCU 只读 GET 与屏幕识别；不读游戏内存、不注入、不改游戏文件、不自动点击/按键、不联网上传对局数据。

## 已知限制

- 独占全屏下悬浮窗无法置顶显示，请改无边框窗口模式。
- 全屏截图黑屏时同样改无边框窗口模式（Windows DWM 对独占全屏的抓屏限制）。
- OCR 依赖字体与分辨率，过小或非中文客户端可能识别失败；可用 F8 手动触发或手动修正。
- 装备倾向只按常见装备 id 粗判 AD/AP/坦克，不能覆盖全部装备。
- 只在英雄联盟客户端处于对局或选人阶段时提供数据；观战/回放模式未在支持范围内。
- LCU 选人阶段依赖客户端进程命令行或安装目录 lockfile；权限受限或客户端未启动时静默降级为仅 Live Client。
- 图标兜底依赖 `icons/` 下的 227 个图标；自定义/新增符文若缺少图标，仍以 OCR 结果为准。

## 数据更新

`data.json`（符文）与 `champions.json`（英雄适配）来自 arammayhem.com / Data Dragon，文件顶部的 `patch`、`updated` 字段标明版本与日期。更新时直接替换这两个文件即可，代码不写死符文或英雄列表；替换后建议重跑 `--selftest` 与单元测试。

## 代码结构

| 文件 | 职责 |
| --- | --- |
| `app.py` | 主循环、状态机、`--selftest` |
| `live_api.py` | Live Client Data API 轮询与英雄映射 |
| `capture.py` | mss 中央区域截屏与全屏图裁剪 |
| `ocr_engine.py` | RapidOCR 封装（可替换，按屏幕高度分档放大） |
| `matcher.py` | 符文名模糊匹配、候选列表与三等分列判定 |
| `icon_match.py` | 图标灰度模板库（NCC）与 OCR 加权裁决 |
| `layout.py` | 卡片/图标区域的相对比例定义 |
| `convert_icons.py` | webp -> PNG 模板转换脚本（webp 解码失败时用） |
| `lcu_api.py` | LCU 只读发现与选人阶段英雄轮询 |
| `champion_ids.json` | 离线 championId -> dd_key 映射（Data Dragon key） |
| `trigger.py` | 低成本卡片色带触发检测 |
| `recommend.py` | 评分与中文理由纯函数 |
| `overlay.py` | tkinter 悬浮窗与全局热键 |
| `data_loader.py` | JSON 数据加载与索引 |
| `make_test_images.py` | 1080p / 1440p 合成测试卡片图 |
| `tests/` | 离线单元测试与合成图 |
