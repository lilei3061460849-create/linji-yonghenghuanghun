# 层级：实现层
import pytest

from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import Entity, GameState, StatusEffect


def make_combat():
    player = Entity(name="玩家", entity_type="轮回者", blood_limit=100, current_hp=100)
    enemy = Entity(name="敌人", entity_type="怪物", blood_limit=100, current_hp=100)
    state = GameState(player=player, enemies=[enemy])
    combat = CombatEngine(state, DiceEngine(seed=1))
    return combat, player, enemy


def test_ordered_selection_sequence_preserves_repeated_actual_targets():
    combat, player, enemy = make_combat()
    sequence = combat.resolve_selection_sequence(
        player, [enemy, enemy, player], source="test")
    results = sequence.results
    assert len(sequence.actual_targets) == 3
    assert all(actual is expected for actual, expected in zip(
        sequence.actual_targets, [enemy, enemy, player]))
    assert [entry["target_ref"] for entry in results] == [
        enemy.runtime_id, enemy.runtime_id, player.runtime_id]
    assert [entry["selection_index"] for entry in results] == [0, 1, 2]
    assert all(entry["selection_occurred"] and entry["effect_allowed"]
               for entry in results)


def test_selection_validates_submitted_order_by_entity_identity():
    combat, player, enemy = make_combat()
    other = Entity(name="旁观者", entity_type="怪物", blood_limit=100, current_hp=100)
    sequence = combat.begin_selection_sequence(
        player, source="test", expected_targets=[other])
    with pytest.raises(ValueError, match="顺序错位"):
        sequence.select(enemy)


def test_selection_records_target_before_shelter_blocks_effect():
    combat, player, enemy = make_combat()
    enemy.status_effects.append(StatusEffect(
        name="庇护", value=1, remaining_rounds=1, source="test"))
    result = combat.resolve_selection_sequence(player, [enemy]).results[0]
    assert result["selected"] is False
    assert result["selection_occurred"] is True
    assert result["effect_allowed"] is False
    assert result["blocked_by"] == "shelter"


def test_out_of_turn_daowen_gate_exempts_other_actions_and_automatic_effects():
    combat, player, enemy = make_combat()
    enemy.status_effects.append(StatusEffect(
        name="必中", value=1, remaining_rounds=2, source="test"))
    assert combat.out_of_turn_active_action_blocked(
        enemy, out_of_turn=True, action_kind="use_daowen")
    assert combat.out_of_turn_active_action_blocked(
        enemy, out_of_turn=True, action_kind="reaction_spell")
    assert not combat.out_of_turn_active_action_blocked(
        enemy, out_of_turn=True, action_kind="use_relic")
    selected = combat.resolve_selection_sequence(player, [enemy]).results[0]
    assert selected["target_has_bizhong"] is True
    assert selected["bizhong_consumed"] is False
    assert selected["oot_blocked"] is False
    assert not combat.out_of_turn_active_action_blocked(
        enemy, out_of_turn=True, automatic=True, action_kind="reaction_spell")
    assert not combat.out_of_turn_active_action_blocked(
        enemy, out_of_turn=False, action_kind="use_daowen")


def test_noncombat_candidate_is_not_recorded_as_an_actual_selection():
    combat, player, enemy = make_combat()
    enemy.in_combat = False
    sequence = combat.resolve_selection_sequence(player, [enemy])
    assert sequence.results[0]["selection_occurred"] is False
    assert sequence.actual_targets == []
