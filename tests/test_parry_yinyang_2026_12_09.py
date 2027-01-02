# 层级：规则层
"""2026-12-09/2026-12-10 裁定后回归：

- 【招架】已于 2026-12-10 删除（不再有道纹/状态/逐击结算）。
- 【阴阳 X】：支付 X 点法力，对目标造成 X 次0～∞伤害，0≤总和≤X²（原文）。
  未指定分配时默认每击 X（总和 X²）。
- 【太极】已删除，不在注册表、不由任何角色默认持有。
"""
import pytest

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.gamedata import MARTIAL_DAOWEN, MONSTER_DEFAULT_MARTIAL
from engine.models import Entity

DaoWenEngine.register_all()


def test_yinyang_default_is_x_per_hit_and_totals_x_squared():
    calc = DaoWenEngine.resolve("阴阳", 3, target=None, caster=None)
    assert calc["hit_damages"] == [3, 3, 3]
    assert calc["hits"] == 3 and calc["cost"] == 3


def test_yinyang_allocation_rules():
    assert DaoWenEngine.yinyang_allocation_error(2, [5, 0]) is not None   # 总和5>X²=4
    assert DaoWenEngine.yinyang_allocation_error(2, [4, 0]) is None       # 总和恰为4
    assert DaoWenEngine.yinyang_allocation_error(2, [1, 1, 1]) is not None  # 击数≠X
    assert DaoWenEngine.yinyang_allocation_error(2, [-1, 2]) is not None  # 负数
    assert DaoWenEngine.yinyang_allocation_error(2, [1.5, 1]) is not None  # 非整数


def test_yinyang_rejects_bad_allocation_in_calculation():
    with pytest.raises(ValueError):
        DaoWenEngine.resolve("阴阳", 2, target=None, caster=None, hit_damages=[5, 0])


def test_yinyang_summary_uses_latest_ruling_text():
    calc = DaoWenEngine.resolve("阴阳", 2, target=Entity("靶", "怪物"), caster=None, hit_damages=[1, 3])
    # 2026-12-27 新裁定条文：「支付X法力，目标受到X次0～∞伤害，0≤总和≤X²」
    assert "支付2法力" in calc["summary"]
    assert "0～∞伤害" in calc["summary"]
    assert "0≤总和≤4" in calc["summary"]


def test_taiji_is_removed_from_registry_and_from_every_default_holder():
    assert "太极" not in DaoWenEngine._registry
    assert MARTIAL_DAOWEN == ()
    assert MONSTER_DEFAULT_MARTIAL == ()
    monster = Entity("靶怪", "怪物", blood_limit=10, current_hp=10)
    assert "太极" not in monster.dao_wen


def test_zhaojia_is_removed_from_registry():
    assert "招架" not in DaoWenEngine._registry
