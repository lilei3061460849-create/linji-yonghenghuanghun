"""2026-12-09 用户裁定：直接伤害只经【阴阳】；攻击流程与【太极】已删除。

替代被删除的攻击流程用例（test_monster_attack_unification.py、test_parry_universal_rule.py、
test_monster_dodge_right.py）中仍有效的规则：
- 阴阳 X：支付 X 法力，X 次伤害，每击由施法者自选，总和 ≤ X²；未指定时每击 X。
- 怪物没有独立攻击行动：攻击资格恒为否，攻击出手数恒为 0。
- 闪避已废止：攻击流程里不再有逐击闪避入口。
"""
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
    (2, [5, 5]),        # 总和 10 > 4
    (2, [1]),           # 击数不等于 X
    (2, [-1, 2]),       # 负数
])
def test_yinyang_rejects_invalid_allocation(x, hits):
    assert DaoWenEngine.yinyang_allocation_error(x, hits) is not None


def test_yinyang_accepts_any_split_within_x_squared():
    assert DaoWenEngine.yinyang_allocation_error(3, [0, 4, 5]) is None  # 总和 9 = X²


def test_monster_has_no_standalone_attack_action():
    monster = Entity("靶怪", "怪物", blood_limit=100, current_hp=100,
                     mana_limit=50, current_mana=3, speed_limit=2, current_speed=2)
    monster.dao_wen.clear()
    monster.actions_used_this_round = 0
    engine = CombatEngine.__new__(CombatEngine)
    assert CombatEngine.monster_can_attack(engine, monster) is False
    assert CombatEngine._monster_attack_actions(engine, monster, set()) == 0
