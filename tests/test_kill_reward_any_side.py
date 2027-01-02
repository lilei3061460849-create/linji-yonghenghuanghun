# 层级：规则层
"""规则层：击杀产点敌我同规则，击杀者当场获得（G3）。"""
import math

from engine.api import GameEngine
from engine.models import Entity


def _engine(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "g3.db"), save_dir=str(tmp_path), rng_seed=5)
    engine.state.player = Entity("P", "轮回者", blood_limit=60, current_hp=60, mana_limit=3, current_mana=3)
    foe = Entity("怪", "怪物", blood_limit=60, current_hp=60, mana_limit=3, current_mana=3)
    friend = Entity("友", "朋友", blood_limit=60, current_hp=60)
    engine.state.enemies = [foe]
    engine.state.friends = [friend]
    return engine, engine.state.player, foe, friend


def _kill(engine, victim, killer):
    engine.combat._apply_hostile_damage(victim, 999, "普通", killer, ctx={
        "timing": "player_action", "source": "测试", "actor": killer,
        "target": victim, "mechanic": "damage"})
    assert victim.is_alive and victim.current_hp <= 0  # 归零，下回合开始仍为0才命零
    engine.combat.round_start({})
    assert not victim.is_alive


def test_enemy_killer_is_paid_immediately(tmp_path):
    engine, player, foe, friend = _engine(tmp_path)
    expected = math.ceil(friend.attribute_points_total * 0.2)
    before = foe.attribute_points
    pool = engine.state.attribute_points
    _kill(engine, friend, foe)
    assert foe.attribute_points == before + expected
    assert engine.state.attribute_points == pool


def test_player_kill_pays_pool_once_and_self_cost_dissipates(tmp_path):
    engine, player, foe, friend = _engine(tmp_path)
    pool = engine.state.attribute_points
    _kill(engine, foe, player)
    assert engine.state.attribute_points == pool + math.ceil(foe.attribute_points_total * 0.2)
    pool = engine.state.attribute_points
    _kill(engine, friend, friend)  # 死于自己支付的代价：消散
    assert engine.state.attribute_points == pool
    assert engine.combat.pool_kill_rewards()[1][0]["name"] == "怪"
