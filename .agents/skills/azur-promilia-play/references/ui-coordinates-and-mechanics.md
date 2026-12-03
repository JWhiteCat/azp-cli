# Calibrated UI Coordinates, CV Thresholds & Game Mechanics (1920×1080 Client)

All coordinates below are in **game client pixels (`1920×1080`)**, converted to physical desktop pixels automatically by `azp/win.py` (`SetProcessDpiAwareness(2)`) and mapped responsively across aspect ratios via `azp/coords.py` (`CanvasGeometry` / `UI_POINTS`).

## 1. HUD, Vision & Minimap Calibration (`azp/vision.py`, `azp/minimap.py`, `azp/coords.py`)

- **Open-World HP Bar, Shield Overlay, G-Card Fallback & Flight State (`is_flying`)**:
  - HP bar at `x=830..1090, y=996..1006` (`hp_white` OR sky-blue party shield overlay `B>205, G>170, R>110, B-R>35`, `ratio > 0.14`, vertical contrast `hp_luma - surr_luma > 24.0`, and above/below bright ratio `< 0.42` so bright cream menus like `Y` `星之旅录` / `山谷秘藏` / `建筑管理` never false-trigger `in_world_hud`; with bright-stone/snow fallback `hp_bright > 0.40 and gcard_std > 42.0 and q_luma_std > 28.0` so sunlit white floors/crystals stay `in_world_hud == True` while menus with `gcard_std < 10` remain `False`).
  - Open-world controls check: combat `Q` slot at `x=1600..1696, y=942..1038` (`std > 28.0`) **OR** bottom-center `G` Star-Bond card slot at `x=1158..1202, y=972..1025` (`std > 32.0`), which keeps `in_world_hud == True` during high-altitude flight when `Q` is hidden over smooth sky/water while staying `False` in Home Ranch (`gcard_std ~ 14..16`).
  - **`is_flying` Detection (Subtitle-Proof, Stale-Hint-Safe & Sunlit-Ground-Safe)**: Right-hand `[Ctrl]` (`降低高度`) white keycap pill at `x=1812..1864, y=591..619` (`> 0.18`; `~0.347` flying vs `0.000` ground/Wolf/Home Ranch) **OR** bounded bottom-right `"Space"` (`x=1718..1786, y=1030..1054`, `0.055 <= ratio <= 0.145`) + `"Shift"` (`x=1814..1882, y=1030..1054`, `0.045 <= ratio <= 0.135`) circle-button captions, gated by `not ground_combat_bar` (`q_luma_std > 28.0 and 0.018 <= q_lbl_w <= 0.20 and 0.030 <= gshift_lbl_w <= 0.22` at `x=1510..1580, y=1030..1054`, which is `0.052–0.099` on ground vs `0.000` during active flight) so stale post-dismount `[Ctrl]` hints never false-trigger `is_flying`.
  - **`is_reward_popup` & Loading Screen**: `获得` (`点击下方空白处关闭`) dark-backdrop centered radial glow (`top_mean < 55, bot_mean < 55, ctr_mean > 125, ctr_mean - top_mean > 80`) is detected by `vision.is_reward_popup()` and excluded from `is_loading_screen()`. Loading screens detect solid dark/light transitions, dark-navy night banners (`B >= G`, `mean < 42.0`, `std < 26.0`), or daytime warm-cream banners (`mean > 220.0`, `std < 22.0`) at `x=80..1840, y=820..1070`, gated by `not hp_bar_valid`.
  - **`hazard_vignette` Environmental DoT Detection**: HP bar (`x=830..1090, y=996..1006`) vivid crimson damage chunk (`R>165, G<95, B<95, R-G>85`, ratio `> 0.04`) while `not in_combat` (empirically `0.128` in `迹影崖谷` `-389 HP/s` corruption mist vs `0.000` on autumn orange grass, red outfits, and normal fights).
  - **Quick-Item Drawer (`Caps`) Recovery**: If the bottom-center `Caps` quick-item drawer accidentally opens (hiding the HP bar so `in_world_hud == False`), close it via `python azp.py click 960 888 --alt` (down-arrow collapse button with `--alt` to free cursor).
