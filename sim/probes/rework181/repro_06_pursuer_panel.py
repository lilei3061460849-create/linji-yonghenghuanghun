#!/usr/bin/env python3
"""返工单 #181-6：「追求者」（怪物分支）没按公式。

复现：事件登记的面板 {96血限/2法限} 被照搬，怪物按自己的 96/2 结算
（panel_cost=20 点、⌈20/20⌉=1 条道纹）。应和其他怪一样用进地区快照的 P，
面板按公式分配。

登记路径与真实事件一致：`resolve_option_effect("拿走口粮", engine, "追求者")`。

期望（修后）：怪物追求者 panel_cost == 快照点数（15血点+10法点单人 → P=50）、
道纹 ⌈50/20⌉=3 条；雇佣分支（员工 96/2）不受影响。
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.abspath(__file__))
while _ROOT != os.path.dirname(_ROOT) and not os.path.isdir(os.path.join(_ROOT, "engine")):
    _ROOT = os.path.dirname(_ROOT)
sys.path.insert(0, _ROOT)

from engine.api import GameEngine
from engine.monster_points import panel_cost, snapshot_points


def _new(seed=8):
    tmp = tempfile.mkdtemp(prefix="repro6_")
    e = GameEngine(db_path=os.path.join(tmp, "e.db"), rng_seed=seed,
                   sealed_candidate_path=os.path.join(tmp, "s.json"),
                   death_book_path=os.path.join(tmp, "d.md"))
    r = e.execute_action("setup_attributes", {"name": "追求者复现",
                                              "blood_points": 15, "mana_points": 10})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": r["result"]["relic_choices"][0]})
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    return e


def main():
    e = _new()
    r = e.execute_action("setup_choose_region", {"region": "龙心谷"})
    assert r["success"], r.get("error")
    e.execute_action("world_initialize", {})
    e.state.forced_monsters_next_battle.clear()
    from engine.events import resolve_option_effect
    result = resolve_option_effect("拿走口粮", e, "追求者")
    print("事件登记:", result["applied"])
    reg = list(e.state.forced_monsters_next_battle)
    print("forced_monsters_next_battle =", reg)

    started = e.execute_action("battle_start", {"relic_choices": {}})
    assert started["success"], started.get("error")
    print("战始: monster_points =", started["monster_points"],
          "draw_count =", started["draw_count"])
    pursuer = next((m for m in e.state.enemies if m.name.startswith("追求者")), None)
    assert pursuer is not None, started
    snapshot_points_value = snapshot_points(e._region_monster_snapshot())
    cost = panel_cost(pursuer.blood_limit, pursuer.mana_limit)
    acquired = [d for d in pursuer.dao_wen if d != "阴阳"]  # 出生自带【阴阳】不计
    print(f"怪物追求者面板: {pursuer.blood_limit}/{pursuer.mana_limit} "
          f"→ panel_cost={cost}（快照P={snapshot_points_value}），"
          f"后天道纹={acquired}（{len(acquired)}条）")
    ok = (cost == snapshot_points_value and len(acquired) == 3)
    print("REPRO-6", "PASS" if ok else "FAIL（未按快照公式）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
