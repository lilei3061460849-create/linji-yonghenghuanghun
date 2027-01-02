# 层级：规则层
"""第一批Q04：呼唤X 支付法力X（正文:300 与引擎结算一致）。"""
from engine.daowen import DaoWenEngine
from engine.derivatives import calculation


def test_huhuan_pays_mana_x():
    calc = calculation("呼唤", 3)
    assert calc["cost_type"] == "消耗"
    assert calc["cost"] == 3
    assert calc["summon_creations"] == 3
    resolved = DaoWenEngine.resolve("呼唤", 2, caster=None)
    assert resolved["cost"] == 2 and resolved["cost_type"] == "消耗"
