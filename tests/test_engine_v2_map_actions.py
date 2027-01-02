# 层级：实现层
"""Run map-only ability sheets against the live legacy map commands."""
import json

import pytest

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.models import DaoWen, DaoWenInstance, Entity, Relic
from engine.world import WorldActorState, WorldState
from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import SpecError

SOURCE = {"who": "地图迁移对照", "what": "夹具"}


@pytest.fixture
def scene(tmp_path):
    old = GameEngine(db_path=str(tmp_path / "rules.db"), save_dir=str(tmp_path / "saves"), autosave=False)
    old.state.phase = "pre_battle"
    legacy = old.state.player = Entity("行路者", "轮回者", current_hp=151, blood_limit=151,
                                        mana_limit=3, current_mana=1)
    owner = Character("traveller", legacy.name, race_key="race_merfolk", faction_key="ally",
                      blood_limit=151, hp=151, mana_limit=3, mana=1)
    foe = Character("other", "远处的人", race_key="race_npc", faction_key="foe",
                    blood_limit=151, hp=151, mana_limit=30, mana=30)
    game = Game([owner, foe], book_owner=owner, seed=17)
    world = WorldState.create(width=5, height=5, seed=3)
    world.map.terrain.update({key: "floor" for key in world.map.terrain})
    world.add_actor(WorldActorState(owner.uid, owner.name, "player", 2, 2, faction="player", mode="manual"))
    world.add_actor(WorldActorState(foe.uid, foe.name, "neutral", 4, 4, faction="neutral", mode="manual"))
    old_world = WorldState.from_dict(world.to_dict())
    old_world.actors[legacy.runtime_id] = old_world.actors.pop(owner.uid)
    old_world.actors[legacy.runtime_id].actor_id = legacy.runtime_id
    old.state.world_state = old_world.to_dict()
    for name in ("唤潮", "蜃景"):
        legacy.dao_wen[name] = DaoWenInstance(DaoWen(name, "", "", "", ""))
        spec = game.registry.spec_for_name(name)
        assert spec.settlement_category == DaoWenEngine.contract_for(name).category
        game.basic.grant_ability(owner, spec.key, "acquired", **SOURCE)
    return old, legacy, game, world


def use_both(scene, name, x, *, params=None, valid=True):
    old, legacy, game, world = scene
    result = old.execute_action("use_daowen", {"daowen_name": name, "x": x, **(params or {})})
    sheet = game.use_map_ability(world, game.book_owner, name, x, params=params)
    assert (result["success"] and not result.get("skipped")) == sheet.valid == valid, (result, sheet.forbid_reason)
    assert legacy.pending_exhaust_mana == game.book_owner.depletion
    assert legacy.current_mana == game.book_owner.mana and legacy.mana_limit == game.book_owner.mana_limit
    return sheet


def test_terrain_conversion_preflights_the_whole_group_before_pay_and_gates_real_movement(scene):
    old, legacy, game, world = scene
    world.map.terrain["3,3"] = "wall"
    world.map.locations["occupied"] = {"x": 1, "y": 3, "active": True}
    old.state.world_state["map"] = world.map.to_dict()
    before = world.to_dict()
    for bad in ([[1, 2], [1, 2]], [[2, 2], [3, 2]], [[1, 2], [3, 3]], [[0, 2], [3, 2]],
                [[1, 3], [3, 2]], [[True, 2], [3, 2]], [[1, 2]]):
        assert not use_both(scene, "唤潮", 2, params={"terrain_cells": bad}, valid=False).costs
    for x in (0, 9, True, "2"):
        assert not use_both(scene, "唤潮", x, valid=False).costs
    assert world.to_dict() == before and legacy.pending_exhaust_mana == 0

    sheet = use_both(scene, "唤潮", 2, params={"terrain_cells": [{"x": 1, "y": 2}, (2, 3)]})
    assert [(c.resource, c.nominal, c.actual) for c in sheet.costs] == [("depletion", 2, 2)]
    owner = game.book_owner
    world_old = old._world_from_state()
    assert world_old.map.to_dict() == world.map.to_dict() and world_old.clock.turn == world.clock.turn == 0
    assert world.map.terrain["1,2"] == world.map.terrain["2,3"] == "water_current"
    for world_state, actor_id in ((world_old, legacy.runtime_id), (world, owner.uid)):
        with pytest.raises(ValueError, match="水流"):
            world_state.move_actor(actor_id, (1, 2))
    assert owner.actions == 0  # even with a decorative race key, the equipment decides

    prior = Relic("鲛族血脉", "")
    old.state.relics.append(prior)
    active = game.basic.grant_relic(owner, "merfolk_blood", **SOURCE)
    old._sync_world_entity_positions(world_old)
    assert world_old.move_actor(legacy.runtime_id, (1, 2))["world_turn"] == 1
    assert game.map_actions.move(world, owner.uid, (1, 2))["world_turn"] == 1
    restored = WorldState.from_dict(json.loads(json.dumps(world.to_dict())))
    assert restored.to_dict() == world.to_dict()
    game.basic._set_relic_field(owner, active, "sealed", True, **SOURCE)
    old.state.sealed_relics[prior.name] = 2
    old._sync_world_entity_positions(world_old)
    assert world_old.map.find_path((1, 2), (2, 2), world_old.actors[legacy.runtime_id]) is None
    game.map_actions.sync(restored)
    assert restored.map.find_path((1, 2), (2, 2), restored.actors[owner.uid]) is None
    game.map_actions.move(restored, owner.uid, (2, 2))  # occupants can still leave blocked terrain
    with pytest.raises(ValueError, match="水流"):
        game.map_actions.move(restored, owner.uid, (1, 2))


