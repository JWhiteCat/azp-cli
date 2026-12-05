# AZP — 蓝色星原：旅谣 大世界探索与自动化 CLI（PC / 内置云游戏 CloudShell）

针对 1920×1080 窗口化 PC 客户端（`AzurPromilia.exe`）与 **内置原生 WebView2 云游戏容器（`azp-cloud.exe`，免下载完整客户端、纯后台零抢占前台）** 实测沉淀的可复用 Python CLI 与脚本库（纯标准库 + `pywin32` / `PIL` / `numpy` / `scipy` + 轻量 `opencv` / `onnxruntime` / `rapidocr-onnxruntime`，内置 100Hz Win32 `BitBlt` 视觉追踪、`PrintWindow` 后台截屏、`PostMessageW -> WebView2 CDP` 后台键鼠与 3D 相对视角驱动、`WH_KEYBOARD_LL`/`WH_MOUSE_LL` 物理输入让权监测、`ViGEmBus` 虚拟 Xbox 手柄驱动、**3D 自由飞行与安全迫降（`fly-bearing` / `land`）+ 闭环 POI 自动清扫（`hunt-pois`）**、**2.5D 大地图代价网格 + A\* 寻路 + 在线障碍记忆**、**模板匹配 + RapidOCR 语义感知与异常复苏**，以及 **可选零 PyTorch ONNX YOLO 3D 目标检测插件**）。

## macOS 云游戏入口

macOS 上的 `python azp.py` 会自动路由至 `azp_macos/cli.py`，通过专用 Chrome 和 CDP 后台操作《云·蓝色星原》。专用浏览器保存自己的游戏登录，支持重连、宽屏坐标、截图、探索、AzurAssistant 路线校验/全图定位（`route-validate` / `route-locate`）和 `farm-crystal` 清体力；底层复用 `azp/` 中零平台 I/O 依赖的纯核心模块（`_compat`、`coords`、`minimap`、2.5D 寻路、`route_schema` / `route_atlas`、YOLO/CV 检测、OCR 与语义感知）。安装、模块架构和运行方法见 [macOS 使用指南](docs/macos.md)。

## 模块结构

代码采用**跨平台纯核心 + 平台门面 + 领域子命令**的分层架构；原有门面模块（`azp/cloud.py`、`azp/actions.py`、`azp/nav.py`、`azp/navmesh.py`、`azp/ocr_tpl.py`、`azp/detector.py` 与 `azp_macos/bridge.py` 等）保持完整重导出以兼容外部导入。

### 命令行入口与域拆分
- [azp.py](azp.py)：轻量统一命令行入口与兼容门面（macOS 自动转交 `azp_macos/cli.py`，支持 `--backend pc|cloud` 及别名 `cloud_web`/`cloudweb`，`AZP_BACKEND`/`AZP_CLOUD_*` 环境变量，惰性加载子命令处理器）
- [azp/cli/](azp/cli/)：Windows 域拆分 CLI 包 — [azp/cli/__init__.py](azp/cli/__init__.py)（`build_parser()` 与 `main()`）、[azp/cli/common.py](azp/cli/common.py)（全局 Cloud 参数与公共辅助）、[azp/cli/input_cmds.py](azp/cli/input_cmds.py)（窗口/截屏/键鼠）、[azp/cli/gameplay_cmds.py](azp/cli/gameplay_cmds.py)（探索/领奖/家园/协作/小游戏）、[azp/cli/nav_cmds.py](azp/cli/nav_cmds.py)（导航/飞行/POI 清扫/2.5D 寻路）、[azp/cli/route_cmds.py](azp/cli/route_cmds.py)（AzurAssistant 路线校验/图集定位/自动执行）、[azp/cli/quest_cmds.py](azp/cli/quest_cmds.py)（支线任务列表/追踪/传送/对话交物/闭环跟随）、[azp/cli/perception_cmds.py](azp/cli/perception_cmds.py)（视觉/OCR/异常恢复/YOLO）、[azp/cli/cloud_cmds.py](azp/cli/cloud_cmds.py)（CloudShell 生命周期、OCR 引导断线重连与后台手柄探测）

