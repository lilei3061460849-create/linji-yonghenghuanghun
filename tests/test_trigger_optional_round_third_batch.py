# 层级：规则层
"""第三批§2：触发可选（持有者可不发）+ 对手指定第几轮响应。

- 触发可选：trigger_spell_choices 提交 {"use": False} 即放弃本次触发，
  窗口照常打开、施法步骤照常结算，反应法术不发动。
- 指定轮次：decision 的 "round"=N 表示只在循环第 N 轮（iteration=N）的
  窗口响应；其余轮次跳过该法术（选择保留到指定轮次）。
"""
from engine.models import Spell
from tests.test_spell_executor_semantics import _cast, _give, _state


def _enemy_reaction(combat, player, enemy):
    _give(enemy, "坠落", "杀伐", "连击")
    enemy.mana_limit = enemy.current_mana = 20
    enemy.spells.append(Spell(
        name="咎由自取", required_daowen=["坠落", "杀伐", "连击"],
        trigger_condition="目标发动道纹前",
        effect_flow="目标发动道纹前→发动坠落X于目标"))
    prepared = combat.prepare_daowen_trigger_spells(player)
    ref = next(iter(prepared))
    steps = [{"x": 1, "target_ref": s["target_ref"]}
             for s in prepared[ref][0]["steps"]]
    return ref, steps


def _reaction_logs(execution):
    return [lg for r in execution.results
            for lg in (r.trigger_spell_logs or [])
            if lg.get("spell") == "咎由自取"]


def test_trigger_choice_use_false_declines_reaction():
    state, combat, player, enemy = _state(mana=20)
    _give(player, "杀伐")
    ref, steps = _enemy_reaction(combat, player, enemy)
    choices = {ref: {"咎由自取": {"use": False}}}
    execution = _cast(combat, player, enemy, "发动杀伐X于目标",
                      [{"x": 1, "trigger_spell_choices": choices}], target=enemy)
    assert execution.results[0].status.name == "COMPLETED"
    assert _reaction_logs(execution) == []


def test_trigger_choice_use_true_fires_reaction():
    state, combat, player, enemy = _state(mana=20)
    _give(player, "杀伐")
    ref, steps = _enemy_reaction(combat, player, enemy)
    choices = {ref: {"咎由自取": {"use": True, "steps": steps}}}
    execution = _cast(combat, player, enemy, "发动杀伐X于目标",
                      [{"x": 1, "trigger_spell_choices": choices}], target=enemy)
    assert _reaction_logs(execution), execution.results[0].trigger_spell_logs


def test_trigger_choice_round_fires_only_on_specified_iteration():
    state, combat, player, enemy = _state(mana=20)
    _give(player, "杀伐")
    ref, steps = _enemy_reaction(combat, player, enemy)
    choices = {ref: {"咎由自取": {"use": True, "steps": steps, "round": 2}}}
    execution = _cast(
        combat, player, enemy, "发动杀伐X于目标→循环3次",
        [{"x": 1, "trigger_spell_choices": choices}], target=enemy)
    assert [r.iteration for r in execution.results] == [1, 2, 3]
    per_round = [
        [lg for lg in (r.trigger_spell_logs or []) if lg.get("spell") == "咎由自取"]
        for r in execution.results
    ]
    assert per_round[0] == [] and per_round[1] and per_round[2] == []


def test_trigger_choice_round_must_be_positive_int():
    state, combat, player, enemy = _state(mana=20)
    _give(player, "杀伐")
    ref, steps = _enemy_reaction(combat, player, enemy)
    choices = {ref: {"咎由自取": {"use": True, "steps": steps, "round": 0}}}
    execution = _cast(combat, player, enemy, "发动杀伐X于目标",
                      [{"x": 1, "trigger_spell_choices": choices}], target=enemy)
    assert execution.results[0].reason.value == "trigger_choices_invalid"