- **Loading Screen**: Solid dark/light frames, Azur Promilia's dark-navy night tip banner (`B >= G`, `mean < 42.0`, `std < 22.0`), OR daytime warm-cream tip banner (`mean > 220.0`, `std < 22.0`) at `x=80..1840, y=820..1070`. Requiring `B >= G` for dark banners prevents night-time dark grass (`G > B + 8`) from falsely triggering loading state.
- **Home Ranch (`星临者的家园`), Harvest (`home-harvest`) & Exit Dialog (`H`)**: Detected when not loading, `in_world_hud == False`, and minimap golden arrow heading is visible (`azp/minimap.py` `is_home_ranch`). Pressing `H` opens a centered white modal (`x=520..1400, y=420..560`, white ratio `> 0.78`) with `确认` at `(1245, 660)` (`azp.py exit-home`, `azp/world_ops.py`, default timeout `25s`). Inside Home Ranch: `家园中枢` (`G`) → `建筑管理 (180, 730)` → `一键收取 (105, 895)` → close harvest summary `X (1855, 245)` → dismiss level-up popup `(960, 950)` → exit back to Home Ranch HUD (checking `is_home_ranch` before each `Esc` to avoid overshooting into the `Esc` pause menu, where `离开家园` sits at `(778, 995)`) (`azp.py home-harvest`, `azp/world_ops.py`).
- **Bottom-Left UID Mask Box (`mask-uid`)**: Normalized `(80/1440, 778/810, 272/1440, 1.0)` filled with opaque `(18, 22, 26)` (covers `(83, 781, 266, 810)` on 1440×810 and `(107, 1037, 363, 1080)` on 1920×1080).
- **`[F]` Interact Pill**: Active white/light-gray option bar at `x=1145..1420, y=548..590` (bright low-saturation pixel ratio `> 0.35`).
- **Kibo Puzzle `Q` Glow & `[Q]` Hint Badge**: `x=1600..1696, y=942..1038` (bright gold/green aura ratio `> 0.165`, or `> 0.14` together with white `[Q]` badge in `点击 [Q] 使用奇波技能进行解谜` at `x=860..888, y=798..824` `> 0.30`), gated on `in_world_hud == True`.
- **Enemy Combat Red HP Bars**: `x=260..1540, y=80..740` (starts at `y=80` to cover top-center World Boss HP bars like `Lv.50 钻山蜥` at `y~88..108` as well as mob bars), contiguous horizontal red runs `>= 36px` (`R>205, G<72, B<72, R-G>140`), vertical span `3..32` rows (filters out red village banners and archery targets).
- **Minimap Geometry (`azp/minimap.py`, `azp/vision.py`)**: Center `(143, 121)`, radius `86px`, North-Up fixed orientation.
  - **Stuck detection**: Compare minimap ROI `(65, 45, 220, 198)` (`MINIMAP_DIFF_ROI`) frame diff (`< 3.2` = stuck). Much cleaner than 3D viewport diff, which gets noisy from mount idle bob and grass sway.
  - **Completed Challenge Filter**: Completed minimap icons carry a small green checkmark immediately bottom-right of the white icon cluster.
- **Top HUD Red Dots**: Monitored at `y=22..48` for `esc, y, f1..f6, p, c` (constants in `azp/coords.py`).

## 2. Kibo Puzzle Wheel (`hold Q`)

Holding `Q` for `0.85s` and releasing opens a 3×3 diamond grid (`点击直接释放奇波解谜技能`). Wait `0.45s` for open animation before clicking:

| Element | Key | Client `(x, y)` | Typical Visual Cue |
| --- | --- | --- | --- |
| Fire (火) | `fire` | `(960, 355)` | Dry leaf piles, burnable vines |
| Earth (地) | `earth` | `(805, 435)` | Cracked rock / amber boulders |
| Grass/Wood (木) | `grass` | `(1115, 435)` | Sprouting stumps, green mushroom buds |
| Ice (冰) | `ice` | `(650, 515)` | Water/heat mechanisms |
| Water (水) | `water` | `(960, 515)` | Fire braziers, dry plants |
| Thunder+Earth (雷/地) | `thunder` | `(1270, 515)` | Electric totems |
| Light (光) | `light` | `(805, 600)` | Dim amber crystal monoliths (`暗淡的结晶似乎可以吸收光之力...`) |
| Dark (暗) | `dark` | `(1115, 600)` | Shadow/dark barriers |

*Tip*: Users may customize the 3×3 diamond wheel via `编辑网格`; `solve-puzzle` therefore sweeps all 9 diamond slots (`KIBO_WHEEL_GRID_SLOTS`, including bottom `(960, 685)`) with wheel-open verification and empty-slot `Esc` guard. Wrong-element hint banners appear at top-center ~1.2s after cast and fade by ~2.5s. Solving a puzzle clears the overhead bunny icon and typically awards `+1` 普通星结卡 (`G` counter).

