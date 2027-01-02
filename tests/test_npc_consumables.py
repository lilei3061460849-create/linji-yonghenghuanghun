# 层级：规则层
"""NPC持有者/阵营/真实效果及三个自动战斗入口。"""
from tests.setup_support import give_turn
import copy
import pytest
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import Entity, GameState, Consumable, StatusEffect
from engine.npc_consumables import auto_use_consumables, consume_tool, tick_world_item_statuses
from tests.attack_support import deal_damage
from tests.test_ally_command_phases import _engine, _start_battle


def item(name, effect="", kind=""):
    return Consumable(name, effect, 2, 2, kind=kind)


def arena():
    state = GameState()
    state.phase = "in_combat"
    state.player = Entity("P", "轮回者", blood_limit=100, current_hp=100)
    monster = Entity("M", "怪物", blood_limit=100, current_hp=30, mana_limit=50, current_mana=10)
    state.enemies = [monster]
    return CombatEngine(state, DiceEngine(seed=1)), monster


def test_npc_heals_self_and_spends_only_own_durability():
    combat, npc = arena()
    npc.consumables = [item("备用血泵")]
    combat.state.consumables = [item("备用血泵")]
    logs = auto_use_consumables(combat, npc)
    assert npc.current_hp == 50 and combat.state.player.current_hp == 100
    assert npc.consumables[0].current_uses == 1
    assert combat.state.consumables[0].current_uses == 2
    assert logs[0]["actor_id"] == npc.runtime_id and npc.actions_used_this_round == 0


@pytest.mark.parametrize("name", ["反怪物电击枪", "高爆手雷", "强光探照灯"])
def test_tools_target_opposite_side_not_another_monster(name):
    combat, npc = arena()
    friend = Entity("F", "朋友", blood_limit=100, current_hp=100)
    combat.state.friends = [friend]
    npc.consumables = [item(name)]
    other = Entity("M2", "怪物", blood_limit=100, current_hp=1)
    combat.state.enemies.append(other)
    logs = auto_use_consumables(combat, npc)
    assert logs and other.current_hp == 1 and not other.status_effects
    assert combat.state.player.current_hp < 100 or friend.current_hp < 100 or any(
        e.has_status("蒙蔽") for e in (combat.state.player, friend))


def test_heal_block_and_mana_block_do_not_waste_items():
    combat, npc = arena()
    npc.add_status(StatusEffect("坏死", 2, value=1))
    npc.add_status(StatusEffect("勾魂", 2, value=1))
    npc.consumables = [item("备用血泵"), item("储能电池")]
    assert auto_use_consumables(combat, npc) == []
    assert [c.current_uses for c in npc.consumables] == [2, 2]


def test_first_aid_makes_explicit_debuff_choice():
    combat, npc = arena()
    npc.add_status(StatusEffect("坏死", 2, value=1))
    npc.consumables = [item("急救箱")]
    logs = auto_use_consumables(combat, npc)
    assert logs and not npc.has_status("坏死")
    assert npc.current_hp == 30  # heal occurs before debuff removal, as for player


def test_exhausted_dead_and_unknown_items_not_spent():
    combat, npc = arena()
    npc.consumables = [item("未知物品"), item("备用血泵"), item("龙血瓶", "回复20")]
    npc.consumables[1].current_uses = 0
    assert auto_use_consumables(combat, npc) == []
    npc.is_alive = False
    npc.consumables[1].current_uses = 2
    assert auto_use_consumables(combat, npc) == []
    assert npc.consumables[1].current_uses == 2


def test_invalid_tool_target_no_consumption():
    combat, npc = arena()
    tool = item("反怪物电击枪")
    before = copy.deepcopy(combat.state.to_dict())
    result = consume_tool(combat, tool, {"target_ref": "enemy:0"}, npc, [combat.state.player])
    assert not result["success"] and tool.current_uses == 2
    assert combat.state.to_dict() == before


def test_named_wing_sculpture_and_healing_use_real_holder():
    combat, npc = arena()
    npc.consumables = [item("定命丸"), item("血翼", kind="wing"),
                       item("雕塑", kind="sculpture"), item("绷带", "恢复10生命")]
    logs = auto_use_consumables(combat, npc)
    assert len(logs) == 4
    assert npc.has_status("固执") and npc.has_status("飞行")
    assert npc.current_hp == 40 and combat.state.player.current_hp == 84
    assert not combat.state.player.status_effects


