# 层级：规则层
"""规则层：战始遗物谁持有谁生效（G2）。"""
from engine.api import GameEngine
from engine.models import Entity, Relic


def _engine(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "g2.db"), save_dir=str(tmp_path), rng_seed=5)
    engine.state.player = Entity("P", "轮回者", blood_limit=30, current_hp=30, mana_limit=2, current_mana=2)
    return engine


def _plate():
    return Relic("防弹插板", "[血限]+10；持有者[战始]获得15格挡")


def test_player_and_enemy_holders_get_shield_at_battle_start(tmp_path):
    engine = _engine(tmp_path)
    engine.state.relics.append(_plate())
    foe = Entity("怪", "怪物", blood_limit=30, current_hp=30)
    foe.relics.append(_plate())
    bare = Entity("友", "朋友", blood_limit=30, current_hp=30)
    engine.state.enemies = [foe]
    engine.state.friends = [bare]
    engine.combat.process_relics("battle_start", {})
    assert engine.state.player.shield == 15
    assert foe.shield == 15
    assert bare.shield == 0
