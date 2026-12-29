# Mirror Wars Auto-Battle

## Mirror Wars auto-battle: full daily cycle (taught 2026-11-29)

SC taught and verified the whole cycle. Steps 1-5 are the complete flow; the sections below hold the details and the measured coordinates.

1. **Reach the settings dialog** — one call to `open_pvp_auto_settings_bd2()`. After a cold start, capture once to identify the landing scene (tavern / field / front). See *Daily Mirror Wars auto-battle entry*.
2. **Verify the four settings** — multiplier `1倍`, `仅使用免费鲜血鸡尾酒` ON, `自动跳过战斗` ON, battle count at its maximum (click `MAX`; the maximum changes, never hardcode 40). See *Mirror Wars auto-battle settings*.
3. **Start** — only when the user explicitly asks to start, click `战斗开始`. Reaching the target state is preparation, not permission.
4. **Finish** — wait for the `反复战斗结果` dialog, click its `×`, then click `离开` on the result screen. See *Mirror Wars auto-battle finish*.
5. **Done** — `离开` returns to the Mirror Wars **tavern**. Per SC, 「离开镜中就是回到酒馆」: this IS leaving Mirror Wars, so stop here. If the user additionally wants the front page, click the upper-right house icon (see *Cassette and front modes*); that is a separate optional action, not part of the finish flow.

**Hard boundary throughout**: never change an untaught setting, never click `战斗` on the result screen, and never invent steps beyond this cycle (extra reward claims, extra confirmations, etc.).

## Daily Mirror Wars auto-battle entry (verified 2026-11-29)

- The FIRST action of the daily cycle (step 1 above) is one call to `open_pvp_auto_settings_bd2()`. Do not rebuild the sequence from separate clicks and key presses, and do not call `hold_keys_bd2` twice with a model round-trip in between.
- After a cold start, capture once to identify the landing scene: it may be the Mirror Wars tavern directly (season info / 胜利分 / red stage), a cassette field, or the front page. If it is the tavern, call the entry tool immediately (measured 19.3 s, 2 steps). Only a cassette/field landing needs the upper-right house to reach front mode first; the front -> collection route is slower and its shelf drag can miss the 镜中之战 row.
- One local call covers: front/home -> open `游戏卡珍藏集` from the cartridge thumbnail -> find the `镜中之战` cover in `战斗玩法游戏卡带` and enter that cassette -> confirm the tavern -> hold `A` 0.3 s then `S` 0.3 s -> confirm the pre-battle screen -> click the auto-battle gear. It is idempotent when the settings dialog is already open.
- Signature `open_pvp_auto_settings_bd2(timeout=180.0, dry_run=False)`; `timeout` is clamped to 30..300 s. `dry_run=True` only reports the recognised page and the action it would take, with no input.
- Returns `ok`, `reason` (`auto_settings_ready` on success), `stage`, `steps`, `attempts`, `elapsed`, `battle_started: false`, `daily_task_completed: false`. Measured wall time: about 19 s from the tavern, 32 s from the front/home page, 6 s when already at the dialog.
- **Hard boundary**: this tool is entry only — stop at the settings dialog, never change a setting and never click `BATTLE` / `战斗开始`. The full cycle is summarised above; the settings, start and finish details live in the sections below. `ok: true` does NOT mean the daily task is finished.
- On `ok: false`, read `reason` and `stage`, then call `capture_bd2` once to inspect. Common reasons: `unrecognized_page`, `<page>_did_not_advance`, `timeout`, `step_limit`, `entry_failed`, `window_unavailable`. Never retry one-shot actions blindly.
- Pages are recognised by OCR text, NOT by colour: the red-stage detector also fires on the collection and pre-battle screens. Coordinates are normalised to the client area. A cheap OCR read costs 1.4-2.1 s per frame, so per-action budgets are 14-35 s; do not lower `timeout` below 60 s.
- `server.py` and `pvp_auto_entry.py` changed: restart the `browndust2` connector before this tool appears in a new session.

