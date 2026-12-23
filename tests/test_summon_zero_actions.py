"""②：先天【召唤】基础 0 出手，不被通用“本回合出手已用完”预检拦截。"""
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


def test_summon_succeeds_after_actions_used_up_and_repeats():
    e, p, _m1, _m2 = _summon_ready()
    p.actions_used_this_round = 1  # 基础预算 1 已用尽
    r1 = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 1,
        "creation_mana_limit": 0, "trigger_spell_choices": {},
    })
    assert r1.get("success"), r1
    assert len(e.state.temp_friends) == 1
    assert p.actions_used_this_round == 1  # 0 出手道纹不增加已用出手
    assert p.current_mana == 98

    # 正文：每场战斗可重复召唤，每次各付一次代价。
    r2 = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 2,
        "creation_mana_limit": 1, "trigger_spell_choices": {},
    })
    assert r2.get("success"), r2
    assert len(e.state.temp_friends) == 2
    assert (e.state.temp_friends[1].mana_limit, e.state.temp_friends[1].blood_limit) == (1, 0)
    assert p.actions_used_this_round == 1
    assert p.current_mana == 94


def test_summon_on_enemy_side_after_actions_used_up():
    e, _p, m1, _m2 = _summon_ready()
    m1.dao_wen["召唤"] = DaoWenInstance(
        DaoWen(name="召唤", formula="", cost_type="消耗", cost_formula="2*X", effect_formula=""),
        x_value=0, x_free=True)
    m1.mana_limit = m1.current_mana = 50
    m1.actions_used_this_round = e.combat.single_round_action_count(m1)
    e.state.duel_turn = "opponent_side"
    ref = next(ref for ref, ent in e.combat._combat_entity_refs().items() if ent is m1)
    before = len(e.state.enemies)
    r = e.execute_action("use_daowen", {
        "actor_ref": ref, "daowen_name": "召唤", "x": 2,
        "creation_mana_limit": 1, "trigger_spell_choices": {},
    })
    assert r.get("success"), r
    assert len(e.state.enemies) == before + 1
    assert m1.actions_used_this_round == e.combat.single_round_action_count(m1)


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

    # 未用普通出手（剩 1 点）时，迟滞 +1 成本恰好用掉 1 点预算，可以发动并计 1。
    p.actions_used_this_round = 0
    p.current_mana = 100
    r2 = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "召唤", "x": 1,
        "creation_mana_limit": 0, "trigger_spell_choices": {},
    })
    assert r2.get("success"), r2
    assert p.actions_used_this_round == 1
