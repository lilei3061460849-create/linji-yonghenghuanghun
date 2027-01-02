# 层级：实现层
"""效果注册与 ctx 固定契约的专项护栏。"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from engine.combat_parts.daowen_effect_registry import (
    DAOWEN_EFFECT_REGISTRY,
    PER_CAST,
    PER_HIT,
    EffectRegistration,
    effect_selection_granularity,
    register_effect,
)
from engine.daowen import DaoWenEngine
from engine.daowen_contracts import DaoWenContract, SETTLEMENT_CATEGORIES
from engine.effect_context import (
    EFFECT_CONTEXT_FIELDS,
    context_only,
    normalize_context,
)

ROOT = Path(__file__).resolve().parents[1]


def test_ctx_has_one_fixed_field_schema_and_projects_event_details():
    ctx = normalize_context({
        "timing": "player_action", "source": "测试来源", "source_type": "test",
        "tags": {"test"}, "event_id": "evt-test",
    })
    assert ctx is not None
    assert set(ctx.to_dict()) == set(EFFECT_CONTEXT_FIELDS)
    with pytest.raises(ValueError, match="未登记字段"):
        normalize_context({"timing": "player_action", "temporary": True})

    # 事件账本可以保留 reaction_logs 等详情，但不能把它们当成 ctx 字段。
    projected = context_only({
        "timing": "player_action", "source": "test", "event_id": "evt-test",
        "reaction_logs": [{"detail": 1}],
    })
    assert projected == {
        "timing": "player_action", "source": "test", "event_id": "evt-test",
    }


def test_selection_granularity_is_declared_at_registration():
    assert DAOWEN_EFFECT_REGISTRY["杀伐"].selection == PER_CAST
    assert DAOWEN_EFFECT_REGISTRY["阴阳"].selection == PER_HIT
    assert DAOWEN_EFFECT_REGISTRY["庇护"].selection == PER_CAST
    assert effect_selection_granularity("阴阳") == PER_HIT
    assert effect_selection_granularity("再生") == PER_CAST


def test_calculator_inputs_come_from_registration_not_signature():
    DaoWenEngine.register_all()
    assert DaoWenEngine.requires_target("杀伐")
    assert not DaoWenEngine.requires_target("波及")
    assert DaoWenEngine.accepts_input("阴阳", "hit_damages")
    assert not DaoWenEngine.accepts_input("杀伐", "hit_damages")
    assert DaoWenEngine.accepts_input("病变", "from_kind")
    assert DaoWenEngine.accepts_input("病变", "to_kind")


def test_engine_has_no_runtime_signature_introspection():
    for path in (ROOT / "engine").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr != "signature":
                continue
            assert not (isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "inspect"), path


def test_hp_loss_event_details_are_projected_before_death(monkeypatch):
    """账本详情不能成为 ctx 的扩充键，也不能把严格校验绕过。"""
    from engine.api import GameEngine
    from tests.setup_support import finish_initial_daowen
    import engine.combat_parts.damage_death as damage_death

    engine = GameEngine(rng_seed=1, autosave=False)
    engine.execute_action("setup_attributes", {
        "blood_points": 11,  "mana_points": 8,
    })
    finish_initial_daowen(engine)
    player = engine.state.player
    player.blood_limit = 50
    player.current_hp = 1
    monkeypatch.setattr(
        damage_death, "note_blood_wing_hp_loss",
        lambda state, entity, amount: ["wing-detail"],
    )
    result = engine.combat._raw_hp_loss(player, 1, ctx={
        "timing": "player_action", "source": "probe", "source_type": "test",
        "actor": player, "target": player, "mechanic": "hp_loss",
        "tags": {"probe"},
    })
    assert result["died"]
    engine.combat.round_start()  # 第2批§2乙：下回始命零后 _death_ctx 登记（ctx 透传）
    assert player._hp_loss_events[-1]["wing_recharge"] == ["wing-detail"]
    assert player._death_ctx["source"] == "probe"

    with pytest.raises(ValueError, match="未登记字段"):
        engine.combat._raw_hp_loss(player, 1, ctx={"temporary": True})


def test_settlement_category_is_required_and_limited_to_five_values():
    assert SETTLEMENT_CATEGORIES == {"伤害", "直接失血", "代价", "回血", "无"}
    for category in SETTLEMENT_CATEGORIES:
        assert DaoWenContract(category=category).category == category
    with pytest.raises(TypeError):
        DaoWenContract()
    with pytest.raises(ValueError, match="category"):
        DaoWenContract(category="混合")

    handler = lambda **kwargs: set()
    with pytest.raises(TypeError):
        EffectRegistration(handler=handler, selection=PER_CAST)
    with pytest.raises(ValueError, match="category"):
        EffectRegistration(handler=handler, selection=PER_CAST, category="道纹")


def test_calculator_registration_rejects_missing_or_illegal_category():
    calculator = lambda x: {"dao_wen": "类别探针", "x": x}
    with pytest.raises(TypeError):
        DaoWenEngine.register_calculator("类别探针", calculator)
    with pytest.raises(ValueError, match="category"):
        DaoWenEngine.register_calculator("类别探针", calculator, category="非法")
    assert "类别探针" not in DaoWenEngine._registry
    assert "类别探针" not in DaoWenEngine._extra_registry


def test_effect_registration_rejects_missing_or_illegal_category():
    handler = lambda **kwargs: set()
    with pytest.raises(TypeError):
        register_effect("类别探针效果", handler)
    with pytest.raises(ValueError, match="category"):
        register_effect("类别探针效果", handler, category="混合")
    assert "类别探针效果" not in DAOWEN_EFFECT_REGISTRY


def test_function_relic_registration_separates_resource_and_settlement_categories():
    from engine import custom_resources

    with pytest.raises(TypeError):
        custom_resources.register_relic_effect("类别探针遗物", lambda ctx: [])
    with pytest.raises(custom_resources.CustomResourceError, match="category"):
        custom_resources.register_relic_effect(
            "类别探针遗物", lambda ctx: [], category="道纹",
        )

    name = "类别探针遗物"
    try:
        resource = custom_resources.register_relic_effect(
            name, lambda ctx: [], category="回血", uses=1,
        )
        assert resource.category == "遗物"
        assert resource.settlement_category == "回血"
        assert resource.spec["category"] == "遗物"
        assert resource.spec["settlement_category"] == "回血"
    finally:
        custom_resources._REGISTRY.pop(name, None)
        custom_resources._FUNCTION_RELICS.discard(name)


def test_declarative_resources_require_explicit_settlement_category():
    from engine import custom_resources

    spec = {
        "name": "类别探针资源", "category": "遗物", "uniqueness": "注册校验",
        "effects": [{"verb": "heal", "target": "self", "amount": 1}],
    }
    with pytest.raises(custom_resources.CustomResourceError, match="settlement_category"):
        custom_resources.register(spec)
    with pytest.raises(custom_resources.CustomResourceError, match="category"):
        custom_resources.register(dict(spec, settlement_category="混合"))


def test_every_registered_calculator_has_a_valid_explicit_category():
    DaoWenEngine.register_all()
    assert DaoWenEngine._registry
    for name in DaoWenEngine._registry:
        assert DaoWenEngine.contract_for(name).category in SETTLEMENT_CATEGORIES, name
    assert DaoWenEngine.contract_for("杀伐").category == "直接失血"
    assert DaoWenEngine.contract_for("阴阳").category == "伤害"
    assert DaoWenEngine.contract_for("再生").category == "回血"
