---
name: azur-promilia-play
description: >-
  Guides the agent to autonomously play and explore Azur Promilia on Windows PC
  (蓝色星原：旅谣 / AzurPromilia.exe) or macOS Chrome cloud gaming, collect open-world rewards
  (chests, Kibo puzzles, Star Melodies, Star Vein teleporters, exploration
  challenges, daily/event rewards), and distill new reusable operations into the
  AZP (`azp.py`) CLI toolkit. Use whenever the user asks to play, explore,
  farm rewards, solve minigames/puzzles, claim dailies, or extend automation
  scripts for Azur Promilia / 蓝色星原.
---

# Azur Promilia (蓝色星原) Open-World Play & Automation Runbook

Use the existing Python CLI (`azp.py` in the AZP project root) to observe, navigate, fight, solve puzzles/minigames, claim rewards, and continuously expand reusable automation.

On macOS, load [the macOS runbook](references/macos.md) before starting the game or sending input. The numbered platform and gameplay runbook below targets Windows.

## 1. Execution Environment & Preflight Gates

Always follow these four hard platform rules before sending any input:

1. **Use `windows-mcp` `PowerShell` for live game commands (set `timeout` for long batches)**:
   - Standard `run_command` executes in an isolated sandbox desktop (`exebox-*`) where `EnumWindows` sees 0 windows.
   - Always run `python azp.py ...` that inspects or controls `AzurPromilia.exe` via `windows-mcp` `PowerShell` from the AZP workspace root.
   - `windows-mcp` `PowerShell` defaults to a **30s timeout**; pass `timeout: 120` (or keep batches to 6–10 steps) when running `coop-explore`, `explore`, or `solve-zuzanka`.
   - Use `run_command` only for offline file work, analyzing already-saved PNGs, `mask-uid`, and running `tests/test_offline.py`.
2. **Verify Windows UIPI elevation first**:
   - `AzurPromilia.exe` runs elevated (High integrity). Non-elevated `SendInput` is silently dropped by Windows UIPI.
   - Run preflight via `windows-mcp` `PowerShell` from the AZP project root:
     ```powershell
     python azp.py status
     ```
   - Confirm `privilege.can_send_input == true` and `size == [1920, 1080]`.
   - If `can_send_input == false` (`open_process_err == 5`), **stop immediately** and ask the user to restart the `windows-mcp` daemon (`C:\Users\wanj\.windows-mcp\start-server.cmd`) from an Administrator PowerShell. Never attempt to bypass UIPI.
3. **Respect foreground exclusivity & user activity (`PhysicalInputMonitor` & `IsIconic` recovery)**:
   - Empirically verified: `AzurPromilia.exe` supports background `PrintWindow` capture (`azp.py bg-snap`), **but ignores both `PostMessage` and `ViGEmBus` Xbox 360 gamepad input when unfocused**.
   - `azp/win.py` automatically detects minimized (`IsIconic`) game windows and restores them (`SW_RESTORE` + `0.35s`) when focusing (e.g., if Steam or a background app minimized the client).
   - **Important**: Some background apps (e.g., Steam / idle MMOs) continuously reset Windows `GetLastInputInfo()` so `user_idle_seconds()` reads `0.0` even when the user is AFK. Always trust `coop.PhysicalInputMonitor` (read-only `WH_KEYBOARD_LL`/`WH_MOUSE_LL` filtering `INJECTED` flags, used inside `coop-explore` and `hunt-pois --idle-sec`) as the source of truth for real physical user input.
   - If the user is physically active, do **not** hijack focus; either wait passively (e.g., via `schedule`) or run `azp.py coop-explore --idle-sec 15` / `azp.py hunt-pois --steps 6 --idle-sec 15` (aborts within ~30ms on physical user takeover).
   - Whenever pausing, asking the user, or finishing a run, always call `windows-mcp` `ControlStatus(release=true)`.
