# AZP CLI Command Reference (`azp.py`)

Run all live-window or CloudShell commands inside `windows-mcp` `PowerShell` from the AZP project root (pass `timeout: 115` for multi-step loops). Global backend options: `--backend pc|cloud`, `--cloud-url <preset|url>`, `--cloud-width 1280`, `--cloud-height 720` (or env `AZP_BACKEND`, `AZP_CLOUD_*`).

> **Architecture & Facade Note**: `azp.py` is a thin entrypoint/facade that delegates Windows CLI parsing & handlers to `azp/cli/` (`azp/cli/__init__.py`, `azp/cli/common.py`, `azp/cli/input_cmds.py`, `azp/cli/gameplay_cmds.py`, `azp/cli/nav_cmds.py`, `azp/cli/route_cmds.py`, `azp/cli/quest_cmds.py`, `azp/cli/perception_cmds.py`, `azp/cli/cloud_cmds.py`), and on macOS delegates to `azp_macos/cli.py`. All existing package facades (`azp/cloud.py`, `azp/actions.py`, `azp/nav.py`, `azp/navmesh.py`, `azp/ocr_tpl.py`, `azp/detector.py`) remain backwards-compatible and re-export symbols from their underlying cohesive submodules (`azp/backend.py`, `azp/coords.py`, `azp/minimap.py`, `azp/route_schema.py`, `azp/route_atlas.py`, `azp/route_runner.py`, `azp/quests.py`, `azp/cloud_protocol.py`, `azp/cloud_config.py`, `azp/rewards.py`, `azp/world_ops.py`, `azp/flight.py`, `azp/poi_hunter.py`, `azp/navmesh_memory.py`, `azp/navmesh_bake.py`, `azp/navmesh_planner.py`, `azp/navmesh_localize.py`, `azp/navmesh_runner.py`, `azp/ocr_engine.py`, `azp/screen_semantics.py`, `azp/recovery.py`, `azp/detector_yolo.py`, `azp/detector_cv.py`, `azp/detector_dataset.py`).

## AZP CloudShell Backend (`--backend cloud`, Pure Background Zero-Focus-Hijack)
| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py cloud build` | `cli/cloud_cmds`, `cloud_config`, `CloudShell` | Build native C++20 WebView2 container → `CloudShell/dist/azp-cloud.exe` |
| `python azp.py cloud launch [--url manjuu\|manjuu-alt\|163\|<url>] [--width 1280\|1920] [--height 720\|1080] [--[no-]hide-floating-ball]` | `cli/cloud_cmds`, `cloud`, `cloud_config` | Launch official 《云·蓝色星原》 WebView2 container with persistent `cache/cloud-shell/WebView2` login state; enables `--hide-floating-ball` by default (hides floating ball & latency badge with click-through during background/automation, restores on manual foreground click, and hot-toggles running shell via `WM_APP + 1`) |
| `python azp.py cloud status` | `cli/cloud_cmds`, `cloud`, `vision`, `minimap` | Inspect CloudShell HWND, `PrintWindow` latency (~20–25ms @ 720p, ~40–55ms @ 1080p), HUD, Home Ranch, minimap, and `red_dots` |
| `python azp.py cloud reconnect [--timeout 75]` | `cli/cloud_cmds`, `cloud`, `ocr_tpl`, `vision` | Recover from CloudShell idle disconnect (`code=1020`) via RapidOCR-guided clicks (`确认 / 开始游戏 / 立即体验 / 继续游戏 / 重新连接 / 开始旅程 / 点击进入`, falling back to fixed coords if OCR is unavailable) until open-world HUD returns |
| `python azp.py cloud close` | `cli/cloud_cmds`, `cloud` | Gracefully close CloudShell window while preserving login cookies |
| `python azp.py --backend cloud <status\|snap\|click\|drag\|key\|run\|turn\|pois\|goto-bearing\|fly-bearing\|land\|hunt-pois\|route-run\|solve-cabbage\|solve-zuzanka\|claim-*\|...>` | `backend`, `cloud`, `cloud_protocol` | Route any AZP subcommand purely in background via `PrintWindow` + `PostMessageW -> WebView2 CDP` (`1920×1080` logical coords auto-scaled to actual 720p/1080p client size; note `--backend pc` requires `1920×1080`) |

## Inspection & Reconnaissance
| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py status` | `cli/input_cmds`, `win`, `vision`, `minimap` | Window rect, focus, UIPI `can_send_input`, HUD/Home Ranch/confirm-dialog state, minimap summary, `red_dots` |
| `python azp.py bg-snap --out <path> [--scale 0.75]` | `cli/input_cmds`, `win`, `vision` | Non-intrusive `PrintWindow` background capture + `focused` & `idle_sec` |
| `python azp.py snap --out <path> [--grid] [--roi x1 y1 x2 y2]` | `cli/input_cmds`, `win`, `vision` | Foreground client capture with optional 160px coordinate grid |
| `python azp.py pois` | `cli/nav_cmds`, `minimap` (via `nav`) | Player compass heading (`0=N`) and clustered minimap POI bearings |
| `python azp.py scan360 --out-dir <dir> --prefix <p>` | `cli/gameplay_cmds`, `actions` | 4-direction 360° panoramic scout (front/right/back/left) |

