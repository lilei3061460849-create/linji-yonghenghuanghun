#!/usr/bin/env python3
"""返工单 #181-2：无尽开关会粘住。

复现：进无尽并撤离后 endless_mode 仍是 True；之后 setup_choose_region
不带 endless 参数选普通地区，还是进无尽（快照点数仍按 Σ×撤离数）。

撤离路径调用 `_continue_after_evacuation`——与真实冠冕撤离链
（_evacuate_crown_carrying_runner → choose_terminal_artifact → 本函数）完全一致。

期望（修后）：撤离即复位 endless_mode=False；不带参数默认普通地区
（快照点数回到 ⌈2Σ÷人数⌉，不再乘撤离数）。
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.abspath(__file__))
while _ROOT != os.path.dirname(_ROOT) and not os.path.isdir(os.path.join(_ROOT, "engine")):
    _ROOT = os.path.dirname(_ROOT)
sys.path.insert(0, _ROOT)

from engine.api import GameEngine

ATTRS = {"blood_points": 15, "mana_points": 10}  # Σ=25


def _new(seed=5):
    tmp = tempfile.mkdtemp(prefix="repro2_")
    e = GameEngine(db_path=os.path.join(tmp, "e.db"), rng_seed=seed,
                   sealed_candidate_path=os.path.join(tmp, "s.json"),
                   death_book_path=os.path.join(tmp, "d.md"))
    r = e.execute_action("setup_attributes", {"name": "无尽复现", **ATTRS})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": r["result"]["relic_choices"][0]})
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    return e


def _enter(e, region, endless=None):
    params = {"region": region}
    if endless is not None:
        params["endless"] = endless
    r = e.execute_action("setup_choose_region", params)
    assert r["success"], r.get("error")
    r = e.execute_action("world_initialize", {})
    assert r["success"], r.get("error")


def main():
    e = _new()
    for region in ("龙心谷", "扭曲都市", "罪孽都市"):
        _enter(e, region)
        e._continue_after_evacuation(region)  # 冠冕撤离链的收尾调用
    _enter(e, "乱葬岗", endless=True)
    print("无尽内: endless_mode =", e.state.endless_mode,
          "撤离数 =", len(e.state.evacuated_regions_this_cycle))
    e._continue_after_evacuation("乱葬岗")
    print("无尽撤离后: endless_mode =", e.state.endless_mode)

    # 不带 endless 参数选普通地区
    _enter(e, "龙心谷")
    snapshot = e._region_monster_snapshot()
    print("重进龙心谷(不带endless参数): endless_mode =", e.state.endless_mode,
          "快照 =", snapshot)
    ok = (not e.state.endless_mode) and snapshot.get("endless") is False \
        and snapshot.get("points") == 50
    print("REPRO-2", "PASS" if ok else "FAIL（无尽开关粘住）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
