# 层级：规则层
"""第一批Q09：残韵施法者满页二选一（放弃/自选替换），代码不得代选。"""
from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity
from tests.test_f1_f2_f4_execution import finish_initial_daowen

import pytest
pytestmark = pytest.mark.usefixtures("roomy_death_pages")


def _inst(name):
    return DaoWenInstance(DaoWen(name=name, formula="", cost_type="消耗",
                                  cost_formula="X", effect_formula=""))


def _setup():
    e = GameEngine(rng_seed=42)
    assert e.execute_action("setup_attributes",
                            {"blood_points": 11, "mana_points": 8})["success"]
    finish_initial_daowen(e)
    e.state.phase = "in_combat"
    p = e.state.player
    p.dao_wen.clear()
    for i in range(8):
        p.dao_wen[f"测试纹{i}"] = _inst(f"测试纹{i}")
    e.state.resonance_core = 3
    enemy = Entity(name="敌", entity_type="怪物", blood_limit=100, current_hp=100)
    enemy.dao_wen["杀伐"] = _inst("杀伐")
    e.state.enemies = [enemy]
    return e, p, enemy


_PARAMS = {"source_daowen": "杀伐", "resonance_type": "转换",
           "target_daowen": "脆弱", "target_ref": "enemy:0"}


def test_full_pages_no_autopick_rejects_and_keeps_core():
    e, p, enemy = _setup()
    r = e.execute_action("use_resonance", dict(_PARAMS))
    assert not r["success"], r
    assert "二选一" in r["error"]
    assert e.state.resonance_core == 3
    assert "脆弱" not in p.dao_wen and "测试纹0" in p.dao_wen
    assert "杀伐" in enemy.dao_wen


def test_full_pages_self_chosen_replace_succeeds():
    e, p, enemy = _setup()
    r = e.execute_action("use_resonance",
                         {**_PARAMS, "replace_daowen": "测试纹0"})
    assert r["success"], r
    assert "脆弱" in p.dao_wen and "测试纹0" not in p.dao_wen
    assert "脆弱" in enemy.dao_wen and "杀伐" not in enemy.dao_wen
    assert e.state.resonance_core == 2