## Low-Level Controls
| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py focus` | `cli/input_cmds`, `win` | Auto-restore minimized (`IsIconic`) `AzurPromilia` window and bring to foreground |
| `python azp.py key <key> [--hold 0.06] [--repeat 1]` | `cli/input_cmds`, `input_ctl` | Hardware scan-code key press |
| `python azp.py click <x> <y> [--button left] [--alt]` | `cli/input_cmds`, `input_ctl` | Click 1920×1080 client coordinates |
| `python azp.py drag <x1> <y1> <x2> <y2> [--duration 0.35]` | `cli/input_cmds`, `input_ctl` | Drag between client coordinates (e.g., world map panning) |
| `python azp.py scroll <delta> [--at x y]` | `cli/input_cmds`, `input_ctl` | Mouse wheel zoom/list scroll |
| `python azp.py move --dir <wasd> --sec <s> [--sprint] [--jump] [--spam-f]` | `cli/gameplay_cmds`, `actions` | Directional movement with optional sprint, jump, and `F` pickup |
| `python azp.py turn --dx <px> [--dy <px>] [--steps 12]` | `cli/input_cmds`, `input_ctl` | Relative 3D mouse camera rotation (~`6.35 px/deg`; keep `|dx|/steps <= 38` to avoid Unity Raw Input clamp) |

## High-Level Exploration, Combat, Rewards & Minigames
| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py mount [--select bird\|wolf]` | `cli/gameplay_cmds`, `actions` | Toggle Kibo mount (`T`) or explicitly pick Bird/Wolf via hold-`T` wheel |
| `python azp.py exit-home [--timeout 25]` | `cli/gameplay_cmds`, `world_ops` (via `actions`) | Exit Home Ranch (`星临者的家园`) via `H` → `确认 (1245, 660)` and wait for open-world HUD |
| `python azp.py home-harvest [--stay] [--timeout 25]` | `cli/gameplay_cmds`, `world_ops` (via `actions`) | Enter Home Ranch (`H`), one-click harvest `建筑管理 → 一键收取` (`尘石`/矿/木/结晶), and return to open world |
| `python azp.py interact [--taps 5] [--interval 0.18]` | `cli/gameplay_cmds`, `actions` | Rapid `F` tapping for chests, teleporters, pickups |
| `python azp.py goto-bearing <deg> [--sec 2.4] [--no-sprint] [--no-spam-f]` | `cli/nav_cmds`, `nav`, `minimap` | Align to compass bearing via minimap arrow (48×48 full-chevron bitmap-IoU matcher + 180° flip guard, 2-pass ground / 3-pass flight closed-loop yaw) and sprint forward with minimap-diff unstuck |
| `python azp.py fly-bearing <deg> [--sec 2.4] [--climb 2.5] [--no-boost] [--land]` | `cli/nav_cmds`, `flight` (via `nav`) | 3D flight navigation: auto-summons flying mount (`T`, retries after step-back if blocked by overhang), calibrated 3-pass flight yaw (`5.8/5.5 px/deg` + 180° flip guard), `W+Space` diagonal climb (never presses `S`), `hazard_vignette` DoT abort, cliff climb unstuck, optional `safe_land()` |
| `python azp.py land [--max-sec 6.5] [--hover]` | `cli/nav_cmds`, `flight` (via `nav`) | Safe zero-fall-damage landing: pulses `Ctrl` until lower/central viewport stops shifting for 2 consecutive checks, then dismounts with `T` (unless `--hover`) |
| `python azp.py hunt-pois [--steps 12] [--max-dist 72] [--no-fly] [--idle-sec 0] [--snap-dir <dir>]` | `cli/nav_cmds`, `poi_hunter` (via `nav`), `ocr_tpl`, `coop` | Autonomous closed-loop POI hunter: approaches nearest uncompleted minimap POI (remembering unreachable POIs to continue sweeping), triggers periodic `Tab` exploration sonar scans, escalates to 3D flight over cliffs (`dist_px >= 28`), auto-solves puzzles (`Q`/9-slot wheel), builds locked facilities (skipping `built_facility` incl. `投食点`/`采矿场`), clears combat, aborts on `hazard_vignette`, and yields on physical user input when `--idle-sec > 0` |
| `python azp.py tab-scan [--kinds ...] [--ocr] [--no-tab]` | `cli/nav_cmds`, `poi_hunter`, `screen_semantics` | Trigger in-game `Tab` exploration sonar scan and return revealed 3D floating markers (`chest/challenge/wumi/egg`) with `steer_dx` + minimap POIs |
| `python azp.py tab-loot [--steps 8] [--kinds chest wumi] [--max-turn 420] [--snap-dir <dir>]` | `cli/nav_cmds`, `poi_hunter`, `actions`, `rewards` | Closed-loop `Tab`-sonar 3D marker chaser: 5s sonar cooldown, resolution-aware threshold (`0.80` on 720p / `0.85` on 1080p) & steer damping, behind-camera 180° turn (`y > 800`), stall detection with elevated flight climb (`y < 340`) or curb mount-hop, auto Kibo puzzle solve, combat on active character (`switch_chars=False`), and strictly never presses `G` |
| `python azp.py sweep-area [--hops 4] [--hop-sec 4.5] [--climb 2.8] [--bearings ...] [--tab-steps 8] [--poi-steps 6]` | `cli/nav_cmds`, `poi_hunter`, `nav` | Multi-hop aerial grid sweeper chaining `fly-bearing --land` + `tab-loot` + `hunt-pois` across a subregion (strictly never presses `G`) |
| `python azp.py nav-bake --map <png> --name <id> [--cell 6] [--preview <png>]` | `cli/nav_cmds`, `navmesh_bake` (via `navmesh`) | Bake 1920×1080 world map into cached 2.5D costmap (roads/grass/slope/ruins/water/boss/fog) |
| `python azp.py nav-plan --name <id> --start X Y --goal X Y [--mode ground\|fly] [--clearance-weight 1.0] [--show-clearance] [--preview <png>]` | `cli/nav_cmds`, `navmesh_planner` (via `navmesh`) | Plan smoothed 8-connected A* path using 2.5D costmap + EDT clearance corridor weighting + online obstacle memory |
| `python azp.py nav-obstacle <add\|portal\|nogo-add\|nogo-del\|reset-push-through\|list\|clear> --name <id> [--xy X Y] [--poly ...]` | `cli/nav_cmds`, `navmesh_memory` (via `navmesh`) | Manage persisted online obstacles, static polygon No-Go zones, anti-deadlock `push_through` flags, and 3D portal edges |
| `python azp.py nav-localize --name <id> [--frame <png>] [--hint X Y]` | `cli/nav_cmds`, `navmesh_localize` (via `navmesh`) | Localize player `(x, y)` on baked world map from minimap terrain correlation (symmetric DoG contrast, white+blue icon dilation mask, 3-point sub-pixel peak, secondary-peak margin ranking & split-half verification) |
| `python azp.py nav-goto --name <id> --goal X Y [--start X Y] [--mode ground\|fly] [--mount] [--trace-out <png>]` | `cli/nav_cmds`, `navmesh_runner` (via `navmesh`) | Closed-loop A* navigation with online snag recording, `push_through` self-healing, and planned-vs-actual PNG+JSON trajectory export |
| `python azp.py world-map <charlulu\|sprout_valley> [--map-open]` | `cli/gameplay_cmds`, `world_ops` (via `actions`) | Open `世界地图 (1810, 950)` and enter target region map |
| `python azp.py teleport <x> <y> [--map-open] [--timeout 18]` | `cli/gameplay_cmds`, `world_ops` (via `actions`) | Click map waypoint → click `传送` → poll until open-world HUD returns |
| `python azp.py kibo-puzzle <element> [--wait 2.8]` | `cli/gameplay_cmds`, `actions` | Hold `Q` wheel (verifying wheel actually opened) and cast specific element (`fire/earth/grass/ice/water/thunder/light/dark`) |
| `python azp.py solve-puzzle [--elements ...]` | `cli/nav_cmds`, `nav` | Layout-agnostic 9-slot diamond wheel sweep (or custom `--elements`) until `Q` glow clears |
| `python azp.py capture [--throws 1] [--wait 3.5]` | `cli/gameplay_cmds`, `actions` | Star-Bond Kibo capture (`G` → `LMB` → wait → `G`) |
| `python azp.py combat [--sec 6.0] [--no-switch] [--no-early-exit]` | `cli/gameplay_cmds`, `actions` | Active combat combo (`Z` + LMB + `E/Q/R` + `Shift` + `1/2/3` swap + post-loot) |
| `python azp.py solve-zuzanka [--max-drops 12] [--lead 0.23]` | `cli/gameplay_cmds`, `minigames` | 100Hz `BitBlt` real-time CV solver for `搭建祖赞卡之梯` |
| `python azp.py solve-race [--max-sec 65] [--gain 0.28] [--restart] [--model <onnx>]` | `cli/gameplay_cmds`, `minigames`, `detector_cv` / `detector_yolo` (via `detector`) | 25Hz `BitBlt` steering solver for `坐骑挑战` (ONNX YOLO or upgraded anti-crystal CV) |
| `python azp.py solve-cabbage [--max-sec 50] [--gain 0.22] [--model <onnx>]` | `cli/gameplay_cmds`, `minigames`, `detector_cv` / `detector_yolo` (via `detector`) | Fast (~27ms/frame) night-sky-proof & 720p-CloudShell-proof `R`-sonar blue-badge + lime-seed chaser for `变身菜鸡` (fast CV default; `--model` opt-in for ONNX YOLO) |