def test_wanjunyin_owned_by_npc_and_never_borrowed_from_player():
    combat, npc = arena()
    npc.consumables = [item("万钧印")]
    assert combat._wanjunyin_holder(npc)
    combat.set_settlement_chooser(
        lambda request: "use" if request.key == "damage_redirect" and request.holder_id == npc.runtime_id else None
    )
    # NPC 持有者同意后，该次伤害改落玩家自己身上，不耗玩家遗物。
    npc_hp0 = npc.current_hp
    player_hp0 = combat.state.player.current_hp
    first = deal_damage(combat, combat.state.player, npc, 5)
    assert first["wanjunyin"]["converted_to"] == combat.state.player.name
    assert npc.current_hp == npc_hp0 and combat.state.player.current_hp == player_hp0 - 5
    assert npc.consumables[0].current_uses == 1
    second = deal_damage(combat, combat.state.player, npc, 5)
    assert second["wanjunyin"]["converted_to"] == combat.state.player.name
    assert npc.consumables[0].current_uses == 0
    ally = Entity("F", "朋友")
    combat.state.consumables = [item("万钧印")]
    assert not combat._wanjunyin_holder(ally)


@pytest.mark.parametrize("kind", ["friend", "employee"])
def test_ally_autonomous_entry_uses_own_items(kind):
    e = _engine("npc-items-" + kind)
    ally = _start_battle(e)
    if kind == "employee":
        e.state.friends = []
        ally.entity_type = "员工"
        ally.is_deployed = True
        e.state.employees = [ally]
    ally.current_hp = 10
    ally.consumables = [item("备用血泵")]
    give_turn(e, ally)
    result = e.execute_action("resolve_ally_phases", {})
    assert result["success"] and ally.current_hp == 30
    assert result["result"]["allies"][0]["consumables"]


def test_world_consumable_status_clock_ticks_once_and_survives_copy():
    combat, npc = arena()
    npc.consumables = [item("定命丸")]
    tick_world_item_statuses(combat.state, [npc], 1)
    auto_use_consumables(combat, npc)
    tick_world_item_statuses(combat.state, [npc], 1)
    assert npc.has_status("固执")
    state = copy.deepcopy(combat.state)
    tick_world_item_statuses(state, state.enemies, 2)
    assert not state.enemies[0].has_status("固执")


def monster_submission():
    from tests.test_monster_phase_transaction import _arena, _actors
    e, npc, prep = _arena()
    npc.blood_limit = 100  # 第三批§2同步口径：先设上限再设当前值
    npc.current_hp = 10
    npc.consumables = [item("备用血泵")]
    ref = next(iter(_actors(prep)))
    # 交替出手：一次提交＝一个行动（发放道纹时不再捆绑攻击组）；
    # 消耗品在怪物真正出手时自动结算，与提交的是攻击还是道纹无关。
    choice = {"actor_ref": ref,
              "daowen": {"name": "烁金",
                         "trigger_spell_choices": {}, "target_ref": "player:0"}}
    return e, prep, choice


def test_monster_prepare_does_not_use_items_then_resolve_does():
    e, prep, choice = monster_submission()
    before = copy.deepcopy(e.state.to_dict())
    e.combat.prepare_monster_phase()
    assert e.state.to_dict() == before
    result = e.execute_action("resolve_monster_phase", {"token": prep["result"]["token"], "choices": [choice]})
    assert result["success"], result
    assert e.state.enemies[0].current_hp == 30
    assert e.state.enemies[0].consumables[0].current_uses == 1
    assert any(log.get("type") == "npc_consumable" for log in result["result"]["details"])