def test_map_lookalikes_follow_world_lifecycle_and_depletion_is_not_refunded(scene):
    old, legacy, game, world = scene
    owner = game.book_owner
    assert not use_both(scene, "蜃景", 4, valid=False).costs  # 未扣费，也未造任何地图单位
    assert len(world.actors) == 2 and owner.depletion == 0
    legacy.mana_limit = 4
    game.basic.set_panel(owner, "mana_limit", 4, **SOURCE)

    def live(world_state):
        return [unit for unit in world_state.actors.values() if unit.is_illusion and unit.alive]

    use_both(scene, "蜃景", 4)
    old_world = old._world_from_state()
    assert len(live(world)) == len(live(old_world)) == 4
    for unit in live(world):
        assert (unit.name, unit.kind, unit.position, unit.owner_actor_id) == (owner.name, "player", (2, 2), owner.uid)
    saved = json.loads(json.dumps(world.to_dict()))
    world = WorldState.from_dict(saved)
    assert world.to_dict() == saved
    assert game.map_actions.wait(world, owner.uid) == old_world.wait(legacy.runtime_id) == 1
    assert {unit.position for unit in live(world)} == {unit.position for unit in live(old_world)} == {
        (1, 2), (2, 1), (3, 2), (2, 3),
    }
    for current, uid in ((world, owner.uid), (old_world, legacy.runtime_id)):
        with pytest.raises(ValueError, match="幻象不能成为战斗参与者"):
            current.start_encounter([uid, live(current)[0].actor_id], (2, 2))
        current.start_encounter([uid, "other"], (2, 2))
        assert len(live(current)) == 4 and len(current.encounters) == 1
        current.add_actor(WorldActorState("contact", "访客", "neutral", 1, 2, mode="manual"))
        assert len(live(current)) == 3
    assert not game.use_map_ability(world, owner, "蜃景", 1).valid
    assert owner.depletion == 4

    legacy.mana_limit = 3  # 支付后面板下降，战始最多扣到 0 并清除全笔登记
    legacy.current_mana = legacy.mana_limit
    game.basic.set_panel(owner, "mana_limit", 3, **SOURCE)
    old.combat.settle_battle_start_exhaust()
    game.begin_round()
    assert (owner.mana, owner.depletion) == (legacy.current_mana, legacy.pending_exhaust_mana) == (0, 0)
    before = world.to_dict()
    game.rewind_to_round_start()
    assert (owner.mana, owner.depletion) == (0, 0) and world.to_dict() == before
    with pytest.raises(ValueError, match="未拥有可净化"):
        DaoWenEngine.resolve("净化", 1, cost_choices=[{"type": "枯竭"}], target=legacy)
    foe = game.by_uid("other")
    cleanse = game.registry.spec_for_name("净化")
    game.basic.grant_ability(foe, cleanse.key, "acquired", **SOURCE)
    failed = game.use_ability(foe, cleanse.key, 1, [owner],
                              params={"choices": {"cost_layers": {"reduce": {"depletion": None}}}})
    assert not failed.valid and not failed.costs and foe.mana == 30

    game.die(owner, killer_uid=foe.uid, reason="对照判死")
    legacy.is_alive = False
    old._sync_world_entity_positions(old_world)
    game.map_actions.sync(world)
    assert not live(world) and not live(old_world)
    assert sum(e["type"] == "mirage_dispersed" for e in world.event_log) == 4


def test_maps_cannot_run_in_combat_or_be_composed_in_spells(scene):
    _, _, game, world = scene
    owner = game.book_owner
    spec = game.registry.spec_for_name("蜃景")
    other = game.by_uid("other")
    game.basic.grant_ability(other, spec.key, "acquired", **SOURCE)
    assert not game.use_map_ability(world, other, spec.key, 1).valid
    game.basic.set_cell(owner, "cooldowns", {spec.key: 1}, **SOURCE)
    assert not game.use_map_ability(world, owner, spec.key, 1).valid
    game.basic.set_cell(owner, "cooldowns", {}, **SOURCE)
    game.start_battle()
    assert not game.use_map_ability(world, owner, spec.key, 1).valid
    game.begin_round()
    assert not game.use_ability(owner, spec.key, 1, []).valid
    with pytest.raises(ValueError, match="不能编入法术"):
        game.define_spell(owner, "非法地图法术", [{"ability": spec.key}])
    assert owner.depletion == 0 and owner.actions == 1
    with pytest.raises(SpecError, match="地图发动"):
        game.registry.install_ability({"key": "invalid_scene", "name": "试验无效图", "text": "试验",
                                       "timing": "active", "channel": "map",
                                       "target": {"mode": "explicit", "count": 0},
                                       "map_action": {"operation": "spawn_lookalikes", "max_x": 2},
                                       "cost": [{"resource": "action", "expr": 1}]})
