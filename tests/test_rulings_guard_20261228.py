# 层级：规则层
"""§8 遗物性格裁定不回退（2026-12-28 复述守护）。

四条已裁定事实，任何一条变动都必须先有用户新裁定：
1. 【猜疑】只计 1 场就定型；
2. 【偏执】不可丢弃（连本人也丢不掉）、不可被豪夺／封印，但绑定主人可【明灭】；
3. 【痴迷】强制启用、耐久∞、本人也停不掉、锁住持有栏；
4. 赤族的【血之诅咒】固定【痴迷】，且换种族时按普通遗物保留（不被先天件清空白名单带走）。
"""
import pytest

from engine.models import (Entity, GameState, Relic,
                           PARANOIA_EFFECT_TEXT, SUSPICION_BATTLES_TO_SETTLE,
                           can_operate_relic, relic_discard_block_reason,
                           swap_innate_relics, BLOOD_CURSE_RELIC, INNATE_RELIC_NAMES)


def _state_and_player():
    state = GameState()
    player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60,
                    mana_limit=10, current_mana=10)
    state.player = player
    return state, player


# ---------- 1. 猜疑 ----------

def test_suspicion_settles_in_one_battle():
    assert SUSPICION_BATTLES_TO_SETTLE == 1


# ---------- 2. 偏执 ----------

def test_paranoia_text_is_the_single_source():
    """【偏执】文案只引用 PARANOIA_EFFECT_TEXT：规则正文与引擎报错都是同一句话。"""
    import pathlib
    doc = pathlib.Path("规则正文.md").read_text(encoding="utf-8")
    assert PARANOIA_EFFECT_TEXT in doc
    source = pathlib.Path("engine/combat_parts/daowen_effect.py").read_text(encoding="utf-8")
    assert "PARANOIA_EFFECT_TEXT" in source


def test_paranoia_cannot_be_discarded_even_by_owner():
    state, player = _state_and_player()
    relic = Relic("偏执件", "效果", personality="偏执")
    relic.paranoia_owner_id = player.runtime_id
    state.relics.append(relic)
    assert relic_discard_block_reason(relic, operator=player, holder=player)


def test_paranoia_only_bound_owner_may_operate():
    state, player = _state_and_player()
    other = Entity(name="别人", entity_type="轮回者", blood_limit=60, current_hp=60)
    relic = Relic("偏执件", "效果", personality="偏执")
    relic.paranoia_owner_id = player.runtime_id
    assert can_operate_relic(relic, operator=player, holder=player) is True
    assert can_operate_relic(relic, operator=other, holder=player) is False
    assert can_operate_relic(relic, operator=None, holder=player) is False


# ---------- 3. 痴迷 ----------

def test_obsession_forces_enabled_and_unlimited_durability():
    state, player = _state_and_player()
    relic = Relic("长明芯", "效果", personality="痴迷")
    state.relics.append(relic)
    assert relic.enabled is True
    assert relic.is_eternal or relic.max_uses is None
    assert state.relic_acquisition_locked(player) is True


def test_obsession_cannot_be_switched_off_by_owner():
    """【明灭】在支付前就拒绝痴迷件——连持有者本人也关不掉。"""
    from engine.combat import CombatEngine
    from engine.dice import DiceEngine
    state, player = _state_and_player()
    state.phase = "in_combat"
    state.combat_subphase = "await_round_start"
    state.relics = [Relic("痴迷件", "效果", personality="痴迷")]
    combat = CombatEngine(state, DiceEngine(seed=1))
    with pytest.raises(ValueError, match="痴迷"):
        combat.prepare_mingmie(player, player, 1, ["痴迷件"])


# ---------- 4. 血之诅咒 ----------

def test_blood_curse_survives_race_swap_and_stays_obsessed():
    """换种族只清先天件；【血之诅咒】是普通遗物，换来换去都跟着人。"""
    assert BLOOD_CURSE_RELIC not in INNATE_RELIC_NAMES
    state, player = _state_and_player()
    player.relics.append(Relic(BLOOD_CURSE_RELIC, "[回终]支付生命20", personality="痴迷",
                              eternal=False))
    swap_innate_relics(player, "怪物")
    assert BLOOD_CURSE_RELIC in [r.name for r in player.relics]
    swap_innate_relics(player, "微光者")
    assert BLOOD_CURSE_RELIC in [r.name for r in player.relics]
    assert next(r for r in player.relics if r.name == BLOOD_CURSE_RELIC).personality == "痴迷"
