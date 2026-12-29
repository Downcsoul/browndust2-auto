---
name: browndust2-control
description: Operate the local Windows Brown Dust II client through its window-scoped MCP tools, including startup, mode switching, cassette navigation, Mirror Wars auto-battle, one-call daily routines, fast zero-OCR field collection runs, screen-condition primitives, and graceful exit.
metadata:
  short-description: Control Brown Dust II on Windows
---

# Brown Dust II on Windows (v2.41.13)

Use the `browndust2_control` MCP tools for the local Windows client. Start with `get_bd2_state` (separates `process_running` from `window_available`). Derive click/drag coordinates from the current client size (ratios, not hardcoded pixels). Keep actions short, and **always verify the window is maximized / full client size before operating**.

## Reference Subdocs (Load Only What You Need)

- **Mirror Wars auto-battle** (entry, settlement/rank interruptions, settings, finish): [references/pvp.md](references/pvp.md)
- **Daily routines** (`daily_guild_checkin_bd2`, `daily_house_bd2`, `find_least_stone_bd2`, `daily_settlement_bd2`, `daily_equip_craft_bd2`, `daily_refine_bd2`, `daily_event_challenge_bd2`): [references/dailies.md](references/dailies.md)
- **Field collection run & teleport** (`collect_map_bd2`, `get_bd2_teleport_state`, `get_bd2_skill_states`, M-map off-pad recovery, cyclic teleport map): [references/field_run.md](references/field_run.md)
- **Screen primitives, Dual System & full MCP tool index** (`smart_locate_bd2`, `inspect_bd2_for_vlm`, `learn_bd2_template`, `hold_keys_bd2`, etc.): [references/primitives.md](references/primitives.md)

## Startup & Window Hygiene

- Call `launch_bd2` to open the registered Windows client (~16 s cold start; poll `get_bd2_state`).
- Dismiss BDX version notices via their visible `CONFIRM` button, then click `TOUCH TO START`. If an update download panel (`下载容量 ...`) appears, click `下载` (not `取消`).
- Cold starts can stack 3–4 promo/attendance/notice overlays on the front page and reset the field skill group to **group 1**; always clear front-page overlays before dailies (note the `×` moves between `公告` at ≈(0.692, 0.255) and grid panels at ≈(0.775, 0.273), and may need two clicks).
- Only click the pet-gathering `F` icon when **both** pet exclamation marks and the `F` exclamation mark are visibly present; re-observe after clicking.

## Cassette & Front Modes

- In field/tavern mode, the upper-right house icon ≈(0.937, 0.087) returns to front mode (confirmed when top band reads `我的小屋` / `好友` / `公会`).
- In front mode, the lower-right cartridge play triangle ≈(0.88, 0.90) is the **only** entry to `游戏卡珍藏集` (never use bottom nav `剧情` or `珍藏集`). In field mode, pressing `p` opens the quick bottom cassette bar directly.
- On `游戏卡珍藏集`, prefer `select_bd2_cassette(section, number)`. Sections in fixed top-to-bottom order: `店长游戏卡` (3), `剧情游戏卡` (20), `角色游戏卡` (19, includes merged event packs; clear any active theme pill before reading numbers), `战斗玩法游戏卡带` (6, manual), `生活玩法游戏卡带` (4, manual).
- Do not rely on `esc` to close the settings/other menu; click the header left of `其他` at ≈(0.117, 0.048).

## Display Mode & Graceful Exit

- Only change `画面模式` when explicitly requested.
- To exit: call `close_bd2_window`, then confirm `process_running: false` with `get_bd2_state` (do not force-kill; inspect screen if an in-game exit dialog remains).
