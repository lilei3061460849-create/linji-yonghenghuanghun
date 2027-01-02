# 层级：规则层
"""第2批 §1 化力口径：支付X法力得X层，每层全额抵消1次0～∞伤害，持续∞。

- 0伤害照样消耗1层；
- 代价与直接失去生命不是伤害，不消耗化力；
- 同名叠层（纯计数）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402


def _engine(suffix):
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    e = GameEngine(
        db_path=f"/tmp/linji_tests/test_batch2_huali_{suffix}.db",
        rng_seed=7,
        sealed_candidate_path=f"/tmp/linji_tests/test_batch2_huali_s_{suffix}.json",
    )
    e.execute_action("setup_attributes", {"name": "白某", "blood_points": 11, "mana_points": 6})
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


def _add_target(e, *, name="靶怪", hp=500):
    t = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp)
    e.state.enemies.append(t)
    return t


def _huali_layers(entity):
    return sum(s.value for s in entity.status_effects if s.name == "化力")


def test_huali_x2_grants_two_layers_permanent():
    e = _engine("x2_layers")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e)
    _give_dw(p, "化力", x=2)
    r = e.execute_action("use_daowen", {"daowen_name": "化力", "target_ref": "enemy:0", "x": 2})
    assert r["success"], r
    assert _huali_layers(enemy) == 2, "化力2 应得 2 层"
    st = next(s for s in enemy.status_effects if s.name == "化力")
    assert st.remaining_rounds == -1, "化力持续∞"


def test_huali_layer_fully_negates_any_amount_and_zero_consumes():
    e = _engine("full_negate")
    p = e.state.player
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="化力", value=2, remaining_rounds=-1, source="test"))
    hp0 = enemy.current_hp
    # 超大伤害被1层全额抵消
    d = e.combat._apply_hostile_damage(enemy, 9999, source=p)
    assert d["actual_damage"] == 0 and enemy.current_hp == hp0, d
    assert _huali_layers(enemy) == 1
    # 0伤害照样消耗1层
    d0 = e.combat._apply_hostile_damage(enemy, 0, source=p)
    assert d0["actual_damage"] == 0, d0
    assert _huali_layers(enemy) == 0


def test_huali_not_consumed_by_cost_or_direct_loss():
    e = _engine("not_consumed")
    p = e.state.player
    enemy = _add_target(e)
    enemy.add_status(StatusEffect(name="化力", value=2, remaining_rounds=-1, source="test"))
    hp0 = enemy.current_hp
    # 代价通道不消耗化力
    e.combat._apply_hostile_damage(enemy, 10, "代价", source=p)
    assert _huali_layers(enemy) == 2
    # 直接失去生命不消耗化力
    e.combat._raw_hp_loss(enemy, 10, ctx={"source": "direct"})
    assert _huali_layers(enemy) == 2
    assert enemy.current_hp == hp0 - 20


def test_huali_same_name_stacks_layers():
    e = _engine("stacks")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    enemy = _add_target(e)
    _give_dw(p, "化力", x=1)
    r1 = e.execute_action("use_daowen", {"daowen_name": "化力", "target_ref": "enemy:0", "x": 1})
    assert r1["success"], r1
    assert _huali_layers(enemy) == 1
    e.combat._ended_turn_sides.discard("player_side")
    e.combat._ended_turn_sides.discard("opponent_side")
    e.state.turn_side = "player_side"
    p.actions_used_this_round = 0
    r2 = e.execute_action("use_daowen", {"daowen_name": "化力", "target_ref": "enemy:0", "x": 2})
    assert r2["success"], r2
    assert _huali_layers(enemy) == 1 + 2
