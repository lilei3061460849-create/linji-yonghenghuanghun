"""一阶怪物面板预算审计契约。"""

from sim import audit_monsters


def test_tier1_monster_budget_is_50_points():
    assert audit_monsters.TIER1_MONSTER_ATTRIBUTE_BUDGET == 50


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
    assert all(
        not {"attack_count", "attack_power", "speed_limit", "current_speed"}
        & monster.keys()
        for monster in monsters
    )


def test_tier1_budget_boundary_uses_blood_and_mana_only():
    assert audit_monsters.panel_cost(204, 8) == 50
    assert audit_monsters.panel_cost(210, 8) == 51
