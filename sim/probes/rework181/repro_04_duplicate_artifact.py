#!/usr/bin/env python3
"""返工单 #181-4：同一地区再撤离，终音法器发两份。

复现：扭曲都市撤离两次（两次都领第 1 项「体外心脏」），
artifacts_owned 变成 ['体外心脏', '体外心脏']。

撤离处置走 `_evacuate_crown_carrying_runner` → `choose_terminal_artifact`，
与真实冠冕撤离链一致。

期望（修后）：该地区法器已拥有则不再发，直接完成撤离
（第二次撤离不再给 pending 终音法器提示；就算调用领取也绝不重复入栏）。
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.abspath(__file__))
while _ROOT != os.path.dirname(_ROOT) and not os.path.isdir(os.path.join(_ROOT, "engine")):
    _ROOT = os.path.dirname(_ROOT)
sys.path.insert(0, _ROOT)

from engine.api import GameEngine


def _new(seed=7):
    tmp = tempfile.mkdtemp(prefix="repro4_")
    e = GameEngine(db_path=os.path.join(tmp, "e.db"), rng_seed=seed,
                   sealed_candidate_path=os.path.join(tmp, "s.json"),
                   death_book_path=os.path.join(tmp, "d.md"))
    r = e.execute_action("setup_attributes", {"name": "法器复现",
                                              "blood_points": 15, "mana_points": 10})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": r["result"]["relic_choices"][0]})
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    return e


def _crown_exit(e, region):
    """模拟带冠冕撤离（与 world 冠冕链同口径的处置调用）。"""
    e._evacuate_crown_carrying_runner({"reason": "最终的冠冕", "actor_id": "p",
                                       "actor_name": e.state.player.name})


def main():
    e = _new()
    r = e.execute_action("setup_choose_region", {"region": "扭曲都市"})
    assert r["success"], r.get("error")
    e.execute_action("world_initialize", {})
    _crown_exit(e, "扭曲都市")
    print("第一次撤离: pending_terminal_region =", e.state.pending_terminal_region)
    r = e.execute_action("choose_terminal_artifact", {"choice": 1})
    assert r["success"], r.get("error")
    print("第一次领取: artifacts_owned =", list(e.state.artifacts_owned),
          "phase =", e.state.phase)

    # 回选同一地区，再撤离一次
    r = e.execute_action("setup_choose_region", {"region": "扭曲都市"})
    assert r["success"], r.get("error")
    e.execute_action("world_initialize", {})
    _crown_exit(e, "扭曲都市")
    print("第二次撤离: pending_terminal_region =", e.state.pending_terminal_region)
    if e.state.pending_terminal_region:
        r = e.execute_action("choose_terminal_artifact", {"choice": 1})
        print("第二次领取: success =", r.get("success"), "error =", r.get("error"))
    print("最终 artifacts_owned =", list(e.state.artifacts_owned))
    ok = (list(e.state.artifacts_owned).count("体外心脏") == 1
          and e.state.phase == "setup")
    print("REPRO-4", "PASS" if ok else "FAIL（法器重复发放）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
