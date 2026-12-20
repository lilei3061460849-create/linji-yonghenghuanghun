"""一阶怪物面板预算审计契约。"""

from sim import audit_monsters


def test_tier1_monster_budget_is_50_points():
    assert audit_monsters.TIER1_MONSTER_ATTRIBUTE_BUDGET == 50


def test_all_tier1_monster_panels_fit_the_50_point_budget():
    monsters = [
        monster
        for monster in audit_monsters.bs.parse_monsters()
        if monster.get("region") in audit_monsters.REGION_EXCLUSIVE
    ]
    assert len(monsters) == 36

    over_budget = [
        (monster["name"], audit_monsters.panel_cost(
            monster["hp"], monster["ap"], monster["ac"]))
        for monster in monsters
        if audit_monsters.panel_cost(
            monster["hp"], monster["ap"], monster["ac"])
        > audit_monsters.TIER1_MONSTER_ATTRIBUTE_BUDGET
    ]
    assert over_budget == []


def test_tier1_budget_boundary_uses_existing_panel_cost_formula():
    assert audit_monsters.panel_cost(204, 4, 4) == 50
    assert audit_monsters.panel_cost(210, 4, 4) == 51
