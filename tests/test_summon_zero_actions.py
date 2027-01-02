# 层级：规则层
"""Q05：先天【召唤】占 1 出手，与其他道纹一致受出手预算约束。"""
from __future__ import annotations

from engine.models import DaoWen, DaoWenInstance, StatusEffect
from tests.test_resource_daowen import _engine, _give


def _summon_ready():
    e, p, m1, m2 = _engine()
    p.mana_limit = p.current_mana = 100
    p.dao_wen["召唤"] = DaoWenInstance(
        DaoWen(name="召唤", formula="", cost_type="消耗", cost_formula="2*X", effect_formula=""),
        x_value=0, x_free=True)
    return e, p, m1, m2


def test_summon_consumes_one_action_and_repeats_after_budget_refresh():
    e, p, _m1, _m2 = _summon_ready()
    # Q05：出手预算用尽时召唤同其他道纹一样被拒。
    p.actions_used_this_round = 1
    blocked = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 1,
        "creation_mana_limit": 0, "trigger_spell_choices": {},
    })
    assert not blocked.get("success") and "本回合出手已用完" in blocked["error"]
    assert e.state.temp_friends == [] and p.current_mana == 100

    p.actions_used_this_round = 0
    r1 = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 1,
        "creation_mana_limit": 0, "trigger_spell_choices": {},
    })
    assert r1.get("success"), r1
    assert len(e.state.temp_friends) == 1
    assert p.actions_used_this_round == 1  # 召唤占 1 出手
    assert p.current_mana == 98

    # 预算刷新后可重复召唤（正文：每次各付一次代价）。
    p.actions_used_this_round = 0
    e.state.turn_side = "player_side"
    r2 = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 2,
        "creation_mana_limit": 1, "trigger_spell_choices": {},
    })
    assert r2.get("success"), r2
    assert len(e.state.temp_friends) == 2
    assert (e.state.temp_friends[1].mana_limit, e.state.temp_friends[1].blood_limit) == (1, 0)
    assert p.actions_used_this_round == 1
    assert p.current_mana == 94


def test_summon_on_enemy_side_consumes_one_action():
    e, _p, m1, _m2 = _summon_ready()
    m1.dao_wen["召唤"] = DaoWenInstance(
        DaoWen(name="召唤", formula="", cost_type="消耗", cost_formula="2*X", effect_formula=""),
        x_value=0, x_free=True)
    m1.mana_limit = m1.current_mana = 50
    m1.actions_used_this_round = e.combat.single_round_action_count(m1) - 1
    e.state.turn_side = "opponent_side"
    ref = next(ref for ref, ent in e.combat._combat_entity_refs().items() if ent is m1)
    before = len(e.state.enemies)
    r = e.execute_action("use_daowen", {
        "actor_ref": ref, "daowen_name": "召唤", "x": 2,
        "creation_mana_limit": 1, "trigger_spell_choices": {},
    })
    assert r.get("success"), r
    assert len(e.state.enemies) == before + 1
    assert m1.actions_used_this_round == e.combat.single_round_action_count(m1)  # 恰好填满预算


def test_other_daowen_still_blocked_when_actions_used_up():
    e, p, _m1, _m2 = _summon_ready()
    _give(p, "杀伐")
    p.actions_used_this_round = 1
    r = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "杀伐", "x": 1,
        "target_ref": "enemy:0", "trigger_spell_choices": {},
    })
    assert not r.get("success")
    assert "本回合出手已用完" in r["error"]


def test_summon_with_chizhi_penalty_still_respects_budget():
    e, p, _m1, _m2 = _summon_ready()
    p.add_status(StatusEffect("迟滞", remaining_rounds=2, value=1))
    p.actions_used_this_round = 1
    r = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 1,
        "creation_mana_limit": 0, "trigger_spell_choices": {},
    })
    assert not r.get("success"), r
    assert e.state.temp_friends == []

    # 迟滞下召唤需 1（召唤）+1（迟滞）=2 点预算，基础预算 1 不足 → 拒绝。
    p.actions_used_this_round = 0
    p.current_mana = 100
    r2 = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 1,
        "creation_mana_limit": 0, "trigger_spell_choices": {},
    })
    assert not r2.get("success") and "需2次" in r2["error"], r2
    assert e.state.temp_friends == []
    # 迟滞解除后恢复正常：占 1 出手。
    p.status_effects = [s for s in p.status_effects if s.name != "迟滞"]
    r3 = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 1,
        "creation_mana_limit": 0, "trigger_spell_choices": {},
    })
    assert r3.get("success"), r3
    assert p.actions_used_this_round == 1
