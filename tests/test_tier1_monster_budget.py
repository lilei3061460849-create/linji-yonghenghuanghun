"""一阶怪物面板预算审计契约。"""

from sim import audit_monsters
from sim.monster_budget import panel_cost as shared_panel_cost
from engine.dungeons import load_dungeon_manifest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tier1_monster_budget_is_50_points():
    assert audit_monsters.TIER1_MONSTER_ATTRIBUTE_BUDGET == 50


def test_monster_budget_is_separate_from_dungeon_index_attribute_points():
    first_tier_index_points = {
        entry.attribute_points
        for entry in load_dungeon_manifest()
        if entry.status == "已实现" and entry.tier == "一阶"
    }
    assert first_tier_index_points == {25}
    assert audit_monsters.TIER1_MONSTER_ATTRIBUTE_BUDGET == 50
    assert audit_monsters.TIER1_MONSTER_ATTRIBUTE_BUDGET not in first_tier_index_points

    rules = (ROOT / "规则正文.md").read_text(encoding="utf-8")
    assert "一阶副本普通怪物池" in rules
    assert "50点" in rules
    assert "⌈血限/6⌉ + 2×法限" in rules


def test_audit_scripts_share_the_same_panel_cost_function():
    assert audit_monsters.panel_cost is shared_panel_cost


def test_all_tier1_monster_panels_fit_the_50_point_budget():
    monsters = audit_monsters.tier1_monsters()
    assert len(monsters) == 36

    over_budget = [
        (monster["name"], audit_monsters.panel_cost(
            monster["blood_limit"], monster["mana_limit"]))
        for monster in monsters
        if audit_monsters.panel_cost(
            monster["blood_limit"], monster["mana_limit"])
        > audit_monsters.TIER1_MONSTER_ATTRIBUTE_BUDGET
    ]
    assert over_budget == []


def test_tier1_budget_boundary_uses_blood_and_mana_only():
    assert audit_monsters.panel_cost(204, 8) == 50
    assert audit_monsters.panel_cost(210, 8) == 51
