"""【必中】（2026-12-13 裁定）：持续X，目标回合外无法发动道纹；不按选中次数消耗；不穿透庇护；不阻止闪避。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from engine.daowen import DaoWenEngine  # noqa: E402
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect  # noqa: E402


def _engine():
    engine = GameEngine(rng_seed=1)
    player = Entity("轮回者", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=50, current_mana=50, speed_limit=9, current_speed=9,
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


def _give(entity, name):
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="", cost_formula="",
               effect_formula=""), x_value=0, x_free=True)


def test_bizhong_applies_duration_status_to_target():
    engine, player, target = _engine()
    _give(player, "必中")
    result = engine.combat.apply_daowen_effect("必中", DaoWenEngine.resolve("必中", 3, target=target), player, target)
    assert result is not None
    st = [s for s in target.status_effects if s.name == "必中"]
    assert st and st[0].remaining_rounds == 3
    assert not any(s.name == "必中" for s in player.status_effects)


def test_bizhong_blocks_out_of_turn_daowen_not_dodge():
    engine, player, target = _engine()
    target.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source=player.name))
    # 只封锁回合外发动道纹
    assert engine.combat.out_of_turn_daowen_blocked(target) is True
    # 不封锁闪避
    hp0 = target.current_hp
    r = engine.combat.resolve_attack(player, target, hit_index=0, is_must_hit=False, dodge=True)
    assert r.get("dodge_success") is True, r
    assert target.current_hp == hp0


def test_bizhong_does_not_consume_on_selection():
    engine, player, target = _engine()
    target.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source=player.name))
    engine.combat.resolve_attack(player, target, hit_index=0, is_must_hit=False, dodge=False, allocated_damage=1)
    st = [s for s in target.status_effects if s.name == "必中"]
    assert st and st[0].remaining_rounds == 2
