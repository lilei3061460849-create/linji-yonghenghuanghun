# 层级：规则层
"""B1 全员透支三处统一（2026-12-27）：
引擎 validate_numeric_cost / special_events.toml 还债条 / 规则正文词条同口径——
所有角色的属性点类代价都可透支：先花空闲池（先假后真），不足部分逐点选扣
血限、扣法限或记负债；未提交逐点选择（或不合法）时拒绝、零扣费。
覆盖：校验器显式开关、事件预检与事件支付、可用行动列表保底列出。
"""
import pytest

from engine.events import _event_preflight, resolve_option_effect
from tests.test_redemption_and_setup import _engine, _give, _ready_combat


def _zero_pools(engine):
    engine.state.attribute_points = 0
    engine.state.fake_attribute_points = 0


def test_validate_numeric_cost_overdraft_flag():
    e = _engine("od_validate")
    _ready_combat(e)
    p = e.state.player
    _zero_pools(e)
    with pytest.raises(ValueError):
        e.combat.validate_numeric_cost(p, "属性点", 3)
    # 显式允许透支（调用方已备逐点选择）→ 不再因额度不足拒绝。
    e.combat.validate_numeric_cost(p, "属性点", 3, allow_attribute_overdraft=True)
    # 非属性点资源仍严格足额。
    with pytest.raises(ValueError):
        e.combat.validate_numeric_cost(p, "法力", 10 ** 6)


def test_event_preflight_overdraft_choices_required_and_validated():
    e = _engine("od_event_preflight")
    _ready_combat(e)
    p = e.state.player
    _zero_pools(e)
    text = "雇佣医生：失去10[属性点]，获得“医生”（50/1）作为待命[员工]"
    # 无逐点选择 → 拒绝（不再是旧口径的笼统"无法承担"）。
    err = _event_preflight(text, e, {"_event_name": "医生"})
    assert err is not None and "attribute_point_choices" in err
    # 长度不等于缺口 → 拒绝。
    err = _event_preflight(text, e, {"_event_name": "医生",
                                     "attribute_point_choices": ["负债"] * 9})
    assert err is not None and "attribute_point_choices" in err
    # 面板余量不足（法限选择数 > 法限 3）→ 拒绝（大额缺口经通用正则提取）。
    err = _event_preflight("测试选项：失去100[属性点]", e, {"_event_name": "测试",
                                     "attribute_point_choices": ["法限"] * 50 + ["负债"] * 50})
    assert err is not None and "attribute_point_choices" in err
    # 合法逐点选择（3 血限 + 2 法限 + 5 负债 = 缺口 10）→ 放行。
    ok = _event_preflight(text, e, {"_event_name": "医生",
                                    "attribute_point_choices":
                                        ["血限"] * 3 + ["法限"] * 2 + ["负债"] * 5})
    assert ok is None
    # 额度足够时提交逐点选择 → 拒绝（与道纹口径一致）。
    e.state.attribute_points = 50
    err = _event_preflight(text, e, {"_event_name": "医生",
                                     "attribute_point_choices": ["负债"]})
    assert err is not None and "不得提交" in err


def test_event_payment_applies_overdraft_choices():
    """事件支付端到端：池空 + 逐点选择 → 面板扣减落地、负债记入真余额。"""
    e = _engine("od_event_pay")
    _ready_combat(e)
    p = e.state.player
    _zero_pools(e)
    blood0, mana0 = p.blood_limit, p.mana_limit
    text = "雇佣医生：失去10[属性点]，获得“医生”（50/1）作为待命[员工]"
    result = resolve_option_effect(text, e, "医生", {
        "attribute_point_choices": ["血限"] * 3 + ["法限"] * 2 + ["负债"] * 5})
    assert not result.get("error"), result
    assert p.blood_limit == blood0 - 3
    assert p.mana_limit == mana0 - 2
    assert e.state.attribute_points == -5


def test_available_actions_lists_attribute_daowen_with_empty_pool():
    """可用行动保底：属性点池空时属性点代价道纹仍列出（X 上限仍按池口径，至少 1）。"""
    e = _engine("od_listing")
    _ready_combat(e)
    p = e.state.player
    _give(p, "买命")  # 属性点代价 1X（cost_type=属性点）
    _zero_pools(e)
    assert e._max_legal_daowen_x(p, "买命") == 1
    e.state.attribute_points = 2
    assert e._max_legal_daowen_x(p, "买命") == 2  # 池口径上限不因透支放宽


def test_generic_lifesteal_status_heals_equal_to_actual_damage():
    """B5：通用【吸血】状态——造成伤害时回复等量（扣除格挡后）生命。"""
    from engine.models import StatusEffect
    from tests.attack_support import resolve_yinyang

    e = _engine("lifesteal_generic")
    _ready_combat(e)
    p = e.state.player
    enemy = e.state.enemies[0]
    p.add_status(StatusEffect(name="吸血", value=1, remaining_rounds=2, source="测试"))
    p.current_hp = max(1, p.blood_limit - 30)
    hp_before = p.current_hp
    enemy_hp_before = enemy.current_hp
    result = resolve_yinyang(e, p.name, [0], damages=[2, 2])
    assert result.get("success"), result
    expected_heal = enemy_hp_before - enemy.current_hp
    assert expected_heal > 0
    assert p.current_hp == hp_before + expected_heal
