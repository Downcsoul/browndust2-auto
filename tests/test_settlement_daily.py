"""Offline checks for settlement_daily: parsers + scripted end-to-end flows."""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "mcp_server"))
import settlement_daily as sd

H = 1476.0
W = 2560.0


def box(raw, nx, ny):
    return {"raw": raw, "text": sd.norm(raw), "cx": nx * W, "cy": ny * H}


def settle(gob, stone, gcount, scount):
    return {"page": "settlement", "client_size": [W, H],
            "rows": sd.parse_rows([box("狩猎场", 0.1726, 0.1211),
                                   box("5.君主之墓·中游", 0.1744, 0.1593),
                                   box("哥布林遗迹", 0.1956, 0.2296),
                                   box(gob, 0.1754, 0.2674),
                                   box("史莱姆王国", 0.1953, 0.3385),
                                   box("史莱姆王国·极难", 0.1754, 0.3759),
                                   box("圣石洞穴", 0.1799, 0.4462),
                                   box(stone, 0.1701, 0.4848)], W, H),
            "buttons": sd.parse_buttons(
                [box("MAX", 0.8400, y) for y in (0.1623, 0.2704, 0.3789, 0.4874)]
                + [box("MIN", 0.5666, y) for y in (0.1623, 0.2704, 0.3789, 0.4874)], W, H),
            "counts": sd.parse_counts([box(f"{gcount}次", 0.7036, 0.2276),
                                       box(f"{scount}次", 0.7036, 0.4449)], H),
            "onekey": [0.8465, 0.9499]}


DLG_TOP = [box("火之洞穴", 0.3545, 0.3943), box("水之洞穴", 0.3545, 0.4854),
           box("风之洞穴", 0.3545, 0.5755), box("光明洞穴", 0.3545, 0.6653)]
DLG_SCROLLED = [box("水之洞穴", 0.3545, 0.3946), box("风之洞穴", 0.3545, 0.4844),
                box("光明洞穴", 0.3545, 0.5745), box("黑暗洞穴", 0.3545, 0.6653)]
HUD = [box(t, 0.9113, y) for t, y in
       zip(("6,627", "3,889", "3,574", "4,335", "6,477"),
           (0.0904, 0.1284, 0.1663, 0.2043, 0.2422))]


def dialog(rows_boxes, selected, hard=True):
    return {"page": "dialog", "client_size": [W, H],
            "dialog": {"title": True,
                       "rows": sd.parse_dialog_rows(rows_boxes, W, H),
                       "counts": sd.parse_hud_counts(HUD, H),
                       "selected": selected, "hard": hard,
                       "hard_point": [0.6439, 0.3106],
                       "ok_point": [0.5586, 0.7537]}}


FRONT = {"page": "front", "client_size": [W, H], "front_icon": [0.1522, 0.4964]}


# --- parser assertions ----------------------------------------------------
rows = sd.parse_rows([box("狩猎场", 0.1726, 0.1211),
                      box("5.君主之墓·中游", 0.1744, 0.1593),
                      box("哥布林遗迹", 0.1956, 0.2296),
                      box("哥布林遗迹·极难", 0.1754, 0.2674),
                      box("史莱姆王国", 0.1953, 0.3385),
                      box("史莱姆王国·极难", 0.1754, 0.3759),
                      box("圣石洞穴", 0.1799, 0.4462),
                      box("风之洞穴·极难", 0.1701, 0.4848)], W, H)
assert set(rows) == {"狩猎场", "哥布林遗迹", "史莱姆王国", "圣石洞穴"}, rows
assert rows["哥布林遗迹"]["level"] == "极难", rows["哥布林遗迹"]
assert rows["圣石洞穴"]["attr"] == "风", rows["圣石洞穴"]
assert abs(rows["圣石洞穴"]["diff_y"] - 0.4848) < 1e-9
btns = sd.parse_buttons([box("MAX", 0.84, y) for y in (0.1623, 0.2704, 0.3789, 0.4874)], W, H)
assert abs(sd.nearest_button(btns, rows["哥布林遗迹"]["diff_y"])["y"] - 0.2704) < 1e-9
cnt = sd.parse_counts([box("30次", 0.7033, 0.2276)], H)
assert sd.nearest_count(cnt, rows["哥布林遗迹"]["title_y"])["count"] == 30
assert sd.parse_dialog_rows(DLG_TOP, W, H)["光明洞穴"]["attr"] == "光"
assert sd.parse_dialog_rows(DLG_SCROLLED, W, H)["黑暗洞穴"]["attr"] == "暗"
stones = sd.parse_hud_counts(HUD, H)
assert [s["attr"] for s in stones] == ["火", "水", "风", "光", "暗"]
assert sd.least_attribute(stones) == "风", stones
assert sd.normalize_attribute("黑暗") == "暗"
assert sd.normalize_attribute("火之洞穴") == "火"
assert sd.normalize_attribute(None) is None
assert sd.normalize_attribute("随便") is None
print("parsers OK, least =", sd.least_attribute(stones))