## 3. World Map, Teleport & Reward Menus (`azp/world_ops.py`, `azp/rewards.py`)

- **Map (`M`)**:
  - `世界地图` button: `(1810, 950)`
  - World overview zones: `夏露露村 (800, 680)`, `新芽山谷 (910, 440)`
  - Region `采集物` button: `(1850, 750)` (and `(1850, 680)` when zoomed/alt layout) → `建材 (365, 765)` → `尘石 (980, 760)` (inspect bag count or track wild nodes)
  - Region `可领取 / 探索度` button: `(1850, 815)`
  - `山谷秘藏` gift box icon (inside Exploration panel): **`(1200, 801)`** (avoid `(1203, 738)` which misses above the icon and closes the panel).
  - `山谷秘藏` claim bars: click left-side level badge column **`x=1390`** across visible rows **`y = 415, 585, 760, 935`** (avoid `x >= 1520` which opens item tooltips), then scroll down over **`(1450, 650)`** (`18 × scroll(-12)` after updating hover position via `move_to`) to reveal Lv.6+ rows (`y = 415, 600, 760`) — automated in `claim-valley`.
  - **Map Zoom Slider Shortcut**: Clicking directly on the bottom zoom track (`y=1005`, e.g., `(840, 1005)` wide overview, `(1015, 1005)` mid zoom showing Star Veins/Facilities/Bosses) snaps zoom immediately on CloudShell.
  - **Tab Exploration Sonar (`Tab`, `tab-scan` / `tab-loot`)**: Tapping `Tab` triggers an in-game sonar pulse revealing nearby chests, exploration challenges, Wumi, Star Melodies, and interactive blocks as 3D floating HUD icons with meter distance (`m`) and elevation arrow (`^`/`v`). Real scanned icons match `detect_floating_markers()` at `score >= 0.86` (chests/challenges typically `0.90–0.98`).
  - **CloudShell Idle Disconnect (`code=1020`) Reconnect (`cloud reconnect`)**: Leaving CloudShell idle for ~5 min displays `游戏退出: code=1020` with yellow `确认` at `(960, 640)` → launcher `开始游戏` at `(1550, 965)` (~24s update check) → title screen `开始旅程` at `(960, 880)` (~16s world load). `azp.py cloud reconnect` now uses RapidOCR to locate and click `开始游戏 / 立即体验 / 继续游戏 / 重新连接 / 开始旅程 / 点击进入 / 确认 / 确定` as soon as rendered, falling back to fixed coordinates only when OCR is unavailable.
  - **2-Item Map Popup Guard**: When a custom pin (`标记点`) sits close to a Star Vein, clicking the Star Vein opens a 2-option selector popup at `(1285, 567)` before the right `传送` drawer appears.
  - Waypoint `传送` / Facility `追踪` button (bottom-right of opened drawer): `(1665, 975)` / `(1670, 1000)` — clicking `追踪` on any locked Booster Facility pins a live 3D HUD icon with distance (`m`) and elevation arrow (`^`/`v`) for deterministic `fly-bearing` approach.
- **Global Reward Popup Dismiss**: Click lower blank area `(960, 920)`.
- **`F1` Events (`活动`)**:
  - `小小侠客养成记` tab: `(165, 330)` — completed rows shift up after claiming; be careful not to click shifted `前往` buttons (which can trigger `奇波对决` map tutorial).
  - `星临旅记` tab: `(165, 890)` — Day 02 `领取` at `(1430, 680)` (`璀璨忆痕`).
  - `来自星海的礼赠` daily check-in popup: Day 02 card `(710, 940)`, close `X` at `(1865, 55)`.
- **`F2` Travelogue Battle Pass (`普罗米利亚游记`)**:
  - `一键领取`: `(1740, 860)`
  - `奖励` tab: `(815, 1030)`
- **`F5` Daily Activity (`日常活跃`)**:
  - Wait ~1.5s for entry animation.
  - Row 1 `领取`: `(1680, 235)` (completed tasks shift up into Row 1).
  - Milestone chests (20 / 40 / 60 / 80 / 100): `y=990`, `x = 800, 1010, 1215, 1425, 1635`.