### 跨平台纯核心基础层（零 Win32 / macOS I/O 依赖）
- [azp/_compat.py](azp/_compat.py)：基于 OpenCV/NumPy 的 `scipy.ndimage` / `scipy.signal` 兼容层（`azp_macos/_compat.py` 为兼容重导出垫片）
- [azp/coords.py](azp/coords.py)：基于锚点的响应式坐标映射（`CanvasGeometry`、`infer_anchor`、`UI_POINTS` 及轮盘/星之旅录/红点坐标常量；`azp_macos/coords.py` 为兼容重导出垫片）
- [azp/backend.py](azp/backend.py)：零 Win32 依赖的活跃后端协议与注册表（`BackendProtocol`、`get_active_backend` / `use_backend` / `is_cloud_active`）
- [azp/vision.py](azp/vision.py)：1920×1080 校准的大世界 HUD（含护盾天蓝血条兼容、`Q` 技能槽 / 高空飞行 `G` 卡槽与亮白石面兜底、结合 `Q` 与地面 `Shift` 键帽防残留 `[Ctrl]` 误判的飞行态检测 `is_flying`、`获得` 暗底居中高光弹窗 `is_reward_popup` 识别与防加载屏误判，以及非战斗血条绯红扣血检测 `hazard_vignette`）/ 夜间蓝黑与日间浅白加载屏 / `[F]` 交互条 / 奇波解谜发光与 `[Q]` 提示徽标 / 确认弹窗 / 战斗血条（含 `y=80..740` 顶部世界头目大血条）/ 顶部红点 / 截图后处理与 UID 打码（`to_rgb_1080`、`postprocess_capture`、`mask_uid_image`）
- [azp/minimap.py](azp/minimap.py)：纯离线小地图感知（POI 连通域聚类、自动适配 CloudShell 720p H.264 柔化白标 `192`+低饱和度阈值、规范化 `48×48` 完整箭头轮廓位图 IoU 朝向估计 `match_arrow_orientation`——亮橙优先 + 金色 + 720p 色偏三级阈值与 3 点抛物线细化，彻底消除 180° 翻转、抗夜间与星脉误判的蓝莲花任务标 `detect_minimap_quest_marker`、`is_home_ranch` 家园判定）

### 跨平台感知、2.5D 寻路与图集路线（去重纯核心 + 平台门面）
- **2.5D 大地图寻路**：纯核心拆分为 [azp/navmesh_memory.py](azp/navmesh_memory.py)（在线障碍记忆、轨迹、3D 传送门与静态多边形禁行区 No-Go）、[azp/navmesh_bake.py](azp/navmesh_bake.py)（大地图语义代价网格烘焙与禁行区栅格化）、[azp/navmesh_planner.py](azp/navmesh_planner.py)（EDT 净空走廊权重、8 邻域 A\* / Dijkstra 寻路、净空约束拉直与反死锁 `push_through` 自愈）、[azp/navmesh_localize.py](azp/navmesh_localize.py)（对称 DoG 地形对比度、白/蓝图标膨胀掩码、能量下限截断、3 点抛物线亚像素定位、次峰边距排序与左右分半防误配验证）；由 [azp/navmesh_runner.py](azp/navmesh_runner.py) + [azp/navmesh.py](azp/navmesh.py)（Windows 门面）与 [azp_macos/navmesh.py](azp_macos/navmesh.py)（macOS 门面）封装闭环执行（`nav-bake` / `nav-plan` / `nav-obstacle` / `nav-localize` / `nav-goto`，支持 `ground` / `fly` 双层模式）
- **AzurAssistant 路线与图集定位**：跨平台纯核心 [azp/route_schema.py](azp/route_schema.py)（兼容 `schemaVersion 1..4` 路线与 `maps.json` 目录，支持单 `.json` / 目录 / `.zip` 路线包，优先读取 `--assets-dir` / `AZP_ROUTE_ASSETS_DIR`，未指定时自动发现仓库根目录 `assets/navigation/`，仓库不内嵌外部 `.bin` 文件；跨设备部署与 AI 自动配置见 [路线与云游戏部署指南](docs/route-setup.md)）与 [azp/route_atlas.py](azp/route_atlas.py)（`AztdTerrainIndex` 亚像素 DoG+分半校验小地图定位，兼容 1080p 与 720p CloudShell；惰性加载 `AzmfFeatureIndex` SIFT+RANSAC 大地图配准，支持宽屏等比缩放）；Windows 闭环执行器 [azp/route_runner.py](azp/route_runner.py)（跨区切换、地图拖拽与 2× OCR 抽屉核验传送、无传送起点自动引导出村或就近星脉传送、loading/受击闪烁防抖与毒雾阵亡自动复苏恢复、大地图锚点兜底恢复、AZTD+IoU 闭环走点与位移朝向兜底、含近距步进的全程二段跳越障、`[F]` OCR 过滤采集、神秘奇波蛋弹窗自动关闭及 stderr 实时步进日志，`route-validate` / `route-locate` / `route-run` 均支持 PC 与 `--backend cloud`）
- **ONNX YOLO 与混合 CV 检测**：纯核心拆分为 [azp/detector_yolo.py](azp/detector_yolo.py)（零 PyTorch ONNXRuntime YOLOv8/YOLO11 推理、letterbox 与 NMS 解码）、[azp/detector_cv.py](azp/detector_cv.py)（坐骑光环与抗夜空/720p 菜鸡 `R` 声呐蓝标 CV + `HybridDetector` 基类）、[azp/detector_dataset.py](azp/detector_dataset.py)（UID 打码训练集冷启动与自动预标注）；由 [azp/detector.py](azp/detector.py) / [azp_macos/detector.py](azp_macos/detector.py) 提供平台门面（`yolo-detect` / `yolo-bench` / `yolo-init-dataset` / `yolo-prelabel`）
- [scripts/train_yolo.py](scripts/train_yolo.py)：复用 `azp/detector_yolo.py` 解码合约，在独立 Python 3.12 训练环境（`.venv-train`）下执行 YOLO11n 10 类训练、验证、ONNX 导出（`models/azp_yolo.onnx` + `models/azp_yolo_metrics.json`）及验证集预测可视化（`yolo_dataset/_qc/preds/`）
- **模板匹配 + RapidOCR 语义感知与异常复苏**：纯核心拆分为 [azp/ocr_engine.py](azp/ocr_engine.py)（RapidOCR ONNX 引擎与 OpenCV `TM_CCOEFF_NORMED` 模板匹配 + `templates/` 图标库）、[azp/screen_semantics.py](azp/screen_semantics.py)（`read-f` 含 720p 紧裁剪兜底与 `photo_spot` / `facility` / `built_facility` 分类、`hud-markers` 3D 悬浮距离标、`map-pois` 大地图 POI 提取、`check-anomaly` 死亡/教学/维修材料 `0/10` 校验）；Windows 实机恢复由 [azp/recovery.py](azp/recovery.py) + [azp/ocr_tpl.py](azp/ocr_tpl.py) 提供，macOS 经由 [azp_macos/ocr_tpl.py](azp_macos/ocr_tpl.py) 提供

