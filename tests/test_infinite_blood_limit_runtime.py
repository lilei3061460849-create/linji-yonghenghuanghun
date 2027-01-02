# 层级：规则层
"""增殖的生效血限必须真为∞；不能用有限基础账本/999伪装为其上限。"""
import math
from engine.daowen import DaoWenEngine
from engine.models import StatusEffect
from tests.test_daowen_wiring import _engine,_give,_monster
from tests.setup_support import hand_priority_to_player


def setup(suffix):
    e=_engine('infinite_limit_'+suffix);p=e.state.player
    _monster(e,'靶',hp=100)
    hand_priority_to_player(e)
    p.add_status(StatusEffect('无限血限',3,value=1,source='增殖'))
    return e,p


def test_real_infinite_constraint_is_not_finite_base_after_clamp():
    e,p=setup('clamp');base=p.blood_limit
    assert math.isinf(p.effective_blood_limit())
    e.state.apply_heal(p,5000)
    hp=p.current_hp
    assert hp>base
    e.combat.clamp_immortal_body(p)
    assert p.current_hp==hp
    assert p.to_dict()['blood_limit']=='∞'


def test_finite_aging_can_exceed_base_without_clamping_life_under_infinite_limit():
    e,p=setup('aging');hp=p.current_hp
    assert e.combat.validate_numeric_cost(p,'衰老',10000)
    e.combat.pay_numeric_cost(p,'衰老',10000)
    assert math.isinf(p.effective_blood_limit()) and p.current_hp==hp and p.is_alive
    assert p.blood_limit==0  # 保留既有基础账本语义，不把它冒充当前∞约束。


def test_generic_blood_limit_delta_does_not_turn_infinite_limit_into_finite_hp_cap():
    e,p=setup('delta');e.state.apply_heal(p,3000);hp=p.current_hp
    e.combat._apply_blood_limit_change(p,-20,'probe','debuff')
    assert p.current_hp==hp and math.isinf(p.effective_blood_limit())


def test_unknown_calculator_state_has_no_999_finite_substitute_for_infinity():
    # 第2批§5甲：折年改属性点 X——不依赖血限，calc 不再有 cost_blood_limit 键，
    # 无状态（未知上限）下同样只按声明支付，不以有限血限冒充∞。
    calc=DaoWenEngine.resolve('折年',1000)
    assert calc['cost_attribute_points']==1000 and 'cost_blood_limit' not in calc


def test_real_spell_aging_supply_respects_current_infinite_limit():
    e,p=setup('spell');_give(p,'折年');hp=p.current_hp
    e.state.attribute_points=2000  # 折年改属性点（§5甲）：足额支付1000后应正常完成
    execution=e.combat.build_instant_execution(p,'发动折年X于自身',p,
        [{'x':1000}],e.combat._combat_entity_refs())
    execution.run_all()
    assert execution.results[0].execution is not None
    assert p.current_hp==hp and p.is_alive and math.isinf(p.effective_blood_limit())