4. **Exit Home Ranch before open-world runs**:
   - If `azp.py status` reports `in_home_ranch: true` (or `hud.confirm_dialog: true` for `是否要离开家园？`), run `python azp.py exit-home` (or let `coop-explore` auto-exit Home Ranch; pass `--no-exit-home` to opt out).
5. **AZP CloudShell Backend (`--backend cloud` — Recommended Pure Background Zero-Focus-Hijack)**:
   - Built-in native C++20 WebView2 container (`CloudShell/dist/azp-cloud.exe`, window class `Azp.CloudShell`) targeting official 《云·蓝色星原》 (`https://azurpromilia.manjuu.com/cloudgame`).
   - **Resolution Compatibility**: Seamlessly supports **both `1280×720` (default) and `1920×1080` (or any 16:9 size)** via `scale_coords()` + `to_rgb_1080()` + automatic `width <= 1360` threshold switching in `azp/minimap.py` (unlike `--backend pc`, which requires `1920×1080` because `client_to_screen()` and PC GDI `BitBlt` do not rescale). Use `--width 1920 --height 1080` on 2K+/100% DPI screens for 1:1 OCR/template sharpness (~40–55ms capture) or keep `1280×720` (~20–25ms capture) on high-DPI 1080p laptops.
   - **Auto-Hide Floating Ball & Latency Badge (Default ON, Runtime Hot-Toggle)**: `azp.py cloud launch` enables `--hide-floating-ball` by default (override via `--no-hide-floating-ball` / `--no-cloud-hide-floating-ball` or `AZP_CLOUD_HIDE_FLOATING_BALL=0`), setting `visibility: hidden; pointer-events: none;` on the cloud floating ball and network latency badge (simple/detailed) during background or automated input to eliminate capture occlusion and swallowed clicks, while auto-restoring on manual foreground clicks; re-running `cloud launch --[no-]hide-floating-ball` hot-toggles a running shell via `WM_APP + 1`.
   - **Web Floating-Ball Recommended Settings**: The cloud-game floating ball cannot switch resolution (resolution is controlled by CloudShell `--width`/`--height`); configure it to **原画 (Original Quality)**, **60帧 (60 FPS)**, **开启画质增强 (Enable Quality Enhancement)**, and **关闭网络状态显示 (Disable Network Status Overlay)**.
   - Uses `PrintWindow` (~20–55ms/frame) + `PostMessageW -> WebView2 CDP` (`unadjustedMovement` raw input pointer lock): runs **100% in background without stealing desktop focus or Administrator/UIPI elevation**, even when covered by user windows.
   - Manage lifecycle with `python azp.py cloud build|launch|status|close` and route any AZP subcommand via `python azp.py --backend cloud ...` (still run via `windows-mcp` `PowerShell` so `EnumWindows` sees the user desktop).
   - CloudShell `1280×720` H.264 stream adaptations are built into `azp/minimap.py` & `azp/nav.py` (low-res minimap white POI threshold `192` + `sat < 42`, three-tier orange/gold/720p chroma-shift chevron bitmap-IoU heading `match_arrow_orientation`, `unadjustedMovement` yaw matching PC `~6.0 px/deg` with CloudShell settle timing), `azp/screen_semantics.py` (via `azp/ocr_tpl.py`, tight `[F]` pill OCR fallback), `azp/route_atlas.py` / `azp/route_runner.py` (sub-pixel DoG `AZTD` localization + 2× OCR map drawer verification + displacement-heading fallback), and `azp/detector_cv.py` (via `azp/detector.py`, night-sky-proof 720p `R`-sonar cabbage badge CV).

## 2. Core Open-World Exploration & Reward Workflow

Work in tight **observe → act → verify** batches (chain multiple short CLI calls per PowerShell turn to minimize latency).

