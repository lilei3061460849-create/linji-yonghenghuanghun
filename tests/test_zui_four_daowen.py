"""罪孽都市道纹（2026-12-10 裁定后）：

- 【赦免】【贿赂】已删除；遗物状态控制由先天道纹【明灭】承接。
- 【烁金】【交易】仍在。
- 罪孽都市·四面体二 因赦免/贿赂删除而出现空位（不重排、不补替代道纹）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from engine.api import GameEngine
from engine.daowen import DaoWenEngine, ResonanceEngine
from engine.gamedata import REGION_EXCLUSIVE_DAOWEN
from engine.models import DaoWen, DaoWenInstance, Entity, Relic
from tests.setup_support import finish_initial_daowen

RETIRED = ("抢劫", "勒索", "赦免", "贿赂")


def _setup(mana=100, attribute_points=0):
    engine = GameEngine(rng_seed=42)
    engine.execute_action("setup_attributes", {"blood_points": 11,  "mana_points": 8})
    finish_initial_daowen(engine)
    engine.state.current_region = "罪孽都市"
    engine.state.phase = "in_combat"
    engine.state.player.current_mana = mana
    engine.state.attribute_points = attribute_points
    engine.state.fake_attribute_points = 0
    engine.state.relics = []
    return engine


def _grant(engine, names):
    for n in names:
        engine.state.player.dao_wen[n] = DaoWenInstance(
            DaoWen(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


def _add_monster(engine, name="靶怪", hp=100, attribute_points=0, fake=0):
    m = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
               )
    m.attribute_points = attribute_points
    m.fake_attribute_points = fake
    engine.state.enemies.append(m)
    return m


def _cast(engine, name, x, **extra):
    params = {"daowen_name": name, "x": x,
               "trigger_spell_choices": {}}
    params.update(extra)
    return engine.execute_action("use_daowen", params)


def test_retired_daowen_are_gone_from_registry_and_loops():
    DaoWenEngine.register_all()
    for name in RETIRED:
        assert name not in DaoWenEngine._registry
        with pytest.raises((ValueError, KeyError)):
            DaoWenEngine.resolve(name, 1)
        assert name not in REGION_EXCLUSIVE_DAOWEN["罪孽都市"]
        assert not any(name in (src, dst)
                       for loop in ResonanceEngine.CLOSED_LOOPS.values()
                       for src, _, dst in loop), name


def test_mingmie_is_innate_and_registered():
    DaoWenEngine.register_all()
    assert "明灭" in DaoWenEngine._registry
    calc = DaoWenEngine.resolve("明灭", 2, target=Entity(name="靶", entity_type="怪物"), relic_names=["甲", "乙"])
    assert calc["cost_type"] == "生命"
    assert calc["cost"] == 24
    assert calc["relic_toggle"] == 2


def test_mingmie_toggles_target_relic_states():
    engine = _setup(mana=50)
    _grant(engine, ["明灭"])  # 明灭是先天但不出生自带（2026-12-21）
    target = _add_monster(engine)
    target.relics = [Relic("甲", "e1", enabled=True), Relic("乙", "e2", enabled=False)]
    engine.state.player.current_hp = 50
    r = _cast(engine, "明灭", 2, target_ref="enemy:0", relic_names=["甲", "乙"])
    assert r["success"], r
    assert target.relics[0].enabled is False
    assert target.relics[1].enabled is True
    assert engine.state.player.current_hp == 26  # 50 - 12*2


def test_mingmie_cannot_toggle_eternal_relic_of_other():
    engine = _setup(mana=50)
    _grant(engine, ["明灭"])  # 明灭是先天但不出生自带（2026-12-21）
    target = _add_monster(engine)
    target.relics = [Relic("偏执遗物", "e1", enabled=True, eternal=True)]
    engine.state.player.current_hp = 50
    r = _cast(engine, "明灭", 1, target_ref="enemy:0", relic_names=["偏执遗物"])
    assert not r["success"]
    assert "偏执" in r["error"]
    assert target.relics[0].enabled is True
    assert engine.state.player.current_hp == 50


def test_shuojin_and_jiaoyi_still_registered():
    DaoWenEngine.register_all()
    shuo = DaoWenEngine.resolve("烁金", 2, caster=None)
    assert shuo["cost_type"] == "消耗" and shuo["cost"] == 2
    assert shuo["attribute_point_burn"] == 20
    jiao = DaoWenEngine.resolve("交易", 2)
    assert jiao["cost_type"] == "属性点" and jiao["cost_real_attribute_points"] == 30
    assert jiao["relic_discovery"] == 2


def test_sin_city_tetrahedron_two_has_gaps():
    tetra = ResonanceEngine.tetrahedra_of_region("罪孽都市")
    assert "罪孽都市·四面体二" in tetra
    # 赦免/贿赂 removed -> gaps remain (RESERVED_SLOT), not rearranged
    edges = tetra["罪孽都市·四面体二"]
    nodes = {n for e in edges for n in (e[0], e[2])}
    assert "赦免" not in nodes
    assert "贿赂" not in nodes
    assert "交易" in nodes
    assert "豪夺" in nodes
