# 层级：规则层
"""第2批 §2 固定伤害阴阳化：D 改阴阳X，X² 取离 D 最近的平方数，总和≤X²。

- 回锋刀固定段 5 → 阴阳2（[2,2]）
- 反怪物电击枪主段 25 → 阴阳5；飞行追加段 15 → 阴阳4（总和16）
- 高爆手雷/石块/雕塑 15 → 阴阳4（总和16）
- 公式伤害（exact）不吸附：回锋刀回始缺口伤保持精确总和
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from engine.combat import CombatEngine


def test_nearest_square_mapping_defaults():
    h = CombatEngine._relic_yinyang_hits
    assert h(5) == [2, 2]            # 最近平方 4
    assert h(25) == [5, 5, 5, 5, 5]  # 最近平方 25
    assert h(15) == [4, 4, 4, 4]     # 最近平方 16
    assert h(1) == [1]
    assert h(2) == [1]               # 距 1 更近
    assert h(3) == [2, 2]            # 距 4 更近
    assert h(16) == [4, 4, 4, 4]
    assert h(0) == []


def test_custom_allocation_sum_at_most_x_squared():
    h = CombatEngine._relic_yinyang_hits
    assert h(15, [1, 2, 3, 4]) == [1, 2, 3, 4]   # 总和 10 ≤ 16
    assert h(5, [0, 4]) == [0, 4]                # 总和 4 ≤ 4
    with pytest.raises(ValueError):
        h(15, [5, 5, 5, 5])                      # 总和 20 > 16
    with pytest.raises(ValueError):
        h(15, [4, 4, 4])                         # 长度必须恰为 X=4
    with pytest.raises(ValueError):
        h(5, [2, 2, 1])                          # 旧阴阳3分配已废止


def test_exact_formula_damage_is_not_snapped():
    h = CombatEngine._relic_yinyang_hits
    # 回锋刀回始缺口伤 12：精确总和 12，X=ceil(sqrt(12))=4 均分
    assert h(12, exact=True) == [3, 3, 3, 3]
    assert h(12, [1, 2, 4, 5], exact=True) == [1, 2, 4, 5]
    with pytest.raises(ValueError):
        h(12, [1, 2, 3, 3], exact=True)          # 精确模式总和必须恰为原值
