"""效果注册与 ctx 固定契约的专项护栏。"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from engine.combat_parts.daowen_effect_registry import (
    DAOWEN_EFFECT_REGISTRY,
    PER_CAST,
    PER_HIT,
    effect_selection_granularity,
)
from engine.daowen import DaoWenEngine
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
        "blood_points": 11, "speed_points": 6, "mana_points": 8,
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
    assert player._hp_loss_events[-1]["wing_recharge"] == ["wing-detail"]
    assert player._death_ctx["source"] == "probe"

    with pytest.raises(ValueError, match="未登记字段"):
        engine.combat._raw_hp_loss(player, 1, ctx={"temporary": True})
