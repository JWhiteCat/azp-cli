## 变更概述
<!-- 简述本次 PR 解决的问题、动机与核心实现；如有对应 Issue 请关联：Closes #123 -->

## 变更类型
- [ ] `feat` 新功能
- [ ] `fix` 缺陷修复
- [ ] `refactor` 重构（不改变对外行为）
- [ ] `docs` 文档 / Skill 更新
- [ ] `test` 测试补充或调整
- [ ] `ci` / `chore` 构建、CI 或工程配置

## 影响范围
- [ ] 跨平台纯核心（`azp/_compat`, `coords`, `backend`, `vision`, `minimap`, `navmesh_*`, `detector_*`, `ocr_engine`, `screen_semantics`, `cloud_protocol/config`）
- [ ] Windows PC / CloudShell 后端与玩法（`azp/`、`azp/cli/`）
- [ ] macOS 云游戏与清体力（`azp_macos/`）
- [ ] 原生 C++20 `CloudShell/`
- [ ] 测试套件 / UID 打码 Fixture（`tests/`、`snaps/`）
- [ ] 文档与 Agent Skill（`README.md`、`docs/`、`.agents/skills/`）

## 验证记录
<!-- 列出已运行的命令与结果；涉及实机交互时注明环境（如 PC 1080p / CloudShell 720p / macOS Chrome） -->
- [ ] `ruff check .`
- [ ] Windows 离线测试：`tests/test_offline.py` / `tests/test_cloud.py` / `tests/test_navmesh.py`
- [ ] macOS 离线与单元测试：`tests/macos/test_offline.py` / `tests/macos/test_navmesh.py` / `python -m unittest discover -s tests/macos`
- [ ] `CloudShell` 编译：`python CloudShell/build.py`（仅修改 `CloudShell/` 时）
- [ ] 实机验证（如适用，补充环境与结果）：

## 提交前自检 Checklist
- [ ] 遵守分层边界：跨平台纯核心未引入 Win32 / macOS 平台 I/O 依赖，且未破坏门面模块的兼容重导出
- [ ] 若新增或修改逻辑坐标/视觉阈值，已考虑 1080p / CloudShell 720p / macOS 宽屏兼容
- [ ] 若包含任何截图或测试 fixture，已使用 `python azp.py mask-uid` 完成左下角 UID 纯色打码，未提交 `cache/`、登录态、模型权重或未打码截图
- [ ] 已同步更新相关文档与 Skill（`README.md`、`docs/macos.md`、`CloudShell/README.md`、`.agents/skills/azur-promilia-play/`）
- [ ] Commit 保持原子化并遵循 Conventional Commits（`<type>(<scope>): <subject>`）
