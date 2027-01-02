# 层级：规则层
"""选中账本（SelectionSequence）与法术步骤/栈帧的直接断言（任务清单 202/203）。

- 法术步骤的实际目标选择逐条写入 execution.selection_sequence.results，
  含重复目标、庇护拦截、自目标不入账三种口径；
- 法术栈帧快照（含 selection_sequence）存读往返后，账本逐条一致，
  且实体身份重绑到恢复后的战斗实体表。
"""
from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect
from engine.spell_execution import StepStatus
from tests.test_selection_contract import make_combat


def _give(entity, name):
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=0)


def _two_step_execution(combat, player, target, flow="发动杀伐X于目标→发动杀伐X于目标",
                        requests=None):
    refs = combat._combat_entity_refs()
    execution = combat.build_instant_execution(
        player, flow, target, requests or [{"x": 1}, {"x": 1}], refs)
    results = execution.run_all()
    assert all(r.status in (StepStatus.COMPLETED, StepStatus.SHELTERED)
               for r in results), results
    return execution, results


def test_spell_target_steps_append_entries_to_sequence_results_in_order():
    """两步同目标：账本逐条入账（下标 0/1、同一实体两次选择事件，不去重）。"""
    combat, player, enemy = make_combat()
    player.mana_limit = player.current_mana = 50
    _give(player, "杀伐")
    execution, results = _two_step_execution(combat, player, enemy)

    sequence = execution.selection_sequence
    assert sequence.actor is player
    assert sequence.source == "spell:瞬发法术"
    assert len(sequence.results) == 2
    assert [entry["selection_index"] for entry in sequence.results] == [0, 1]
    assert [entry["target_ref"] for entry in sequence.results] == [
        enemy.runtime_id, enemy.runtime_id]
    assert [entry["actor_ref"] for entry in sequence.results] == [
        player.runtime_id, player.runtime_id]
    assert all(entry["selection_occurred"] and entry["effect_allowed"]
               for entry in sequence.results)
    # attempted / actual 均保留同一实体对象的两次事件（按身份逐条）
    assert sequence.attempted_targets == [enemy, enemy]
    assert sequence.actual_targets == [enemy, enemy]
    assert sequence.was_actually_selected(enemy)
    assert len(sequence.results_for(enemy)) == 2
    # 每步的 StepResult 携带账本中对应位置的那一条
    assert results[0].selection_results == [sequence.results[0]]
    assert results[1].selection_results == [sequence.results[1]]


def test_spell_step_shelter_blocked_attempt_is_recorded_as_blocked():
    """庇护拦截：尝试逐条入账（selection_occurred=True、effect_allowed=False、
    blocked_by=shelter）；第二步因庇护层耗尽正常生效，逐次差异由账本标记区分。"""
    combat, player, enemy = make_combat()
    player.mana_limit = player.current_mana = 50
    _give(player, "杀伐")
    enemy.status_effects.append(StatusEffect(
        name="庇护", value=1, remaining_rounds=3, source="test"))
    execution, results = _two_step_execution(combat, player, enemy)
    assert results[0].status == StepStatus.SHELTERED
    assert results[1].status == StepStatus.COMPLETED
    sequence = execution.selection_sequence
    assert len(sequence.results) == 2
    first, second = sequence.results
    assert first["selection_occurred"] is True
    assert first["effect_allowed"] is False
    assert first["blocked_by"] == "shelter"
    assert second["effect_allowed"] is True
    assert sequence.attempted_targets == [enemy, enemy]
    # 两次选择均已实际发生（selection_occurred）都进入 actual_targets；
    # 只有 effect_allowed 区分庇护拦截那一次（恢复校验亦按 occurred 派生 actual）。
    assert sequence.actual_targets == [enemy, enemy]
    assert sequence.was_actually_selected(enemy)


def test_spell_self_step_does_not_enter_selection_ledger():
    """自目标步骤（role=self）不经账本：账本只含随后目标步骤的一条。"""
    combat, player, enemy = make_combat()
    player.mana_limit = player.current_mana = 50
    _give(player, "杀伐")
    _give(player, "再生")
    execution, results = _two_step_execution(
        combat, player, enemy,
        flow="发动再生X于自身→发动杀伐X于目标")
    sequence = execution.selection_sequence
    assert len(sequence.results) == 1, sequence.results
    assert sequence.results[0]["target_ref"] == enemy.runtime_id
    assert sequence.attempted_targets == [enemy]
    assert sequence.actual_targets == [enemy]
    assert results[0].selection_results == []
    assert results[1].selection_results == [sequence.results[0]]


def test_spell_stack_frame_selection_ledger_round_trips_entry_by_entry(tmp_path):
    """帧快照→恢复：选中账本逐条一致，且实体重绑到恢复后的实体表。"""
    engine = GameEngine(autosave=False, rng_seed=5)
    player = Entity(name="玩家", entity_type="轮回者", blood_limit=100,
                    current_hp=100, mana_limit=50, current_mana=50)
    enemy = Entity(name="敌一", entity_type="怪物", blood_limit=100, current_hp=100)
    _give(player, "杀伐")
    engine.state.player = player
    engine.state.enemies = [enemy]
    engine.state.phase = "in_combat"
    combat = engine.combat

    execution, _ = _two_step_execution(combat, player, enemy)
    original_results = [dict(entry) for entry in execution.selection_sequence.results]
    original_attempted = list(execution.selection_sequence.attempted_targets)
    assert len(original_results) == 2

    combat._spell_stack.append({
        "execution": execution, "caster_side": "player_side",
        "awaiting_side": "opponent_side", "token": "tok-ledger",
        "huangfu_temp_granted": [],
    })
    snapshot = engine._snapshot_combat_runtime()
    frame_snapshot = snapshot["spell_stack"][0]
    assert frame_snapshot["token"] == "tok-ledger"
    assert frame_snapshot["selection_sequence"]["results"] == original_results
    assert frame_snapshot["selection_sequence"]["attempted_target_refs"] == [
        ("enemy", 0), ("enemy", 0)]

    combat._spell_stack = []
    engine._restore_combat_runtime(snapshot)

    assert len(combat._spell_stack) == 1
    restored_frame = combat._spell_stack[0]
    assert restored_frame["token"] == "tok-ledger"
    restored_sequence = restored_frame["execution"].selection_sequence
    # 账本内容逐条一致（dict 全等），身份重绑到当前实体对象
    assert restored_sequence.results == original_results
    assert restored_sequence.actor is player
    assert all(actual is expected for actual, expected in zip(
        restored_sequence.attempted_targets, original_attempted))
    assert all(actual is expected for actual, expected in zip(
        restored_sequence.actual_targets, original_attempted))
    assert restored_sequence.source == execution.selection_sequence.source