### Step A — Anomaly Guard, Claim Ready Rewards & Check Goals
1. Before or after long runs, check screen anomalies (`revive`, `tutorial_modal`, `confirm_dialog` with `have/need` material check, `build_panel`, `floating_tip`) and recover cleanly:
   ```powershell
   python azp.py check-anomaly
   python azp.py recover --auto-confirm   # auto-revives, dismisses tutorials, or confirms repairs when materials suffice
   ```
2. Check `red_dots` from `azp.py status` and claim ready rewards via one-line commands:
   ```powershell
   python azp.py claim-daily --tasks 4   # F5 Daily Activity + F2 Battle Pass
   python azp.py claim-journal           # Y 星之旅录 completed tasks + point milestone orbs
   python azp.py claim-valley            # M -> 探索度 -> 山谷秘藏 milestones
   python azp.py claim-events            # F1 星临旅记 (safe against shifting 前往 rows)
   python azp.py claim-codex             # Esc -> 星临图志 -> 调查奖励
   python azp.py home-harvest            # H -> 家园中枢 -> 建筑管理 -> 一键收取 (300+ 尘石/矿/木/结晶) -> 自动返回大世界
   ```
3. Track regional Exploration Progress milestones (e.g., Sprout Valley Lv.2 `550` EXP unlocks free-altitude flying).

### Step B — Perception & 2.5D A* Pathfinding Navigation
Avoid blind wandering or walking straight into cliffs/lakes/World Bosses. Combine **world-map POI extraction + 2.5D A* navmesh** with **3D floating marker & OCR perception**:
```powershell
# 1. Extract map POIs (Star Veins, locked facilities, shops, World Bosses) with safe_click zoom-bar guards
python azp.py map-pois --frame snaps/map.png --ocr

# 2. Bake a 1920x1080 world-map screenshot into a cached 2.5D semantic costmap (roads, slopes, water, ruins, bosses)
python azp.py nav-bake --map snaps/map.png --name wolf_north --preview snaps/wolf_north_debug.png

# 3. Plan & execute closed-loop 2.5D A* navigation with EDT clearance weighting, polygon No-Go zones, push-through self-healing & trace export
python azp.py nav-plan --name wolf_north --start 352 585 --goal 630 530 --mode ground --clearance-weight 1.0 --show-clearance
python azp.py nav-obstacle nogo-add --name wolf_north --id cliff_a --nogo-mode ground --poly 900 400 980 400 980 480 900 480 --reason cliff
python azp.py nav-goto --name wolf_north --start 352 585 --goal 630 530 --max-legs 8 --trace-out snaps/nav_trace.png

# 4. Live 3D viewport perception: Tab exploration sonar, floating distance icons, [F] prompt OCR, and optional ONNX YOLO / hybrid CV
python azp.py tab-scan                # triggers in-game Tab sonar scan and detects revealed 3D chest/challenge/wumi/egg markers + steer_dx
python azp.py tab-loot --steps 10 --kinds chest wumi  # closed-loop Tab-sonar marker chaser (5s sonar cooldown, 720p steer damping, behind-camera 180° turn, elevated climb / curb mount-hop, auto-puzzle & combat, never presses G)
python azp.py sweep-area --hops 4 --hop-sec 4.5       # multi-hop aerial sweeper combining fly-bearing + tab-loot + hunt-pois across a subregion (never presses G)
python azp.py --backend cloud cloud reconnect --timeout 75  # RapidOCR-guided recovery from CloudShell idle disconnect (code=1020 -> 开始游戏 -> 开始旅程)
python azp.py hud-markers             # detects chest/challenge/wumi/egg icons + OCRs distance (m) & steer_dx
python azp.py read-f                  # OCRs active [F] prompt bar and classifies chest/facility/star_vein/challenge/gather
python azp.py yolo-detect             # runs optional models/azp_yolo.onnx (zero PyTorch) or hybrid CV/template fallback
python azp.py pois                    # minimap player heading (48x48 full-chevron bitmap-IoU) & clustered uncompleted POI bearings

# 5. AzurAssistant-compatible route validation, atlas localization & automated route execution (supports .json / dir / .zip)
# Point AZP_ROUTE_ASSETS_DIR (or --assets-dir) to external user-provided maps.json + *.bin navigation indexes
python azp.py route-validate routes/egg_pack.zip --assets-dir <nav_assets_dir>
python azp.py --backend cloud route-locate --assets-dir <nav_assets_dir> [--local-map] [--sift]
python azp.py --backend cloud route-run routes/egg_pack.zip --assets-dir <nav_assets_dir> [--dry-run] [--pickup|--no-pickup] [--start-index 0]
```
- Prefer `nav-goto` (passing `--start <x> <y>` from your last Star Vein teleport or `nav-localize`; add `--mount` for ~1.75× Wolf speed or `--mode fly` once regional flying is unlocked) for multi-hundred-meter routing around lakes, cliffs, and red World Boss danger bubbles.
- For **3D free flight** (unlocked at Sprout Valley Lv.2+, **recommended mount: `森彩灵蝶`**, `T` summons flying mount, `hud.is_flying` detected via right-hand `[Ctrl]` pill or bounded subtitle-proof `"Space"`+`"Shift"` captions):
  - Use `python azp.py fly-bearing <deg> --sec <sec> --climb <sec> [--no-boost] [--land]` and `python azp.py land`.
  - **3D Map Tracking Trick (`追踪`)**: Click any locked Booster Facility on the map (`M`) → click `追踪 (1665, 975)` to pin a live 3D HUD marker with distance (`m`) and elevation arrow (`^`/`v`), then fly directly to it with `fly-bearing`.
  - **CRITICAL FLIGHT RULES**:
    1. **NEVER press `S` while flying** — holding `S` turns the flying mount 180° and the flight camera auto-follows, silently reversing heading. Always clear cliffs/canopies with `W + Space` simultaneous climb (`~730` speed; stationary `Space` alone barely rises).
    2. **NEVER tap `T` at high altitude** — causes lethal fall damage. Always descend with `Ctrl` until touchdown (`python azp.py land` or `--land`) before dismounting.
    3. **Story Barriers & Hazard Zones**: Avoid crossing the golden fog barrier into **`迹影崖谷` (`0%`)** before Star-Sense Lv.20+ (`-389 HP/s` DoT; `fly-bearing` auto-aborts on `hazard_vignette`), and note **`常青之庭`** (`雾叶密林`) is wrapped in a prismatic story barrier (`露米` pushes the character 180° back) — route **around via `河间廊桥` (`20° → 285°`)** to reach `屹湖湾地` cleanly.
