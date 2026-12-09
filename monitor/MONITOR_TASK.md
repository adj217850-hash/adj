# 任务：海克斯大乱斗实时识别助手（自动监测版）

## 目标
在 Windows 本地运行的 Python 助手：对局中自动识别「三选一强化符文」界面弹出的 3 个符文，结合当前英雄与已选符文，给出推荐排序与一句话理由，显示在置顶悬浮窗中。

## 红线（必须遵守）
- 只用两类数据来源：① Riot 官方本地 Live Client Data API（https://127.0.0.1:2999/liveclientdata/...，自签名证书需跳过验证）；② 屏幕截图 + OCR。
- 禁止读取游戏进程内存、注入、修改游戏文件、自动点击/自动按键替玩家做选择。助手只给建议，选择永远由玩家自己点。
- 不联网上传任何对局数据；所有数据用本地 `data.json` 与 `champions.json`。

## 数据文件（已提供，勿改内容）
- `data.json`：227 个符文（name_zh、name_en、rarity、rank、grade、pick_rate、effect、top_champions、tags、icon、slug）。
- `champions.json`：173 个英雄（slug、dd_key、name_zh、name_en、tier、win_rate、augments: 按稀有度列出的该英雄适配符文及 champ_grade/champ_rank/pick_rate）。

## 功能要求
1. **对局感知**：每 1 秒轮询 Live Client API：`activeplayername`、`playerlist`（找自己的 championName、level、items、isDead）、`gamestats`（gameMode、gameTime）。不在对局时低频轮询（5 秒）。用 dd_key 把 championName 映射到 champions.json（注意 championName 可能是英文 id，做大小写与空格归一化）。
2. **三选一检测**：用 mss 截屏。常态每 500ms 截一次屏中央区域（横向 20%–80%、纵向 25%–75% 的相对区域），OCR 识别文字；当同一帧内匹配到 ≥2 个不同符文中文名（对 227 个 name_zh 做模糊匹配，容忍 1 字 OCR 错误）且这些文字位于卡片标题的横向三等分区域时，判定三选一出现。连续 2 帧一致才触发推荐（防误报）。卡片消失（连续 2 帧无匹配）后回到常态，并把本轮候选记为「待确认已选」。
3. **OCR**：优先 RapidOCR（rapidocr-onnxruntime，中文模型）；对截图先放大 1.5 倍再 OCR。把 OCR 引擎封装成独立模块，接口 `recognize(image) -> list[(text, box, score)]`，方便以后替换 WinRT OCR。
4. **已选记录**：悬浮窗推荐卡片带「我选了这个」按钮，玩家点一下记录已选（写入本地 session 记录并影响后续推荐）；也提供「手动修正」下拉（从 227 个里选）。不做自动猜测已选。
5. **推荐算法**（输出 3 个候选的排序 + 每个一句话理由）：
   - 基础分：grade 映射 S+=100, S=92, S-=86, A+=80, A=74, A-=68, B+=62, B=56, B-=50, C+=44, C=38, C-=32, D=24；pick_rate 做小幅修正（±5 内）。
   - 英雄适配分：候选在该英雄 champions.json 对应稀有度列表中时，按 champ_rank 加分（#1 +25、#2 +21、#3 +18、#4 +15、#5 +12、#6 +10，列表外 +0）；champ_grade 与全局 grade 差异大时在理由里点明（如「总榜 S 但你的英雄适配一般」）。
   - 协同分：与已选符文 tags 重合每个 +4（上限 +12）；与当前装备倾向（由 items 的 AD/AP/坦克属性粗判）契合 +5；理由里引用命中的 tags。
   - 排序后第一名标「推荐」，理由模板化生成中文一句话（如「盲僧的金色符文里排第 2，攻速流核心」）。分数与理由的生成逻辑写成独立纯函数并配单元测试。
6. **悬浮窗**：tkinter 实现，置顶、无边框、可拖动，默认停靠右上角；显示当前英雄、三候选排序（名次、符文名、grade 徽章色、理由、「我选了这个」按钮）、已选列表、状态行（监测中/已识别/等待对局）。深色半透明底。提供最小化与退出按钮。全局热键：F8 手动立即识别一次，F9 显示/隐藏悬浮窗。
7. **调试与校准**：`--debug` 模式把每次触发的截图与 OCR 结果存到 `debug/` 目录（带时间戳），并在日志里记录识别耗时；`--selftest` 模式用 `tests/` 下的合成卡片图跑离线识别测试（见下）。
8. **离线测试图**：写一个脚本 `make_test_images.py`，用 Pillow 按三卡布局合成测试图（深色背景、三张卡片、符文名大字、效果小字、稀有度边框色），生成至少 6 组不同组合（含棱彩/金/银混合、含易混淆名如珠光护手/珠光手镯），`--selftest` 必须全部识别正确才算通过。

## 工程要求
- Python 3.11+；依赖写入 `requirements.txt`（mss、rapidocr-onnxruntime、Pillow、requests；tkinter 用标准库）。
- 提供 `run.bat` 一键启动（自动建 venv 并装依赖，首次运行）。
- 代码结构：`app.py`（主循环）、`live_api.py`、`capture.py`、`ocr_engine.py`、`matcher.py`（符文名模糊匹配）、`recommend.py`（评分纯函数）、`overlay.py`、`data_loader.py`，每模块有简短中文注释。
- `README.md`：启动方法、无边框窗口模式要求、热键、调试方法、已知限制（独占全屏无法悬浮、全屏截图黑屏时改无边框）、数据更新方法。
- 单元测试：`tests/test_recommend.py`（评分逻辑）、`tests/test_matcher.py`（模糊匹配含错字用例），用 pytest 或 unittest 均可，必须能离线跑通。

## 验收标准
- `--selftest` 合成图 6 组全对；单元测试全绿。
- 无游戏运行时助手不报错，状态显示「等待对局」。
- 推荐函数对给定英雄+三候选+已选输入输出稳定排序与中文理由（测试覆盖）。
- 全程无任何游戏内存读取/注入/自动点击代码（自查并在汇报中声明）。