## Mirror Wars entry interruptions: season settlement and rank change (verified 2026-11-30)

- Handle these two pages as **entry interruptions**, not as the end-of-batch `反复战斗结果` dialog. On 2026-11-30, entering the Mirror Wars cassette showed a season settlement/reward notice first, then a rank-change/confirmation page, before the tavern was usable. Allow either page to be absent on later visits; do not click through a fixed sequence blindly.
- **Season settlement / reward notice**: identify the visible season reward/settlement overlay after entering Mirror Wars. Dismiss it once using its visible dismissal/close control, then inspect the next page. The verified dismissal point was (2144, 1128) on a 2560x1476 client; treat this only as a historical location cue, never a reusable click target. Read the current screenshot to locate the actual control; do not invent a button label or click reward items.
- **Rank-change / confirmation page**: identify the rank presentation/confirmation screen that follows settlement. Click its visible bottom-centre continuation/confirmation control once, then verify that the Mirror Wars tavern appears. The verified point was (1278, 1377) on a 2560x1476 client; derive the actual target from the current screenshot, not these saved pixels. Do not hardcode a rank, season number, score, or assume the rank moved up rather than down.
- **Fast recovery from entry-tool failure**: `open_pvp_auto_settings_bd2` now recognises common season-reward / rank-change overlays (`赛季奖励` / `赛季结算` / `恭喜晋级` / `段位下滑`) and auto-clicks an OCR-confirmed `确认`/`关闭` button (up to 3 times). If it still stops with `unrecognized_page` or `pvp_notice_no_confirm_button`, capture once (or call `inspect_bd2_for_vlm`), dismiss the overlay directly, verify the tavern, and resume `open_pvp_auto_settings_bd2` once.
- Confirm each dismissal by the old page disappearing or the next known page/tavern appearing. If the screen does not advance or the control is unclear, stop and inspect; do not repeat clicks blindly. These pages do not mean a battle has started or today's batch has completed, and dismissing them does not authorise starting a battle.

## Mirror Wars auto-battle settings (taught 2026-11-29)

**Target state before starting** — the `自动战斗` dialog must read: multiplier `1倍`, `仅使用免费鲜血鸡尾酒` ON, `自动跳过战斗` ON, `自动战斗 N次` at its maximum, start button `战斗开始 🍷1`. SC supplied a reference screenshot of this state. Only when it matches, click `战斗开始` to enter the battles.

- **Rule 1 — multiplier = 1倍**: if it is not 1倍, click the small gear next to the multiplier, click `MIN` in the `设置鲜血鸡尾酒消耗量` sub-dialog, then `确认`. If it already reads 1倍, do not open the gear. `MIN` snaps to 1倍 regardless of the current value and only takes effect after `确认`. The sub-dialog offers `MIN | -5 | +5 | MAX`, a slider and `取消` / `确认`. Verified 18倍 -> 1倍 on a 2560x1476 client; the start button changed from `18倍战斗开始 🍷18` to `战斗开始 🍷1`.
- **Rule 2 — `仅使用免费鲜血鸡尾酒` must be ON** (SC marked this important). **Rule 3 — `自动跳过战斗` must be ON.** Read both toggles from the current screen and click only the ones that are off; never switch either one off.
  - **The free-cocktail toggle is NOT remembered** (verified 2026-12-05: it came up OFF, the day before it was ON). Always re-read it.
  - OCR cannot read the toggle state, so measure pixels. The switch sits just right of its label, x ≈ 0.678 of the client width (1706–1766 on 2560) and roughly level with the label centre. ON = bright warm block, mean ≈ (105, 97, 77), saturation ≈ 0.34; OFF = dark grey, mean ≈ (70, 73, 79), saturation ≈ 0.20. The `后台模式` row is always OFF and serves as the OFF reference swatch.
  - Click the switch centre (≈ (0.678, row y)) to flip it, then re-measure before pressing `战斗开始`.
