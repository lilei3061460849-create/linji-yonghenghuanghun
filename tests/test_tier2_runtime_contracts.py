# 层级：规则层
"""二阶地区现运行时的机械验收：不是通关率实验，也不反推属性预算。

任务单一（2026-12-29）：出怪配方式已废除——进地区快照一次性投放；
每只怪面板由点数公式决定（P=⌈2×Σ÷人数⌉）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from engine.api import GameEngine
from sim.build_learner import _resolve_monster_turn
from sim.optional_actions import round_start_relic_choices
from tests.setup_support import finish_initial_daowen


def tier2_engine(tmp_path, seed):
    e = GameEngine(db_path=str(tmp_path / f"tier2-{seed}.db"), rng_seed=seed,
                   save_dir=str(tmp_path / "saves"),
                   sealed_candidate_path=str(tmp_path / "sealed.json"),
                   death_book_path=str(tmp_path / "deaths.md"))
    assert e.execute_action("setup_attributes", {
        "name": "二阶接口验收", "blood_points": 11, "mana_points": 6})["success"]
    finish_initial_daowen(e, prefer="杀伐", only_prefer=True)
    assert e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})["success"]
    result = e.execute_action("setup_choose_region", {"region": "乱葬岗"})
    assert result["success"], result
    from sim.build_learner import _take_discovered_relic
    choice = _take_discovered_relic(e)
    assert choice["success"], choice
    e.state.energy = 0
    result = e.execute_action("battle_start", {})
    assert result["success"], result
    return e, result


@pytest.mark.parametrize("seed", [7, 30601])
def test_tier2_spawn_and_real_multi_round_submission_contract(tmp_path, seed):
    e, start = tier2_engine(tmp_path, seed)
    assert start["draw_count"] == e.state.region_monster_snapshot["headcount"]
    assert start["monster_points"] > 0
    assert len(e.state.enemies) == start["draw_count"]
    # 为了单独验证回合协议而注入耐久；不把此结果当作合法强度/胜率数据。
    e.state.player.blood_limit = e.state.player.current_hp = 100000
    for _ in range(2):
        assert e.execute_action("round_start", {
            "relic_choices": round_start_relic_choices(e)})["success"]
        # 交替出手：驱动每步只结算一个怪物 actor，并把玩家侧优先权交出去；
        # 反复推进到双方都无出手权（await_round_end）才允许回终。
        # 交替出手下玩家侧有候选时会占去玩家行动，需给足内层步数推至双方都无出手权；
        # 怪物脱战/离场（【传送】等）时战斗提前结束（合法结局）——驱动必须停。
        battle_over = False
        for _ in range(80):
            if e.state.combat_subphase == "await_round_end":
                break
            if e.state.phase != "in_combat":
                battle_over = True
                break
            result = _resolve_monster_turn(e)
            assert result["success"], result
        assert all(m.mutation_count >= 0 for m in e.state.enemies)
        if battle_over:
            break
        end = e.execute_action("round_end", {})
        assert end["success"], end
    assert e.state.current_round == 2


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
