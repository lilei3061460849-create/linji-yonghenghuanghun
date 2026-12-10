"""【束缚】不限制闪避与已经存在的招架状态；临时主动发动【招架】被拒绝（回归测试）。

2026-12-06 用户裁定：【招架】是【庇护】的衍生道纹，作为道纹受【束缚】限制；
但预先施加的招架状态在敌方回合生效不构成回合外行动，照常结算。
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


def _grant_parry(entity):
    from engine.models import DaoWen, DaoWenInstance
    entity.dao_wen["招架"] = DaoWenInstance(
        DaoWen(name="招架", formula="招架X", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_free=True)


def test_shufu_blocks_a_fresh_parry_declaration():
    """临时主动发动【招架】是道纹 → 受【束缚】限制；不付法力、伤害照常落地。"""
    engine, player, target = _engine()
    _grant_parry(target)
    _bind(target)
    mana0 = target.current_mana
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, parry=True, allocated_damage=10)
    assert result.get("parry_attempted") is True and result.get("parry_success") is False, result
    assert "束缚" in result.get("parry_fail_reason", "")
    assert target.current_mana == mana0
    assert result["damage_dealt"] == 10


def test_shufu_does_not_erase_a_pre_applied_parry_state():
    """预挂招架状态不是回合外行动：照常按 parry_hit_adjust 结算（2026-12-09 裁定）。
    d=10 ≥ 当前法力 m=6 → 承担 d−m=4 并消耗 1 层（旧「免疫」口径已废止）。"""
    engine, player, target = _engine()
    target.add_status(StatusEffect("招架", -1, 1, "测试"))
    _bind(target)
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, parry=True, allocated_damage=10)
    assert result.get("parry_success") is True and result["damage_dealt"] == 4, result


def test_unbound_target_still_dodges_and_parries():
    engine, player, target = _engine()
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, dodge=True)
    assert result.get("dodge_success") is True, result

    engine, player, target = _engine()
    _grant_parry(target)
    # 未受束缚可临时发动：付 1 法力（6→5，不返还），再按当前法力减免 10−5=5
    result = engine.combat.resolve_attack(
        player, target, hit_index=0, is_must_hit=False, parry=True, allocated_damage=10)
    assert result.get("parry_success") is True and result["damage_dealt"] == 5, result
    assert target.current_mana == 5, "主动发动付1不返还"
