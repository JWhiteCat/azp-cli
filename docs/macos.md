# macOS 云游戏使用指南

在 macOS 上运行仓库根目录的 `azp.py`，入口会加载 `azp_macos/`。Chrome 后端通过 CDP 向游戏标签页发送键盘、点击、拖动、滚轮、文本和相对视角事件。截图在浏览器内缩放和编码。MuMu for Mac 另提供 ADB 截图与单指触控。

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

## MuMu for Mac

在模拟器中开启 ADB，使用其显示的端口或已连接设备序列号。以下端口仅为示例。

```bash
python azp.py mumu-list
python azp.py --mumu-addr 127.0.0.1:16384 mumu-status
python azp.py --mumu-addr 127.0.0.1:16384 mumu-snap --out snaps/mumu.png
```

`--backend mumu` 的 `click`、`drag`、`key`、`type` 使用 Android 单指触控、按键事件和 ASCII 文本。移动与转向通过滑动执行，移动中的跳跃或连续交互需要多指操作。移动端小地图以 `(200, 175)` 为参考中心，候选目标使用估算半径。飞行和闭环探索采用 Chrome 桌面游戏布局。用 `--mumu-adb` 指定 ADB 可执行文件。

## YOLO 与验证

`yolo-detect` 从 `models/azp_yolo.onnx` 加载可选模型，缺少权重时使用 CV 和模板。`yolo-init-dataset` 和 `yolo-prelabel` 可从截图生成需要人工核对的训练集。训练环境中运行 `.venv-train/bin/python scripts/train_yolo.py --device mps` 可在 Apple Silicon 上训练与导出 ONNX，CPU 训练用 `--device cpu`。

macOS 回归测试放在 `tests/macos/`。

```bash
python tests/macos/test_offline.py
python tests/macos/test_navmesh.py
python -m unittest discover -s tests/macos
```

Chrome 端到端测试使用临时配置和本地网页，覆盖桥接重连、浏览器重启后的会话保留、坐标、截图和输入。`AZP_TEST_CHROME` 可指定用于测试的 Chromium 可执行文件。`farm-crystal` 的回归通过真实截图和模拟输入验证。