### Windows 后端、输入与大世界玩法模块
- [azp/cloud_protocol.py](azp/cloud_protocol.py) & [azp/cloud_config.py](azp/cloud_config.py)：纯标准库 CloudShell `PostMessageW` 协议打包（VK/扩展键 `lParam`、`WM_CHAR` UTF-16 代理对、`MK_XBUTTON2` 相对视角分步钳位）与 URL 预设/可执行文件配置解析
- [azp/cloud.py](azp/cloud.py)：内置云游戏后端（面向原生 C++20/WebView2 `CloudShell` 窗口 `Azp.CloudShell`，`PrintWindow` 纯后台截屏、`PostMessageW` 后台键鼠/滚轮/`WM_CHAR` 文本与 `MK_XBUTTON2` 3D 相对视角旋转、`1920×1080` 逻辑坐标自动等比缩放至 `1280×720` 物理客户区、支持 `manjuu` / `manjuu-alt` / `163` 预设或自定义 URL、独立持久化的 `cache/cloud-shell/WebView2` 登录态目录，接入 `azp/backend.py` 活跃后端注册表）
- [CloudShell/](CloudShell/)：原生 Windows C++20 WebView2 云游戏壳（静态 CRT `/MT` + 静态 `WebView2LoaderStatic.lib`，输出单文件 `CloudShell/dist/azp-cloud.exe`，内置反遮挡休眠参数、`InputBridge` 与 `cloud_policy.js` 指针锁定/前台状态桥接）
- [azp/win.py](azp/win.py)：PC 端 DPI 感知窗口定位（含 `IsIconic` 最小化窗口自动检测与 `SW_RESTORE` 恢复）、焦点管理、前台/后台 `PrintWindow` 客户区截屏、`user_idle_seconds()` 空闲检测、UIPI 管理员权限预检
- [azp/input_ctl.py](azp/input_ctl.py)：基于 `SendInput` 硬件扫描码（`KEYEVENTF_SCANCODE`）的键鼠控制器、3D 相对视角旋转、地图拖拽与滚轮缩放
- [azp/gamepad.py](azp/gamepad.py)：基于本机 `ViGEmBus` / `ViGEmClient.dll` 的虚拟 Xbox 360 手柄驱动
- [azp/actions.py](azp/actions.py)：核心可中断跑图收集、骑乘（`mount`）、360° 侦察（`scan360`）、奇波轮盘解谜（`kibo-puzzle`）、星结捕获（`capture`）、自动战斗切人（`combat`）、对话/弹窗推进与大世界巡逻（`explore`），同时兼容重导出 `azp/rewards.py` 与 `azp/world_ops.py`
- [azp/rewards.py](azp/rewards.py)：一键领奖与增效设施建造（日常/游记 `claim-daily`、星之旅录 `claim-journal`、山谷秘藏支持自动下滚翻页领取 Lv.6+ 的 `claim-valley`、星临旅记 `claim-events`、星临图志 `claim-codex`、支持多词条 `[F]` 列表重试的 `build-facility`）
- [azp/world_ops.py](azp/world_ops.py)：世界地图区域切换（`world-map`）、地图传送+抽屉关闭与边缘居中+等待加载（`teleport`）、退出家园（`exit-home`）及家园一键收取（`home-harvest`）
- [azp/nav.py](azp/nav.py)：导航门面，提供地面按罗盘方位导航（`goto-bearing`，含 `95°` 180° 翻转护栏）与不依赖自定义排布的 9 格菱形奇波轮盘自动求解（`solve-puzzle`），并重导出 `azp/minimap.py`、`azp/flight.py` 与 `azp/poi_hunter.py`
- [azp/flight.py](azp/flight.py)：**3D 自由飞行导航（`fly-bearing`，校准 `5.8/5.5 px/deg` 飞行偏航闭环 + `W+Space` 斜爬坡 + 永不按 `S` + 毒雾扣血熔断）与零坠伤安全降落（`land`）**
- [azp/poi_hunter.py](azp/poi_hunter.py)：**闭环小地图 POI 自动清扫（`hunt-pois`，遇崖切飞行、不可达跳过记忆、周期 `Tab` 探索扫描、自动解谜/建设施/跳过已建建筑/清怪拾取/人工让权）与 `Tab` 探索声呐 3D 悬浮标追踪拾取（`tab-scan` / `tab-loot`，严格不触发 `G` 抓奇波）**
- [azp/quests.py](azp/quests.py)：**支线任务感知与闭环自动化**（`quest-status` / `quest-list` / `quest-track` 含 720p 模糊匹配与 `--row` 行号定位 / `quest-warp` 跨区与同区最近星脉一键传送 / `quest-dialog` 含半透明 `AUTO`+`SKIP` 识别、跳过确认不再提示、对话分支 `[F]`、黑屏旁白推进、道具交付 `提交` 与典籍面板 `Esc` 退出 / `quest-follow` 结合 `templates/hud_quest.png` 3D 蓝莲花标与小地图方位、自动飞行越障、屏蔽路边商店/奇波对决、`V` 一键调整次日时间与自动战斗对话）
- [azp/minigames.py](azp/minigames.py)：100Hz/25Hz `BitBlt` / CloudShell `PrintWindow` 实时视觉小游戏求解器（`solve-zuzanka` 11/12 三星通关、`solve-race` 坐骑挑战支持 ONNX YOLO 或抗水晶山白核 CV、`solve-cabbage` 变身菜鸡默认 27ms 抗夜空 `R` 声呐蓝标 CV + `--model` 可选 ONNX YOLO）
- [azp/bg_play.py](azp/bg_play.py)：PC 端 `PrintWindow` + `ViGEmBus` 虚拟手柄后台探测模块（`bg-test` / `bg-explore`）
- [azp/coop.py](azp/coop.py)：PC 端空闲协作探索模块（`coop-explore`，`PhysicalInputMonitor` 区分物理操作与注入 `SendInput`，人工动键鼠 ~30ms 内松键让权，支持自动退出家园）

