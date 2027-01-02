# 层级：规则层
from engine.api import GameEngine
from engine.events import resolve_option_effect
from engine.models import Entity


def _engine(tmp_path, attribute_points=500, peak=500):
    engine = GameEngine(db_path=str(tmp_path / "altar.db"),
                        save_dir=str(tmp_path), rng_seed=101)
    engine.state.player = Entity("P", "轮回者", blood_limit=30, current_hp=30)
    engine.state.attribute_points = attribute_points
    engine.state.attribute_points_peak = peak
    return engine


def test_altar_random_integer_is_direct_profit_or_loss_multiplier(tmp_path, monkeypatch):
    engine = _engine(tmp_path, attribute_points=500, peak=500)
    monkeypatch.setattr(
        engine.dice, "auto_roll",
        lambda _key, options, context="": {
            "selected": -3,
            "record": {"selected": -3, "context": context},
        },
    )

    result = resolve_option_effect(
        "投资属性点", engine, event_name="祭坛",
        params={"x": 100, "multiplier": 3},
    )

    assert result["outcome_multiplier"] == -3
    assert result["net_delta"] == -300
    assert engine.state.attribute_points == 200
    assert result["outcome"] == "亏损"


def test_altar_zero_result_returns_principal_without_profit_or_loss(tmp_path, monkeypatch):
    engine = _engine(tmp_path, attribute_points=500, peak=500)
    monkeypatch.setattr(
        engine.dice, "auto_roll",
        lambda _key, options, context="": {
            "selected": 0,
            "record": {"selected": 0, "context": context},
        },
    )

    result = resolve_option_effect(
        "投资属性点", engine, event_name="祭坛",
        params={"x": 100, "multiplier": 3},
    )

    assert result["net_delta"] == 0
    assert engine.state.attribute_points == 500
    assert result["outcome"] == "持平"


def test_altar_multiplier_cap_increases_once_per_hundred_principal(tmp_path):
    engine = _engine(tmp_path, attribute_points=1000, peak=1000)
    invalid = resolve_option_effect(
        "投资属性点", engine, event_name="祭坛",
        params={"x": 100, "multiplier": 12},
    )
    valid = resolve_option_effect(
        "投资属性点", engine, event_name="祭坛",
        params={"x": 200, "multiplier": 12},
    )

    assert invalid.get("error") or invalid.get("success") is False
    assert valid.get("outcome_multiplier") is not None
    assert -12 <= valid["outcome_multiplier"] <= 12


def test_generic_event_attribute_point_gain_updates_this_run_peak(tmp_path):
    from engine.api import GameEngine
    from engine.events import resolve_option_effect

    engine = GameEngine(
        db_path=str(tmp_path / "event-shard-peak.db"),
        save_dir=str(tmp_path / "saves"), autosave=False, rng_seed=37,
    )
    from engine.models import Entity
    engine.state.phase = "pre_battle"
    engine.state.player = Entity(
        name="测试者", entity_type="轮回者",
        blood_limit=30, current_hp=30, mana_limit=10, current_mana=10,
    )
    engine.state.attribute_points = 10
    engine.state.attribute_points_peak = 10

    result = resolve_option_effect("获得20[属性点]", engine, event_name="债务")

    assert "error" not in result, result
    assert engine.state.attribute_points == 30
    assert engine.state.attribute_points_peak == 30
