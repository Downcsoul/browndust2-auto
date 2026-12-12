"""Day-scoped markers for the once-a-day game actions.

Why this exists
---------------
On 2026-12-11 the daily settlement was run twice: the first call was the
intentional one, the second came from a stray click that landed on
`一键进行` (its clickable area, x 0.72-0.94 / y 0.92-0.98 of the client, sits
exactly where the front page's `返回战场` button is).  A stray click cannot be
prevented from inside a tool, but a tool that is asked to run the same
consuming action twice on the same day can refuse and say so.

Design
------
* One JSON file, ``<this dir>/.daily_state.json``, mapping
  ``"<action>@<YYYY-MM-DD>"`` to the UTC+8 timestamp it was completed at.
* The date is taken in the game's own timezone (UTC+8), so the marker flips
  when the daily reset does, not at UTC midnight.
* Nothing is ever pruned automatically beyond dropping keys of other days,
  so the file cannot grow without bound.
* Writes are best-effort: a read-only directory must not break a game action,
  so failures are swallowed and reported in the return value.

The marker records intent, not proof: callers mark an action only after the
game confirmed it (e.g. `run_started`), never before.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".daily_state.json")
GAME_TZ = timezone(timedelta(hours=8))


def today() -> str:
    """The current game-side date as YYYY-MM-DD (UTC+8)."""
    return datetime.now(GAME_TZ).strftime("%Y-%m-%d")


def _read() -> dict:
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict) -> bool:
    try:
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, STATE_PATH)
        return True
    except OSError:
        return False


def done(action: str) -> dict | None:
    """Return the record for `action` if it was completed today, else None."""
    return _read().get(f"{action}@{today()}")


def mark(action: str) -> dict:
    """Record `action` as completed today. Returns {ok, date, path}."""
    key = f"{action}@{today()}"
    data = _read()
    data = {k: v for k, v in data.items() if k.endswith("@" + today())}
    data[key] = datetime.now(GAME_TZ).isoformat(timespec="seconds")
    ok = _write(data)
    return {"ok": ok, "date": today(), "key": key, "path": STATE_PATH}


def clear(action: str) -> bool:
    """Forget today's record for `action` (used by force/retry paths)."""
    key = f"{action}@{today()}"
    data = _read()
    if key not in data:
        return True
    data.pop(key, None)
    return _write(data)