### macOS 云游戏模块（`azp_macos/`）
- **本地 CDP 桥接与浏览器生命周期**：[azp_macos/bridge_auth.py](azp_macos/bridge_auth.py)（回环校验与令牌文件）、[azp_macos/bridge_client.py](azp_macos/bridge_client.py)（HTTP 客户端）、[azp_macos/bridge_server.py](azp_macos/bridge_server.py)（CDP 发现与会话服务）、[azp_macos/bridge_launcher.py](azp_macos/bridge_launcher.py)（守护进程启停与文件锁）、[azp_macos/bridge.py](azp_macos/bridge.py)（兼容门面）、[azp_macos/cdp_ws.py](azp_macos/cdp_ws.py)（零依赖 RFC-6455 WebSocket + CDP）、[azp_macos/isolated_chrome.py](azp_macos/isolated_chrome.py)（独立 Chrome 配置目录）、[azp_macos/cloud.py](azp_macos/cloud.py)（云游戏会话管理）
- **系统探针、画布与键鼠**：[azp_macos/os_probe.py](azp_macos/os_probe.py)（CoreGraphics HID 空闲时间与前台应用检测）、[azp_macos/web_win.py](azp_macos/web_win.py)（画布检查、浏览器内压缩截屏与窗口缩放）、[azp_macos/input_ctl.py](azp_macos/input_ctl.py)（CDP 键鼠与 WellLink 相对视角）、[azp_macos/vision.py](azp_macos/vision.py)（任意宽高比响应式 HUD 检测）
- **导航、玩法、清体力与 CLI**：[azp_macos/nav_common.py](azp_macos/nav_common.py)（共享导航常量与按键保持，解耦 `actions.py`/`nav.py` 循环依赖）、[azp_macos/actions.py](azp_macos/actions.py)、[azp_macos/nav.py](azp_macos/nav.py)（朝向估计委托 `azp/minimap.py` 位图 IoU）、[azp_macos/minigames.py](azp_macos/minigames.py)、[azp_macos/cli_parsers.py](azp_macos/cli_parsers.py)（分域子命令参数解析器，含 `route-validate` / `route-locate`）与 [azp_macos/cli.py](azp_macos/cli.py)（命令分发入口）；结晶清体力（`farm-crystal`）拆分为 [azp_macos/crystal_session.py](azp_macos/crystal_session.py)、[azp_macos/crystal_ui.py](azp_macos/crystal_ui.py)、[azp_macos/crystal_battle.py](azp_macos/crystal_battle.py) 与 [azp_macos/crystals.py](azp_macos/crystals.py)

