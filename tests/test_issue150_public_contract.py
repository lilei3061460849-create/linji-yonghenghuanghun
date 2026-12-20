from __future__ import annotations

import inspect

import pytest

from engine.api import GameEngine
from engine.enums import ActionPhase, DamageType, TriggerTiming
from engine.models import (
    DaoWen, DaoWenInstance, Entity, GameState, Spell, StatusEffect,
)


def _engine() -> tuple[GameEngine, Entity, Entity]:
    engine = GameEngine(autosave=False)
    player = Entity("玩家", "轮回者", blood_limit=60, current_hp=60,
                    mana_limit=20, current_mana=20)
    opponent = Entity("对手", "轮回者", blood_limit=60, current_hp=60,
                     mana_limit=20, current_mana=20)
    engine.state = GameState(player=player, enemies=[opponent])
    engine.combat.state = engine.state
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.in_final_duel = True
    engine.state.duel_turn = "player_side"
    return engine, player, opponent


def test_active_relic_obeys_final_duel_priority_gate():
    engine, _, _ = _engine()
    engine.state.duel_turn = "opponent_side"

    error = engine._phase_error("use_relic", {"name": "测试遗物"})

    assert error is not None
    assert "当前轮到opponent_side" in error["error"]


def test_attack_resolver_rejects_retired_defense_and_hit_flags():
    engine, player, opponent = _engine()

    for method in (engine.combat.calculate_attack_damage,
                   engine.combat.resolve_attack,
                   engine.combat._resolve_attack_impl):
        assert "is_must_hit" not in inspect.signature(method).parameters
    assert "is_must_hit" not in engine.combat.calculate_attack_damage(player, opponent)

    with pytest.raises(TypeError):
        engine.combat.resolve_attack(player, opponent, parry=True)
    with pytest.raises(TypeError):
        engine.combat.resolve_attack(player, opponent, is_must_hit=True)


def test_direct_damage_type_classification_is_retained():
    engine, _, _ = _engine()

    assert engine.combat._damage_context_subtype(DamageType.MUST_HIT.value) == "must_hit"


def test_entity_snapshots_drop_retired_speed_and_attack_fields():
    engine, player, _ = _engine()

    snapshot = engine._serialize_entity_full(player)
    retired = {"speed_limit", "current_speed", "attack_count", "attack_power"}
    assert retired.isdisjoint(snapshot)

    # Historical snapshot keys are ignored at the read boundary, not migrated back
    # into the entity or into replacement combat attributes.
    restored = engine._deserialize_entity_full({
        **snapshot, "speed_limit": 4, "current_speed": 3,
        "attack_count": 8, "attack_power": 12,
    })
    assert retired.isdisjoint(restored.__dict__)


def test_activate_resource_priority_uses_the_actual_resource_owner():
    engine, _, opponent = _engine()
    engine.state.duel_turn = "player_side"

    error = engine._phase_error("activate_resource", {
        "name": "测试遗物", "owner_ref": opponent.runtime_id,
    })

    assert error is not None
    assert "当前轮到player_side" in error["error"]
    assert opponent.name in error["error"]


def test_bizhong_does_not_block_active_relic_but_blocks_daowen_in_spell_window():
    engine, player, _ = _engine()
    player.add_status(StatusEffect(name="必中", value=1, remaining_rounds=1,
                                   source="测试"))
    engine.combat._spell_stack.append({"test_window": True})

    assert engine._phase_error("use_relic", {"name": "测试遗物"}) is None
    error = engine._phase_error("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "杀伐",
    })
    assert error is not None
    assert "回合外无法发动道纹" in error["error"]

    cast_error = engine._phase_error("cast", {"actor_ref": "player:0"})
    assert cast_error is not None
    assert "回合外无法发动道纹" in cast_error["error"]


def _give_daowen(entity: Entity, name: str) -> None:
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="", cost_formula="",
               effect_formula=""), x_value=1)


def test_reaction_spell_gate_uses_the_selected_target_duration_snapshot():
    engine, player, opponent = _engine()
    _give_daowen(opponent, "杀伐")
    opponent.spells.append(Spell(
        name="先发制人", required_daowen=["杀伐"],
        trigger_condition=ActionPhase.BEFORE_DAMAGE_TAKEN.value,
        effect_flow="发动杀伐X于攻击者"))
    opponent.add_status(StatusEffect(name="必中", value=1, remaining_rounds=1,
                                     source="测试"))
    sequence = engine.combat.begin_selection_sequence(player, source="test")
    selection = engine.combat.resolve_selection(
        player, opponent, selection_sequence=sequence, source="test")

    assert selection["selection_occurred"] is True
    assert selection["target_has_bizhong"] is True
    assert selection["oot_blocked"] is False
    assert sequence.last_result is selection

    # The response stays blocked for this selection even if the status is later removed.
    opponent.status_effects.clear()
    assert engine.combat._eligible_spell_flows(
        opponent, ActionPhase.BEFORE_DAMAGE_TAKEN.value,
        out_of_turn=True, active=True, selection_sequence=sequence,
        selection_result=selection) == {}

    # A later out-of-turn event after the duration has ended can use the same spell.
    next_selection = engine.combat.resolve_selection(
        player, opponent, selection_sequence=sequence, source="test-after-expiry")
    assert engine.combat._eligible_spell_flows(
        opponent, ActionPhase.BEFORE_DAMAGE_TAKEN.value,
        out_of_turn=True, active=True, selection_sequence=sequence,
        selection_result=next_selection).keys() == {"先发制人"}


def test_automatic_spell_flow_is_not_filtered_by_bizhong():
    engine, player, _ = _engine()
    _give_daowen(player, "封印")
    player.spells.append(Spell(
        name="镇魔印", required_daowen=["封印"],
        trigger_condition=TriggerTiming.SELF_TURN_END.value,
        effect_flow="发动封印X于任意目标", automatic=True))
    player.add_status(StatusEffect(name="必中", value=1, remaining_rounds=1,
                                   source="测试"))

    flows = engine.combat._eligible_spell_flows(
        player, TriggerTiming.SELF_TURN_END.value,
        out_of_turn=True, active=True)

    assert "镇魔印" in flows
