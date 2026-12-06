"""【束缚】不限制闪避，也不限制招架（回归测试）。

【束缚】封的是受击方的直接发动道纹；闪避与招架都是回合外的通用规则（规则正文·§七
「被动行动」），不是道纹、不需要持有任何东西，受击时逐击照常可选
（直接发动被【束缚】拒绝、条件法术照常的口径见 test_shufu_cast_only / test_parry_universal_rule）。
"""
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
        player, target, hit_index=0, is_must_hit=False, parry=True, allocated_damage=10)
    assert result.get("parry_attempted") is True and result.get("parry_success") is True, result
    assert result["damage_dealt"] == 0, "真刀被招架：免疫该击伤害"
    assert target.current_speed == speed0, "逐击付 1 点速度，真刀返还 1 点"


def test_unbound_target_still_dodges_and_parries():
    engine, player, target = _engine()
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, dodge=True)
    assert result.get("dodge_success") is True, result

    engine, player, target = _engine()
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, parry=True, allocated_damage=10)
    assert result.get("parry_success") is True and result["damage_dealt"] == 0, result