### 测试套件
- [tests/test_offline.py](tests/test_offline.py)：基于实机（UID 已打码）截图的离线视觉、位图 IoU 朝向估计、导航、家园/弹窗及 UID 打码回归测试
- [tests/test_cloud.py](tests/test_cloud.py)：CloudShell URL 预设、CLI 参数构造、VK/扩展键 `lParam`、`WM_CHAR` UTF-16 代理对、`MK_XBUTTON2` 3D 相对视角分步钳位、`1920×1080 -> 1280×720` 坐标缩放及 `--backend cloud` 全链路离线单元测试
- [tests/test_navmesh.py](tests/test_navmesh.py)：2.5D 代价图烘焙、EDT 净空、禁行区、A\* 寻路、`push_through` 自愈、DoG/次峰边距/分半校验小地图定位与 CLI 集成离线测试
- [tests/test_routes.py](tests/test_routes.py)：AzurAssistant 路线 JSON / `.zip` 解析校验、`AZTD`/`AZMF` 离线定位、传送拖拽与抽屉 OCR、走点二段跳/位移朝向兜底、蛋展示弹窗关闭及 Windows/macOS CLI 集成离线测试
- [tests/macos/](tests/macos/)：macOS 离线回归（[tests/macos/test_offline.py](tests/macos/test_offline.py)、[tests/macos/test_navmesh.py](tests/macos/test_navmesh.py)）与 `unittest` 全量套件（覆盖桥接模式、独立 Chrome、后端、感知、导航与 `farm-crystal` 清体力）

## 前置权限与环境说明

