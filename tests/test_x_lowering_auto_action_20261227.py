# 层级：规则层
"""2026-12-27 第三节守护：目标不足X自动降X（主动/法术/怪物三路同一口径）、
自动触发按道纹声明的 action_cost 支付出手（不足跳步）。

- 目标不足X → X降到实际数，按降后X付代价；降0不发动、零支付。
- 含招魂（用户裁定无例外）。
- 自动触发只付声明值（【聚能】2X/【召唤】1），基础1手是主动才付的。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.models import Entity  # noqa: E402
from engine.spell_dsl import ActionStep  # noqa: E402
from tests.setup_support import hand_priority_to_player  # noqa: E402
from tests.test_daowen_wiring import _engine, _give, _monster  # noqa: E402

import pytest
pytestmark = pytest.mark.usefixtures("roomy_death_pages")


def _ref(e, ent):
    return next(ref for ref, x in e.combat._combat_entity_refs().items() if x is ent)


# ---------------------------------------------------------------------------
# 主动路降X
# ---------------------------------------------------------------------------

def test_active_ganran_lowers_x_to_candidate_count_and_pays_lowered_cost():
    e = _engine("lower_ganran")
    p = e.state.player
    _give(p, "感染")
    m = _monster(e, "靶怪")
    _give(m, "杀伐")
    _give(m, "不死")  # 恰2种可感染（外加初始阴阳则3种，见下行收口）
    m.dao_wen.pop("阴阳", None)
    hand_priority_to_player(e)
    mut0 = p.mutation_count
    r = e.execute_action("use_daowen", {"daowen_name": "感染", "x": 5,
                                        "target_ref": _ref(e, m)})
    assert r["success"], r
    assert r["calculation"]["x"] == 2, r["calculation"]
    assert p.mutation_count == mut0 + 4, "异变代价按降后X=2付2X=4（不是10）"
    assert "杀伐" not in m.dao_wen and "不死" not in m.dao_wen
    assert "感染" in m.dao_wen


def test_active_ganran_zero_candidates_skips_zero_payment():
    e = _engine("lower_ganran0")
    p = e.state.player
    _give(p, "感染")
    m = _monster(e, "空怪")
    m.dao_wen.clear()
    hand_priority_to_player(e)
    mut0, used0 = p.mutation_count, p.actions_used_this_round
    r = e.execute_action("use_daowen", {"daowen_name": "感染", "x": 3,
                                        "target_ref": _ref(e, m)})
    assert r["success"] and r.get("skipped"), r
    assert r["result"]["x"] == 0
    assert p.mutation_count == mut0 and p.actions_used_this_round == used0


def test_active_zhaohun_lowers_to_corpse_count_including_no_exceptions():
    e = _engine("lower_zhaohun")
    p = e.state.player
    _give(p, "招魂")
    hand_priority_to_player(e)
    # 无尸体 → 降0不发动、零支付
    mana0, used0 = p.current_mana, p.actions_used_this_round
    r0 = e.execute_action("use_daowen", {"daowen_name": "招魂", "x": 2})
    assert r0["success"] and r0.get("skipped"), r0
    assert p.current_mana == mana0 and p.actions_used_this_round == used0
    # 1具尸体、声明X=3 → 降1，只付2法力，唤回1个12生命造物
    corpse = Entity(name="亡者", entity_type="怪物", blood_limit=50, current_hp=0)
    e.state.dead_monsters.append(corpse)
    r = e.execute_action("use_daowen", {"daowen_name": "招魂", "x": 3})
    assert r["success"], r
    assert r["calculation"]["x"] == 1
    assert p.current_mana == mana0 - 2
    revived = [t for t in e.state.temp_friends if t.name.startswith("亡者")]
    assert len(revived) == 1 and revived[0].current_hp == 12


def test_active_jieshi_no_corpse_skips_zero_payment():
    e = _engine("lower_jieshi0")
    p = e.state.player
    _give(p, "借尸")
    m = _monster(e, "靶怪")
    hand_priority_to_player(e)
    mana0, used0 = p.current_mana, p.actions_used_this_round
    r = e.execute_action("use_daowen", {"daowen_name": "借尸", "x": 3,
                                        "target_ref": _ref(e, m)})
    assert r["success"] and r.get("skipped"), r
    assert p.current_mana == mana0 and p.actions_used_this_round == used0


def test_active_yuanchu_lowers_to_unowned_count():
    e = _engine("lower_yuanchu")
    p = e.state.player
    _give(p, "原初")
    m = _monster(e, "靶怪")
    m.dao_wen.clear()
    _give(m, "不死")
    _give(m, "迟滞")  # 玩家没有的恰2种（阴阳在玩家处，不算候选）
    hand_priority_to_player(e)
    mut0 = p.mutation_count
    r = e.execute_action("use_daowen", {"daowen_name": "原初", "x": 5,
                                        "target_ref": _ref(e, m)})
    assert r["success"], r
    assert r["calculation"]["x"] == 2
    assert p.mutation_count == mut0 + 10, "异变5X按降后X=2付10"
    assert "不死" in p.dao_wen and "迟滞" in p.dao_wen


# ---------------------------------------------------------------------------
# 法术单步降X（统一核心）
# ---------------------------------------------------------------------------

def test_spell_step_lowers_ganran_and_zero_skips():
    e = _engine("lower_spell")
    p = e.state.player
    _give(p, "感染")
    m = _monster(e, "靶怪")
    m.dao_wen.clear()
    _give(m, "杀伐")
    _give(m, "不死")
    hand_priority_to_player(e)
    refs = e.combat._combat_entity_refs()
    mut0 = p.mutation_count
    res = e.combat._execute_single_daowen_step(
        definition=None, step=ActionStep(daowen="感染", target="any"),
        entry={"x": 5, "target_ref": _ref(e, m)},
        caster=p, attacker=None, refs=refs)
    assert res.status.value == "completed", res.to_log()
    assert res.x == 2
    assert p.mutation_count == mut0 + 4

    # 降0：目标无可感染道纹 → SKIPPED、零支付、不中断后续
    m2 = _monster(e, "空怪")
    m2.dao_wen.clear()
    refs = e.combat._combat_entity_refs()
    res2 = e.combat._execute_single_daowen_step(
        definition=None, step=ActionStep(daowen="感染", target="any"),
        entry={"x": 3, "target_ref": _ref(e, m2)},
        caster=p, attacker=None, refs=refs)
    assert res2.status.value == "skipped" and res2.x == 0
    assert p.mutation_count == mut0 + 4


# ---------------------------------------------------------------------------
# 自动触发声明出手支付
# ---------------------------------------------------------------------------

def test_auto_step_pays_declared_action_cost_only():
    e = _engine("auto_juneng")
    p = e.state.player
    _give(p, "聚能")
    hand_priority_to_player(e)
    refs = e.combat._combat_entity_refs()
    p.current_mana = 10
    used0 = p.actions_used_this_round
    res = e.combat._execute_single_daowen_step(
        definition=None, step=ActionStep(daowen="聚能", target="self"),
        entry={"x": 2, "target_ref": "player:0"},
        caster=p, attacker=None, refs=refs,
        charge_declared_action_cost=True)
    assert res.status.value == "completed", res.to_log()
    assert p.actions_used_this_round == used0 + 4, "自动步付声明的2X=4手，不付基础1手"
    assert p.current_mana > 10


def test_auto_step_insufficient_action_skips_zero_payment():
    e = _engine("auto_juneng_skip")
    p = e.state.player
    _give(p, "聚能")
    hand_priority_to_player(e)
    refs = e.combat._combat_entity_refs()
    budget = e.combat.single_round_action_count(p)
    p.actions_used_this_round = budget - 1  # 只剩1手，聚能1需2手
    p.current_mana = 10
    res = e.combat._execute_single_daowen_step(
        definition=None, step=ActionStep(daowen="聚能", target="self"),
        entry={"x": 1, "target_ref": "player:0"},
        caster=p, attacker=None, refs=refs,
        charge_declared_action_cost=True)
    assert res.status.value == "skipped", res.to_log()
    assert res.reason.value == "action_insufficient"
    assert p.actions_used_this_round == budget - 1
    assert p.current_mana == 10, "跳步零支付：法力不动"


def test_auto_step_without_declaration_pays_no_action():
    e = _engine("auto_labels")
    p = e.state.player
    _give(p, "杀伐")
    m = _monster(e, "靶怪")
    hand_priority_to_player(e)
    refs = e.combat._combat_entity_refs()
    used0 = p.actions_used_this_round
    hp0 = m.current_hp
    res = e.combat._execute_single_daowen_step(
        definition=None, step=ActionStep(daowen="杀伐", target="any"),
        entry={"x": 1, "target_ref": _ref(e, m)},
        caster=p, attacker=None, refs=refs,
        charge_declared_action_cost=True)
    assert res.status.value == "completed", res.to_log()
    assert p.actions_used_this_round == used0, "无声明action_cost的道纹自动步不付出手"
    assert m.current_hp < hp0


def test_monster_choice_lowers_ganran():
    e = _engine("lower_monster")
    p = e.state.player
    m = _monster(e, "施法怪")
    m.dao_wen.clear()
    _give(m, "感染")
    m.dao_wen["感染"].x_value = 5  # 固定面板X=5
    m.mana_limit = 50
    m.current_mana = 50
    # 玩家恰2种可感染候选
    p.dao_wen.clear()
    _give(p, "杀伐")
    _give(p, "不死")
    refs = e.combat._combat_entity_refs()
    mut0 = m.mutation_count
    result = e.combat._resolve_monster_daowen_choice(
        m, {"name": "感染", "target_ref": _ref(e, p)}, refs, set(), {})
    assert "daowen_skipped" not in result, result
    assert m.mutation_count == mut0 + 4, "怪物路同样降X：异变2×2=4"
    assert "杀伐" not in p.dao_wen and "感染" in p.dao_wen


def test_monster_attribute_point_overdraft_with_explicit_choices():
    """第三节：只有属性点代价可透支、逐点选扣面板或记负债（怪物路同口径）。"""
    e = _engine("monster_overdraft")
    m = _monster(e, "施法怪")
    m.dao_wen.clear()
    _give(m, "豪夺")
    m.dao_wen["豪夺"].x_value = 1
    m.attribute_points = 2  # 豪夺1需5点属性点，缺口3
    m.fake_attribute_points = 0
    refs = e.combat._combat_entity_refs()

    # 不给逐点选择 → 付不起跳过、零扣费。
    skipped = e.combat._resolve_monster_daowen_choice(
        m, {"name": "豪夺", "target_ref": "player:0"}, refs, set(), {})
    assert skipped.get("daowen_skipped") == "豪夺", skipped
    assert m.attribute_points == 2

    # 给出恰好缺口的逐点选择（3点记负债）→ 支付成立、不再被跳过。
    result = e.combat._resolve_monster_daowen_choice(
        m, {"name": "豪夺", "target_ref": "player:0",
            "attribute_point_choices": ["负债", "负债", "负债"]},
        refs, set(), {})
    assert "daowen_skipped" not in result, result
    assert not result.get("error"), result
    assert m.attribute_points == -3, "先付2点真池，缺口3点记负债"
