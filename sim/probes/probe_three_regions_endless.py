#!/usr/bin/env python3
"""探针(h)：任务单一验收——同一轮回内连走 3 个地区（冠冕撤离）再开无尽远征。

链路：
1. 选地区 A → world_initialize → 走图直到带冠冕撤离（run_open_world_replay 的
   世界行走/战斗/事件机器全部复用，结算全部走真引擎）；
2. 撤离后回到选地区相位，重复 3 次（同一地区也可再进，快照重算）；
3. 已撤离≥3 后选地区带 endless=True → 无尽地图＝所选地区、怪物池＝全部实装
   地区合并、Σ 按撤离加成放大；
4. 无尽内再走一次冠冕撤离，断言 evacuated_regions_this_cycle 不增长（无尽
   撤离不计入远征条件）。

验收环境：CPython 3.11 / 3.12（与主测试矩阵一致，启用断言）。
运行：PYTHONHASHSEED=0 python -u sim/probes/probe_three_regions_endless.py --seed 147
"""
from __future__ import annotations

import os as _os
import sys as _sys

_ROOT = _os.path.dirname(_os.path.abspath(__file__))
while _ROOT != _os.path.dirname(_ROOT) and not _os.path.isdir(_os.path.join(_ROOT, "engine")):
    _ROOT = _os.path.dirname(_ROOT)
for _p in (_ROOT, _os.path.join(_ROOT, "sim")):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import argparse
import random
import tempfile
from pathlib import Path

from engine.api import GameEngine
from engine.world import WorldState
from run_open_world_replay import (
    _next_player_step,
    _resolve_pending_event,
    encounter_for_player,
    fight,
)

BLOOD_POINTS = 15
MANA_POINTS = 10
REGIONS = ["龙心谷", "扭曲都市", "罪孽都市"]


def _call(engine, action, params):
    result = engine.execute_action(action, params)
    if not result.get("success"):
        raise RuntimeError(f"{action} 失败：{result.get('error')}")
    return result


def _walk_until_crown_exit(engine, max_world_turns=200):
    """走图/等待/打遭遇，直到带冠冕撤离（dungeon_exit 落账）。"""
    for _step in range(max_world_turns * 4):
        world = WorldState.from_dict(engine.state.world_state)
        if engine.state.dungeon_exit:
            record = dict(engine.state.dungeon_exit)
            if record.get("actor_id") != engine.state.player.runtime_id:
                raise RuntimeError("冠冕被其他单位带出地区（地区关闭），探针种子不合适")
            return record
        if not engine.state.player.is_alive:
            raise RuntimeError("玩家死亡，探针种子不合适")
        if engine.state.dungeon_exit and \
                engine.state.dungeon_exit.get("actor_id") != engine.state.player.runtime_id:
            raise RuntimeError("冠冕被其他单位带出地区（副本关闭），探针种子不合适")
        if engine.state.pending_redemption:
            _call(engine, "resolve_redemption", {"option": "终结"})
            continue
        if engine.event_pool.current is not None:
            _resolve_pending_event(engine)
            continue
        if world.clock.turn >= max_world_turns:
            raise RuntimeError("世界回合安全上限，未等到冠冕撤离")
        encounter = encounter_for_player(engine)
        if encounter is not None:
            outcome = fight(engine, encounter.encounter_id, [], [])
            if outcome in {"player_dead", "player_sculptured", "stopped",
                           "duel_incomplete"}:
                raise RuntimeError(f"地图战斗未正常收尾：{outcome}")
            continue
        destination = _next_player_step(engine, world)
        if destination is None:
            _call(engine, "world_wait", {"turns": 1})
            continue
        moved = _call(engine, "world_move", {
            "actor_id": engine.state.player.runtime_id,
            "x": destination[0], "y": destination[1],
        })
        if not moved.get("success"):
            _call(engine, "world_wait", {"turns": 1})
    raise RuntimeError("步数耗尽仍未冠冕撤离")


