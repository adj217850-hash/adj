# 任务：DirectComposition 全屏悬浮窗（overlay_dx）

## 背景（实测结论）
- 现 tkinter 悬浮窗（WS_POPUP + WS_EX_LAYERED + TOPMOST）在英雄联盟独占全屏下不被合成显示（桌面正常、游戏内不可见；窗口矩形/置顶/Z 序均正常）。
- 目标：用 DirectComposition + DXGI composition swapchain 做悬浮窗，使其在全屏（FSO/independent flip）下也能被 DWM 合成显示，类似 Game Bar widget / 虎牙式悬浮。不注入游戏进程、不读内存、不自动点击。

## 交付物
新增 `overlay_dx.py`，接口与现有 `overlay.py` 的 Overlay 类保持一致（app.py 可无感切换）：
- `Overlay(on_pick, on_correct)` 构造；`set_state(...)` / 现有 overlay 的公开方法逐一对齐（先读 overlay.py 接口再实现，缺一不可）。
- app.py 增加 `--overlay dx|tk` 参数，Windows 默认 dx；dx 初始化失败时自动回退 tk 并在状态行提示。

## 技术方案（ctypes COM，禁止引入 pywin32 以外的新重型依赖；pywin32 可用但优先 ctypes）
1. 窗口：Win32 `CreateWindowExW`，样式 WS_POPUP，扩展样式 WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOREDIRECTIONBITMAP | WS_EX_LAYERED（按需）| WS_EX_TRANSPARENT 仅在非交互区？整窗需要鼠标点击选卡与拖动：不要整窗透明穿透；用 WM_NCHITTEST 返回 HTCLIENT/HTCAPTION 分区（标题栏拖动、按钮区点击）。
2. D3D11：`D3D11CreateDevice`（BGR support flag），DXGI factory `CreateSwapChainForComposition`（2 buffers, B8G8R8A8_UNORM, FLIP_SEQUENTIAL, alpha premultiplied）。
3. DirectComposition：`DCompositionCreateDevice` → `CreateTargetForHwnd` → `CreateVisual` → `SetContent(swapchain)` → root visual → `Commit`。
4. 渲染：Direct2D device context 绑定 swapchain surface；UI 先用 PIL 渲染成 BGRA 位图（复用现有配色/布局逻辑：标题、状态行、候选卡片含评级徽章/理由/「我选了这个」按钮、已选列表、手动修正下拉改为点击循环切换），状态变化时 `CreateBitmap` 上传并 DrawBitmap 后 Present(1,0)。字体：PIL 用系统字体 msyh.ttc/msyhbd.ttc（找不到回退 simhei），禁止用默认点阵字体渲染中文。
5. 消息循环：独立线程跑 Win32 message loop；与 app 主线程通信用现有回调 + 线程安全队列（参照 overlay.py 现有线程模型）。热键 F8/F9 沿用现有全局热键实现（若在 app.py 中则不动）。
6. 位置：右上角，x = 屏宽 - 窗宽 - 12，y = 12；DPI 感知 SetProcessDpiAwareness(2) 在创建窗口前调用；可拖动，拖动后记住位置（仅内存）。
7. 每 2 秒 SetWindowPos(HWND_TOPMOST, SWP_NOACTIVATE) 重新置顶。

## 验收
- 全部单元测试通过（38 个，新增 overlay_dx 的纯逻辑测试：布局矩形、命中测试、位图尺寸计算，不依赖真实窗口）。
- `--selftest` 保持 12/12。
- 提供 `python overlay_dx.py --demo` 独立演示：显示示例三选一推荐窗 10 秒自动关闭（供人工/截图验证）。
- 红线自检：无注入、无内存读取、无自动点击/按键代码；COM 失败时干净回退 tk。
- 汇报：实现要点、demo 是否成功创建窗口与 swapchain、测试结果。
