"""道纹两分法（2026-12-01 用户裁定，2026-12-10/11 最新裁定同步）：

- 先天道纹：聚能／召唤／阴阳／庇护／逃离／化力／明灭——**任何角色**（含[造物]）出生自带；
  不进任何获取池；不占死者之页；不计入命零碎片的 "道纹数×5"。
- 【招架】已于 2026-12-10 删除；【太极】已于 2026-12-09 删除。
- 后天道纹：经叙事修习／发现／学习／残韵／衍生获得。
"""
import pytest

from engine.daowen import DaoWenEngine
from engine.gamedata import (INNATE_DAOWEN, MARTIAL_DAOWEN, BIRTH_DAOWEN, MONSTER_DEFAULT_MARTIAL,
                             non_page_daowen,
                             daowen_classification, daowen_origin, learnability_error,
                             learnable_daowen_pool, SHAFA_LOOP_DAOWEN)
from engine.models import Entity, DaoWen, DaoWenInstance
from tests.test_resource_daowen import _cast, _engine, _give

DaoWenEngine.register_all()


def test_exactly_two_classes_and_the_innate_set():
    assert INNATE_DAOWEN == ("聚能", "召唤", "阴阳", "庇护", "逃离", "化力", "明灭")
    assert BIRTH_DAOWEN == INNATE_DAOWEN
    assert MARTIAL_DAOWEN == () and MONSTER_DEFAULT_MARTIAL == ()
    assert "太极" not in DaoWenEngine._registry
    assert "招架" not in DaoWenEngine._registry
    assert "定型" not in DaoWenEngine._registry
    assert "献锋" not in DaoWenEngine._registry
    assert "赦免" not in DaoWenEngine._registry
    assert "贿赂" not in DaoWenEngine._registry
    assert set(INNATE_DAOWEN) | set(MARTIAL_DAOWEN) <= set(DaoWenEngine._registry)
    assert {daowen_classification(n) for n in DaoWenEngine._registry} == {"先天", "后天"}
    for n in INNATE_DAOWEN:
        assert daowen_classification(n) == "先天"
        assert daowen_origin(n)["source"] == "出生自带"
        assert "造物" in daowen_origin(n)["acquire"] and "除外" not in daowen_origin(n)["acquire"]
    for n in set(DaoWenEngine._registry) - set(INNATE_DAOWEN):
        assert daowen_classification(n) == "后天"
    for n in ("杀伐", "阴阳", "连击"):
        assert set(daowen_origin(n)) == {"class", "source", "path", "acquire"}


def test_innate_daowen_are_granted_at_birth_to_every_role_including_creations():
    for etype in ("轮回者", "怪物", "朋友", "员工", "造物"):
        e = Entity(f"角色-{etype}", etype, blood_limit=10, current_hp=10)
        assert set(INNATE_DAOWEN) <= set(e.dao_wen), (etype, list(e.dao_wen))
        assert all(e.dao_wen[n].x_free for n in INNATE_DAOWEN)
    player = Entity("轮回者", "轮回者", blood_limit=10, current_hp=10)
    creation = Entity("胚兽", "造物", blood_limit=6, current_hp=6)
    monster = Entity("怪", "怪物", blood_limit=6, current_hp=6)
    for e in (player, creation, monster):
        assert "太极" not in e.dao_wen
        assert "招架" not in e.dao_wen
    assert set(creation.dao_wen) == set(INNATE_DAOWEN) | set(MONSTER_DEFAULT_MARTIAL)


def test_innate_and_martial_daowen_do_not_occupy_death_pages():
    e = Entity("轮回者", "轮回者", blood_limit=10, current_hp=10)
    for n in ("杀伐", "再生"):
        e.dao_wen[n] = DaoWenInstance(DaoWen(n, "", "消耗", "X", ""))
    non_page = non_page_daowen()
    assert set(INNATE_DAOWEN) | set(MARTIAL_DAOWEN) == non_page
    assert e.pages_used == 2
    assert set(e.acquired_daowen) == {"杀伐", "再生"}


def test_martial_daowen_may_be_learned_by_player_but_not_monster():
    """历史上【太极】是武学后天道纹；太极删除后武学集合为空，本断言保留其约束语义。"""
    assert MARTIAL_DAOWEN == ()
    kw = dict(owned=set(), region="罪孽都市", known=DaoWenEngine.list_all())
    err = learnability_error("太极", **kw)
    assert err and "未知道纹" in err


def test_yinyang_default_is_every_hit_uses_post_payment_mana():
    e, p, m, _ = _engine()
    _give(p, "阴阳")
    p.current_mana = 4
    r = _cast(e, "阴阳", 1)
    assert r["success"], r.get("error")
    assert p.current_mana == 3
    calc = r.get("calculation", {})
    assert calc.get("hits") == 1
    assert calc.get("hit_damages") == [1]
    assert m.current_hp == 59  # 60 - 1


def test_decision_layer_keeps_daowen_action_but_no_attack_option():
    e = _engine()
    try:
        from engine.ai_preview import build_prepare
    except Exception:
        pytest.skip("ai_preview not available")
    # 旧“攻击”选项已删除；阴阳等道纹仍可作为道纹行动出现。
    prep = build_prepare(e, e.state.player)
    avail = prep["available_actions"]
    assert "攻击" not in {a["action"] for a in avail}
    assert any(a["action"] == "use_daowen" and a.get("daowen_name") == "阴阳" for a in avail)