## 4. Minigame: 搭建祖赞卡之梯 (`azp/minigames.py`)

- **UI Buttons**: Start `开始 (1585, 910)`, Retry `重新开始 (1135, 845)`, Exit `退出 (770, 845)`.
- **Physics & CV Calibration**:
  - Base totem center: `x = 960`.
  - Carrying bird swings on an upper arc across `x = 420..1500, y = 70..330` (golden wings: `R>220, G>165, B<125, R-B>105`).
  - Dropped totems retain horizontal velocity during free-fall (~`0.23s` effective lead time).
  - Using Win32 GDI `BitBlt` (`FastROIGrabber`, ~4ms/frame) with `lead_sec = 0.23`, `tol = 12px`, `settle_sec = 2.05` drops totems dead-center (`11/12`, 3 stars, unlocks Bronze + Silver + Gold chests).

## 5. Key Controls & Movement Notes

- **3D Camera Yaw Calibration**: Ground/Wolf empirically **`6.35 px/deg`** (`dx = 572` ≈ 90° right turn). **Flying mounts empirically share ~`5.8 / 5.5 px/deg` yaw sensitivity** with banking inertia (~`0.40–0.50s W` settle) — `approach_poi()` uses 3-pass closed-loop alignment plus a **180° heading-flip guard** (`err_exp > 115°` on pass 1+) so bright teal/ruin minimap backgrounds never reverse heading. Keep per-step delta `<= ~38px` (`steps = max(8, abs(dx) // 35)`) so Unity Raw Input never clamps large single-frame turns.
- **Minimap Arrow vs Camera Alignment**: The minimap player arrow shows the **character/mount body heading**, estimated in `azp/minimap.py` via three-tier color thresholding around `(144, 124)` (bright orange-gold primary resistant to tan camp/road terrain, golden secondary, and 720p H.264 chroma-shift tertiary) followed by normalized `48×48` full-chevron silhouette bitmap-IoU matching (`match_arrow_orientation`, 180 bearings × 18 shape/notch variants, 3-bin parabolic refinement, non-adjacent angular margin `>= 0.03`, `min_iou = 0.58`) to eliminate 180° flips. After `S`/`A`/`D` movement, tap `W` (`~0.24s` ground / `0.40s` flight) before reading heading so body & camera realign.
- **3D Flight Physics (`T`, `Space`, `Ctrl`, `Shift`, `azp/flight.py`)**:
  - `T`: Summon / dismount flying mount (blocked under tight rock overhangs — step back `S` `0.65s` and retry). **Never tap `T` at high altitude** (causes lethal fall damage); use `azp.py land` (`Ctrl` pulses until lower/central viewport diff `< 3.0` twice, then `T`).
  - `W + Space` simultaneously climbs steeply at speed `~730` (the green wing gauge is live flight speed, not stamina; stationary `Space` alone barely rises). **Never press `S` while flying** (turns mount 180° and auto-reverses camera).
  - `Shift` fires a speed-dash impulse (~3s cooldown); default-zoom horizontal flight cruise is `~30 map px/s` (`--no-boost`) / `~45 map px/s` (with `Shift` dash).
- **Mount (`T`) & Mount Wheel (`hold T`)**: **Recommended exploration/flight mount: `森彩灵蝶`**. Fast ground travel + high jump (`Space`) for floating Star Melodies; auto-dismounts in deep water. Mount-up animation locks camera yaw for ~`0.9s` (`toggle_mount()` waits `0.95s`).
  - Mount wheel slots (`hold T`): Slot 1 Bird (`速 350`, hovers/glides; climbs freely once region flying unlocks) at **`(960, 290)`**, Slot 2 Wolf (`速 800`, fast ground sprint) at **`(1140, 345)`**, Snack Bag (`零食袋`) at **`(560, 720)`** → `一键添加 (1780, 975)`.