- **PC 客户端（`--backend pc`）**：`AzurPromilia.exe` 以管理员权限运行；请确保在**管理员权限终端**下运行，并通过 `python azp.py status` 确认 `privilege.can_send_input == true` 且窗口为 **`1920×1080`**（视觉函数会自动缩放，但 PC 端 `client_to_screen()` 点击与 GDI `BitBlt` 小游戏抓屏按 `1920×1080` 像素直出，不做等比缩放，因此原生 PC 端仅完整兼容 `1920×1080`）。
- **内置云游戏 CloudShell（`--backend cloud`，零抢占前台、无需管理员权限）**：
  - 依赖 Windows 本机已安装的 Microsoft Edge WebView2 Runtime；构建阶段需要 Visual Studio 2022 C++ / CMake（首次运行 `python azp.py cloud build` 会自动下载并校验 WebView2 NuGet SDK，产物输出至 `CloudShell/dist/azp-cloud.exe`）。
  - 默认打开官方《云·蓝色星原》网页端（`manjuu` -> `https://azurpromilia.manjuu.com/cloudgame`），也可切换 `--cloud-url manjuu-alt`（`https://azurpromilia.manjuu.com/cloud/`）、`--cloud-url 163`（`https://cg.163.com`）或任意 `http(s)://` 地址；登录 Cookie 与缓存持久化保存在 `cache/cloud-shell/WebView2`。
  - **分辨率兼容（同时兼容 720p 与 1080p 及任意 16:9 尺寸）**：所有操作通过 `PrintWindow` 后台截屏与 `PostMessageW -> WebView2 CDP` 投递，逻辑坐标保持 `1920×1080` 并按物理客户区真实宽高自动等比缩放，视觉/OCR 统一归一化，`azp/minimap.py` 按截图宽度 `<= 1360` 自动切换 720p 抗压缩阈值与 1080p 原生阈值。默认 `1280×720`（截屏 ~20–25ms，流畅度高）；若显示器为 2K+ 或 100% DPI 缩放，可用 `--width 1920 --height 1080` 启动以获得 1:1 像素对齐与更高 OCR/模板识别稳定性（`PrintWindow` 单帧耗时约升至 ~40–55ms）。
  - **自动隐藏悬浮球与延迟角标（默认开启，支持运行中热切换）**：`python azp.py cloud launch` 默认启用 `--hide-floating-ball`（可通过 `--no-hide-floating-ball` / `--no-cloud-hide-floating-ball` 或 `AZP_CLOUD_HIDE_FLOATING_BALL=0` 关闭），在后台运行或自动化输入期间自动将《云·蓝色星原》悬浮球与网络延迟角标（简洁/详细模式）设为 `visibility: hidden; pointer-events: none;` 消除截图遮挡与吞点击，前台手动点击窗口时自动恢复显示；对已运行的 CloudShell 再次执行 `cloud launch --[no-]hide-floating-ball` 会通过 `WM_APP + 1` 实时热生效，无需重启会话。
  - **云游戏网页悬浮球推荐设置**：网页悬浮球本身不支持切换分辨率（分辨率由 CloudShell 启动窗口尺寸 `--width/--height` 控制）；建议在悬浮球内将画质设为 **原画**、帧率 **60帧**、**开启画质增强**、**关闭网络状态显示**（减少画面压缩糊化与叠加开销）。
- **大世界探索推荐配置**：
  - **推荐坐骑**：**森彩灵蝶**（适合大世界探索与 `fly-bearing` / `hunt-pois` 自由飞行越崖，建议设为默认按 `T` 召唤坐骑）。

## 常用命令速查

