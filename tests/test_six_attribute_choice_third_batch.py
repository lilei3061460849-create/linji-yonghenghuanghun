# 层级：规则层
"""第三批§6：属性点支付逐点选择 + 负债通用当场检查。

逐点选择（不足时）：支付属性点额度（真＋假）不足部分，逐点指定去向——
  "血限" 扣血限面板1点、"法限" 扣法限面板1点、"负债" 记负债（余额-1）。
选择在任何扣款前全量校验（长度/令牌/面板余量），不合法整笔拒绝、零扣费。
假属性点代价不可转（仍只能由假池承担）。

通用负债检查：余额 < -⌈血限÷6+法限×2⌉ 时当场按还债口径结算——
挂在属性点支付后、血限/法限面板削减后（`_apply_blood_limit_change` 与
数值支付路径），不限回终结算点；怪物转还债绑定、其余角色吞噬离场。
"""
from engine.enums import EffectPolarity
from tests.test_spell_executor_semantics import _cast, _give, _state


def _set_panel(entity, blood, mana):
    entity.blood_limit = blood
    entity.mana_limit = mana
    entity.current_hp = blood
    entity.current_mana = mana


def test_shortfall_points_allocated_to_panels():
    _s, combat, player, enemy = _state()
    combat.state.attribute_points = 3
    combat.state.fake_attribute_points = 0
    calc = {"cost_attribute_points": 5}
    err = combat.pay_daowen_attribute_point_cost(
        player, "买命", calc, 5, attribute_point_choices=["血限", "法限"])
    assert err is None
    assert combat.state.attribute_points == 0
    assert player.blood_limit == 99 and player.current_hp == 99
    assert player.mana_limit == 99


def test_shortfall_points_recorded_as_debt_within_limit():
    _s, combat, player, enemy = _state()
    _set_panel(player, blood=30, mana=10)  # 负债上限25
    combat.state.attribute_points = 0
    combat.state.fake_attribute_points = 0
    calc = {"cost_attribute_points": 3}
    err = combat.pay_daowen_attribute_point_cost(
        player, "买命", calc, 3, attribute_point_choices=["负债"] * 3)
    assert err is None
    assert combat.state.attribute_points == -3
    assert player.is_alive and not player.is_departed
    assert "_debt_result" not in calc


def test_debt_allocation_beyond_limit_dies_at_payment():
    _s, combat, player, enemy = _state()
    _set_panel(player, blood=30, mana=10)  # 负债上限25
    combat.state.attribute_points = 0
    combat.state.fake_attribute_points = 0
    calc = {"cost_attribute_points": 30}
    err = combat.pay_daowen_attribute_point_cost(
        player, "买命", calc, 30, attribute_point_choices=["负债"] * 30)
    assert err is None
    assert calc.get("_debt_result", {}).get("type") == "debt_death"
    assert player.is_departed and player.departure_reason == "还债"
    assert not player.is_alive


def test_panel_cuts_shrinking_limit_below_debt_trigger_death():
    _s, combat, player, enemy = _state()
    _set_panel(player, blood=30, mana=10)  # 负债上限25，余额-20尚存活
    combat.state.attribute_points = -20
    combat.state.fake_attribute_points = 0
    calc = {"cost_attribute_points": 3}
    # 法限10→7 使上限降为 ⌈5+14⌉=19，余额-20 跌破 → 当场还债
    err = combat.pay_daowen_attribute_point_cost(
        player, "买命", calc, 3, attribute_point_choices=["法限"] * 3)
    assert err is None
    assert calc.get("_debt_result", {}).get("type") == "debt_death"
    assert player.departure_reason == "还债" and not player.is_alive


def test_choices_length_mismatch_rejected_without_deduction():
    _s, combat, player, enemy = _state()
    combat.state.attribute_points = 3
    calc = {"cost_attribute_points": 5}
    err = combat.pay_daowen_attribute_point_cost(
        player, "买命", calc, 5, attribute_point_choices=["血限"])
    assert err
    assert combat.state.attribute_points == 3
    assert player.blood_limit == 100 and player.mana_limit == 100


def test_choices_when_sufficient_rejected_without_deduction():
    _s, combat, player, enemy = _state()
    combat.state.attribute_points = 10
    calc = {"cost_attribute_points": 5}
    err = combat.pay_daowen_attribute_point_cost(
        player, "买命", calc, 5, attribute_point_choices=["负债"] * 5)
    assert err
    assert combat.state.attribute_points == 10