- **Minigame: 变身菜鸡 (`solve-cabbage`)**: Advance `呱呱` intro dialog via `dialog` (do **not** click Skip, which cancels; choose `我就不能辜负菜鸡的期待了。` at `(1540, 588)` or decline `抱歉，我还有点事...` at `(1540, 638)`). Player transforms into a hovering helicopter Cabbage Chicken (`Space` ascend, `Ctrl` descend, `R` sonar ping reveals electric-blue circular target badges with white 4-point star cores for ~2s; `C` retries; 6/10/18 seeds unlock Bronze/Silver/Gold chests). `detect_cabbage_seeds_cv()` (`azp/detector_cv.py`, re-exported by `azp/detector.py`) uses strict night-sky-proof & 720p-CloudShell-proof thresholds (`B>185, G>110, R<78, B-R>110` + white core `R>180, G>195, B>205 >= 10px`, ~27ms/frame, 0 false positives on night sky or blue quest flowers).
- **Exploration Challenge: `寻觅潜影` Photo Spot (`read-f` category `photo_spot`)**:
  - Interact `[F] 寻觅潜影` to enter camera view.
  - Angle switch `< 视角01 / 视角02 >`: `(855, 980)` / `(1065, 980)`.
  - Camera pan: `drag` directly on viewport (camera pans in same direction as drag).
  - Right-hand zoom arc: `1x` anchor at `(1645, 535)`; drag **down** (`1645 535 → 1750 780`) zooms **in (`3x 77mm`)**; drag **up** zooms **out (`0.5x`)**.
  - Lock-on cue: Top pill transitions from `○ 找找乌咪藏在哪?` to cyan checkmark **`✓ 发现乌咪了!`** + center cyan lock-on ring.
  - Capture & exit: Click shutter `(1785, 535)` → photo preview `保存 (1482, 978)` → press `Esc` **once** (check `in_world_hud` before a 2nd `Esc` so you do not open the Esc pause menu) → spawns `+20 EXP` reward.
- **CloudShell Resolution Compatibility, Web Settings & H.264 Calibration (`--backend cloud`, `azp/cloud.py`, `azp/cloud_config.py`, `azp/cloud_protocol.py`)**:
  - **Resolution Compatibility Matrix**:
    - `--backend cloud`: Simultaneously compatible with **`1280×720`**, **`1920×1080`**, and any 16:9 client size (`scale_coords()` proportionally maps `1920×1080` logical coordinates to the actual client rect; `to_rgb_1080()` / `FastROIGrabber` normalize frames to `1920×1080`; `azp/minimap.py` switches thresholds automatically at `width <= 1360`). Running `--width 1920 --height 1080` (best on ≥2K or 100% DPI monitors) eliminates 1.5× upsampling blur for sharper OCR/template matching at ~40–55ms/frame `PrintWindow` cost (vs ~20–25ms at 720p).
    - `--backend pc`: Requires **`1920×1080`** client size — vision normalizes frames, but `GameWindow.client_to_screen()` and PC GDI `BitBlt` minigame ROIs use raw `1920×1080` pixel offsets without rescaling.
  - **Cloud-Game Web Floating-Ball Settings**: The web floating ball cannot change resolution (controlled by CloudShell `--width`/`--height`). Set it to **原画 (Original Quality)**, **60帧 (60 FPS)**, **开启画质增强 (Quality Enhancement ON)**, and **关闭网络状态显示 (Network Status Overlay OFF)** to maximize visual fidelity and prevent overlay interference.
  - With `unadjustedMovement` raw input pointer lock enabled in `CloudShell`, camera yaw sensitivity matches PC (`~6.0 px/deg` ground & flight; `approach_poi()` adds `0.34s W` + `0.20s` stream settle on CloudShell pass 1+ and tightens the 180°-flip guard to `95°`).
  - 720p H.264 stream softens minimap white POIs to `~195–225` (auto-relaxed to `192` + `sat < 42` when `width <= 1360` in `azp/minimap.py`), shifts the minimap golden arrow core to `B ~ 168` (`gold_cloud` fallback `R>175, G>145, B<178, R-B>40`), and benefits from a tight `[F]` pill OCR crop `(1175, 540, 1460, 594)` fallback in `read_interact_prompt()` (`azp/screen_semantics.py`, re-exported by `azp/ocr_tpl.py`).
  - Cannot summon flying mount `T` while swimming in deep water — step onto dry shore or teleport to a Star Vein first.
- **Hazard Regions & Story Barriers**:
  - Fogged **`迹影崖谷` (`0%`)** inflicts continuous `-389 HP/s` corruption-mist DoT until Star-Sense Lv.20+ story unlock (`fly-bearing` in `azp/flight.py` auto-aborts on `hazard_vignette` or >16% non-combat HP drop); `CHALLENGE FAILED / 复苏` revive button sits at `(960, 800)` (handled automatically by `azp.py recover` via `azp/recovery.py`).
  - **`常青之庭`** (`雾叶密林`) is surrounded by a prismatic story barrier dome before Star-Sense Lv.20 (`露米: 呜哇...那边看起来很不妙，我们还是...不要过去吧...` automatically turns the character 180° and walks her back). To reach **`屹湖湾地`** and its Booster Facility (`元素祭坛`), route **East via `河间廊桥` (`20° → 285°`)** around the dome.