## AzurAssistant Route Execution (`route-*`)
External navigation atlas indexes (`maps.json` + `*.bin`) are resolved via `--assets-dir`, `AZP_ROUTE_ASSETS_DIR`, or auto-discovered from `<repo>/assets/navigation/` (untracked in git; for cross-device bundle deployment & AI auto-setup prompt, see [docs/route-setup.md](../../../docs/route-setup.md)). All `route-*` commands support single `.json` files, directories, and `.zip` route packs (and work with both `--backend pc` and `--backend cloud`; `route-validate` and `route-locate` are also available on macOS).

| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py route-validate <routes...> [--assets-dir <dir>] [--verify-hashes] [--require-all-indexes] [--schema-only]` | `cli/route_cmds`, `route_schema` | Validate AzurAssistant route JSONs (`schemaVersion 1..4`) from `.json` files, directories, or `.zip` packs against `maps.json` bounds and optional SHA-256 index hashes |
| `python azp.py route-locate [--assets-dir <dir>] [--frame <png>] [--map-id <id>] [--hint X Y] [--radius 240] [--local-map] [--no-player] [--sift]` | `cli/route_cmds`, `route_atlas`, `route_schema` | Localize player region map, atlas `(X, Y)` and heading via `AZTD` minimap terrain correlation (sub-pixel DoG + split-half verification, 1080p & 720p CloudShell compatible) or `--local-map` `AZMF` SIFT+RANSAC (isotropic non-16:9 support) |
| `python azp.py route-run <routes...> [--assets-dir <dir>] [--pickup\|--no-pickup] [--allowlist <kw...>] [--start-index 0] [--end-index N] [--no-teleport] [--arrive-px <px>] [--dry-run] [--idle-sec 0] [--skip-stuck] [--continue-on-error]` | `cli/route_cmds`, `route_runner`, `route_atlas`, `route_schema` | Execute AzurAssistant routes end-to-end: cross-region world-map switch (25s+ load wait, M-key retry, `标记点` guard, recentered overlap list OCR, `max_drags=20` for large regions), local-map anchor recovery, closed-loop AZTD (with sparse-terrain local tracking & global jump guard) + bitmap-IoU travel with cross-waypoint hint seeding, pure lateral double-jump & 3D flight cliff-hop obstacle clearing, `[F]` OCR-filtered pickup (`前往` portal load wait), `--skip-stuck` resilience, and auto-dismiss of egg showcase modals (`获得 / 点击界面任意处关闭`) |

## Side-Quest Automation (`quest-*`)
| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py quest-status [--frame <png>] [--no-ocr]` | `cli/quest_cmds`, `quests`, `minimap`, `screen_semantics` | Inspect left HUD quest tracker, minimap blue lotus (`detect_minimap_quest_marker`), 3D lotus (`templates/hud_quest.png`), `[F]` prompt, SKIP & handover state |
| `python azp.py quest-list [--tab side\|main\|companion\|event] [--pages 2] [--keep-open]` | `cli/quest_cmds`, `quests` | Open Quest Journal (`J`), switch bottom tab, drag-scroll left list (`360,750 -> 360,200`) and OCR all visible quests |
| `python azp.py quest-track [query] [--row N] [--tab side] [--pages 3] [--keep-map]` | `cli/quest_cmds`, `quests` | Fuzzy-match quest title/region (or click 1-based `--row` on page 0) and click `追踪目标 (1485, 822)` |
| `python azp.py quest-warp [query] [--row N] [--timeout 22]` | `cli/quest_cmds`, `quests`, `world_ops` | Track quest (if given) and warp via map `前往 (1560, 1005)` → `确认 (1245, 660)` or nearest active Star Vein |
| `python azp.py quest-dialog [--max-steps 25] [--no-skip] [--delay 0.9]` | `cli/quest_cmds`, `quests` | Smart dialogue/cutscene/handover/lore-book handler: `>> SKIP`, skip-confirm `不再提示`, branch `[F]`, `提交` handover, black-card Space advance, and 3-frame static `Esc` |
| `python azp.py quest-follow [--steps 10] [--fly] [--no-combat] [--no-dialog] [--snap-dir <dir>]` | `cli/quest_cmds`, `quests`, `flight`, `actions` | Closed-loop follower for tracked quest: 3D lotus + minimap bearing, `--fly` wall-hop & auto-land, ambient shop/`奇波对决`/`织补星律` exclusion, `V` time-adjust (`前往调整时间`), combat & dialog |

