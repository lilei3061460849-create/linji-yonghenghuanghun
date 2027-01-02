# 层级：实现层
"""地区怪物池模板审计契约测试（任务单一 2026-12-29）。

文档面板＝种族模板；实战面板/道纹数/偏爱/遗物由进地区快照的点数公式决定
（engine/monster_points.py）。本文件不再有"≤100/道纹≤5"的预算判定。
"""
import importlib.util
import os
import sys

from engine.monster_points import panel_cost as shared_panel_cost

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_spec = importlib.util.spec_from_file_location(
    "audit_dungeons", os.path.join(ROOT, "sim", "audits", "audit_dungeons.py"))
ad = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ad)


def test_audit_uses_the_engine_panel_cost_formula():
    assert ad.panel_cost is shared_panel_cost


def test_dungeon_templates_parse_for_implemented_and_draft_regions():
    """乱葬岗（已实装二阶）与沉沦海（草案）的模板池都可解析且非空。"""
    for fname in ("乱葬岗", "沉沦海"):
        monsters = [m for m in ad.parse_monsters(f"副本/{fname}.md")
                    if m["name"] not in ad.SPECIAL_MONSTERS]
        assert len(monsters) > 0
        for m in monsters:
            # 模板成本可按 ⌈血限/6⌉+2×法限 计算；不再设上限判定。
            assert shared_panel_cost(m["hp"], m["mana_limit"]) > 0


def test_special_monsters_exempted():
    """疫巢(boss)/潜水员(员工)豁免模板审计；永夜庭特殊属性点豁免。"""
    for fname in ("乱葬岗", "沉沦海"):
        monsters = ad.parse_monsters(f"副本/{fname}.md")
        for m in monsters:
            if m["name"] in ad.SPECIAL_MONSTERS:
                assert True  # 豁免，不检查模板配额
    assert ad.EXEMPT_TARGETS == {"永夜庭"}


def test_panel_cost_uses_blood_and_mana_only():
    """边界：面板成本只计⌈血限/6⌉+2×法限。"""
    assert shared_panel_cost(216, 4) == 44  # ⌈216/6⌉36+2×4
    assert shared_panel_cost(258, 28) == 99  # ⌈258/6⌉43+2×28
    assert shared_panel_cost(0, 0) == 0
