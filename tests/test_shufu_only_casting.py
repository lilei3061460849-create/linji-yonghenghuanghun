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




