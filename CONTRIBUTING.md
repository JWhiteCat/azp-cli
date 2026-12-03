# AZP 开发与 Pull Request 规范

欢迎向 `azp-cli` 贡献代码、测试与文档。本文档约定本仓库的架构边界、编码风格、隐私合规要求、验证流程以及 Git / PR 协作规范，适用于所有人类贡献者与 AI 编程助手。

---

## 1. 开发环境与依赖

| 环境 | 推荐配置 | 备注 |
| --- | --- | --- |
| Python 运行时 | Python 3.12+（语法兼容 3.9+） | 共享核心与 `azp_macos/` 保持 3.9 语法兼容 |
| Windows 开发依赖 | `pywin32`, `numpy`, `Pillow>=9.1`, `opencv-python`（或 `headless`）, `onnxruntime`, `rapidocr-onnxruntime`, `ruff` | PC 端需管理员终端以满足 UIPI 权限；CloudShell 后台模式无需管理员权限 |
| macOS 开发依赖 | `requirements-macos.txt` + `rapidocr-onnxruntime` + `onnxruntime` + `ruff` | 详见 [docs/macos.md](docs/macos.md) |
| YOLO 训练环境 | 独立虚拟环境 `.venv-train` | 仅用于 `scripts/train_yolo.py`，勿将 PyTorch/Ultralytics 混入主运行时 |
| `CloudShell/` 构建 | Visual Studio 2022（MSVC C++20）、CMake 3.24+、Ninja、WebView2 Runtime | 详见 [CloudShell/README.md](CloudShell/README.md) |

---

## 2. 架构边界与模块规范

仓库采用 **跨平台纯核心 + 平台门面 + 领域拆分 CLI + 原生云游戏壳** 的分层结构，修改代码时请严格遵守以下边界：

### 2.1 跨平台纯核心层（严禁平台 I/O 依赖）

以下模块由 Windows（`azp/`）与 macOS（`azp_macos/`）共享，**禁止**引入 `win32*`、`ctypes.windll`、`CoreGraphics`、窗口句柄或浏览器/网络 I/O：

- 基础与坐标：`azp/_compat.py`、`azp/coords.py`、`azp/backend.py`
- 视觉与小地图：`azp/vision.py`、`azp/minimap.py`
- 2.5D 寻路核心：`azp/navmesh_memory.py`、`azp/navmesh_bake.py`、`azp/navmesh_planner.py`、`azp/navmesh_localize.py`
- AzurAssistant 路线与图集定位核心：`azp/route_schema.py`、`azp/route_atlas.py`
- 目标检测核心：`azp/detector_yolo.py`、`azp/detector_cv.py`、`azp/detector_dataset.py`
- OCR 与语义感知核心：`azp/ocr_engine.py`、`azp/screen_semantics.py`
- 纯标准库协议与配置：`azp/cloud_protocol.py`、`azp/cloud_config.py`

> 新增可复用的视觉算法、寻路策略、坐标映射或语义分类逻辑时，应优先沉淀到上述纯核心层，避免在 `azp/` 与 `azp_macos/` 之间复制粘贴。

### 2.2 平台门面与向后兼容

- 原有对外门面模块（`azp/cloud.py`、`azp/actions.py`、`azp/nav.py`、`azp/navmesh.py`、`azp/ocr_tpl.py`、`azp/detector.py`，以及 `azp_macos/bridge.py`、`azp_macos/_compat.py`、`azp_macos/coords.py`、`azp_macos/navmesh.py`、`azp_macos/ocr_tpl.py`、`azp_macos/detector.py`）须保留兼容重导出，避免破坏现有脚本与测试导入路径。
- 活跃执行后端统一通过 `azp/backend.py`（`get_active_backend` / `use_backend` / `is_cloud_active`）获取与切换，**禁止**使用 `sys.modules` 隐式查找后端。

### 2.3 禁止循环依赖

- 保持玩法层、导航层与协作层单向依赖：共享状态与常量下沉到纯核心或轻量公共模块（如 `azp/minimap.py`、`azp_macos/nav_common.py`），不得在 `actions` / `nav` / `coop` 之间引入环状导入。

### 2.4 CLI 域拆分规范

- 根目录 `azp.py` 仅作为轻量统一入口与兼容门面，不直接堆叠业务逻辑。
- Windows 新增或修改子命令按功能域放入 `azp/cli/`：
  - `input_cmds.py`（窗口/截屏/键鼠）
  - `gameplay_cmds.py`（探索/领奖/家园/协作/小游戏）
  - `nav_cmds.py`（导航/飞行/POI 清扫/2.5D 寻路）
  - `route_cmds.py`（AzurAssistant 路线校验/图集定位/自动执行）
  - `quest_cmds.py`（支线任务列表/追踪/传送/对话/跟随）
  - `perception_cmds.py`（视觉/OCR/异常恢复/YOLO）
  - `cloud_cmds.py`（CloudShell 生命周期与后台探测）
  - 公共参数与输出辅助放入 `azp/cli/common.py`
