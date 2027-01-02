# 层级：规则层
"""救赎触发时机登记表：四条通路 + 唯一判定入口（审计 B 项）。"""
import re
import pathlib

from engine.redemption_triggers import (
    REDEMPTION_DERIVED_CASES, REDEMPTION_ENTRY_POINTS, REDEMPTION_TRIGGERS,
    assert_declared, trigger_of_change,
)


def test_triggers_match_the_rule_line():
    """条文原话是「生命、血限、法限或异变变化后立即检查」——登记表必须逐字对应。"""
    text = pathlib.Path("data/rules/special_events.toml").read_text(encoding="utf-8")
    rule = next(line for line in text.splitlines()
                if "每次生命、血限、法限或异变变化后立即检查" in line)
    for trigger in REDEMPTION_TRIGGERS:
        assert trigger in rule, f"登记通路 {trigger} 在条文里找不到"
    assert REDEMPTION_TRIGGERS == ("生命", "血限", "法限", "异变")


def test_derived_cases_fall_into_declared_triggers():
    for case, trigger in REDEMPTION_DERIVED_CASES.items():
        assert trigger in REDEMPTION_TRIGGERS, f"{case} 落到了未登记的通路 {trigger}"
    for trigger, entries in REDEMPTION_ENTRY_POINTS.items():
        assert trigger in REDEMPTION_TRIGGERS
        assert entries, f"{trigger} 没有登记统一入口"
    assert assert_declared("异变") == "异变"
    try:
        assert_declared("代价类型")
    except ValueError as exc:
        assert "未登记" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("未登记的通路必须报错")


def test_trigger_mapping_from_numeric_changes():
    assert trigger_of_change(hp_changed=True) == "生命"
    assert trigger_of_change(blood_limit_changed=True) == "血限"
    assert trigger_of_change(mana_limit_changed=True) == "法限"
    assert trigger_of_change(mutation_changed=True) == "异变"
    assert trigger_of_change() is None


def test_check_redemption_has_a_single_definition():
    """判定只能有一份实现：其它模块不得另写「生命≤20%血限」的判定。"""
    root = pathlib.Path("engine")
    definitions = [p for p in root.rglob("*.py")
                   if re.search(r"def check_redemption\(", p.read_text(encoding="utf-8"))]
    assert definitions == [root / "combat_parts" / "monster_life.py"], definitions
    # 阈值公式也不得复制：只有 redemption_hp_threshold 一处。
    threshold_owners = [p for p in root.rglob("*.py")
                        if "def redemption_hp_threshold(" in p.read_text(encoding="utf-8")]
    assert threshold_owners == [root / "combat_parts" / "monster_life.py"], threshold_owners