def test_fake_cost_cannot_be_converted_to_panel_or_debt():
    _s, combat, player, enemy = _state()
    combat.state.attribute_points = 0
    combat.state.fake_attribute_points = 0
    calc = {"cost_fake_attribute_points": 3}
    err = combat.pay_daowen_attribute_point_cost(
        player, "买命", calc, 3, attribute_point_choices=["负债"] * 3)
    assert err
    assert combat.state.attribute_points == 0 and player.blood_limit == 100


def test_monster_debt_beyond_limit_binds_at_payment():
    _s, combat, player, enemy = _state()
    _set_panel(enemy, blood=30, mana=10)  # 负债上限25
    enemy.attribute_points = 0
    enemy.fake_attribute_points = 0
    calc = {"cost_attribute_points": 30}
    err = combat.pay_daowen_attribute_point_cost(
        enemy, "买命", calc, 30, attribute_point_choices=["负债"] * 30)
    assert err is None
    assert calc.get("_debt_result", {}).get("type") == "debt_bind"
    assert enemy.is_debt_bound and enemy in combat.state.employees


def test_blood_limit_cut_generic_debt_check():
    """面板被削路径：血限下调使负债上限收缩、既有余额跌破 → 当场还债（不限回终）。"""
    _s, combat, player, enemy = _state()
    _set_panel(player, blood=36, mana=10)  # 负债上限26
    combat.state.attribute_points = -26  # 恰等上限存活
    result = combat._apply_blood_limit_change(player, -6, "测试削减", EffectPolarity.DEBUFF.value)
    assert player.blood_limit == 30
    assert result.get("debt_result", {}).get("type") == "debt_death"
    assert player.departure_reason == "还债" and not player.is_alive


def test_mana_limit_payment_generic_debt_check():
    """支付路径：法限代价削面板使上限收缩跌破既有负债 → 当场还债。"""
    _s, combat, player, enemy = _state()
    _set_panel(player, blood=30, mana=10)  # 负债上限25
    combat.state.attribute_points = -20
    combat.pay_numeric_cost(player, "法限", 3)
    assert player.mana_limit == 7
    assert player.departure_reason == "还债" and not player.is_alive


def test_use_daowen_handler_accepts_attribute_point_choices():
    """直接发动道纹路径（handlers/daowen）：params 的逐点选择透传到支付。"""
    from tests.test_daowen_wiring import _engine, _give, _monster
    e = _engine("six_choice_use")
    p = e.state.player
    _give(p, "买命")
    m = _monster(e, "靶", hp=100)
    e.state.attribute_points = 0
    e.state.fake_attribute_points = 0
    r = e.execute_action("use_daowen", {
        "daowen_name": "买命", "x": 2, "target": m.name,
        "attribute_point_choices": ["负债", "负债"]})
    assert r.get("success"), r
    assert e.state.attribute_points == -2
    assert m.current_hp == 98


def test_use_daowen_handler_debt_death_stops_resolution():
    """支付后跌破负债上限：发动在支付处收束，效果不执行（目标不掉血）。"""
    from tests.test_daowen_wiring import _engine, _give, _monster
    e = _engine("six_choice_death")
    p = e.state.player
    _give(p, "买命")
    m = _monster(e, "靶", hp=100)
    p.blood_limit = 30
    p.mana_limit = 10
    p.current_hp = 30
    p.current_mana = 10
    e.state.attribute_points = 0
    e.state.fake_attribute_points = 0
    r = e.execute_action("use_daowen", {
        "daowen_name": "买命", "x": 30, "target": m.name,
        "attribute_point_choices": ["负债"] * 30})
    assert r.get("success"), r
    assert r["result"]["daowen_resolved"] is False
    assert r["result"]["debt_result"]["type"] == "debt_death"
    assert p.departure_reason == "还债"
    assert m.current_hp == 100


def test_instant_cast_step_accepts_attribute_point_choices():
    _s, combat, player, enemy = _state()
    _give(player, "买命")
    combat.state.attribute_points = 0
    combat.state.fake_attribute_points = 0
    execution = _cast(
        combat, player, enemy, "发动买命X于目标",
        [{"x": 2, "attribute_point_choices": ["负债", "负债"]}], target=enemy)
    assert execution.results[0].status.name == "COMPLETED", execution.results[0].detail
    assert enemy.current_hp == 98
    assert combat.state.attribute_points == -2