- For short-range sprints (<80m), use `python azp.py goto-bearing <deg> --sec <sec>` (2-pass closed-loop yaw alignment + minimap-diff unstuck recovery; pass `--no-spam-f` when walking away from an interactive modal building).
- Mount (`T`) uses the last selected mount from `hold T` wheel. Switch explicitly via `python azp.py mount --select wolf` (Slot 2 `(1140, 345)`, `速 800`, fast ground travel) or `python azp.py mount --select bird` (Slot 1 `(960, 290)`, `速 350`, hovers/glides; climbs freely once region flying unlocks). Avoid `--jump` while swimming.

### Step C — Execute High-Value Reward Targets (Priority Order)
1. **Unactivated Star Vein Teleporters (`星脉节点`)**: High Exploration EXP + `90 红晶` + new fast-travel anchor. Approach and run `azp.py interact --taps 6` + `azp.py dismiss`. Note: `雾叶密林` (Mist-Leaf Forest) has continuous poison-mist DoT until story/antidote progression.
2. **Booster Facilities (`增效设施`)**: Use `python azp.py build-facility` (waits `1.15s` after `F` for panel slide-in; handles both white repair modals `确认 (1245, 660)` and right-hand parchment build panels `建造 (1570, 885)`, whether already opened by `goto-bearing` spam-F or still in open-world). Already-built facilities (`采集小屋`/`伐木场`/`星辉矿场`/`元素祭坛` etc.) are classified as `built_facility` by `read-f` and automatically skipped by `hunt-pois`. If short on `尘石` or `风铜矿`, run `python azp.py home-harvest` first to one-click harvest Home Ranch production buildings (live-verified `0 → 311 尘石`!).
3. **Kibo Puzzles (`奇波解谜`)**: When near a puzzle (`near_kibo_puzzle: true` or bunny icon overhead):
   - If the element is obvious (amber crystal → `light`, sprout/stump → `grass`, dry leaf pile → `fire`, cracked cairn → `thunder`, shadow barrier → `dark`), run `python azp.py kibo-puzzle <element>`.
   - Otherwise run `python azp.py solve-puzzle` (layout-agnostic 9-slot diamond grid sweep across `KIBO_WHEEL_GRID_SLOTS`, retries `hold Q` once after `1.8s` if previous Kibo skill CD is still finishing, handles custom `编辑网格` user wheel layouts with empty-slot `Esc` guard and wheel-open verification until `Q` glow clears). If an element (e.g. Water) is missing from the wheel, open `hold Q` → `编辑网格 (960, 845)` → `一键装配 (1480, 830)` to auto-fill available elements from already-owned Kibos without capturing any new Kibo.
