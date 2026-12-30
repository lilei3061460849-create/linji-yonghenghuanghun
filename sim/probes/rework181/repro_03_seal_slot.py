#!/usr/bin/env python3
"""返工单 #181-3：撤离后结束轮回，总进 1 号封存格。

复现：撤离乱葬岗（2 号格）后 end_current_cycle，封进 1 号格——
原因是撤离清空了 current_region，_finalize_victory_seal 拿空地区查 REGION_TIERS
兜底 1。

期望（修后）：按最后一次撤离地区对应的格封存（乱葬岗 → 2 号格）。
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.abspath(__file__))
while _ROOT != os.path.dirname(_ROOT) and not os.path.isdir(os.path.join(_ROOT, "engine")):
    _ROOT = os.path.dirname(_ROOT)
sys.path.insert(0, _ROOT)

from engine.api import GameEngine
from engine.gamedata import REGION_TIERS


def _new(seed=6):
    tmp = tempfile.mkdtemp(prefix="repro3_")
    e = GameEngine(db_path=os.path.join(tmp, "e.db"), rng_seed=seed,
                   sealed_candidate_path=os.path.join(tmp, "s.json"),
                   death_book_path=os.path.join(tmp, "d.md"))
    r = e.execute_action("setup_attributes", {"name": "封存格复现",
                                              "blood_points": 15, "mana_points": 10})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": r["result"]["relic_choices"][0]})
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    return e


def main():
    e = _new()
    r = e.execute_action("setup_choose_region", {"region": "乱葬岗"})
    assert r["success"], r.get("error")
    e.execute_action("world_initialize", {})
    e._continue_after_evacuation("乱葬岗")   # 冠冕撤离链收尾：清空 current_region
    print("撤离后 phase =", e.state.phase, "current_region =", repr(e.state.current_region))
    result = e.execute_action("end_current_cycle", {})
    assert result["success"], result.get("error")
    seal = result["result"]["seal"]
    expected = REGION_TIERS["乱葬岗"]
    print("封存结果: tier =", seal["tier"], "（期望", expected, "号格）")
    slots = e._load_seal_slots()
    print("封存槽占用:", {k: len(v) for k, v in slots.items()})
    ok = seal["tier"] == expected and slots.get(expected)
    print("REPRO-3", "PASS" if ok else "FAIL（封错格）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
