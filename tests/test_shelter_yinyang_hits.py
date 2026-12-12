"""庇护选中回归（#150 批次A）。

裁定：攻击按击选中；道纹按一次发动选中，不能把内部伤害段数重复计为多次选中。
不选中的失血不消耗庇护。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from engine.models import DaoWen, DaoWenInstance, StatusEffect  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402


def _engine():
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    e = GameEngine(db_path="/tmp/linji_tests/test_shelter_yinyang_hits.db", rng_seed=7,
                   sealed_candidate_path="/tmp/linji_tests/test_shelter_yinyang_s.json")
    e.execute_action("setup_attributes", {"name": "白某", "blood_points": 11, "speed_points": 8, "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "曲解"})
    e.execute_action("setup_choose_region", {"region": "乱葬岗"})
    e.state.phase = "in_combat"
    e.state.current_round = 2
    return e


def _give_dw(entity, name, x=1):
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""),
        x_value=x,
    )


def test_yinyang_consumes_shelter_once_per_cast():
    """阴阳3击命中带2层庇护的目标：整次发动被庇护抵消，第二层庇护保留。"""
    e = _engine()
    p = e.state.player
    p.current_mana = 99
    p.mana_limit = 99
    from engine.models import Entity
    enemy = Entity(name="靶怪", entity_type="怪物", blood_limit=200, current_hp=200)
    e.state.enemies.append(enemy)
    enemy.add_status(StatusEffect(name="庇护", value=2, remaining_rounds=-1, source="test"))

    _give_dw(p, "阴阳", x=3)
    before = enemy.current_hp
    r = e.execute_action("use_daowen", {
        "daowen_name": "阴阳",
        "target_ref": "enemy:0",
        "x": 3,
        "hit_damages": [1, 2, 3],
    })
    assert r["success"], r
    # 一次发动只消耗1层，整次效果失效；第二层庇护保留。
    assert enemy.current_hp == before
    shelter_left = sum(s.value for s in enemy.status_effects if s.name == "庇护")
    assert shelter_left == 1


def test_yinyang_with_zero_damage_segment_still_consumes_one_shelter_charge():
    """含0伤击的阴阳发动仍只消耗一次庇护。"""
    e = _engine()
    p = e.state.player
    p.current_mana = 99
    p.mana_limit = 99
    from engine.models import Entity
    enemy = Entity(name="靶怪", entity_type="怪物", blood_limit=200, current_hp=200)
    e.state.enemies.append(enemy)
    enemy.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))

    _give_dw(p, "阴阳", x=2)
    before = enemy.current_hp
    r = e.execute_action("use_daowen", {
        "daowen_name": "阴阳",
        "target_ref": "enemy:0",
        "x": 2,
        "hit_damages": [0, 2],
    })
    assert r["success"], r
    # 整次道纹选中被庇护抵消，不因内部伤害段数重复计数。
    assert enemy.current_hp == before
    shelter_left = sum(s.value for s in enemy.status_effects if s.name == "庇护")
    assert shelter_left == 0


def test_non_selection_hp_loss_does_not_consume_shelter():
    """不选中的失血（直接失血/代价）不消耗庇护。"""
    e = _engine()
    p = e.state.player
    p.add_status(StatusEffect(name="庇护", value=2, remaining_rounds=-1, source="test"))
    before_hp = p.current_hp
    # 直接失血不是“敌方选中”，不应消耗庇护。
    e.combat._raw_hp_loss(p, 3, ctx=None)
    assert p.current_hp == before_hp - 3
    shelter_left = sum(s.value for s in p.status_effects if s.name == "庇护")
    assert shelter_left == 2



def test_regular_daowen_selection_is_blocked_by_shelter():
    """庇护统一拦截普通道纹，而不依赖道纹效果分支内的特判。"""
    e = _engine()
    p = e.state.player
    p.current_mana = 99
    p.mana_limit = 99
    from engine.models import Entity
    enemy = Entity(name="靶怪", entity_type="怪物", blood_limit=200, current_hp=200)
    e.state.enemies.append(enemy)
    enemy.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    _give_dw(p, "化力", x=1)
    r = e.execute_action("use_daowen", {"daowen_name": "化力", "target_ref": "enemy:0", "x": 1})
    assert r["success"], r
    assert not any(s.name == "化力" for s in enemy.status_effects)
    assert not any(s.name == "庇护" for s in enemy.status_effects)