4. **Exploration Challenges (`探索挑战`)**:
   - **Zuzanka Ladder (`搭建祖赞卡之梯`)**: Start challenge (`F` → click `开始 (1585, 910)`), then run the 100Hz BitBlt CV solver:
     ```powershell
     python azp.py solve-zuzanka --max-drops 12 --lead 0.23 --settle 2.15
     ```
     Exit (`click 770 845`) and loot all 3 spawned chests (Bronze/Silver/Gold). Use `read-f` or sidestep past `拆除祖赞卡之梯` if it sits at slot #1 in the `[F]` list.
   - **Mount Race (`坐骑挑战`)**: Run `python azp.py solve-race --max-sec 65 --gain 0.28 [--restart]` (25Hz BitBlt with ONNX YOLO or anti-crystal-mountain CV).
   - **Cabbage Chicken (`变身菜鸡`)**: Advance `呱呱` intro dialog via `dialog` (do **not** skip, which cancels), then run `python azp.py solve-cabbage --max-sec 52 --gain 0.22` (fast ~27ms night-sky-proof & 720p-CloudShell-proof `R`-sonar blue-badge + lime-seed CV by default; pass `--model models/azp_yolo.onnx` only if explicitly benchmarking YOLO; uses `Space`/`Ctrl` helicopter altitude control).
   - **Photo Spot (`寻觅潜影`, `read-f` category `photo_spot`)**: Press `F` → switch angle `< 视角01 / 视角02 >` via `(855, 980)`/`(1065, 980)` → pan by dragging viewport directly → zoom in (`3x 77mm`) by dragging right zoom arc `(1645, 535)` **down** → wait for top pill cyan **`✓ 发现乌咪了!`** lock-on → click shutter `(1785, 535)` → `保存 (1482, 978)` → press `Esc` **once** (check `in_world_hud` before a 2nd `Esc`) to spawn the `+20 EXP` reward.
   - **Multi-wave Rifts / Guarded Chests**: Use `python azp.py combat --sec 18 --no-early-exit` (prevents early exit during wave spawn gaps; enemy HP detector scans `y=80..740` including top-center World Boss bars), then `azp.py interact --taps 6`.
5. **Star Melodies (`星律`), Chests, Wumi (`乌咪`) & New Kibo**:
   - Jump / mount-jump into floating golden Saturn-ring orbs (`星律`).
   - Aim at uncaptured / Shiny Kibo (species with white card icon next to nameplate) and run `python azp.py capture --throws 1`.
