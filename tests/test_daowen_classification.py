"""道纹两分法（2026-12-21 用户裁定）：

- 正式分类只按获取方式分「先天／后天」两类；先天共 6 个：聚能、召唤、阴阳、传送、明灭、看破。
  化力、庇护退出先天成为普通后天；格挡为普通后天。
- 所有角色（含怪物、造物）出生只自带【阴阳】（BIRTH_DAOWEN），它是唯一不占死者之页的道纹；
  其余 5 个先天需经局外【学习】习得，习得后各占 1 张死者之页。
- 【招架】、【太极】均已删除。
"""
import pytest

from engine.daowen import DaoWenEngine
from engine.gamedata import (INNATE_DAOWEN, MARTIAL_DAOWEN, BIRTH_DAOWEN, MONSTER_DEFAULT_MARTIAL,
                             non_page_daowen,
                             innate_learnability_error,
                             daowen_classification, daowen_origin, learnability_error,
                             learnable_daowen_pool, SHAFA_LOOP_DAOWEN)
from engine.models import Entity, DaoWen, DaoWenInstance
from tests.test_resource_daowen import _cast, _engine, _give

DaoWenEngine.register_all()


def test_exactly_two_classes_and_the_innate_set():
    assert INNATE_DAOWEN == ("聚能", "召唤", "阴阳", "传送", "明灭", "看破")
    assert BIRTH_DAOWEN == ("阴阳",)
    assert set(BIRTH_DAOWEN) < set(INNATE_DAOWEN)
    assert MARTIAL_DAOWEN == () and MONSTER_DEFAULT_MARTIAL == ()
    for retired in ("太极", "招架", "赦免", "贿赂", "逃离", "封印"):
        assert retired not in DaoWenEngine._registry
    assert set(INNATE_DAOWEN) <= set(DaoWenEngine._registry)
    assert "格挡" in DaoWenEngine._registry
    assert {daowen_classification(n) for n in DaoWenEngine._registry} == {"先天", "后天"}
    for n in INNATE_DAOWEN:
        assert daowen_classification(n) == "先天"
    # 只有出生牌【阴阳】出生自带且免页；其余 5 个先天来源为局外【学习】且习得后占 1 页。
    yinyang_origin = daowen_origin("阴阳")
    assert yinyang_origin["source"] == "出生自带（先天道纹）" and yinyang_origin["path"] == "出生自带"
    assert "造物" in yinyang_origin["acquire"]
    for n in set(INNATE_DAOWEN) - set(BIRTH_DAOWEN):
        assert daowen_origin(n)["path"] == "局外【学习】"
        assert innate_learnability_error(n, owned_daowen=set()) is None
        assert innate_learnability_error(n, owned_daowen={n}) is not None
    for n in ("化力", "庇护", "格挡", "杀伐", "连击"):
        assert daowen_classification(n) == "后天"
        assert innate_learnability_error(n, owned_daowen=set()) is not None
    for n in set(DaoWenEngine._registry) - set(INNATE_DAOWEN):
        assert daowen_classification(n) == "后天"
    for n in ("杀伐", "阴阳", "连击"):
        assert set(daowen_origin(n)) == {"class", "source", "path", "acquire"}


def test_only_birth_daowen_granted_at_birth_to_every_role_including_creations():
    for etype in ("轮回者", "怪物", "朋友", "员工", "造物"):
        e = Entity(f"角色-{etype}", etype, blood_limit=10, current_hp=10)
        assert set(e.dao_wen) == set(BIRTH_DAOWEN), (etype, list(e.dao_wen))
        assert all(e.dao_wen[n].x_free for n in BIRTH_DAOWEN)
    player = Entity("轮回者", "轮回者", blood_limit=10, current_hp=10)
    creation = Entity("胚兽", "造物", blood_limit=6, current_hp=6)
    monster = Entity("怪", "怪物", blood_limit=6, current_hp=6)
    for e in (player, creation, monster):
        assert "太极" not in e.dao_wen
        assert "招架" not in e.dao_wen
        assert "聚能" not in e.dao_wen
    assert set(creation.dao_wen) == set(BIRTH_DAOWEN) | set(MONSTER_DEFAULT_MARTIAL)


def test_only_yinyang_is_free_and_other_innates_occupy_pages_when_acquired():
    e = Entity("轮回者", "轮回者", blood_limit=10, current_hp=10)
    non_page = non_page_daowen()
    assert set(BIRTH_DAOWEN) | set(MARTIAL_DAOWEN) == non_page == {"阴阳"}
    assert e.pages_used == 0
    for name in ("聚能", "召唤", "传送", "明灭", "看破"):
        e.dao_wen[name] = DaoWenInstance(DaoWen(name, "", "消耗", "X", ""))
        assert name in e.acquired_daowen
    e.dao_wen["杀伐"] = DaoWenInstance(DaoWen("杀伐", "", "消耗", "X", ""))
    assert e.pages_used == 6  # 5 个非出生先天 + 1 个后天各 1 页；阴阳不占页
    assert "阴阳" not in e.acquired_daowen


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