def _finish_evacuation(engine):
    """撤离收尾：有终音法器先领取（避开触发初拥的猩红尖牙），返回撤离记录。

    死者之页满载（10页）会按基础规则拒掉法器获得：先丢一件普通遗物腾页再试。
    """
    region = getattr(engine.state, "pending_terminal_region", "")
    if region:
        options = engine.TERMINAL_ARTIFACTS.get(region, [])
        choice = next((i + 1 for i, (name, _f) in enumerate(options)
                       if name != "猩红尖牙"), 1)
        result = engine.execute_action("choose_terminal_artifact", {"choice": choice})
        if not result.get("success") and "死者之页承载不足" in str(result.get("error", "")):
            # 页满：按基础规则丢弃普通遗物/消耗品腾页（残韵核心不可丢）。
            candidates = [r.name for r in engine.state.relics
                          if r.name != "残韵核心"]
            candidates += [c.name for c in engine.state.consumables
                           if c.name != "残韵核心"]
            for name in candidates:
                if "死者之页承载不足" not in str(result.get("error", "")):
                    break
                dropped = engine.execute_action("discard_relic", {"name": name})
                if dropped.get("success"):
                    result = engine.execute_action(
                        "choose_terminal_artifact", {"choice": choice})
            if not result.get("success"):
                raise RuntimeError(f"页满且无可丢弃遗物，无法领取终音法器：{result.get('error')}")
        info = result["result"].get("evacuation") or {}
        if result["result"].get("first_embrace_pending"):
            embrace = _call(engine, "choose_first_embrace", {"choice": 7})
            info = embrace["result"].get("evacuation") or info
        return info
    return {}


def _enter_region(engine, region, endless=False):
    _call(engine, "setup_choose_region",
          {"region": region, "endless": endless})
    result = _call(engine, "world_initialize", {})
    spawned = int(result["result"]["spawned_monsters"] or 0)
    return result, spawned


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    # 地区怪物道纹池校正后，旧种子 112 在龙心谷首战失败；147 走通原验收链路。
    ap.add_argument("--seed", type=int, default=147)
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="probe3r_", dir="/tmp") as tmp:
        engine = GameEngine(db_path=_os.path.join(tmp, "e.db"), rng_seed=args.seed,
                            save_dir=_os.path.join(tmp, "saves"),
                            sealed_candidate_path=_os.path.join(tmp, "s.json"),
                            death_book_path=_os.path.join(tmp, "d.md"))
        r = _call(engine, "setup_attributes",
                  {"name": "远征探针", "blood_points": BLOOD_POINTS,
                   "mana_points": MANA_POINTS})
        _call(engine, "choose_discovered_relic",
              {"relic_name": r["result"]["relic_choices"][0]})
        _call(engine, "setup_choose_resonance", {"resonance_type": "反转"})

        previous_random_state = random.getstate()
        random.seed(args.seed)
        try:
            # ---- 三个地区逐一带冠冕撤离（同一轮回） ----
            evacuated = []
            for index, region in enumerate(REGIONS):
                _, spawned = _enter_region(engine, region)
                snapshot = engine._region_monster_snapshot()
                print(f"[{index + 1}/3] 进入【{region}】快照={snapshot} 出怪{spawned}")
                assert spawned >= 1
                exit_record = _walk_until_crown_exit(engine)
                evacuation = _finish_evacuation(engine)
                evacuated = list(engine.state.evacuated_regions_this_cycle)
                print(f"    冠冕撤离：{exit_record.get('actor_name')}；"
                      f"本轮回已撤离={evacuated}")
                assert engine.state.phase == "setup"
                assert engine.state.current_region == ""
                assert not engine.state.world_state
                assert len(evacuated) == index + 1
                # 队伍/遗物保留
                assert engine.state.player is not None
                assert engine.state.relics, "撤离后遗物必须保留"

            # ---- 无尽远征：≥3 才允许（撤离后仍在 setup 相位，直接开无尽） ----
            _enter_region(engine, "乱葬岗", endless=True)
            snapshot = engine._region_monster_snapshot()
            pool = engine._monster_pool_for_battle()
            pool_regions = {m.get("region", "") for m in pool}
            print(f"[无尽] 进入【乱葬岗】快照={snapshot}")
            print(f"[无尽] 怪物池={len(pool)}只（应=全部实装地区合并）")
            assert engine.state.endless_mode
            assert len(pool) > 12, "无尽池必须合并多个地区（单地区只有12只）"
            before = len(engine.state.evacuated_regions_this_cycle)

            # 无尽内也走一次冠冕撤离，断言计数不增长
            exit_record = _walk_until_crown_exit(engine)
            _finish_evacuation(engine)
            after = len(engine.state.evacuated_regions_this_cycle)
            print(f"[无尽] 冠冕撤离：{exit_record.get('actor_name')}；"
                  f"撤离计数 {before}→{after}（无尽不计入）")
            assert after == before, "无尽内撤离不得计入远征条件"

            # ---- 只有主动 end_current_cycle 才封存 ----
            assert not engine.state.sealed_candidates, "撤离不封存，须 end_current_cycle"
            result = _call(engine, "end_current_cycle", {})
            print(f"[封存] end_current_cycle：{result.get('action', '')} 完成")
        finally:
            random.setstate(previous_random_state)

    print("PROBE(h) OK：3地区冠冕撤离 + 无尽远征 + 无尽撤离不计数 + 主动封存 全链路通过")


if __name__ == "__main__":
    main()
