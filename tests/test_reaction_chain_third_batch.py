# 层级：规则层
"""第三批§2：删除反应屏蔽——事件型法术步骤同样开放「目标发动道纹前」窗口。

- A 循环中 B 的反应可使 A 下一步失败（命零后循环中断）。
- 嵌套链：B 的反应步骤再开窗，A 预提交的选择可以响应（A→B→A 连锁合法）。
- 事件型步骤未提交嵌套选择时默认放弃，不中断该步（不靠屏蔽、靠默认拒绝）。
"""
from engine.models import Spell
from tests.test_spell_executor_semantics import _cast, _give, _state


def _spell(name, flow):
    return Spell(name=name, required_daowen=["杀伐"],
                 trigger_condition="目标发动道纹前", effect_flow=flow)


def _prepared_steps(combat, actor, holder_name, spell_name):
    prepared = combat.prepare_daowen_trigger_spells(actor)
    refs = combat._combat_entity_refs()
    for ref, schemas in prepared.items():
        holder = refs[ref]
        if getattr(holder, "name", "") != holder_name:
            continue
        for schema in schemas:
            if schema["spell_name"] == spell_name:
                return ref, [{"x": 1, "target_ref": s["target_ref"]}
                             for s in schema["steps"]]
    raise AssertionError(f"未找到 {holder_name} 的 {spell_name} 准备选项: {prepared}")


def test_b_reaction_during_a_loop_makes_next_step_fail():
    state, combat, player, enemy = _state(mana=20)
    _give(player, "杀伐")
    _give(enemy, "穿梭")
    enemy.mana_limit = enemy.current_mana = 20
    enemy.spells.append(Spell(
        name="反制", required_daowen=["穿梭"],
        trigger_condition="目标发动道纹前",
        effect_flow="发动穿梭X于攻击者"))
    ref, steps = _prepared_steps(combat, player, enemy.name, "反制")
    choices = {ref: {"反制": {"use": True, "steps": steps}}}
    execution = _cast(
        combat, player, enemy, "发动杀伐X于目标→循环3次",
        [{"x": 1, "trigger_spell_choices": choices}], target=enemy)
    # B 在第 1 轮窗口把 A【穿梭】暂离：A 本步以 caster_unavailable 中断，循环不再继续。
    assert state.is_sealed_away(player) or player.is_departed
    assert execution.results[0].status.name == "INTERRUPTED"
    assert execution.results[0].reason.value == "caster_unavailable"
    assert any(lg.get("spell") == "反制"
               for lg in (execution.results[0].trigger_spell_logs or []))
    assert len(execution.results) == 1


def test_nested_window_during_b_reaction_step_can_fire_a_reaction():
    state, combat, player, enemy = _state(mana=20)
    _give(player, "杀伐")
    _give(enemy, "杀伐")
    enemy.mana_limit = enemy.current_mana = 20
    enemy.spells.append(_spell("逆袭", "发动杀伐X于攻击者"))
    player.spells.append(_spell("反击", "发动杀伐X于攻击者"))
    # 外层：B 对 A 的杀伐窗口响应；B 的决策步骤里预提交 A 的嵌套响应「反击」。
    ref_b, steps_b = _prepared_steps(combat, player, enemy.name, "逆袭")
    ref_a, steps_a = _prepared_steps(combat, enemy, player.name, "反击")
    steps_b[0]["trigger_spell_choices"] = {
        ref_a: {"反击": {"use": True, "steps": steps_a}}}
    choices = {ref_b: {"逆袭": {"use": True, "steps": steps_b}}}
    execution = _cast(combat, player, enemy, "发动杀伐X于目标",
                      [{"x": 1, "trigger_spell_choices": choices}], target=enemy)
    logs = execution.results[0].trigger_spell_logs or []
    assert any(lg.get("spell") == "逆袭" for lg in logs), logs
    # 嵌套窗口里 A 的「反击」在 B 的反应步骤期间发动并命中 B
    # （嵌套日志挂在 B 步的 trigger_spell_logs 里，递归收集）。
    assert "反击" in _all_spell_names(logs), logs
    assert enemy.current_hp < 100


def _all_spell_names(logs):
    names = []
    for lg in logs or []:
        if lg.get("spell"):
            names.append(lg["spell"])
        names += _all_spell_names(lg.get("trigger_spell_logs"))
    return names


def test_event_step_without_nested_choices_declines_by_default():
    state, combat, player, enemy = _state(player_hp=60, mana=20)
    _give(player, "杀伐")
    _give(enemy, "杀伐")
    enemy.mana_limit = enemy.current_mana = 20
    enemy.spells.append(Spell(
        name="逆袭", required_daowen=["杀伐"],
        trigger_condition="目标发动道纹前",
        effect_flow="发动杀伐X于攻击者"))
    player.spells.append(Spell(
        name="反击", required_daowen=["杀伐"], trigger_condition="失去生命后",
        effect_flow="发动杀伐X于攻击者"))
    refs = combat._combat_entity_refs()
    logs = combat._resolve_spell_reactions(
        "失去生命后", player, enemy,
        {"反击": {"use": True, "steps": [{"x": 1, "target_ref": "enemy:0"}]}}, refs)
    fired = [lg for lg in logs if lg.get("spell") == "反击" and lg.get("execution")]
    assert fired, logs
    # 事件型步骤已开窗，但敌方未提交嵌套选择 → 默认放弃：不中断该步、不触发逆袭。
    assert "逆袭" not in _all_spell_names(logs), logs
    assert enemy.current_hp == 99
