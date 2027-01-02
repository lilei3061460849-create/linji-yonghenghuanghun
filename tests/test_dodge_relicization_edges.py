# 层级：规则层
"""独立闪避系统删除后的边界：不保留闪避事件、记账或速度扣除入口。

【窥隙法匣】的现行触发是成功中断法术，见 test_relic_field_triggers.py；
旧“闪避后攒法力”与【急速】闪避计数分支不得复活。
"""
from engine.api import GameEngine
from engine.combat_events import CombatEventType


def test_retired_dodge_runtime_surfaces_are_absent():
    engine = GameEngine(rng_seed=7)
    combat = engine.combat
    for name in ("_note_dodge", "_spend_dodge_speed", "charge_reaction_penalty"):
        assert not hasattr(combat, name), name
    assert not hasattr(CombatEventType, "DODGE_DECLARED")
    assert not hasattr(engine.state.player, "_jisu_dodges")