6. **Side-Quest Automation (`任务 (J)` → `长路余音`, `azp/quests.py`)**:
   - Inspect and track side quests via `python azp.py --backend cloud quest-list --tab side --pages 2`, `quest-track "<substring>"` (supports fuzzy 720p OCR matching and `--row <N>` 1-based page-0 row bypass for OCR-tricky titles like `咩咩嗷嗷`), and `quest-warp ["<substring>" | --row <N>]` (auto-tracks and uses map `前往 (1560, 1005)` → `确认 (1245, 660)` or nearest active Star Vein).
   - Run closed-loop execution with `python azp.py --backend cloud quest-follow --steps 5 --fly` (tracks `templates/hud_quest.png` 3D blue lotus + minimap lotus, skips ambient shops / `奇波对决` / `织补星律` prompts, auto-adjusts time via `V` → `确定 (1090, 718)` on `前往调整时间`, handles combat, and delegates non-HUD states to `quest-dialog`).
   - `quest-dialog` handles dark & bright-foliage translucent `>> SKIP` (`1824, 45`), skip-confirm `本次登录不再提示 (890, 555)` + `确认 (1245, 660)`, right-side dialogue choices (`[F]`), item handover (`提交 (1598, 915)`), black-screen narration cards (`advance_black_card`), and static lore books/boards (`Esc` after 3 unchanged frames).
   - **Special Quest Mechanics**:
     - **Home Ranch Workbench crafting** (`夏露露村仪式篝火` / `夏露露村祭祀武器`): Enter Home Ranch (`H`), interact with `工作台` → `冒险 (1065, 195)` → Slot #2 `(712, 338)` → `开始生产 (1568, 905)` (~4s each) → `Esc` → `[F] 收取` → dismiss `(960, 920)`.
     - **Quest Photo Mode** (`帮游客拍照`): Pan viewport via `drag` until top banner turns cyan `✓ 已将镜头转移至正确位置`, click shutter `(1760, 540)` → `保存 (1480, 978)` → return `(1870, 46)`.
     - **Unaccepted Map `?` Side Quests**: Blue `?` hexagonal markers on the Adventure Map (`M`) represent unaccepted regional encounters (e.g., `驮驮龙大调查`); click the icon → click `追踪 (1675, 1005)` to pin & accept them.
7. **Fast Travel, Region Switching & Cooperative Patrol**:
   - Switch region maps via `python azp.py world-map sprout_valley` (or `charlulu`), run `map-pois` to locate targets, then run `python azp.py teleport <x> <y> --map-open` (automatically drags bottom-edge targets above the zoom bar before clicking).
   - For rapid local clearing of clusters (Kibo puzzles + Booster Facilities + guarded chests + camps), use `python azp.py hunt-pois --steps 6 --max-dist 58 [--idle-sec 15]` (passing `--max-dist 58` cleanly skips off-map edge-pinned quest icons at `r ~ 62..74`; keep `--steps <= 6` per `PowerShell(timeout=115)` turn so JSON returns cleanly) — automatically approaches nearest uncompleted minimap POIs (`sat<55, min_px=22` on 720p CloudShell catches wireframe challenges over teal water while rejecting 10–17px terrain speckles), escalates to `W+Space` 3D flight when blocked by cliffs/ledges at `dist_px >= 16`, fast-solves glowing `Q` puzzles with post-CD re-verification (`+1.8s`) before declaring `quick_q` solved (falling back to 9-slot wheel cycling with `puzzle_failed_here` retry guard), builds locked facilities via `read-f` + `build-facility` while skipping already-built `built_facility` and ambient `gather` prompts, clears aggroed combat, dismounts ground mounts (`0.35 < hp_bright_ratio < 0.88`) with `T` (falling back to `Esc` on bright full-screen UIs), aborts on lethal `hazard_vignette`, and yields within ~30ms on physical user input when `--idle-sec > 0`.
- Run `python azp.py coop-explore --idle-sec 15 --steps 10 --snap-dir snaps/coop_run` (with `PowerShell(timeout=120)`) for safe idle-aware patrol, or `python azp.py explore --steps 10 --step-sec 2.6` when foreground play is explicitly requested.

