# 层级：规则层
"""
pytest 风格测试 - 撤离链路的两个引擎级回归钉（任务单一 2026-12-29）

* NPC（流浪轮回者/商人）死者之页满载时跳过地图遗物拾取：否则自动拾取把
  页面撑爆后，世界事务的增长校验会整体回滚，world_wait 全局软锁（探针 h 实测）。
* 战始额外怪（悬赏/事件）上图必须同步回 state.world_state：`_world_from_state`
  返回拷贝，不同步则战终重建世界时额外怪凭空消失（探针 ④ 实测）。

运行方式：
    python -m pytest tests/test_evacuation_chain_units.py -v
"""
import os

os.makedirs("/tmp/linji_tests", exist_ok=True)
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import Entity, Relic
from engine.world import WorldState
from tests.setup_support import finish_initial_daowen


def _world_engine(seed: int = 112) -> GameEngine:
    engine = GameEngine(
        db_path=f"/tmp/linji_tests/test_evac_{seed}.db", rng_seed=seed)
    engine.execute_action("setup_attributes", {"blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "扭曲都市"})
    engine.execute_action("choose_discovered_relic",
                          {"relic_name": setup["result"]["relic_choices"][0]})
    assert engine.execute_action("world_initialize", {})["success"]
    return engine


def _find_npc(engine: GameEngine) -> Entity:
    npc = next((e for e in engine.state.enemies
                if e.entity_type == "轮回者" and e.name.startswith("流浪轮回者")), None)
    assert npc is not None, "正式地图应生成流浪轮回者"
    return npc


def test_npc_with_full_death_pages_skips_relic_pickup():
    """边界：NPC 页满后踩中遗物格不拾取，地点保持有效且世界事务不再增长。"""
    engine = _world_engine()
    npc = _find_npc(engine)
    from engine.death_pages import bind_resources, resource_keys
    # 填满 NPC 的死者之页（遗物每件1页；先天道纹不占页）。
    fill = 0
    while len(resource_keys(npc)) < npc.load_capacity:
        npc.relics.append(Relic(name=f"页满填充{fill}", effect=""))
        fill += 1
    assert len(resource_keys(npc)) >= npc.load_capacity
    world = engine._world_from_state()
    actor = world.actors.get(npc.runtime_id)
    assert actor is not None
    # 在 NPC 脚下放一个遗物地点（与丢弃落地同款结构）。
    relic_name = "页满试验遗物"
    location_id = "test_full_pages_relic"
    world.map.add_location(location_id, {
        "kind": "relic", "name": relic_name, "relic_name": relic_name,
        "relic_effect": "", "x": int(actor.position[0]), "y": int(actor.position[1]),
        "active": True,
    })
    engine.state.world_state = world.to_dict()

    pickups = engine._resolve_world_relic_pickups(engine._world_from_state())
    assert all(p.get("actor_id") != npc.runtime_id for p in pickups), \
        "页满 NPC 不得自动拾取"
    stored = WorldState.from_dict(engine.state.world_state)
    assert stored.map.locations[location_id].get("active", True), "地点保持有效"
    assert relic_name not in {r.name for r in npc.relics}

    # 腾出一页后同一地点可被拾取（不因页满永久卡死）。
    npc.relics.pop()
    bind_resources(engine.state)
    engine._resolve_world_relic_pickups(engine._world_from_state())
    assert relic_name in {r.name for r in npc.relics}


def test_extra_monster_join_persists_world_state():
    """边界：额外怪上图必须写回 state.world_state，战终重建世界时仍在场。"""
    engine = _world_engine(seed=113)
    world = engine._world_from_state()
    before = world.to_dict()
    monster = Entity(name="悬赏怪探针", entity_type="怪物",
                     blood_limit=96, mana_limit=2)
    monster.current_hp = 96
    engine._join_extra_monster_to_world_encounter(world, None, monster)
    stored = WorldState.from_dict(engine.state.world_state)
    assert monster.runtime_id in stored.actors, "额外怪必须同步回世界状态"
    assert before.get("map", {}).get("version") != stored.map.version
    assert monster.name in [a.name for a in stored.actors.values()
                            if a.kind == "enemy"]


if __name__ == "__main__":
    raise SystemExit(__import__("pytest").main([__file__, "-v"]))
