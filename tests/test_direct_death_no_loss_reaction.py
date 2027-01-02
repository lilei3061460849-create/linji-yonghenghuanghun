# 层级：规则层
"""特殊死亡/离场不是额外的「失去生命」事件。"""
from unittest.mock import patch

from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import Entity, GameState


def test_debt_departures_do_not_emit_hp_loss_reactions_or_death_rewards():
    player = Entity("玩家", "轮回者", blood_limit=100, current_hp=100,
                    mana_limit=10, current_mana=10)
    enemy_side_debtor = Entity(
        "敌侧债友", "朋友", blood_limit=30, current_hp=20,
        attribute_points=-10, attribute_points_peak=0,
    )
    player_side_debtor = Entity(
        "己侧员工", "员工", blood_limit=30, current_hp=20,
        attribute_points=-10, attribute_points_peak=0,
    )
    state = GameState(phase="in_combat", current_round=1)
    state.player = player
    state.enemies = [enemy_side_debtor]
    state.friends = [player_side_debtor]
    combat = CombatEngine(state, DiceEngine())

    with patch.object(combat, "_fire_after_life_lost",
                      wraps=combat._fire_after_life_lost) as after_life_lost:
        effects = combat.settle_victory_paths()

    assert len([effect for effect in effects if effect["type"] == "debt_death"]) == 2
    for debtor in (enemy_side_debtor, player_side_debtor):
        assert debtor.current_hp == 0
        assert not debtor.is_alive and debtor.is_departed
        assert debtor.departure_reason == "还债"
        assert not getattr(debtor, "_death_triggers_emitted", False)
        assert debtor not in state.dead_monsters, "还债吞噬不是普通击杀/命零奖励"
    assert after_life_lost.call_count == 0, "还债直接吞噬不是一笔失血反应"