## 3. Distilling New Mechanics, YOLO Dataset & Committing Safely

Whenever encountering a new repeatable UI flow, puzzle, or minigame:
1. Capture a 1920×1080 reference frame with `--grid --grid-step 160` to measure exact client coordinates and color signatures.
2. For latency-sensitive minigames, use `FastROIGrabber` (Win32 GDI `BitBlt`, ~4ms/frame) from `azp/minigames.py` instead of `PIL.ImageGrab` (~110ms on multi-monitor setups).
3. To train/upgrade the optional zero-PyTorch ONNX YOLO 3D detector (`models/azp_yolo.onnx`), run `python azp.py yolo-init-dataset` (automatically masks bottom-left UID) → `python azp.py yolo-prelabel` → refine labels → run `.venv-train\Scripts\python.exe scripts/train_yolo.py --epochs 50 --verify-azp-bench` (exports `models/azp_yolo.onnx`, writes `models/azp_yolo_metrics.json`, renders val overlays to `yolo_dataset/_qc/preds/`, and benchmarks via `python azp.py yolo-bench`).
4. Add the reusable function under the appropriate cohesive submodule in `azp/` (e.g., `azp/rewards.py`, `azp/world_ops.py`, `azp/flight.py`, `azp/poi_hunter.py`, `azp/screen_semantics.py`, or `azp/actions.py`, re-exported from its facade if public) and register a clean subcommand under `azp/cli/` (automatically exposed via `azp.py`).
5. **Mask UID before committing ANY screenshot**:
   - Never commit raw screenshots with visible bottom-left UID. Always run:
     ```powershell
     python azp.py mask-uid snaps/<raw>.png --out snaps/<fixture>.png
     ```
   - Whitelist only masked offline test fixtures in `.gitignore` and add assertions in `tests/test_offline.py` (which enforces masked UID boxes on all committed fixtures).
6. Update `README.md` and this skill's references when adding subcommands or calibrated coordinates.
7. **CloudShell / Field Gotchas**:
   - `click`, `drag`, and `teleport` always accept **1920×1080 virtual coordinates** (even when CloudShell runs at 1280×720).
   - `solve-puzzle` (`solve_puzzle_auto`) defaults to `require_glow=True` and returns `not_near_puzzle: True` if `near_kibo_puzzle` is not active, preventing false-positive `solved_by: "top"` reports.
   - Avoid calling `tab-loot` immediately (<6s) after `tab-scan`; the in-game `Tab` scan cooldown can prevent `tab-loot`'s initial scan from firing while prior markers fade.

## 4. Verification & Clean Handoff

Before concluding or committing:
1. Run all offline regression test suites and CLI sanity check via `run_command` from the AZP project root:
   ```powershell
   python tests/test_offline.py && python tests/test_cloud.py && python tests/test_navmesh.py && python tests/test_routes.py && python azp.py --help
   ```
2. Verify live game is cleanly back in open-world HUD (`python azp.py status` or `bg-snap`).
3. Release desktop control via `windows-mcp` `ControlStatus(release=true)`.

## References

Load these only when needed:
- [UI Coordinates, CV Thresholds & Game Mechanics](./references/ui-coordinates-and-mechanics.md) — Calibrated 1920×1080 coordinates, Kibo wheel slots, mount wheel, menu buttons, Home Ranch exit dialog, Zuzanka/Cabbage/Race physics, and background input test matrix.
- [AZP CLI Command Reference](./references/cli-reference.md) — Complete catalog of all 76 `azp.py` subcommands (PC, CloudShell, 3D flight `fly-bearing`/`land`, autonomous `hunt-pois`, 2.5D A* navmesh, AzurAssistant route execution `route-validate`/`route-locate`/`route-run`, RapidOCR/templates, anomaly recovery, Home Ranch harvest, Y-Journal claim, and ONNX YOLO) and module responsibilities.