- macOS 子命令参数解析放入 `azp_macos/cli_parsers.py`，命令分发放入 `azp_macos/cli.py`。
- 所有 CLI 子命令的标准输出应保持结构化 JSON（中文不转义：`ensure_ascii=False`），便于脚本和 Agent 稳定解析。

### 2.5 原生 C++20 `CloudShell/` 合约

- 保持 CMake 编译选项 `/utf-8 /W4 /WX /permissive-` 零警告，以及静态 CRT（`/MT`）与静态 `WebView2LoaderStatic.lib` 链接，确保产物 `CloudShell/dist/azp-cloud.exe` 无外部运行时依赖。
- 修改 `CloudShell/src/InputBridge.cpp`、`KeyMap.cpp`、`ShellWindow.cpp` 或 `CloudShell/scripts/cloud_policy.js` 涉及协议或窗口行为时，必须同步更新 `azp/cloud_protocol.py`、`azp/cloud.py`、`CloudShell/README.md` 及 `tests/test_cloud.py`。

---

## 3. 编码风格与多分辨率规范

### 3.1 Python 编码约定

- 模块顶部统一声明 `from __future__ import annotations`（保证 3.9+ 注解兼容），并附简明模块 docstring。
- 公开函数与数据结构提供清晰类型注解；新增或修改代码建议单行不超过 **120 列**。
- 静态检查配置统一托管在 [pyproject.toml](pyproject.toml)，提交前执行 `ruff check .` 必须 **0 告警**。
- 避免在功能 PR 中对未涉及的旧文件做大范围纯格式改动。

### 3.2 坐标与分辨率兼容

- 统一以 **`1920×1080`** 作为逻辑坐标参考系。
- 涉及 Windows CloudShell 的视觉/小地图/OCR 逻辑必须同时兼容 **`1280×720`**（H.264 压缩流）与 **`1920×1080`**，通过 `scale_coords()`、`to_rgb_1080()` 与自适应阈值处理，不要假设固定像素直出。
- 涉及 macOS 端点的点击与视觉检测必须走 `azp/coords.py`（`CanvasGeometry` + 锚点映射），支持任意 16:9 及非 16:9 宽屏窗口。

---

## 4. 隐私、安全与合规红线

1. **提交截图必须对 UID 打码（强制）**：
   - 严禁向仓库提交未打码的实机截图。
   - 任何新增至 `snaps/` 或 `snaps/fixtures/` 的测试截图，必须先执行：
     ```powershell
     python azp.py mask-uid snaps/raw.png --out snaps/masked.png
     ```
     确保左下角 UID 区域（`UID_BOX_NORM` / 1440×810 下 `(83, 781, 266, 810)`）被纯色不透明覆盖，并通过 `tests/test_offline.py`（`_assert_uid_masked`）或 `tests/macos/test_offline.py`（`test_uid_masked_fixtures`）断言（区域像素标准差 `< 10.0`）。
   - 新增离线 fixture 时需显式更新 `.gitignore` 白名单；不要批量取消 `snaps/*` 忽略规则。
2. **禁止提交运行时缓存、模型权重与敏感数据**：
   - 严禁提交 `cache/`（含 WebView2 登录态 Cookie）、`nav_cache/`、`yolo_dataset/`、`runs/`、`models/*.onnx`、`models/*.pt`、`CloudShell/dist/`、个人 Chrome 目录、鉴权令牌或硬编码的本机绝对路径。
   - 根目录 `AGENTS.md` 已被 `.gitignore` 忽略，仅用于个人本地工作区配置，请勿强制追踪提交。
3. **安全与交互边界**：
   - 禁止绕过 Windows UIPI 权限检查、验证码或反作弊机制。
   - 本地桥接 HTTP 服务仅监听回环地址（`127.0.0.1`），并保持令牌与源站校验；macOS 专用浏览器逻辑严禁读写用户个人 Chrome 配置目录。
   - 前台自动化流程必须保留物理人工输入让权机制（Windows `PhysicalInputMonitor` / macOS HID 空闲时间监测）。

---

## 5. 测试与验证规范

提交 PR 前请在本地执行与改动相关的离线验证（CI 会在每次 PR 时自动运行）：

```powershell
# 1. 代码静态检查（必跑）
ruff check .

# 2. Windows 离线回归套件
python tests/test_offline.py
python tests/test_cloud.py
python tests/test_navmesh.py
python tests/test_routes.py

# 3. macOS 离线回归与单元测试套件（无 Chrome 时自动跳过端到端用例）
python tests/macos/test_offline.py
python tests/macos/test_navmesh.py
python -m unittest discover -s tests/macos

# 4. 原生 CloudShell 编译校验（仅修改 CloudShell/ 时必跑）
python CloudShell/build.py
```

