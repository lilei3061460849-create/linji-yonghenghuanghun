"""召唤X（先天道纹，出生自带；原"来源：育兽术"已删除）：与【分裂】【招魂】同一套造物口径，不另开召唤系统。"""
import pytest

from engine.daowen import DaoWenEngine
from tests.test_resource_daowen import _cast, _engine, _give


def _summon_engine():
    e, p, _m1, _m2 = _engine()
    p.current_mana = 100
    p.mana_limit = 100
    _give(p, "召唤")
    return e, p


def test_panel_scales_with_x_and_takes_one_action():
    e, p = _summon_engine()
    r = _cast(e, "召唤", 2)
    assert r["success"], r
    (beast,) = e.state.temp_friends
    assert beast.entity_type == "造物"                      # 与【分裂】【招魂】同类落地
    assert (beast.blood_limit, beast.current_hp) == (12, 12)  # 6X
    assert (beast.speed_limit, beast.current_speed) == (2, 2)  # X
    assert (beast.mana_limit, beast.current_mana) == (2, 2)    # X
    assert beast.dao_wen == {}                                # 不携带道纹
    assert p.current_mana == 96                               # 法力2X
    assert p.actions_used_this_round == 1                     # 1次出手，不是 X 次
    effect = next(x for x in r["execution"]["effects"] if x["type"] == "summon")
    assert effect["source"] == "召唤" and effect["creations"] == 1


def test_does_not_inherit_caster_panel_or_relics():
    """面板只按 X：不继承召唤者的速限/法限/遗物，也不吃创作者面板。"""
    e, p = _summon_engine()
    p.speed_limit, p.current_speed = 9, 9
    p.attack_count, p.attack_power = 7, 5
    assert _cast(e, "召唤", 1)["success"]
    (beast,) = e.state.temp_friends
    assert (beast.blood_limit, beast.speed_limit, beast.mana_limit) == (6, 1, 1)
    assert beast.relics == []
    # 通用面板换算：击数=当前速度=1、攻力=当前法力=1
    assert (beast.effective_attack_count(), beast.effective_attack_power()) == (1, 1)


def test_x_zero_is_a_refusal_not_a_free_summon():
    e, p = _summon_engine()
    r = _cast(e, "召唤", 0)
    assert r["success"] and r.get("skipped") is True
    assert e.state.temp_friends == []
    assert p.current_mana == 100 and p.actions_used_this_round == 0


def test_calc_and_rules_text_agree():
    calc = DaoWenEngine.resolve("召唤", 3)
    assert calc["cost_type"] == "消耗" and calc["cost"] == 6
    assert (calc["creation_blood_limit"], calc["creation_speed_limit"],
            calc["creation_mana_limit"]) == (18, 3, 3)
    with pytest.raises(ValueError):
        DaoWenEngine.resolve("召唤", 0)
    text = open("规则正文.md", encoding="utf-8").read()
    assert "召唤X" in text and "支付：法力2X＋1次出手" in text
    assert "来源：育兽术" not in text  # 召唤是先天道纹，不再写育兽术来源
    assert "血限/当前生命 6X、法限/当前法力 X、速限/当前速度 X" in text