- **World Map Right-Hand Drawer Guard**: When a right-hand parchment drawer (`标记点` or facility card) is open on the map (`M`), the first click anywhere on the map only dismisses the drawer without selecting a waypoint; `map_teleport()` (`azp/world_ops.py`) automatically dismisses open drawers before clicking the target Star Vein.
- **Booster Facilities (`增效设施`, `azp/rewards.py`)**: Pressing `F` (wait `1.15s` for slide-in animation) opens either the universal white repair modal (`确认 (1245, 660)`, `取消 (950, 660)`) or the right-hand parchment build panel (`建造 (1570, 885)`, close `Esc` or `X (1865, 50)`). Already-built facilities (`元素祭坛`, `采集小屋`, `星辉矿场`, `伐木场`, `采石场`, `林果园`, `仓库`, `牧场`) are classified as `built_facility` by `read-f` (`azp/screen_semantics.py`) and skipped by `hunt-pois` (`azp/poi_hunter.py`). Note: some facilities consume `尘石` (harvested in bulk via `azp.py home-harvest` in `azp/world_ops.py` from `家园-风铜矿场`).
- **Background Focus Thieves & Idle Detection**: Background apps (e.g., Steam / idle MMOs) may minimize `AzurPromilia.exe` (`IsIconic`) and continuously reset Windows `GetLastInputInfo()` (`user_idle_seconds() == 0.0`). `azp/win.py` auto-restores minimized windows in `find_game_window()` / `focus_game()`, and `coop.PhysicalInputMonitor` (`WH_KEYBOARD_LL`/`WH_MOUSE_LL` filtering `INJECTED` events) reliably detects true physical user input.
- **Esc Menu & `Y` (`星之旅录`) Panels (`azp/rewards.py`, `azp/coords.py`)**: `Esc → 星临图志 (1345, 990)` → `调查奖励 (1835, 995)` → `点击继续 (960, 950)`; `成就 (1728, 990)`; close `X (1865, 50)`. `Y` (`星之旅录`) tabs at `x=230, y=175/290/390/485/575`, completed tasks sort to Row 1 `(680, 195)`, bottom milestone orbs (50/120/190/220/260) at `y=955, x=590/780/975/1170/1365` (`azp.py claim-journal`).
- **Kibo Capture (`G`)**: Press `G` to enter Star-Bond aim mode → `LMB` throws card → wait ~3.5s → press `G` to exit.
- **Combat Rotation**: `Z` summon Kibo → 4× `LMB` → `E` → `Q`/`R` → `Shift` dodge → rotate `1/2/3`. Use `--no-early-exit` for 3-wave rifts so spawn gaps do not terminate combat early.

## 6. Background / Non-Hijacking Input Test Matrix

Empirically verified on Windows 11 with elevated `AzurPromilia.exe` (`UnityWndClass`):

| Mechanism | Focused | Unfocused (Background) | Notes |
| --- | --- | --- | --- |
| `PrintWindow(hwnd, dc, 2)` (`bg-snap`) | ✅ Works | ✅ Works | Full 1920×1080 capture even when covered (window must not be minimized). |
| `SendInput` scan codes (`azp/input_ctl.py`) | ✅ Works (Admin) | ❌ Needs focus | Requires elevated caller (`can_send_input: true`). |
| `PostMessage` `WM_KEYDOWN` | — | ❌ Ignored (`diff=0.01`) | Blocked by Unity Raw Input / `GameInputRawInputProxy.exe`. |
| `ViGEmBus` Virtual Xbox 360 (`azp/gamepad.py`) | ✅ Switches to Xbox UI | ❌ Ignored (`mm_diff=0.25`) | Game mutes XInput when unfocused. |
| Idle-Aware Cooperative (`coop-explore`) | ✅ Yields in ~30ms via `PhysicalInputMonitor` | ✅ Waits until physically idle | Uses read-only `WH_KEYBOARD_LL`/`WH_MOUSE_LL` (`INJECTED` flag filter) to distinguish physical user input from our own `SendInput`. |
| AZP CloudShell (`--backend cloud`, `azp/cloud.py` / `azp/cloud_protocol.py` / `azp/backend.py`) | ✅ Works (~20–35ms `PrintWindow` + CDP) | ✅ Works (zero focus hijack, no Admin!) | Native C++20 WebView2 container (`1280×720`, `unadjustedMovement` raw input matching PC `~6.0 px/deg` yaw). Live-verified for full exploration, side quests (`quest-*`), `hunt-pois`, `fly-bearing`, `寻觅潜影`, `solve-cabbage`, and reward claiming while desktop stays completely untouched. |

