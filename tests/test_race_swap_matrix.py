# 层级：规则层
"""§9 验收：各种族互变时先天遗物正确交换，且换过去之后各自的全套规则生效。

覆盖：
1. 6×6 换族矩阵：换族＝先失原种族先天件、再得新种族先天件；普通遗物与
   【血之诅咒】不动；
2. NPC 没有先天件（只有出生自带的【阴阳】）；
3. 【变形】走同一条交换路径，到期把原种族与原先天件换回来；
4. 换过去之后规则生效：怪物免死者之页、鲛族可走水流、血族[回终]照常结算。
"""
import itertools

import pytest

from engine.enums import RACE_IDENTITIES
from engine.models import (Entity, GameState, Relic, DaoWen, DaoWenInstance,
                           BLOOD_CLAN_RELIC, BLOOD_CURSE_RELIC, DRAGON_BLOOD_RELIC,
                           MERFOLK_BLOOD_RELIC, PREFERENCE_RELICS, RESONANCE_CORE_NAME,
                           RACE_INNATE_RELICS, swap_innate_relics)
from engine.daowen import DaoWenEngine
from engine.combat import CombatEngine
from engine.dice import DiceEngine


def _entity(race="微光者", name="被试"):
    entity = Entity(name=name, entity_type=race, blood_limit=60, current_hp=60,
                    mana_limit=10, current_mana=10)
    # 先按「出生就在该种族」补齐先天件，再谈换族。
    from engine.models import innate_relic_objects
    entity.relics = innate_relic_objects(race)
    return entity


def _innate_names(race):
    # 怪物的先天件是「随机一种偏爱」（池子里抽一件），不是五件齐发。
    if race == "怪物":
        return set(PREFERENCE_RELICS)
    return set(RACE_INNATE_RELICS[race])


def _assert_target_innates(entity, target):
    """目标种族的先天件必须到位：怪物恰好一枚偏爱，其它种族整组齐全。"""
    names = set(_names(entity))
    if target == "怪物":
        got = names & set(PREFERENCE_RELICS)
        assert len(got) == 1, f"怪物应恰好拿到一枚偏爱，实得{got}"
        return
    for name in RACE_INNATE_RELICS[target]:
        assert name in names, f"应得到【{name}】"


def _names(entity):
    return [relic.name for relic in entity.relics]


# ==================== 1. 6×6 矩阵 ====================

@pytest.mark.parametrize("source,target", list(itertools.product(RACE_IDENTITIES, repeat=2)))
def test_every_race_pair_swaps_exactly_the_innate_relics(source, target):
    entity = _entity(source)
    entity.relics.append(Relic(name="普通遗物", effect="不该被动"))
    entity.relics.append(Relic(name=BLOOD_CURSE_RELIC, effect="[回终]支付生命20",
                              personality="痴迷"))
    ordinary = {"普通遗物", BLOOD_CURSE_RELIC}

    result = swap_innate_relics(entity, target)

    _assert_target_innates(entity, target)
    expected = _innate_names(target)
    # 原种族独有的先天件必须消失（两族共有的件不重复发）
    for name in _innate_names(source) - expected:
        assert name not in _names(entity), f"{source}→{target} 应失去【{name}】"
    # 任何第三种族的先天件都不许出现
    for other in RACE_IDENTITIES:
        if other in (source, target):
            continue
        for name in _innate_names(other) - expected:
            assert name not in _names(entity), f"{source}→{target} 混进了【{name}】"
    # 普通遗物与【血之诅咒】始终不动
    assert ordinary <= set(_names(entity))
    assert set(result["removed"]) <= _innate_names(source)


def test_npc_race_has_no_innate_relic():
    entity = _entity("微光者")
    swap_innate_relics(entity, "NPC")
    innate_all = {name for names in RACE_INNATE_RELICS.values() for name in names}
    assert not (set(_names(entity)) & innate_all), "NPC 没有先天件"


# ==================== 2. 变形走同一路径 ====================

