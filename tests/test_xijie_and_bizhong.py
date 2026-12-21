"""洗劫只在持有状态下夺属性点；必中按2026-12-13裁定为目标侧持续X的回合外道纹禁令。"""
import os
import sys

from tests.setup_support import finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.daowen import DaoWenEngine
from engine.dice import DiceEngine
from engine.models import DaoWen, DaoWenInstance, Entity, GameState, StatusEffect
from tests.monster_phase_support import resolve_monster_phase


def _engine(region="罪孽都市"):
    engine = GameEngine(rng_seed=1)
    engine.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11,  "mana_points": 6,
    })
    finish_initial_daowen(engine)
    engine.state.relics = []
    # 2026-10-13：遗物池删2件后随机发放漂移，本文件断言与开局遗物无关，清空钉死环境。
    engine.state.current_region = region
    engine.state.phase = "in_combat"
    engine.state.player.current_mana = 5
    return engine


def _monster(engine, *, name="靶怪", hp=500, atk=8, hits=1, attribute_points=20, daowen=None):
    # 2026-10-25：怪物攻击并入玩家同一套面板后，击数＝[攻击次数]＝当前速度，
    # 故 speed_limit 必须与 hits 同值（旧面板两者可以各写一个数）。
    m = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
                
                 attribute_points=attribute_points, fake_attribute_points=0)
    m.relics = []
    if daowen:
        for n, x in daowen.items():
            inst = DaoWenInstance(
                DaoWen(name=n, formula=f"{n}X", cost_type="异变" if n == "必中" else "消耗",
                       cost_formula="X", effect_formula=""),
                x_value=x)
            m.dao_wen[n] = inst
    engine.state.enemies.append(m)
    return m


# ==================== 洗劫（保持旧口径）====================

def test_shaifa_without_xijie_does_not_steal():
    engine = _engine()
    m = _monster(engine, attribute_points=20)
    engine.combat.reset_monster_activation()
    engine.state.current_round = 1
    attribute_points0 = engine.state.attribute_points
    engine.combat.resolve_attack(engine.state.player, m, hit_index=0)
    assert m.attribute_points == 20
    assert engine.state.attribute_points == attribute_points0, "没洗劫时玩家属性点不应增加"


def test_shaifa_with_xijie_status_steals():
    engine = _engine()
    player = engine.state.player
    m = _monster(engine, attribute_points=20)
    player.current_mana = 5
    player.add_status(StatusEffect(name="洗劫", value=2, remaining_rounds=2, source=player.name))
    attribute_points0 = engine.state.attribute_points
    engine.combat.resolve_attack(player, m, hit_index=0, allocated_damage=5)
    assert m.attribute_points == 15
    assert engine.state.attribute_points - attribute_points0 == 5, f"洗劫应偷5属性点，实际+{engine.state.attribute_points - attribute_points0}"


def test_xijie_expired_no_longer_steals():
    engine = _engine()
    player = engine.state.player
    m = _monster(engine, attribute_points=20)
    player.current_mana = 5
    player.add_status(StatusEffect(name="洗劫", value=0, remaining_rounds=0, source=player.name))
    attribute_points0 = engine.state.attribute_points
    engine.combat.resolve_attack(player, m, hit_index=0)
    assert m.attribute_points == 20
    assert engine.state.attribute_points == attribute_points0


# ==================== 必中X（2026-12-13 裁定：目标持续状态，窄门禁）====================

def test_bizhong_is_duration_debuff_on_target():
    """必中改为对目标施加持续X状态：回合外无法发动道纹，不按选中次数消耗。"""
    engine = _engine()
    player = engine.state.player
    m = _monster(engine, hits=1, atk=8)
    engine.state.player.current_mana = 99
    calc = DaoWenEngine.resolve("必中", 2, target=m)
    assert calc["duration"] == 2
    assert calc["cost_mutation"] == 2
    engine.combat.apply_daowen_effect("必中", calc, player, target=m)
    st = [s for s in m.status_effects if s.name == "必中"]
    assert st and st[0].remaining_rounds == 2
    assert not any(s.name == "必中" for s in player.status_effects)


def test_bizhong_x_costs_x_mutation():
    calc = DaoWenEngine.resolve("必中", 5)
    assert calc["cost_mutation"] == 5


def test_bizhong_does_not_block_non_daowen_active_action():
    """2026-12-13 裁定：必中不扩大为所有回合外主动行动封锁。"""
    engine = _engine()
    player = engine.state.player
    m = _monster(engine, hits=1, atk=8)
    m.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source=player.name))

    assert engine.combat.out_of_turn_daowen_blocked(m) is True
    assert not engine.combat.out_of_turn_active_action_blocked(
        m, out_of_turn=True, action_kind="use_relic")
