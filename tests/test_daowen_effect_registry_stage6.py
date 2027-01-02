# 层级：实现层
"""阶段6：杀伐、阴阳、庇护通过普通函数注册表结算。"""
from inspect import isfunction

from engine.combat_parts.daowen_effect_registry import (
    DAOWEN_EFFECTS,
    apply_bihu_effect,
    apply_huoxing_effect,
    apply_muxing_effect,
    apply_tuxing_effect,
    apply_shaifa_effect,
    apply_yinyang_effect,
    effect_uses_per_hit_selection,
)
from engine.daowen import DaoWenEngine


def test_stage6_effect_registry_maps_only_handler_daowen():
    assert DAOWEN_EFFECTS == {
        "杀伐": apply_shaifa_effect,
        "阴阳": apply_yinyang_effect,
        "庇护": apply_bihu_effect,
        "木行": apply_muxing_effect,
        "火行": apply_huoxing_effect,
        "土行": apply_tuxing_effect,
    }
    assert all(isfunction(handler) for handler in DAOWEN_EFFECTS.values())


def test_stage6_calculators_remain_the_registered_numeric_validation_layer():
    DaoWenEngine.register_all()
    assert DaoWenEngine._registry["杀伐"] == DaoWenEngine.calculate_shaifa
    assert DaoWenEngine._registry["阴阳"] == DaoWenEngine.calculate_yinyang
    assert DaoWenEngine._registry["庇护"] == DaoWenEngine.calculate_bihu


def test_per_hit_selection_policy_comes_from_the_registered_effect_function():
    assert effect_uses_per_hit_selection("阴阳")
    assert not effect_uses_per_hit_selection("杀伐")
    assert not effect_uses_per_hit_selection("庇护")
    assert not effect_uses_per_hit_selection("再生")