def _arena():
    state = GameState()
    player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60,
                    mana_limit=100, current_mana=100)
    state.player = player
    state.phase = "in_combat"
    state.combat_subphase = "await_round_start"
    monster = Entity(name="靶怪", entity_type="怪物", blood_limit=100, current_hp=100)
    state.enemies = [monster]
    combat = CombatEngine(state, DiceEngine(seed=5))
    combat.reset_monster_activation()
    return state, combat, player, monster


def test_bianxing_into_npc_then_back_restores_the_monster_innates():
    from engine.models import innate_relic_objects
    state, combat, player, monster = _arena()
    monster.relics = innate_relic_objects("怪物")
    combat.apply_daowen_effect(
        "变形", DaoWenEngine.resolve("变形", 1, target=monster, identity="NPC"),
        player, monster)
    assert monster.race == "NPC"
    assert not (set(_names(monster)) & set(PREFERENCE_RELICS))

    monster.tick_status_effects()
    assert monster.race == "怪物"
    assert set(_names(monster)) & set(PREFERENCE_RELICS), "到期把原先天件换回来"


# ==================== 3. 换过去之后规则生效 ====================

def test_transformed_monster_loses_the_death_page_exemption():
    """怪物免死者之页；被变形改成微光者后，页数规则立刻按微光者算。"""
    from engine.death_pages import resource_keys
    state, combat, player, monster = _arena()
    monster.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=1)
    assert resource_keys(monster) == set(), "怪物不受页数约束"
    combat.apply_daowen_effect(
        "变形", DaoWenEngine.resolve("变形", 1, target=monster, identity="微光者"),
        player, monster)
    assert monster.race == "微光者"
    assert ("道纹", "杀伐") in resource_keys(monster), "微光者要占页"


def test_transformed_merfolk_can_walk_water():
    from engine.api import GameEngine
    from tests.setup_support import finish_initial_daowen

    engine = GameEngine(db_path="/tmp/linji_tests/test_race_matrix.db")
    engine.execute_action("setup_attributes", {"name": "贾凡", "blood_points": 11,
                                              "mana_points": 6})
    finish_initial_daowen(engine)
    if sum(engine.state.resonance.values()) == 0:
        engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    engine.execute_action("setup_choose_region", {"region": "扭曲都市"})
    while engine.state.pending_relic_choices:
        engine.execute_action("choose_discovered_relic",
                              {"relic_name": engine.state.pending_relic_choices[0]})
    player = engine.state.player
    assert engine._entity_is_merfolk(player) is False
    # 轮回者的遗物放在 state.relics（不是 player.relics）
    engine.state.relics.append(Relic(name=MERFOLK_BLOOD_RELIC, effect="持有即视为鲛族"))
    assert engine._entity_is_merfolk(player) is True
    engine.state.relics = [r for r in engine.state.relics if r.name != MERFOLK_BLOOD_RELIC]
    assert engine._entity_is_merfolk(player) is False


def test_transformed_blood_clan_holder_still_settles_round_end():
    state, combat, player, monster = _arena()
    side = state.temp_friends
    being = Entity(name="胚兽", entity_type="造物", blood_limit=40, current_hp=40,
                   mana_limit=2, current_mana=2)
    side.append(being)
    combat.apply_daowen_effect(
        "变形", DaoWenEngine.resolve("变形", 1, target=being, identity="血族"),
        player, being)
    assert being.race == "血族" and BLOOD_CLAN_RELIC in _names(being)
    # 本回合没造成伤害 → [回终]支付生命20
    hp_before = being.current_hp
    combat.round_end()
    assert being.current_hp == hp_before - 20


def test_chizu_curse_survives_every_race_pair():
    entity = _entity("血族")
    entity.relics.append(Relic(name=BLOOD_CURSE_RELIC, effect="[回终]支付生命20",
                              personality="痴迷"))
    for race in RACE_IDENTITIES:
        swap_innate_relics(entity, race)
        assert BLOOD_CURSE_RELIC in _names(entity)
    assert DRAGON_BLOOD_RELIC not in _names(entity) and RESONANCE_CORE_NAME not in _names(entity)
