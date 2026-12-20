"""【束缚】规则不再为已废止的闪避／招架机制提供例外。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine                                    # noqa: E402
from engine.models import Entity, StatusEffect                       # noqa: E402


def _engine():
    engine = GameEngine(rng_seed=1)
    player = Entity("轮回者", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=30, current_mana=30, speed_limit=9, current_speed=9,
                    attack_count=1, attack_power=8)
    target = Entity("靶怪", "怪物", blood_limit=500, current_hp=500,
                    mana_limit=6, current_mana=6,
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



def test_shufu_does_not_create_a_dodge_exception():
    engine, player, target = _engine()
    _bind(target)
    speed0 = target.current_speed
    with pytest.raises(TypeError, match="dodge"):
        engine.combat.resolve_attack(player, target, hit_index=0, dodge=True)
    assert target.current_speed == speed0