- **Rule 4 — battle count = maximum**: click `MAX` in the `MIN | -10 | +10 | MAX` row. One click jumps the count straight to the maximum (observed `自动战斗 1次` -> `自动战斗 40次`, no extra confirmation dialog; the `战斗开始 🍷1` button stays the same). **Do not hardcode 40** — SC said 「现在最大是40次，以后视具体情况而定」, so read the resulting `自动战斗 N次` from the screen each time.
- Verified target state on 2026-11-29: 1倍 / both toggles ON / 自动战斗 40次 / `战斗开始 🍷1`.
- **Execution guard**: clicking `战斗开始` spends the free cocktails and runs the whole batch, so start only when the user explicitly asks to start / run today's battles. Reaching the target state is preparation, not permission. Verified start cue (2026-11-29): `正在进行40次中的第1次 | 0胜0负 | 积分0` with a `结束自动战斗 ESC` button and a TURN counter. Once the batch ends, follow the finish flow in the next section; do not act on result screens before the `反复战斗结果` dialog appears.
- Read every value and derive every click point from the current `capture_bd2` / `ocr_bd2_region` result, not from remembered pixels; the client size is not fixed.

## Mirror Wars auto-battle finish (taught 2026-11-29)

SC supplied two reference screenshots of the end-of-batch flow. Do not act on these buttons while a battle is still running.

- **End signal**: when the Mirror Wars batch ends, a `反复战斗结果` (repeated-battle result) dialog appears over a dimmed result screen. It shows 胜利分, `已完成N次的战斗`, 攻击战绩 (N胜N负 / 胜率), 积分变化 and 斗魂奖牌总获得量, with a `×` at the dialog's upper-right corner. `已完成N次` is not necessarily 40 — the batch may have been stopped early.
- **Only the `反复战斗结果` dialog is the end signal (verified 2026-12-11)**. A batch can still be running while the screen already shows the front page or the tavern — one run read 「画面自动回到前台页」, reported the batch finished, and was wrong: a second inspection 14 minutes later found `正在进行40次中的第9次`. Never infer completion from "it looks like it went back to the front page"; wait for the dialog, or read the bottom-left `正在进行40次中的第N次` line to see whether the batch is still alive.
- **Step 1**: click that `×` to close the result dialog. Click nothing else inside it.
- **Step 2**: the underlying result screen is then clear — a wide `DEFEAT` / `VICTORY` banner (last battle's outcome; do not assume which word), the opponent name and 胜利分, a `REWARD` row, and at the bottom the two buttons `战斗` (with a cocktail cost) and `离开`. Click **`离开`**. Per SC, 「离开镜中就是回到酒馆」 — this completes the cycle; it is not an intermediate screen that needs another step.
- Never click `战斗` here (it starts another battle); leave the reward row and the side icons alone.
- SC's reference images came from a small (~1024 px wide) window while the MCP client area has been 2560x1476. Derive both click points from the current `capture_bd2`; `ocr_bd2_region` with `texts=["离开"]` can locate the button. Do not reuse the reference image's pixels.
- **Verified landing after `离开` (2026-11-29)**: the Mirror Wars tavern scene (第N赛季 / 还剩… / 胜利分 / red stage / cocktail counter). Stop there. If the user additionally wants the front page, click the upper-right house icon (see *Cassette and front modes*); SC named this explicitly and it is a separate optional action, not part of the finish flow.
- **Post-`离开` rank promotion confirmation (verified and authorised 2026-12-01)**: after clicking `离开`, a rank presentation page (`钻石II` / `恭喜晋级。` / current 胜利分) with a single bottom-centre `确认` button may appear before the tavern. This is part of the finish flow, not an extra reward claim: SC explicitly authorised clicking `确认` to return to the tavern. Click it once, then verify the tavern scene; do not hardcode the rank, score or button pixels — derive the point from the current screenshot. Note that post-batch screens can vary across runs (result overlay with/without `×`, opponent list vs single `DEFEAT`/`VICTORY` screen, promotion modal, returning to tavern vs field) — always read the current screen via OCR / `inspect_bd2_for_vlm` before clicking. If a different/untaught confirmation appears, stop and ask SC instead of guessing.

