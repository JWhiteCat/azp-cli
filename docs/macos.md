# macOS 云游戏使用指南

在 macOS 上运行仓库根目录的 `azp.py`，入口会加载 `azp_macos/`。Chrome 后端通过 CDP 向游戏标签页发送键盘、点击、拖动、滚轮、文本和相对视角事件，截图在浏览器内缩放和编码。

## 安装和启动

安装 Google Chrome，并在项目根目录创建 Python 3.12 环境。核心运行时也支持 Python 3.9，OCR 和 ONNX Runtime 需要与解释器匹配的安装包。

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-macos.txt
python -m pip install rapidocr-onnxruntime
python azp.py cloud launch --url manjuu --width 1280 --height 720
python azp.py status
python azp.py bg-snap --out snaps/check.jpg
```

第一次启动时，在专用 Chrome 窗口登录游戏。登录和排队页面可用 `page-snap` 查看，进入游戏后 `status` 返回画布尺寸、HUD 和小地图。

专用 Chrome 使用 `~/Library/Application Support/AZP/Chrome` 保存游戏登录。调试端口仅监听本机，桥接地址默认为 `127.0.0.1:19223`。结束桥接后，`python azp.py bridge start` 会重连同一浏览器。退出浏览器后，`cloud launch` 会使用同一目录重新启动。游戏登录过期时，在该窗口重新登录。[Chrome 独立调试目录说明](https://developer.chrome.com/blog/remote-debugging-port)

`cloud launch --url` 支持 `manjuu`、`manjuu-alt`、`163` 和自定义网址。游戏内识别与相对视角按官服 WellLink 页面校准。`cloud close` 关闭当前游戏标签页，`bridge stop` 结束本地桥接。`--backend cloud_web` 和 `cloudweb` 都指向 Chrome 后端。

需要接入日常 Chrome 的已登录游戏时，在该浏览器的 `chrome://inspect/#remote-debugging` 允许远程调试，然后运行 `python azp.py --browser existing bridge start`。后续命令也加全局选项 `--browser existing`，或设置 `AZP_BROWSER=existing`。此模式使用端口 `19222`。`AZP_CHROME_BINARY` 可指定专用浏览器可执行文件，`AZP_CHROME_USER_DATA_DIR` 可指定专用数据目录。

## 清体力

```bash
.venv/bin/python azp.py farm-crystal
```

命令复用或启动官服云游戏，从家园或大世界打开 F4 日常委托，进入「基础材料 → 结晶萃取」。它优先选择已解锁的难度Ⅱ。只有难度Ⅰ时先领取一份，再检查Ⅱ是否解锁。首次通关使用键鼠战斗，三星通关后使用游戏提供的 F1 自动战斗。

每份奖励消耗 30 点现有体力，每场最多三倍领取。领取前读取倍率和实际价格，领取后核对余额。余额低于 30 时返回游戏。命令以现有体力为预算。首次游戏登录和 Chrome 登录会话恢复通过专用窗口完成。

JSON 输出中的 `runs`、`stamina_spent`、`stamina_after` 表示已核实的结算次数、总消耗和最后读取的余额。领取提交后无法核实时，命令以非零退出码结束，并在 `unverified_claim` 中保留待核实的领取信息。

## 坐标、探索与识别

点击使用 1920×1080 逻辑坐标，宽屏 HUD 按锚点换算，再映射为 Chrome CSS 坐标。`click --raw` 接收原画布像素。`snap --full` 保留原始画布尺寸，默认截图在 Chrome 内按 0.67 倍缩放。需要高清 OCR 或模板对齐时，可用 `resize-window 1920 1080` 调整浏览器窗口。

`hold shift w --sec 1.5` 同时按住多个键。`type` 支持中文。`click-text` 用于大厅 DOM 按钮，`find` 和 `click-text --ocr` 查找游戏画面文字。`read-f` 可区分已建设施、待建设施和拍照点。

`pois`、`scan360`、`goto-bearing`、`fly-bearing`、`land` 和 `hunt-pois` 提供侦察、地面与飞行导航。游戏中先将已解锁的飞行坐骑设为默认 T 坐骑。`coop-explore --idle-sec 15` 和 `hunt-pois --idle-sec 15` 使用 macOS 物理输入空闲时间让权。奖励、家园收取、小游戏和断线恢复的参数可通过各子命令的 `--help` 查看。

离线地图可以先烘焙代价图并检查路线。

```bash
python azp.py nav-bake --map snaps/fixtures/world_map.jpg --name demo
python azp.py nav-obstacle nogo-add --name demo --id cliff --poly 850 400 930 400 930 460 850 460
python azp.py nav-plan --name demo --start 430 480 --goal 1500 500 --show-clearance --preview snaps/path.png
```

`nav-goto --trace-out snaps/route.png` 导出规划路线和实际轨迹。代价图支持净空加权、禁行区、动态障碍和旧版缓存。

也支持直接校验 AzurAssistant 路线（单 `.json` / 目录 / `.zip`）并借助用户自备导航图集索引（通过 `--assets-dir` 或 `AZP_ROUTE_ASSETS_DIR` 指定）定位全图坐标（`--local-map` 支持非 16:9 宽屏等比 SIFT 配准）：