## Template Matching, RapidOCR & ONNX YOLO Perception
| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py ocr [--frame <png>] [--roi x1 y1 x2 y2]` | `cli/perception_cmds`, `ocr_engine` (via `ocr_tpl`) | Run RapidOCR (ONNX) on live client or offline screenshot ROI |
| `python azp.py read-f [--frame <png>]` | `cli/perception_cmds`, `screen_semantics` (via `ocr_tpl`) | Read active `[F]` interact prompt (with CloudShell 720p tight-pill fallback) and classify (`chest/facility/built_facility/photo_spot/star_vein/challenge/gather/...`) |
| `python azp.py hud-markers [--frame <png>] [--kinds ...] [--no-ocr]` | `cli/perception_cmds`, `screen_semantics` (via `ocr_tpl`) | Detect 3D floating distance icons (`chest/challenge/wumi/egg`) + OCR distance (`m`) |
| `python azp.py map-pois [--frame <png>] [--ocr]` | `cli/perception_cmds`, `screen_semantics` (via `ocr_tpl`) | Extract world-map POIs (`star_vein_active/locked`, `facility_locked`, `shop_bag`, `boss`) with `safe_click` guard for `navmesh` |
| `python azp.py check-anomaly [--frame <png>] [--no-ocr]` | `cli/perception_cmds`, `screen_semantics` (via `ocr_tpl`) | Classify screen anomalies (`revive`, `tutorial_modal`, `confirm_dialog` + `have/need` check, `build_panel`, `floating_tip`) |
| `python azp.py recover [--auto-confirm] [--dry-run] [--frame <png>]` | `cli/perception_cmds`, `recovery` (via `ocr_tpl`) | Automatically recover from death/tutorial/modal/tip screens back to open-world HUD |
| `python azp.py yolo-detect [--frame <png>] [--model <onnx>] [--classes ...]` | `cli/perception_cmds`, `detector_yolo`, `detector_cv` (via `detector`) | Run optional zero-PyTorch ONNX YOLO (`models/azp_yolo.onnx`) or hybrid CV/template fallback |
| `python azp.py yolo-bench [--model <onnx>] [--frame <png>] [--runs 10]` | `cli/perception_cmds`, `detector_yolo` (via `detector`) | Benchmark ONNXRuntime / hybrid detector inference latency and FPS |
| `python azp.py yolo-init-dataset [--out <dir>] [--max-images 120]` | `cli/perception_cmds`, `detector_dataset` (via `detector`) | Bootstrap UID-masked Ultralytics dataset (`data.yaml`, `train/val`) from `snaps/` |
| `python azp.py yolo-prelabel [--dataset <dir>] [--min-score 0.76]` | `cli/perception_cmds`, `detector_dataset` (via `detector`) | Auto-generate initial YOLO `.txt` labels using Part-1 templates + CV |
| `python azp.py dialog [--max 20]` | `cli/gameplay_cmds`, `actions` | Advance dialogue/cutscenes until open-world HUD returns |
| `python azp.py dismiss [--clicks 2]` | `cli/gameplay_cmds`, `rewards` (via `actions`) | Dismiss full-screen reward popups (`960, 920`) |
| `python azp.py claim-daily [--tasks 4]` | `cli/gameplay_cmds`, `rewards` (via `actions`) | Auto-claim `F5` Daily Activity tasks/chests + `F2` Travelogue BP |
| `python azp.py claim-valley [--clicks 2]` | `cli/gameplay_cmds`, `rewards` (via `actions`) | Auto-claim `M` → `探索度` → `山谷秘藏` regional exploration rewards (sweeps Lv.1–5, then scrolls down over `(1450, 650)` to claim Lv.6+) |
| `python azp.py claim-events [--clicks 2]` | `cli/gameplay_cmds`, `rewards` (via `actions`) | Safely claim `F1` `星临旅记` event rewards |
| `python azp.py claim-codex [--clicks 3]` | `cli/gameplay_cmds`, `rewards` (via `actions`) | Claim `Esc` → `星临图志` → `调查奖励` star-level Codex rewards |
| `python azp.py claim-journal [--tabs ...] [--clicks 2]` | `cli/gameplay_cmds`, `rewards` (via `actions`) | Claim `Y` (`星之旅录`) completed top-row tasks across tabs + unlocked milestone orbs |
| `python azp.py build-facility [--wait 4.2]` | `cli/gameplay_cmds`, `rewards` (via `actions`) | Repair or build nearby Booster Facility (`增效设施`) via `F` → `确认`/`建造 (1570, 885)` |

## Autonomous, Cooperative & Offline Utilities
| Command | Module | Purpose |
| --- | --- | --- |
| `python azp.py explore --steps 12 --step-sec 2.6 [--snap-dir <dir>]` | `cli/gameplay_cmds`, `actions` | Autonomous patrol, F-loot, combat, and minimap-diff unstuck loop |
| `python azp.py coop-explore --idle-sec 15 --steps 12 [--no-exit-home]` | `cli/gameplay_cmds`, `coop` | Idle-aware cooperative loop (`PhysicalInputMonitor` distinguishes physical vs injected input; ~30ms abort on takeover; auto-exits Home Ranch) |
| `python azp.py bg-test` / `bg-explore` | `cli/cloud_cmds`, `bg_play`, `gamepad` | `PrintWindow` + `ViGEmBus` virtual Xbox 360 background probe/loop |
| `python azp.py mask-uid <paths...> [--out <path>] [--color 18 22 26]` | `cli/perception_cmds`, `vision` | Solid opaque mask over bottom-left UID region before committing screenshots |

## Offline Verification
```powershell
python tests/test_offline.py && python tests/test_cloud.py && python tests/test_navmesh.py && python tests/test_routes.py
```
Validates `vision.py` (HUD, top-center World Boss HP bar, loading, `[F]` pill, `Q` glow, confirm dialog, UID masking), `minimap.py` & `nav.py` (PC & CloudShell 720p 48×48 full-chevron bitmap-IoU heading & POI clustering), `detector_yolo.py` / `detector_cv.py` (night-sky-proof & 720p cabbage `R`-sonar CV), `ocr_engine.py` / `screen_semantics.py` (`photo_spot` & anomalies), `cloud_protocol.py` / `cloud_config.py` / `cloud.py` (`--backend cloud`), `navmesh_*.py` (EDT clearance, No-Go zones, `push_through`, DoG/peak-margin/split-half localization), `route_schema.py` / `route_atlas.py` / `route_runner.py` (JSON/`.zip` routes, `AZTD`/`AZMF` localization, teleport panning/OCR, double-jump & egg modal handling, Windows/macOS CLI), and `coop.py` without touching the desktop.
