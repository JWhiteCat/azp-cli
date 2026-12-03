# macOS 云游戏操作

从仓库根目录运行 `.venv/bin/python azp.py`，入口在 macOS 加载 `azp_macos/`。安装、参数和测试方法见 [macOS 使用指南](../../../../docs/macos.md)。

1. 用 `cloud launch` 打开专用 Chrome 窗口，或用 `bridge start` 重连该窗口。首次游戏登录在专用窗口完成。用 `bridge status` 查看连接，登录和排队页面用 `page-snap`，游戏画面用 `bg-snap`。用户选择日常 Chrome 时，命令前加全局选项 `--browser existing`。
2. 在 `status` 中检查 `can_send_input`、`vision.in_world_hud` 和 `in_home_ranch`。从家园返回大世界用 `exit-home`，异常界面先用 `check-anomaly` 识别。`farm-crystal` 可以从家园、大世界或日常委托入口开始。
3. 用户要求消耗现有体力刷角色经验时，运行 `farm-crystal`。结束后检查 `stamina_spent`、`stamina_after` 和结算次数。若 `unverified_claim` 有内容，先观察游戏结算与余额，再决定恢复步骤。
4. 探索前用 `pois` 读取方向和未完成目标，`scan360` 侦察周围。`goto-bearing` 地面前进，`fly-bearing` 使用默认 T 坐骑，`land` 确认下降。使用游戏中已解锁的飞行坐骑。共享电脑上用 `coop-explore --idle-sec 15` 或 `hunt-pois --idle-sec 15` 根据真实输入空闲时间让权。
5. 点击以 1920×1080 为逻辑坐标，HUD 通过 `azp/coords.py`（`azp_macos/coords.py` 兼容重导出）的锚点映射到实际画布。`--raw` 接收画布像素。小游戏采集可用 `capture_roi_np`。新增回归截图先处理 UID 和昵称，再运行 `tests/macos/` 的相应测试。

## 模块索引

- **复用 `azp/` 跨平台纯核心**：`azp/_compat.py`、`azp/coords.py`（`azp_macos/_compat.py` / `azp_macos/coords.py` 重导出）、`azp/minimap.py`（位图 IoU 玩家朝向估计，由 `azp_macos/nav.py` 委托调用）、`azp/navmesh_memory.py`、`azp/navmesh_bake.py`、`azp/navmesh_planner.py`、`azp/navmesh_localize.py`（经由 `azp_macos/navmesh.py`）、`azp/route_schema.py`、`azp/route_atlas.py`（支撑 `route-validate` / `route-locate` 路线校验与图集坐标定位，含非 16:9 宽屏等比 SIFT 配准）、`azp/detector_yolo.py`、`azp/detector_cv.py`、`azp/detector_dataset.py`（经由 `azp_macos/detector.py`）、`azp/ocr_engine.py`、`azp/screen_semantics.py`（经由 `azp_macos/ocr_tpl.py`）。
- **桥接与浏览器传输**：`azp_macos/bridge_auth.py`、`azp_macos/bridge_client.py`、`azp_macos/bridge_server.py`、`azp_macos/bridge_launcher.py`、`azp_macos/bridge.py`（兼容门面）、`azp_macos/cdp_ws.py`、`azp_macos/isolated_chrome.py`、`azp_macos/cloud.py`。
- **系统探针、画布与输入**：`azp_macos/os_probe.py`（CoreGraphics HID 空闲与前台应用探测）、`azp_macos/web_win.py`、`azp_macos/input_ctl.py`、`azp_macos/vision.py`。
- **导航、玩法、清体力与 CLI**：`azp_macos/nav_common.py`、`azp_macos/actions.py`、`azp_macos/nav.py`、`azp_macos/minigames.py`、`azp_macos/crystal_session.py`、`azp_macos/crystal_ui.py`、`azp_macos/crystal_battle.py`、`azp_macos/crystals.py`、`azp_macos/cli_parsers.py`、`azp_macos/cli.py`。
