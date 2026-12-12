"""召唤：两维分配、法力支付与实际造物面板。"""
import pytest

from engine.daowen import DaoWenEngine
from engine.gamedata import INNATE_DAOWEN
from tests.test_resource_daowen import _cast, _engine, _give


def _summon_engine():
    e, p, _m1, _m2 = _engine()
    p.current_mana = 100
    p.mana_limit = 100
    _give(p, "召唤")
    return e, p


def test_panel_scales_with_x_and_costs_mana_only():
    e, p = _summon_engine()
    r = _cast(e, "召唤", 2)
    assert r["success"], r
    (beast,) = e.state.temp_friends
    assert beast.entity_type == "造物"                      # 与【呼唤】【招魂】同类落地
    assert (beast.mana_limit, beast.current_mana) == (0, 0)
    assert (beast.blood_limit, beast.current_hp) == (12, 12)
    assert (beast.speed_limit, beast.current_speed) == (0, 0)
    assert set(beast.dao_wen) == set(INNATE_DAOWEN)  # 2026-12-09：【太极】已删除
    assert p.current_mana == 96                               # 法力2X
    assert p.actions_used_this_round == 0                     # 0 出手（2026-12-02）
    assert r["calculation"]["summary"].startswith("支付：4法力")
    effect = next(x for x in r["execution"]["effects"] if x["type"] == "summon")
    assert effect["source"] == "召唤" and effect["creations"] == 1


@pytest.mark.parametrize("x,mana,blood", [(1, 0, 6), (2, 1, 0), (5, 2, 6), (5, 1, 18)])
def test_free_allocation(x, mana, blood):
    e, p = _summon_engine()
    result = _cast(e, "召唤", x, creation_mana_limit=mana)
    assert result["success"], result
    (beast,) = e.state.temp_friends
    assert (beast.mana_limit, beast.current_mana) == (mana, mana)
    assert (beast.blood_limit, beast.current_hp) == (blood, blood)
    assert beast.attribute_points_total == x
    assert p.current_mana == 100 - 2 * x
    assert "creation_speed_limit" not in result["calculation"]


@pytest.mark.parametrize("mana", [-1, 2, True, 1.5, "1", None])
def test_invalid_allocation_rejected_before_payment(mana):
    e, p = _summon_engine()
    result = _cast(e, "召唤", 3, creation_mana_limit=mana)
    assert not result["success"] and "法限" in result["error"]
    assert not e.state.temp_friends and p.current_mana == 100
    assert p.actions_used_this_round == 0


def test_x_zero_is_a_refusal_not_a_free_summon():
    e, p = _summon_engine()
    r = _cast(e, "召唤", 0)
    assert r["success"] and r.get("skipped") is True
    assert e.state.temp_friends == []
    assert p.current_mana == 100 and p.actions_used_this_round == 0


def test_calc_and_rules_text_agree():
    calc = DaoWenEngine.resolve("召唤", 3)
    assert calc["cost_type"] == "消耗" and calc["cost"] == 6
    assert (calc["creation_mana_limit"], calc["creation_blood_limit"]) == (0, 18)
    with pytest.raises(ValueError):
        DaoWenEngine.resolve("召唤", 0)
    text = open("规则正文.md", encoding="utf-8").read()
    assert "召唤X（先天道纹）：支付法力2X" in text
    assert "来源：育兽术" not in text  # 召唤是先天道纹，不再写育兽术来源
    assert "属性点由施法者自由分配到法限／血限（2点=1法限、1点=6血限）" in text