### 测试编写要求

- **优先离线可复现**：新增视觉规则、坐标换算、状态机、协议打包或寻路逻辑，均应补充离线单测（使用合成图像或已打码 fixture），确保无需游戏客户端也能在 GitHub Actions 中稳定回归。
- **实机验证记录**：若改动影响实机交互（如飞行控制、小游戏 CV、领奖点击、结晶清体力），请在 PR 描述的「验证记录」中注明实机测试环境（PC 1080p / CloudShell 720p 或 1080p / macOS Chrome）及观察结果。

---

## 6. 文档与 Skill 同步要求

修改代码后，**必须在同一 PR 中同步更新受影响的文档**，避免文档与实现漂移：

| 改动内容 | 必须同步更新的文档 |
| --- | --- |
| 新增/修改 CLI 子命令、参数或模块架构 | [README.md](README.md)、[.agents/skills/azur-promilia-play/references/cli-reference.md](.agents/skills/azur-promilia-play/references/cli-reference.md) |
| macOS 后端、依赖、桥接或 `farm-crystal` 变更 | [docs/macos.md](docs/macos.md)、[.agents/skills/azur-promilia-play/references/macos.md](.agents/skills/azur-promilia-play/references/macos.md) |
| `CloudShell/` 编译方式、启动参数或通信协议变更 | [CloudShell/README.md](CloudShell/README.md) |
| 游戏内坐标、HUD 机制、解谜/飞行/探索策略变更 | [.agents/skills/azur-promilia-play/SKILL.md](.agents/skills/azur-promilia-play/SKILL.md)、[.agents/skills/azur-promilia-play/references/ui-coordinates-and-mechanics.md](.agents/skills/azur-promilia-play/references/ui-coordinates-and-mechanics.md) |

---

## 7. Git 分支与 Commit 规范

### 7.1 分支策略

- 默认主分支为 `master`，请始终基于最新 `master` 创建短生命周期开发分支：
  - `feat/<topic>`：新功能（例如 `feat/macos-cloud-cli`）
  - `fix/<topic>`：缺陷修复（例如 `fix/cloud-720p-minimap`）
  - `refactor/<topic>`：重构
  - `docs/<topic>`：纯文档或 Skill 更新
  - `test/<topic>`：测试补充
  - `chore/<topic>`：工程配置、CI、依赖维护

### 7.2 Conventional Commits 格式

提交信息遵循 `<type>(<scope>): <subject>`（scope 可选，标题简明祈使句，建议 ≤ 72 字符）：

- **允许的 `type`**：`feat`、`fix`、`refactor`、`docs`、`test`、`perf`、`ci`、`chore`
- **推荐的 `scope`**：`cli`、`backend`、`cloud`、`cloudshell`、`navmesh`、`perception`、`gameplay`、`macos`、`crystals`、`docs`、`ci`、`tests`

示例：
```text
feat(cloud): harden 720p H.264 vision and boss HP bar detection
fix(macos): reject personal Chrome profile symlinks during launch
refactor(navmesh): split and deduplicate cross-platform costmap and planner
docs: update architecture and module docs after refactoring
```

### 7.3 鼓励原子化多 Commit

- 改动较大时，**鼓励拆分为多个职责单一的原子 Commit**（例如：核心层抽象 → 平台门面适配 → 单元测试 → 文档更新），每个 Commit 应尽量保持代码可导入、可测试，便于按提交逐段 Review 与回溯（`git bisect`）。

---

## 8. Pull Request 流程、评审与合入策略

### 8.1 发起 PR 前

1. 确认分支已同步最新 `master`，无合并冲突。
2. 按 [.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md) 完整填写变更概述、影响范围、验证记录与自检 Checklist。
3. 保持 PR 聚焦单一目标；若单个 PR 跨越多个独立领域，优先拆分为独立 PR，或组织为清晰的原子化 Commit 序列。

### 8.2 Code Review 重点清单

Reviewer 审查 PR 时重点核对：
- 架构分层是否干净（纯核心零平台依赖、无循环导入、门面重导出兼容）。
- 视觉阈值与坐标逻辑是否兼顾 PC 1080p、CloudShell 720p/1080p 与 macOS 宽屏。
- 是否有未打码截图、运行时缓存、敏感路径或安全边界回退。
- 是否有充分的离线回归测试与同步更新的文档/Skill。

### 8.3 CI 门禁与合入方式

- **合入前提**：GitHub Actions（`CI` 全部 Job，及涉及 `CloudShell/**` 时的 `CloudShell Build`）全部通过，且至少获得一次 Review 批准。
- **合入方式**：
  - 提交历史清晰、原子化拆分良好的 PR：**推荐使用常规 Merge Commit**（保留原子化 Commit 记录）。
  - 包含较多临时修补 / WIP 提交的小型 PR：可使用 **Squash & Merge**，但最终合入标题必须符合 Conventional Commits 格式。
