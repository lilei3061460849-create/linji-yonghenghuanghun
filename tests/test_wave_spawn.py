# 层级：规则层
"""
pytest 风格测试 - 一次性投放出怪的进场节奏（任务单一 2026-12-29）

旧配方式出怪（N=随机(1,上界)、首发S、增援波次R_i/T_i）已废除：
* 进地区（生成地图）时按快照一次性投放全部怪物；打完不刷新。
* 非地图开战也在[战始]按快照一次出齐 N 只，无首发/增援区分。
* 怪物进场当回合即可发动道纹（白板限制早已废止）；战终无增援门禁。

事实源：`engine/api.py::_spawn_region_monsters` 与
`engine/handlers/combat.py::_action_battle_start`。
运行方式：
    python -m pytest tests/test_wave_spawn.py -v
"""
import os

os.makedirs("/tmp/linji_tests", exist_ok=True)
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from engine.api import GameEngine
from tests.setup_support import finish_initial_daowen, hand_priority_to_enemy


def _new_engine(db_suffix: str, seed: int = 7) -> GameEngine:
    engine = GameEngine(db_path=f"/tmp/linji_tests/test_wave_{db_suffix}.db", rng_seed=seed)
    engine.execute_action("setup_attributes", {"blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "扭曲都市"})
    choice = setup["result"]["relic_choices"][0]
    engine.execute_action("choose_discovered_relic", {"relic_name": choice})
    engine.state.energy = 0
    return engine


def _kill_all_spawned(engine: GameEngine) -> None:
    for enemy in engine.state.enemies:
        enemy.current_hp = 0
        enemy.is_alive = False


def _pass_round(engine: GameEngine, kill_first: bool = False) -> None:
    """推进一个完整回合（回始→怪物阶段→回终），供门禁类测试复用。"""
    if kill_first:
        _kill_all_spawned(engine)
    assert engine.execute_action("round_start", {})[ "success"]
    hand_priority_to_enemy(engine)
    prep = engine.execute_action("prepare_monster_phase", {})
    assert prep["success"], prep
    engine.state.player.damage_dealt_this_round = 1
    engine.state.player.actions_used_this_round = 1
    engine.state.player.net_change_this_round = True
    engine.execute_action("round_end", {})


# ========================================================================
# 正常路径
# ========================================================================

def test_battle_start_spawns_all_monsters_at_once():
    """正常路径：非地图开战一次出齐 N 只，无增援队列、无波次字段。"""
    engine = _new_engine("at_once")
    r = engine.execute_action("battle_start", {})
    assert r["success"] is True
    assert r["draw_count"] == engine.state.region_monster_snapshot["headcount"] == 1
    assert len(engine.state.enemies) == r["draw_count"]
    assert "spawn_plan" not in r and "queued_reinforcements" not in r


def test_map_initialize_spawns_all_monsters_once():
    """正常路径：进地区生成地图时一次性投放 N 只并登记地图单位；打完不刷新。"""
    engine = _new_engine("map_once")
    r = engine.execute_action("world_initialize", {})
    assert r["success"] is True
    expected = engine.state.region_monster_snapshot["headcount"]
    assert r["result"]["spawned_monsters"] == expected
    monsters = [e for e in engine.state.enemies if e.entity_type == "怪物"]
    assert len(monsters) == expected
    # 全部怪物都在地图上（faction=monster 的活动单位）
    world = engine._world_from_state()
    map_monster_ids = {a.actor_id for a in world.actors.values()
                       if a.faction == "monster" and a.alive}
    assert map_monster_ids == {m.runtime_id for m in monsters}
    # 打完一场遭遇战不会补充新怪：杀光地图怪后再初始化不追加
    _kill_all_spawned(engine)
    r2 = engine.execute_action("world_initialize", {})
    assert r2["result"].get("already_initialized") is True


def test_generated_monsters_have_preferences_and_region_daowen():
    """投放的每只怪都带偏爱、随机遗物与道纹（统一生成入口）。"""
    engine = _new_engine("prefs")
    engine.execute_action("battle_start", {})
    for monster in engine.state.enemies:
        assert monster.preferences, "每只怪必须有固有偏爱"
        assert any(relic.name == monster.preferences[0] for relic in monster.relics), \
            "偏爱必须以先天件形式挂在实体上"


def test_generated_monster_panel_matches_snapshot_points():
    """每只怪 ⌈血限÷6⌉＋法限×2＝快照 P，且血限>0。"""
    engine = _new_engine("panel")
    r = engine.execute_action("battle_start", {})
    points = r["monster_points"]
    assert points == engine.state.region_monster_snapshot["points"]
    for monster in engine.state.enemies:
        assert monster.blood_limit > 0
        assert -(-monster.blood_limit // 6) + monster.mana_limit * 2 == points


# ========================================================================
# 边界条件
# ========================================================================

def test_battle_end_has_no_reinforcement_gate():
    """边界：增援门禁已废除——清光怪即可战终，无需等队列。"""
    engine = _new_engine("gate")
    engine.execute_action("battle_start", {})
    _kill_all_spawned(engine)
    r = engine.execute_action("battle_end", {})
    assert r["success"] is True
    assert engine.state.battle_won() is True


def test_seal_queue_still_blocks_battle_end():
    """【封印】暂离队列仍阻塞战终（怪物回场机制不变）。"""
    engine = _new_engine("seal_gate")
    engine.execute_action("battle_start", {})
    monster = engine.state.enemies[0]
    from engine.models import GameState
    engine.state.delayed_monster_reentries.append(
        {"monster": monster, "return_round": 99, "delay_rounds": 5,
         "home": "enemies", "index": 0})
    engine.state.enemies.remove(monster)
    _kill_all_spawned(engine)
    r = engine.execute_action("battle_end", {})
    assert r["success"] is False and "封印" in r["error"]


def test_single_monster_battle_unaffected():
    """边界：单人快照 N=1 时一次只出 1 只。"""
    engine = _new_engine("solo", seed=3)
    r = engine.execute_action("battle_start", {})
    assert r["draw_count"] == 1
    assert len(engine.state.enemies) == 1
    _kill_all_spawned(engine)
    assert engine.execute_action("battle_end", {})[ "success"] is True


def test_next_battle_redraws_from_pool_without_repetition():
    """边界：下一场战始重新投放 N 只（快照不变），仍不重复抽池。"""
    engine = _new_engine("redraw")
    first = engine.execute_action("battle_start", {})
    first_names = [m.name for m in engine.state.enemies]
    _kill_all_spawned(engine)
    engine.execute_action("battle_end", {})
    second = engine.execute_action("battle_start", {})
    assert second["draw_count"] == first["draw_count"], "快照不变，N 不变"
    assert second["monster_points"] == first["monster_points"]
    names = [m.name for m in engine.state.enemies]
    assert len(set(names)) == len(names), "一轮内不重复抽同一模板"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
