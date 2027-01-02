# 层级：规则层
"""地区怪物池模板审计与点数公式契约（任务单一 2026-12-29）。

* 面板点数公式唯一事实源＝`engine/monster_points.py`（P=⌈2×Σ÷人数⌉；
  ⌈血限/6⌉+2×法限=P）；sim/ 审计脚本引用同一实现，不再有独立的"50点预算"。
* 文档面板＝种族模板：实战面板/道纹数/偏爱/遗物由进地区快照在运行时决定。
"""

from pathlib import Path

from sim import audit_monsters
from engine.dungeons import load_dungeon_manifest
from engine.monster_points import panel_cost as shared_panel_cost

ROOT = Path(__file__).resolve().parents[1]


def test_audit_scripts_share_the_engine_panel_cost_formula():
    assert audit_monsters.panel_cost is shared_panel_cost


def test_doc_panels_are_species_templates_without_budget_cap():
    """36只模板怪可解析；模板成本仅作参照，不再有"≤50"预算判定。"""
    monsters = audit_monsters.tier1_monsters()
    assert len(monsters) == 36
    costs = [shared_panel_cost(m["blood_limit"], m["mana_limit"]) for m in monsters]
    # 模板数值有高有低（乱葬岗等二阶模板更高），只要求可解析为正成本。
    assert all(cost > 0 for cost in costs)


def test_dungeon_index_metadata_is_region_meta_not_monster_budget():
    """地区索引的属性点元数据与怪物面板公式是两回事（后者已接管实战面板）。

    任务单一后地区不再分阶级；已实装地区的属性点元数据＝三个25＋乱葬岗100。
    """
    implemented_points = {
        entry.attribute_points
        for entry in load_dungeon_manifest()
        if entry.status == "已实现"
    }
    assert implemented_points == {25, 100}


def test_rules_state_the_point_formula():
    rules = (ROOT / "规则正文.md").read_text(encoding="utf-8")
    assert "⌈血限/6⌉ + 2×法限" in rules
    assert "⌈2×Σ÷人数⌉" in rules


def test_panel_cost_boundary_uses_blood_and_mana_only():
    assert shared_panel_cost(204, 8) == 50
    assert shared_panel_cost(210, 8) == 51
