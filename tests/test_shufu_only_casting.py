"""【束缚】不限制招架与闪避的回归测试。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine                                    # noqa: E402
from engine.models import Entity, StatusEffect                       # noqa: E402


def _engine():
    engine = GameEngine(rng_seed=1)
    player = Entity("轮回者", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=30, current_mana=30, speed_limit=9, current_speed=9,
                    attack_count=1, attack_power=8)
    target = Entity("靶怪", "怪物", blood_limit=500, current_hp=500,
                    speed_limit=6, current_speed=6, attack_count=1, attack_power=8)
    engine.state.player = player
    engine.state.enemies = [target]
    engine.state.friends = []
    engine.state.employees = []
    engine.state.temp_friends = []
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.combat._bind_existing_hp_hooks()
    return engine, player, target


def _bind(target):
    target.add_status(StatusEffect("束缚", 2, 1, "测试束缚"))


def test_shufu_does_not_block_dodge():
    engine, player, target = _engine()
    _bind(target)
    speed0 = target.current_speed
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, dodge=True)
    assert result.get("dodge_success") is True, result
    assert target.current_speed == speed0 - 1


def test_shufu_does_not_block_parry():
    engine, player, target = _engine()
    _bind(target)
    speed0 = target.current_speed
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, parry=True)
    assert result.get("parry_success") is True, result
    # 规则正文·战斗行动【招架】：真刀（分配伤害>0）成立后返还1点速度，
    # 所以净速度不变；这里只验证【束缚】不封锁招架这条路径。
    assert target.current_speed == speed0


def test_unbound_target_still_dodges_and_parries():
    engine, player, target = _engine()
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, dodge=True)
    assert result.get("dodge_success") is True, result

    engine, player, target = _engine()
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, parry=True)
    assert result.get("parry_success") is True, result
