# 层级：规则层
"""§7 鲛族判定收敛：只剩「仅持有【鲛族血脉】」这一条（2026-12-28 定版）。

口径：
- 「是鲛族」＝持有并生效中的遗物【鲛族血脉】（耐久∞）；
- 不看 entity_type／种族栏／状态；遗物被【明灭】【封印】【豪夺】影响时同样失灵；
- 地图上的 `species` 只是这条判定的投影，每次同步重算，不能自己变成第二事实源。
"""
import pytest

from engine.models import Entity, GameState, Relic
from engine.world import WorldActorState, WorldState
from engine.combat import CombatEngine
from engine.dice import DiceEngine

MERFOLK_BLOOD = "鲛族血脉"
MERFOLK_BLOOD_EFFECT = "持有即视为鲛族"


def _engine():
    from engine.api import GameEngine
    from tests.setup_support import finish_initial_daowen

    engine = GameEngine(db_path="/tmp/linji_tests/test_merfolk_gate.db")
    engine.execute_action("setup_attributes", {"name": "贾凡", "blood_points": 11,
                                              "mana_points": 6})
    finish_initial_daowen(engine)
    return engine


def _with_blood(engine):
    engine.state.relics.append(Relic(name=MERFOLK_BLOOD, effect=MERFOLK_BLOOD_EFFECT,
                                     tags=["先天", "鲛族"]))
    return engine.state.player


# ==================== 唯一判定 ====================

def test_player_with_blood_relic_is_merfolk():
    engine = _engine()
    player = _with_blood(engine)
    assert engine._entity_is_merfolk(player) is True


def test_player_without_blood_relic_is_not_merfolk():
    engine = _engine()
    assert engine._entity_is_merfolk(engine.state.player) is False


def test_race_label_alone_does_not_make_a_merfolk():
    """种族栏写鲛族、或 entity_type=鲛族，都不算——判定只认遗物。"""
    engine = _engine()
    fish = Entity(name="假鲛人", entity_type="鲛族", blood_limit=10, current_hp=10)
    assert engine._entity_is_merfolk(fish) is False


def test_legacy_status_marker_does_not_make_a_merfolk():
    from engine.models import StatusEffect
    engine = _engine()
    player = engine.state.player
    player.add_status(StatusEffect(name="鲛族", remaining_rounds=99, value=1, source="旧档"))
    assert engine._entity_is_merfolk(player) is False


# ==================== 失效的三条途径 ====================

def test_disabled_blood_relic_stops_counting():
    engine = _engine()
    player = _with_blood(engine)
    next(r for r in engine.state.relics if r.name == MERFOLK_BLOOD).enabled = False
    assert engine._entity_is_merfolk(player) is False


def test_sealed_blood_relic_stops_counting():
    engine = _engine()
    player = _with_blood(engine)
    engine.state.sealed_relics[MERFOLK_BLOOD] = 2
    assert engine._entity_is_merfolk(player) is False


def test_stolen_blood_relic_stops_counting():
    engine = _engine()
    _with_blood(engine)
    engine.state.relics = [r for r in engine.state.relics if r.name != MERFOLK_BLOOD]
    assert engine._entity_is_merfolk(engine.state.player) is False


# ==================== 地图通行 ====================

def test_only_merfolk_can_cross_water_current():
    world = WorldState.create(width=5, height=5, seed=2)
    world.map.terrain = {f"{x},{y}": "floor" for y in range(5) for x in range(5)}
    world.map.terrain["2,1"] = "water_current"
    world.add_actor(WorldActorState("m", "鲛人", "player", 1, 1, faction="player",
                                    mode="manual", species="鲛族"))
    assert world.map.is_passable((2, 1), world.actors["m"]) is True
    assert world.move_actor("m", (2, 1))["world_turn"] == 1


def test_non_merfolk_cannot_cross_water_current():
    world = WorldState.create(width=5, height=5, seed=2)
    world.map.terrain = {f"{x},{y}": "floor" for y in range(5) for x in range(5)}
    world.map.terrain["2,1"] = "water_current"
    world.add_actor(WorldActorState("p", "玩家", "player", 1, 1, faction="player",
                                    mode="manual", species=""))
    with pytest.raises(ValueError, match="仅鲛族"):
        world.move_actor("p", (2, 1))


def test_species_marker_is_recomputed_from_the_relic_each_sync():
    """遗物被夺走后，地图上的 species 标记在下一次同步就跟着消失。"""
    engine = _engine()
    _with_blood(engine)
    if sum(engine.state.resonance.values()) == 0:
        engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    engine.execute_action("setup_choose_region", {"region": "扭曲都市"})
    while engine.state.pending_relic_choices:
        engine.execute_action("choose_discovered_relic",
                              {"relic_name": engine.state.pending_relic_choices[0]})
    engine.state.relics.append(Relic(name=MERFOLK_BLOOD, effect=MERFOLK_BLOOD_EFFECT,
                                     tags=["先天", "鲛族"]))
    initialized = engine.execute_action("world_initialize", {"width": 7, "height": 7})
    assert initialized["success"], initialized
    world = engine._world_from_state()
    actor = next(a for a in world.actors.values() if a.kind == "player")
    assert actor.species == "鲛族"

    engine.state.relics = [r for r in engine.state.relics if r.name != MERFOLK_BLOOD]
    engine._sync_world_entity_positions(world)
    assert actor.species == ""


def test_state_layer_has_no_second_merfolk_branch():
    """静态兜底：引擎里不存在别的「鲛族判定」入口。"""
    import pathlib
    import re
    hits = []
    for path in pathlib.Path("engine").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r".*鲛族.*", text):
            line = match.group(0)
            if any(token in line for token in ("entity_type ==", 'entity_type=="', 'has_status("鲛族")')):
                hits.append(f"{path}: {line.strip()}")
    assert hits == [], f"鲛族判定出现了遗物以外的分支：{hits}"