```bash
python azp.py route-validate routes/pack.zip --assets-dir <nav_assets_dir>
python azp.py route-locate --assets-dir <nav_assets_dir> [--local-map] [--sift]
```

## 模块架构

`azp_macos/` 负责 macOS 上的 Chrome/CDP 通信、系统探针、Web 玩法与 CLI 调度，核心算法复用 `azp/` 下零平台 I/O 依赖的纯核心模块：

- **本地桥接与浏览器传输**：`azp_macos/bridge_auth.py`（回环校验、源站匹配与令牌文件）、`azp_macos/bridge_client.py`（桥接 HTTP 客户端）、`azp_macos/bridge_server.py`（Chrome CDP 端口发现与 `BridgeState` 会话服务）、`azp_macos/bridge_launcher.py`（守护进程启停、文件锁与云会话启动）、`azp_macos/bridge.py`（对外兼容门面与模块入口）、`azp_macos/cdp_ws.py`（RFC-6455 WebSocket + CDP RPC）、`azp_macos/isolated_chrome.py`（独立用户目录管理）和 `azp_macos/cloud.py`（云游戏生命周期）。
- **系统探针、画布与输入**：`azp_macos/os_probe.py`（CoreGraphics HID 空闲时长与前台应用 Bundle ID 检测）、`azp_macos/web_win.py`（画布几何读取、浏览器内缩放截屏与窗口尺寸调整）、`azp_macos/input_ctl.py`（CDP 键鼠与 WellLink 相对视角旋转）和 `azp_macos/vision.py`（任意宽高比响应式 HUD 与界面检测）。
- **导航、玩法与 CLI**：`azp_macos/nav_common.py`（共享导航常量、角度差、中止原因与组合键保持，解除 `actions.py` 与 `nav.py` 的循环依赖）、`azp_macos/actions.py`、`azp_macos/nav.py`（玩家朝向委托 `azp/minimap.py` 位图 IoU 模板匹配）、`azp_macos/minigames.py`、`azp_macos/cli_parsers.py`（按功能域拆分的 argparse 子命令解析器，含 `route-validate` / `route-locate`）和 `azp_macos/cli.py`（命令分发入口）。
- **结晶清体力（`farm-crystal`）**：`azp_macos/crystal_session.py`（会话恢复与进入可操作界面）、`azp_macos/crystal_ui.py`（原画布坐标下的结晶萃取界面与倍率/体力读取）、`azp_macos/crystal_battle.py`（战斗执行至结算弹窗）和 `azp_macos/crystals.py`（体力预算控制与已核实领取闭环）。
- **复用 `azp/` 纯核心与平台门面**：
  - 基础、坐标与小地图：`azp/_compat.py`、`azp/coords.py`（通过 `azp_macos/_compat.py` 与 `azp_macos/coords.py` 保持兼容重导出）、`azp/minimap.py`（规范化 `48×48` 完整箭头轮廓位图 IoU 朝向估计，抗 180° 翻转与 720p 色偏）。
  - 2.5D 寻路：`azp/navmesh_memory.py`、`azp/navmesh_bake.py`、`azp/navmesh_planner.py`、`azp/navmesh_localize.py`（对称 DoG 地形对比度、白/蓝图标掩码、次峰边距与分半验证），由 `azp_macos/navmesh.py` 封装 macOS 闭环执行器。
  - AzurAssistant 路线与图集定位：`azp/route_schema.py`（支持单 `.json` / 目录 / `.zip` 路线包及外部 `--assets-dir` / `AZP_ROUTE_ASSETS_DIR` 目录解析）、`azp/route_atlas.py`（`AZTD` 小地图地形索引 + `AZMF` SIFT 宽屏等比配准，支撑 `route-validate` 与 `route-locate`）。
  - YOLO / CV 检测：`azp/detector_yolo.py`、`azp/detector_cv.py`、`azp/detector_dataset.py`，由 `azp_macos/detector.py` 封装门面。
  - OCR 与语义感知：`azp/ocr_engine.py`、`azp/screen_semantics.py`，由 `azp_macos/ocr_tpl.py` 结合 Web CDP 异常恢复封装门面。

## YOLO 与验证

`yolo-detect` 从 `models/azp_yolo.onnx` 加载可选模型，缺少权重时使用 CV 和模板。`yolo-init-dataset` 和 `yolo-prelabel` 可从截图生成需要人工核对的训练集。训练环境中运行 `.venv-train/bin/python scripts/train_yolo.py --device mps` 可在 Apple Silicon 上训练与导出 ONNX，CPU 训练用 `--device cpu`。

macOS 回归测试放在 `tests/macos/`。

```bash
python tests/macos/test_offline.py
python tests/macos/test_navmesh.py
python -m unittest discover -s tests/macos
```

Chrome 端到端测试使用临时配置和本地网页，覆盖桥接重连、浏览器重启后的会话保留、坐标、截图和输入。`AZP_TEST_CHROME` 可指定用于测试的 Chromium 可执行文件。`farm-crystal` 的回归通过真实截图和模拟输入验证。