def test_monster_item_failure_rolls_back_item_damage_and_resources(monkeypatch):
    import engine.npc_consumables as module
    e, prep, choice = monster_submission()
    before = copy.deepcopy(e.state.to_dict())
    real = module.consume_tool

    def failing(*args, **kwargs):
        real(*args, **kwargs)
        raise ValueError("模拟物品执行后异常")

    monkeypatch.setattr(module, "consume_tool", failing)
    result = e.execute_action("resolve_monster_phase", {"token": prep["result"]["token"], "choices": [choice]})
    assert not result["success"] and result["recoverable"]
    assert e.state.to_dict() == before
    monkeypatch.setattr(module, "consume_tool", real)
    result = e.execute_action("resolve_monster_phase", {"token": prep["result"]["token"], "choices": [choice]})
    assert result["success"], result


def test_map_npc_vs_npc_does_not_use_world_attack_bypass(tmp_path):
    from engine.api import GameEngine
    from engine.world import WorldState, WorldClock, WorldActorState
    from tests.test_open_world import _open_map
    e = GameEngine(db_path=str(tmp_path / "npc-world.db"), save_dir=str(tmp_path), autosave=False)
    e.state.phase = "pre_battle"
    e.state.player = Entity("P", "轮回者", blood_limit=100, current_hp=100)
    a = Entity("A", "轮回者", blood_limit=100, current_hp=100)
    b = Entity("B", "怪物", blood_limit=20, current_hp=20)
    a.consumables = [item("反怪物电击枪")]
    e.state.enemies = [a, b]
    world = WorldState(clock=WorldClock(), map=_open_map())
    for entity, kind, faction, pos in [(e.state.player, "player", "player", (1, 1)),
                                       (a, "enemy", "enemy", (3, 3)), (b, "enemy", "monster", (4, 3))]:
        world.add_actor(WorldActorState(entity.runtime_id, entity.name, kind, *pos, faction=faction))
    assert world.detect_adjacent_encounters() == []

    before_a, before_b = a.current_hp, b.current_hp
    e._resolve_world_npc_encounters(world)
    assert a.is_alive and b.is_alive
    assert (a.current_hp, b.current_hp) == (before_a, before_b)
    assert a.consumables[0].current_uses == 2
    assert e.state.player.current_hp == 100
    assert not any(log["type"] in {"npc_skirmish_attack", "npc_consumable_used"}
                   for log in world.event_log)


def test_npc_consumption_survives_entity_save_encoding(tmp_path):
    from engine.api import GameEngine
    combat, npc = arena()
    npc.consumables = [item("备用血泵")]
    auto_use_consumables(combat, npc)
    # Same entity codec used by normal save/load, not a bespoke NPC representation.
    e = GameEngine(db_path=str(tmp_path / "npc-codec.db"), save_dir=str(tmp_path), autosave=False)
    encoded = e._serialize_entity_full(npc)
    restored = e._deserialize_entity_full(encoded)
    assert restored.current_hp == 50
    assert restored.consumables[0].current_uses == 1
    e.state = combat.state
    e.combat = combat
    assert e.save_game("npc-items")["success"]
    npc.consumables[0].current_uses = 0
    assert e.load_game("npc-items")["success"]
    assert e.state.enemies[0].runtime_id == npc.runtime_id
    assert e.state.enemies[0].consumables[0].current_uses == 1


def test_npc_bailian_doubles_consumable_effect_and_resets_window():
    """【百炼】：NPC 自主使用遗物同样享受「效果数值翻倍」，窗口用完即复位。

    玩家路径的窗口在 handlers/items.py；NPC 自动决策走
    auto_use_consumables，两条路径必须读同一个标记。回复翻倍体现在
    actual_heal（heal_ctx.amount 记基础值 10）。
    """
    combat, npc = arena()
    npc.add_status(StatusEffect("百炼", 1, value=1))
    npc.consumables = [item("绷带", "恢复10生命")]
    logs = auto_use_consumables(combat, npc)
    assert len(logs) == 1
    assert npc.current_hp == 50                      # 30 + 10×2
    heal = logs[0]["detail"]["result"]["heal"]
    assert heal["actual_heal"] == 20
    assert combat.state._consumable_effect_multiplier == 1

    # 窗口只活在这一次使用内：状态消失后，后续使用不再翻倍。
    npc.status_effects.clear()
    npc.current_hp = 30
    npc.consumables = [item("绷带", "恢复10生命")]
    auto_use_consumables(combat, npc)
    assert npc.current_hp == 40