# --- scripted flows -------------------------------------------------------
clock = {"t": 0.0}


def now():
    clock["t"] += 0.4
    return clock["t"]


def nap(seconds):
    clock["t"] += max(0.0, seconds)


def play(script, **kwargs):
    state = {"i": 0}
    acts = []

    def observe():
        return script[min(state["i"], len(script) - 1)]

    def act(action):
        acts.append(action)
        state["i"] += 1
        return {"performed": True}

    clock["t"] = 0.0
    res = sd.SettlementFlow(observe, act, clock=now, pause=nap, **kwargs).run()
    return res, acts


# 1) attribute omitted -> least from the HUD; stops before 一键进行
script = [FRONT,
          settle("哥布林遗迹·极难", "光明洞穴·极难", 0, 0),
          settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 0),
          settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 0),
          dialog(DLG_TOP, None),
          dialog(DLG_TOP, "风"),
          settle("哥布林遗迹·极难", "风之洞穴·极难", 30, 0),
          settle("哥布林遗迹·极难", "风之洞穴·极难", 30, 10),
          settle("哥布林遗迹·极难", "风之洞穴·极难", 30, 10)]
res, acts = play(script, run=False)
print(res["ok"], res["reason"], res["steps"])
assert res["ok"] and res["reason"] == "ready_to_run", res
assert res["goblin"]["maxed"] and res["goblin"]["count"] == 30
assert res["stone"]["maxed"] and res["stone"]["attribute"] == "风"
assert not res["run_started"]
assert not any(abs(a.get("x", 0) - 0.8465) < 1e-6 for a in acts)

# 2) explicit attribute already configured + run=True -> exactly one 一键进行 click
script2 = [FRONT,
           settle("哥布林遗迹·极难", "光明洞穴·极难", 0, 0),
           settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 0),
           settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 0),
           settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 0),
           settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 10),
           settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 10),
           settle("哥布林遗迹·极难", "光明洞穴·极难", 30, 10)]
res, acts = play(script2, attribute="光", run=True)
print(res["ok"], res["reason"], res["steps"])
assert res["reason"] == "run_clicked" and res["run_started"], res
assert sum(1 for a in acts if abs(a.get("x", 0) - 0.8465) < 1e-6) == 1, acts
assert res["stone"]["attribute"] == "光"

# 3) 哥布林遗迹 is not 极难 -> left alone, reported, stone still handled
script3 = [FRONT,
           settle("哥布林遗迹·困难", "风之洞穴·极难", 0, 10),
           settle("哥布林遗迹·困难", "风之洞穴·极难", 0, 10)]
res, acts = play(script3, attribute="风", run=False)
print(res["ok"], res["reason"], res["steps"])
assert res["goblin"]["maxed"] and res["goblin"]["skipped"], res
assert not any(abs(a.get("y", 0) - 0.2704) < 1e-6 for a in acts), acts
assert res["stone"]["maxed"] and res["stone"]["count"] == 10

# 4) 黑暗洞穴 needs one list drag
script4 = [FRONT,
           settle("哥布林遗迹·极难", "风之洞穴·极难", 30, 10),
           settle("哥布林遗迹·极难", "风之洞穴·极难", 30, 10),
           dialog(DLG_TOP, "风"),
           dialog(DLG_SCROLLED, "风"),
           dialog(DLG_SCROLLED, "暗"),
           settle("哥布林遗迹·极难", "黑暗洞穴·极难", 30, 10),
           settle("哥布林遗迹·极难", "黑暗洞穴·极难", 30, 10)]
res, acts = play(script4, attribute="暗", run=False)
print(res["ok"], res["reason"], res["steps"])
assert res["ok"] and res["stone"]["attribute"] == "暗", res
assert any(a["kind"] == "drag" for a in acts), acts
print("flow OK")
