# 跨设备路线与云游戏（CloudShell）环境部署指南

本指南用于在新 Windows 设备上快速配置 `LSXY`（`azp-cli`）执行 **AzurAssistant 兼容路线（`route-*`）** 与 **内置云游戏（`CloudShell`）** 所需的全部非仓库追踪文件，并提供可直接发给 AI 助手的自动部署提示词。

> [!IMPORTANT]
> **许可与隐私边界**：导航图集二进制索引（`*.bin`）与路线文件源自 GPL-3.0 协议的 `AzurAssistant`，不会提交到本仓库（已在 `.gitignore` 中忽略）。打包产物 **不包含** `cache/cloud-shell/WebView2` 登录态，新设备首次运行 `cloud launch` 需手动登录一次游戏账号。

---

## 1. 一键部署包内容（`azp-route-bundle-win-x64.zip`）

部署包默认生成于 `dist/azp-route-bundle-win-x64.zip`（压缩后约 22.3 MB，解压约 70.9 MB，共 59 个运行文件 + `BUNDLE_MANIFEST.json`）。包内路径与 `LSXY` 仓库根目录完全对齐，**直接解压到仓库根目录即可被 `azp.py` 自动发现，无需手动配置环境变量**：

| 解压目标路径 | 内容 | 体积（未压缩） | 自动发现机制 |
| --- | --- | --- | --- |
| `assets/navigation/` | `maps.json` + 3 张区域 `*-terrain-detail.bin`（AZTD）+ 3 张 `*-features.bin`（AZMF） | ~68.1 MB | `azp/route_schema.py` 默认检测 `<LSXY>/assets/navigation/maps.json` |
| `CloudShell/dist/azp-cloud.exe` | 预编译原生 C++20/WebView2 后台云游戏容器（免装 VS2022/CMake） | ~2.56 MB | `azp/cloud_config.py` 默认检测 `<LSXY>/CloudShell/dist/azp-cloud.exe` |
| `routes/` | 51 份实测路线文件（44 份 `.json` 单文件 + 7 份 `.zip` 路线包，含 `采蛋路线（2026_12_4）.zip`） | ~246 KB | 直接作为 `route-validate` / `route-run` 参数传入 |
| `BUNDLE_MANIFEST.json` | 全量文件字节数、SHA-256 校验值、Python 依赖与验证命令清单 | ~14 KB | 供脚本或 AI 自动核对完整性 |

> [!NOTE]
> `*-landing-features.bin`、`recognition.json` 与模板 `.png` 不被 `azp-cli` 使用，因此未打入包内；校验时请使用 `--verify-hashes`（**不要**加 `--require-all-indexes`）。

---

## 2. 系统前置依赖（Windows x64）

1. **Python 3.10+**（64 位）
2. **Python 依赖包**：
   ```powershell
   pip install numpy Pillow opencv-python pywin32 rapidocr-onnxruntime
   ```
   > 仅使用 `route-*` 与 CloudShell 无需安装 PyTorch 或 `scipy`（`azp/_compat.py` 已内置基于 OpenCV/NumPy 的兼容实现；若需使用 `nav-bake` 等旧式 2.5D 烘焙也可按需补充 `scipy`）。
3. **Microsoft Edge WebView2 Runtime**：Windows 11 默认自带；Windows 10 若缺失，运行 `azp-cloud.exe` 会提示安装，可从微软官方安装 Evergreen Standalone Installer 或通过 `winget install Microsoft.EdgeWebView2Runtime` 安装。

---

## 3. 手动安装与校验步骤

在 `LSXY` 仓库根目录（PowerShell）执行：

```powershell
# 1. 将压缩包直接解压到仓库根目录（替换 <压缩包路径>）
Expand-Archive -Path "<压缩包路径>\azp-route-bundle-win-x64.zip" -DestinationPath . -Force

# 2. 安装 Python 运行时依赖
pip install numpy Pillow opencv-python pywin32 rapidocr-onnxruntime

# 3. 依据 BUNDLE_MANIFEST.json 校验全部文件 SHA-256
python -c "import hashlib, json, pathlib; m = json.load(open('BUNDLE_MANIFEST.json', encoding='utf-8')); bad = [f['path'] for f in m['files'] if not pathlib.Path(f['path']).is_file() or hashlib.sha256(pathlib.Path(f['path']).read_bytes()).hexdigest() != f['sha256']]; assert not bad, bad; print('OK:', len(m['files']), 'files verified')"

# 4. 校验图集哈希、路线格式与离线测试
python azp.py route-validate routes --verify-hashes
python azp.py route-validate "routes/采蛋路线（2026_12_4）.zip" --verify-hashes
python tests/test_routes.py
```

---

## 4. 首次运行 CloudShell 与自动跑路线

```powershell
# 1. 启动 CloudShell（首次需在弹出窗口内完成一次登录，登录态持久化于 cache/cloud-shell/WebView2）
python azp.py cloud launch

# 2. 检查容器与游戏状态（若挂机断线，可用 cloud reconnect 自动恢复至大世界）
python azp.py cloud status
python azp.py cloud reconnect --timeout 75

# 3. 干跑预览路线计划（不发送输入）
python azp.py --backend cloud route-run "routes/采蛋路线（2026_12_4）.zip" --dry-run

# 4. 后台全自动执行采蛋路线
python azp.py --backend cloud route-run "routes/采蛋路线（2026_12_4）.zip" --pickup --continue-on-error
```

---

## 5. 发给其他设备 AI 助手的自动配置提示词

把 `LSXY` 仓库与 `azp-route-bundle-win-x64.zip` 放到新电脑后，直接发给 AI 助手即可（详细步骤和校验清单均已写在本文档与包内 `BUNDLE_MANIFEST.json` 中）：

```text
请按 docs/route-setup.md 自动配好当前 LSXY 项目的路线与 CloudShell 环境：资源包在 <填压缩包路径>，解压到仓库根目录，安装缺失的 Python/WebView2 依赖，校验 BUNDLE_MANIFEST.json、route-validate 和 tests/test_routes.py 全部通过后汇报结果（不要自动启动游戏）。
```
