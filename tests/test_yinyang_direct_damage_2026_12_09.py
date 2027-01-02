# 层级：规则层
"""2026-12-09 用户裁定：直接伤害只经【阴阳】道纹，怪物没有独立普攻行动。"""
import pytest

from engine.combat import CombatEngine
from engine.daowen import DaoWenEngine
from engine.models import Entity

DaoWenEngine.register_all()


def test_yinyang_default_allocation_is_x_hits_of_x():
    calc = DaoWenEngine.calculate_yinyang(3)
    assert calc["hit_damages"] == [3, 3, 3]
    assert sum(calc["hit_damages"]) == 9


@pytest.mark.parametrize("x,hits", [
    (2, [5, 5]),
    (2, [1]),
    (2, [-1, 2]),
])
def test_yinyang_rejects_invalid_allocation(x, hits):
    assert DaoWenEngine.yinyang_allocation_error(x, hits) is not None


def test_yinyang_accepts_any_split_within_x_squared():
    assert DaoWenEngine.yinyang_allocation_error(3, [0, 4, 5]) is None


def test_monster_has_no_standalone_attack_action():
    monster = Entity("靶怪", "怪物", blood_limit=100, current_hp=100,
                     mana_limit=50, current_mana=3)

    assert not hasattr(CombatEngine, "monster_can_attack")
    assert not hasattr(CombatEngine, "_monster_attack_actions")
    assert not hasattr(monster, "attack_count")
    assert not hasattr(monster, "attack_power")
