"""Live probe for the teleport tools.

The MCP connector is a long-lived process, so a freshly edited server.py is not
reachable through the MCP tools until the connector is restarted. This probe
imports the same module and calls the very same functions, so behaviour can be
verified on the real client without waiting for a restart.

Usage (from 智能玩游戏/mcp_server, with its venv):
    .venv/Scripts/python.exe ../tests/probe_teleport.py state
    .venv/Scripts/python.exe ../tests/probe_teleport.py open
    .venv/Scripts/python.exe ../tests/probe_teleport.py go 1
    .venv/Scripts/python.exe ../tests/probe_teleport.py cast
    .venv/Scripts/python.exe ../tests/probe_teleport.py walk w,d
    .venv/Scripts/python.exe ../tests/probe_teleport.py map
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "mcp_server"))

import server  # noqa: E402


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else "state"
    if command == "state":
        result = server.get_bd2_teleport_state()
    elif command == "open":
        result = server.open_teleport_map_bd2()
    elif command == "go":
        index = int(sys.argv[2]) if len(sys.argv) > 2 else None
        dry = "--dry" in sys.argv
        result = server.teleport_map_go_bd2(index=index, dry_run=dry)
    elif command == "cast":
        result = server.cast_teleport_skill_bd2()
    elif command == "collect":
        dry = "--dry" in sys.argv
        timeout = float(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2] != "--dry" else 240.0
        result = server.collect_map_bd2(timeout=timeout, dry_run=dry)
    elif command == "walk":
        keys = sys.argv[2].split(",") if len(sys.argv) > 2 else ["w"]
        steps = int(sys.argv[3]) if len(sys.argv) > 3 else 6
        result = server.walk_onto_teleport_circle_bd2(keys=keys, max_steps=steps)
    elif command == "map":
        # read-only page model + markers on an already open map
        import numpy as np
        import pyautogui
        hwnd, _pid = server._find_game_window()
        server._focus_game(hwnd)
        left, top, width, height = server._client_bounds(hwnd)
        img = pyautogui.screenshot(region=(left, top, width, height)).convert("RGB")
        state = server._teleport_map_state(img, width, height, with_markers=True)
        state["title"] = server._teleport_map_text(
            img, width, height, server.TELEPORT_MAP_TITLE_REGION)
        state["client_size"] = {"width": width, "height": height}
        result = state
    elif command == "skills":
        result = server.get_bd2_skill_states()
    elif command == "wait_collection":
        # Read-only watcher: wait until the 游戏卡珍藏集 page is on screen.
        # No focus, no click - the user opens the page by hand.
        import time

        import pyautogui

        limit = float(sys.argv[2]) if len(sys.argv) > 2 else 150.0
        hwnd, _pid = server._find_game_window()
        left, top, width, height = server._client_bounds(hwnd)
        deadline = time.monotonic() + limit
        last = ""
        while time.monotonic() < deadline:
            image = pyautogui.screenshot(region=(left, top, width, height)).convert("RGB")
            strip = image.crop((0, 0, int(width * 0.45), int(height * 0.12)))
            boxes = server._cassette_ocr(strip, origin=(0, 0), scale=1.5, border=8)
            last = " ".join(b["text"] for b in boxes if b["score"] > 0.5)
            if any(key in last for key in server.CASSETTE_TITLE_KEYS):
                result = {"ok": True, "reason": "collection_open", "title": last}
                break
            time.sleep(2.0)
        else:
            result = {"ok": False, "reason": "timeout", "title": last}
    else:
        result = {"ok": False, "reason": "unknown_command", "command": command}
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