```powershell
# 0. 内置云游戏 CloudShell（纯后台零抢占前台，无需管理员权限）
python azp.py cloud build                                   # 编译原生 C++20 WebView2 容器 -> CloudShell/dist/azp-cloud.exe
python azp.py cloud launch                                  # 启动官方《云·蓝色星原》网页端 (默认 1280x720，自动保存登录态，默认自动隐藏悬浮球与延迟角标)
python azp.py cloud launch --no-hide-floating-ball          # 关闭自动隐藏悬浮球/延迟角标（若外壳已运行则实时热切换）
python azp.py cloud launch --width 1920 --height 1080       # 以 1080p 启动（2K+ 屏/100% 缩放推荐，与 720p 无缝兼容）
python azp.py cloud launch --url 163 --width 1280 --height 720  # 切换网易云游戏或自定义 URL
python azp.py cloud status                                  # 查看容器进程、截屏耗时、HUD/红点/小地图状态
python azp.py cloud reconnect --timeout 75                  # OCR 引导一键从挂机断线（code=1020 -> 开始游戏 -> 开始旅程）自动恢复至大世界 HUD
python azp.py --backend cloud snap --out snaps/cloud.png    # 纯后台 PrintWindow 截屏
python azp.py --backend cloud click 960 540                 # 1920x1080 逻辑坐标自动缩放到物理客户区后台点击
python azp.py --backend cloud turn --dx 360                 # MK_XBUTTON2 协议后台旋转 3D 视角
python azp.py --backend cloud run --dir w --sec 2.5         # 后台冲刺移动（不抢占桌面焦点/键鼠）
python azp.py --backend cloud type "hello"                  # WM_CHAR UTF-16 后台文本输入
python azp.py --backend cloud click-text "开始旅程"          # RapidOCR 找字并后台点击
python azp.py --backend cloud hunt-pois --steps 6           # 直接复用大世界探索/寻路/领奖/小游戏等全部子命令
python azp.py cloud close                                   # 优雅关闭窗口（保留 cache/cloud-shell/WebView2 登录态）

# 1. PC 端状态、后台截屏与小地图 POI 侦察
python azp.py status                                        # 窗口/UIPI权限/HUD/家园/红点/小地图
python azp.py bg-snap --out snaps/bg.png                    # PrintWindow 后台截屏（不抢前台焦点）
python azp.py pois                                          # 小地图玩家朝向与未完成 POI 方位聚类
python azp.py scan360 --out-dir snaps/scout --prefix s1     # 4 方向 360° 全景侦察

# 2. 移动、罗盘导航、家园收取与地图传送
python azp.py mount --select wolf                           # 切换指定奇波坐骑 (wolf 速800 / bird 速350)
python azp.py home-harvest                                  # 进家园一键收取尘石/矿/木/结晶并自动返回大世界
python azp.py exit-home                                     # 退出星临者的家园 (H -> 确认 -> 等待大世界 HUD)
python azp.py goto-bearing 273.3 --sec 3.0                  # 对齐罗盘方位并冲刺拾取
python azp.py fly-bearing 85 --sec 4.0 --climb 3.5 --land   # 3D 自由飞行导航（W+Space 越崖 + 3 轮飞行偏航对齐 + 毒雾熔断 + Ctrl 零坠伤迫降）
python azp.py land                                          # 从高空安全按 Ctrl 降落至触地后再按 T 下坐骑（零坠伤）
python azp.py hunt-pois --steps 12 --idle-sec 15            # 闭环小地图 POI 自动清扫（遇崖切飞行、周期 Tab 扫描、不可达跳过、自动解谜/建设施/战斗拾取，动键鼠 ~30ms 让权）
python azp.py tab-scan                                      # 触发游戏内 Tab 探索声呐扫描，输出 3D 悬浮图标（宝箱/挑战/乌咪/奇波蛋）及转向 steer_dx
python azp.py tab-loot --steps 10 --kinds chest wumi        # 基于 Tab 声呐的闭环 3D 悬浮标追踪拾取（5s 声呐冷却/720p 转向阻尼/背后 180° 回头/高台飞行攀爬/矮坎跳跃脱困，不按 G 抓奇波）
python azp.py sweep-area --hops 4 --hop-sec 4.5             # 多跳空中网格清扫：串联 fly-bearing + tab-loot + hunt-pois 自动扫荡子区域（不按 G 抓奇波）
python azp.py nav-plan --name sprout_valley --start 820 540 --goal 1386 241 --clearance-weight 1.0 --preview snaps/plan.png --show-clearance  # EDT 净空走廊加权规划与净空可视化预览
python azp.py nav-obstacle nogo-add --name sprout_valley --id cliff_a --nogo-mode ground --poly 900 400 980 400 980 480 900 480 --reason cliff  # 添加静态多边形禁行区
python azp.py nav-obstacle nogo-del --name sprout_valley --id cliff_a                    # 删除指定 ID 的静态禁行区
python azp.py nav-obstacle reset-push-through --name sprout_valley                       # 重置反死锁 push_through 穿透标记
python azp.py nav-goto --name wolf_central --goal 1386 241 --mount --trace-out snaps/nav_trace.png  # 2.5D A* 寻路导航并导出规划/实测轨迹 PNG+JSON（支持 --mount 或 --mode fly）
python azp.py world-map sprout_valley                       # 切换世界地图至新芽山谷 / charlulu
python azp.py teleport 890 610                              # 打开地图→点击锚点→点击传送→等待加载完成

# 3. 解谜、捕获、战斗与小游戏
python azp.py kibo-puzzle light                             # 释放指定属性奇波解谜
python azp.py solve-puzzle                                  # 自动轮询奇波轮盘属性直至解谜成功
python azp.py capture --throws 1                            # 星结捕获奇波 (G + LMB)
python azp.py combat --sec 16.0 --no-early-exit             # 多波次裂隙战斗轮换
python azp.py solve-zuzanka --max-drops 12 --lead 0.23      # 搭建祖赞卡之梯 100Hz 自动叠塔
python azp.py solve-race --max-sec 65 --gain 0.30           # 坐骑挑战 25Hz 实时转向（支持 --model ONNX YOLO 或抗蓝水晶 CV）
python azp.py solve-cabbage --max-sec 45                    # 变身菜鸡 25Hz 发光绿种子追踪（支持 --model ONNX YOLO）

# 4. 模板匹配 + RapidOCR 语义感知、异常复苏 & ONNX YOLO 检测管线
python azp.py map-pois --frame snaps/g3_map_now.png         # 提取大地图星脉/增效设施/头目坐标（直接喂给 nav-plan/nav-goto）
python azp.py hud-markers                                   # 识别 3D 视野悬浮图标（宝箱/挑战/乌咪/奇波蛋）+ OCR 距离(m)
python azp.py read-f                                        # OCR 读取当前 [F] 交互提示并分类
python azp.py check-anomaly                                 # 检测死亡复苏/教学弹窗/修复材料不足/建造卡片/冻结气泡
python azp.py recover --auto-confirm                        # 一键自动恢复异常界面回到大世界 HUD
python azp.py yolo-detect                                   # 运行 ONNX YOLO（models/azp_yolo.onnx）或混合 CV/模板降级检测
python azp.py yolo-bench --model models/azp_yolo.onnx       # 压测零 PyTorch ONNXRuntime 推理耗时与 FPS
python azp.py yolo-init-dataset --max-images 120            # 从 snaps/ 自动采样并打码 UID 生成 Ultralytics 训练集框架
python azp.py yolo-prelabel                                 # 使用模板+CV 自动生成初始 YOLO .txt 标注
.venv-train\Scripts\python.exe scripts/train_yolo.py --epochs 50 --verify-azp-bench  # 在隔离 Py3.12 环境中训练 YOLO11n 并导出 models/azp_yolo.onnx

# 5. AzurAssistant 兼容路线自动执行（支持单 .json / 目录 / .zip 路线包，PC 与 --backend cloud 通用）
# 导航图集索引（maps.json + *.bin）自动发现于 assets/navigation/（亦支持 --assets-dir 或 AZP_ROUTE_ASSETS_DIR）；跨设备一键部署包与 AI 自动配置提示词见 docs/route-setup.md
python azp.py route-validate routes --verify-hashes                  # 校验目录内全部路线格式与图集 SHA-256 哈希
python azp.py route-validate "routes/采蛋路线（2026_12_4）.zip" --verify-hashes  # 校验单个 .zip 路线包与图集边界
python azp.py --backend cloud route-locate [--local-map] [--sift]    # 基于 AZTD 小地图地形 / AZMF 大地图 SIFT 定位全图坐标 (X, Y) 与朝向
python azp.py --backend cloud route-run "routes/采蛋路线（2026_12_4）.zip" --dry-run  # 干跑预览跨区传送、走点与采集计划（不发送输入）
python azp.py --backend cloud route-run "routes/采蛋路线（2026_12_4）.zip" --pickup --skip-stuck --continue-on-error  # 自动跨区传送、闭环走点、二段跳/3D飞行越障、[F] 采集与神秘蛋弹窗关闭（支持 --start-index / --end-index / --no-teleport / --allowlist / --skip-stuck）

# 6. 支线任务自动化（长路余音 / 跨区传送 / 智能对话交物 / 闭环跟随）
python azp.py --backend cloud quest-list --tab side --pages 2         # 打开 J 任务日志并 OCR 读取长路余音列表
python azp.py --backend cloud quest-track "林间白影"                  # 模糊匹配并追踪指定支线（亦支持 --row 1 绕过 OCR 错字）
python azp.py --backend cloud quest-warp "甘泉的恩惠"                 # 一键追踪并传送至距离目标最近的已激活星脉（支持跨区与同区）
python azp.py --backend cloud quest-status                            # 检视左侧 HUD 目标、小地图蓝莲花、3D 距离标与 [F] 交互提示
python azp.py --backend cloud quest-dialog --max-steps 25             # 智能推进对话、点击 >> SKIP、勾选不再提示、选分支 [F]、提交道具与退出典籍
python azp.py --backend cloud quest-follow --steps 6 --fly            # 闭环跟随当前追踪任务（3D 标/小地图导航、飞行越障、V 调整时间、自动战斗与对话）

# 7. 空闲协作、一键领奖与提交前工具
python azp.py coop-explore --idle-sec 15 --steps 20         # PC 端空闲协作探索（物理动键鼠 ~30ms 立即让权）
python azp.py claim-daily                                   # 一键领取 F5 日常活跃 + F2 游记奖励
python azp.py claim-journal                                 # 一键领取 Y 星之旅录各页签任务与积分里程碑
python azp.py claim-valley                                  # 一键领取 M -> 探索度 -> 山谷秘藏奖励
python azp.py claim-events                                  # 安全领取 F1 星临旅记活动奖励
python azp.py claim-codex                                   # 一键领取 Esc -> 星临图志 -> 调查奖励
python azp.py build-facility                                # 自动修复/建造附近增效设施 (F -> 确认/建造)
python azp.py mask-uid snaps/a.png --out snaps/a_masked.png # 提交截图前对左下角 UID 进行纯色打码
```

## 参与贡献与开发规范

欢迎提交 Issue 与 Pull Request。开发与提交前请先阅读 [开发与 PR 规范（CONTRIBUTING.md）](CONTRIBUTING.md)，遵守跨平台纯核心分层、Conventional Commits、文档同步与截图 UID 打码要求，并运行本地自检：

```powershell
ruff check .
python tests/test_offline.py
python tests/test_cloud.py
python tests/test_navmesh.py
python tests/test_routes.py
python tests/macos/test_offline.py
python tests/macos/test_navmesh.py
python -m unittest discover -s tests/macos
```
