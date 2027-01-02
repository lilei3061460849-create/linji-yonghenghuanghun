# 层级：规则层
"""同名合并：当前耐久与耐久上限各自相加；残韵核心封顶＝当前耐久上限。"""
from engine.api import GameEngine
from engine.models import (Consumable, Relic, gain_resonance_core, get_resonance_core,
                           resonance_core_relic)
from tests.setup_support import finish_initial_daowen


def _engine(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "merge.db"), rng_seed=3)
    engine.execute_action("setup_attributes",
                          {"name": "甲", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine)
    return engine


def test_duplicates_merge_after_a_successful_action(tmp_path):
    engine = _engine(tmp_path)
    first = Relic("无名匣", "效果", current_uses=2, max_uses=3)
    engine.state.relics.append(first)
    engine.state.consumables.append(Consumable("无名匣", "效果", 3, 3))
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    result = engine.execute_action("setup_choose_region", {"region": "罪孽都市"})
    assert result["success"], result
    merged = [r for r in engine.state.relics + engine.state.consumables if r.name == "无名匣"]
    assert merged == [first]
    assert (first.current_uses, first.max_uses) == (5, 6)


def test_merged_resonance_core_cap_follows_max_uses(tmp_path):
    state = _engine(tmp_path).state
    state.relics[:] = [r for r in state.relics if r.name != "残韵核心"]
    state.relics.extend([resonance_core_relic(), resonance_core_relic()])
    state.merge_duplicate_items()
    player = state.player
    assert get_resonance_core(state) == 6
    assert player is not None
    assert gain_resonance_core(state, 5) == 6
