"""洗劫只在持有状态下夺碎片；必中X=给自身上buff（2026-09-28 最终口径：你选中的目标无法闪避，持续X）。"""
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
        "name": "贾凡", "blood_points": 11, "speed_points": 8, "mana_points": 6,
    })
    finish_initial_daowen(engine)
    engine.state.relics = []
    # 2026-10-13：遗物池删2件后随机发放漂移，本文件断言与开局遗物无关，清空钉死环境。
    engine.state.current_region = region
    engine.state.phase = "in_combat"
    engine.state.player.current_mana = 5
    engine.state.player.attack_power = 5
    return engine


def _monster(engine, *, name="靶怪", hp=500, atk=8, hits=1, shards=20, daowen=None):
    # 2026-10-25：怪物攻击并入玩家同一套面板后，击数＝[攻击次数]＝当前速度，
    # 故 speed_limit 必须与 hits 同值（旧面板两者可以各写一个数）。
    m = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
               speed_limit=hits, current_speed=hits,
               attack_count=hits, attack_power=atk, shards=shards, fake_shards=0)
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
    m = _monster(engine, shards=20)
    engine.combat.reset_monster_activation()
    engine.state.current_round = 1
    shards0 = engine.state.shards
    engine.combat.resolve_attack(engine.state.player, m, hit_index=0,
                                 is_must_hit=True, dodge=False)
    assert m.shards == 20
    assert engine.state.shards == shards0, "没洗劫时玩家碎片不应增加"


def test_shaifa_with_xijie_status_steals():
    engine = _engine()
    player = engine.state.player
    m = _monster(engine, shards=20)
    player.current_mana = 5
    player.add_status(StatusEffect(name="洗劫", value=2, remaining_rounds=2, source=player.name))
    shards0 = engine.state.shards
    engine.combat.resolve_attack(player, m, hit_index=0, is_must_hit=True, dodge=False)
    assert m.shards == 15
    assert engine.state.shards - shards0 == 5, f"洗劫应偷5碎片，实际+{engine.state.shards - shards0}"


def test_xijie_expired_no_longer_steals():
    engine = _engine()
    player = engine.state.player
    m = _monster(engine, shards=20)
    player.current_mana = 5
    player.add_status(StatusEffect(name="洗劫", value=0, remaining_rounds=0, source=player.name))
    shards0 = engine.state.shards
    engine.combat.resolve_attack(player, m, hit_index=0, is_must_hit=True, dodge=False)
    assert m.shards == 20
    assert engine.state.shards == shards0


# ==================== 必中X（2026-12-13 裁定：目标持续状态）====================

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


def test_bizhong_does_not_block_dodge():
    """2026-12-13 裁定：必中只封锁回合外发动道纹，不封锁闪避。"""
    engine = _engine()
    player = engine.state.player
    m = _monster(engine, hits=1, atk=8)
    m.speed_limit = m.current_speed = 4
    engine.combat.reset_monster_activation()
    engine.state.current_round = 0
    engine.combat.round_start()
    m.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source=player.name))
    hp0 = m.current_hp
    res = engine.combat.resolve_attack(player, m, hit_index=0,
                                       is_must_hit=False, dodge=True)
    assert res.get("dodge_success") is True
    assert m.current_hp == hp0