## 7. Quest Journal (`J`), Dialog/Handover, Time-Adjust, Photo Mode & Workbench (`azp/quests.py`, `azp/coords.py`)

- **Quest Journal (`J`)**:
  - Bottom category tabs (`y=984`): `星之旅谣` Main `(750, 984)`, `偕绊任务` Companion `(970, 984)`, `长路余音` Side `(1110, 984)` (shifts left to `~936, 984` when Tab 4 is expanded), `活动任务` Event `(1250, 984)`.
  - Left quest list (`x=210..560, y=110..910`, row pitch `~73.5px`, top row center `y=159.5`): does **not** respond to mouse wheel scroll — drag `(360, 750) -> (360, 200)` (`duration=0.45s`) to scroll pages.
  - Action buttons: Map pin `(1312, 822)`, `追踪目标` / `取消追踪` `(1485, 822)`. Clicking `追踪目标` switches NPC phasing and opens the Adventure Map centered on the quest with **`前往 (1560, 1005)`** in the right drawer → confirm modal **`确认 (1245, 660)`** warps directly to the nearest Star Vein (both cross-region and same-region!).
  - Unaccepted regional side quests on the Adventure Map (`M`) appear as hexagonal **blue `?`** icons (e.g., `驮驮龙大调查`); clicking one opens a right drawer with **`追踪 (1675, 1005)`**.
- **Dialog, Skip, Handover & Lore Books (`quest-dialog`)**:
  - Top-right `|> AUTO` `(1640..1750, 25..66)` + `>> SKIP` `(1760..1895, 25..66)` button center `(1824, 45)`. First skip per login displays a confirm modal with `本次登录不再提示 (890, 555)` + `确认 (1245, 660)`.
  - Right-side dialogue choices (`x=1390..1820, y=520..760`, white translucent bars, `bright > 195` ratio `0.10..0.65`) are selectable directly by pressing **`F`** (`select_choice_f`).
  - Item handover panel (`提交`): right-hand translucent white panel (`bg_light > 0.78`) with dark submit pill **`(1598, 915)`**.
  - Black-screen narration cards (`向XX解释了...`) mimic `loading: true` but wait for `Space` / click `(960, 820)`.
  - Static lore books (`《弗利斯建城史考》`) / commission boards (`《甘泉的恩惠》`) have dark backdrops that can mimic `>> SKIP`; checking `static_streak >= 3` before `click_skip` exits cleanly via `Esc`.
- **In-Game Time Adjust (`前往调整时间`)**:
  - Pressing `V` while a time-gated quest is tracked opens the clock slider **pre-set to the required hour** (e.g., `次日8:00`); click golden **`确定 (1090, 718)`** and wait `~4.5s`.
- **Quest Photo Mode (`帮游客拍照`)**:
  - Pan camera via `drag` on viewport until top banner turns cyan **`✓ 已将镜头转移至正确位置`** → shutter **`(1760, 540)`** → preview **`保存 (1480, 978)`** → return **`(1870, 46)`**.
- **Home Ranch Workbench (`工作台`) Quest Crafting**:
  - Open `[F] 工作台` → `冒险` tab `(1065, 195)` → quest blueprint (blue lotus badge, typically Slot #2 `(712, 338)`) → `开始生产 (1568, 905)` (~4s per item) → `Esc` → `[F] 收取` → dismiss `(960, 920)`.
- **3D & Minimap Quest Lotus Markers**:
  - 3D floating marker: `templates/hud_quest.png` (40×40 template, `detect_floating_markers(kinds=("quest",))` matches at `0.81–0.98`).
  - Minimap blue lotus (`detect_minimap_quest_marker` in `azp/minimap.py`): night-proof `B>155, G>125, R<160, B-R>40` with crisp white petal core (`R>190, G>200, B>210`, `white_core >= 10`, weighted `5×` in candidate score to beat ambient Star Vein / blue `?` icons).
