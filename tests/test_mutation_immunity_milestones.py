# 层级：规则层
"""§5 怪物异变改强化（2026-12-28 定版）验收。

口径：
- 删除异变 50 层【崩溃】致死；
- 怪物每累积 50 层异变，随机免疫一种「特殊事件致死/离场」；
- 免疫不重复、可累加；池子抽空后再叠层不再给；
- 免疫真的挡下对应事件（癌变／凡庸／雕塑）；
- 非怪物按自己的实时阈值触发迷失。
"""
import pytest

from engine.combat import CombatEngine
from engine.combat_events import CombatEventType
from engine.dice import DiceEngine
from engine.models import (Entity, GameState,
                           MUTATION_IMMUNITY_POOL, mutation_immunity_pool_for)


def _entity(name="怪物", entity_type="怪物", blood_limit=100, mana_limit=10):
    return Entity(name, entity_type, blood_limit=blood_limit, current_hp=blood_limit,
                  mana_limit=mana_limit, current_mana=0)


def _arena(monster=None):
    player = _entity("轮回者", "轮回者", blood_limit=60)
    monster = monster if monster is not None else _entity()
    state = GameState(player=player, enemies=[monster], phase="in_combat",
                      combat_subphase="await_round_start")
    return state, CombatEngine(state, DiceEngine(seed=7)), player, monster


# ---------- 池子口径 ----------

def test_monster_pool_is_the_three_special_events():
    """怪物池＝癌变／凡庸／雕塑；迷失只作用于微光者，不进怪物池。"""
    _, _, _, monster = _arena()
    assert mutation_immunity_pool_for(monster) == ("癌变", "凡庸", "雕塑")
    assert set(mutation_immunity_pool_for(monster)) <= set(MUTATION_IMMUNITY_POOL)


def test_non_monster_cannot_earn_mutation_immunity():
    _, _, player, _ = _arena()
    assert mutation_immunity_pool_for(player) == ()


# ---------- 叠层发放 ----------

def test_each_50_layers_grants_one_immunity_without_repeats():
    _, combat, _, monster = _arena()
    granted = []
    for target in (50, 100, 150):
        result = combat.pay_numeric_cost(monster, "异变", target - monster.mutation_count)
        assert result["owner"]["mutation"]["mutation_total"] == target
        granted = list(monster.mutation_immunities)
        assert len(granted) == target // 50
        assert len(set(granted)) == len(granted), "免疫不重复"
    assert sorted(granted) == sorted(mutation_immunity_pool_for(monster))


def test_pool_exhausted_stops_granting_but_monster_survives():
    """池子只有三件：叠到 200 层也只给三件，之后不再给，且始终不死。"""
    _, combat, _, monster = _arena()
    combat.pay_numeric_cost(monster, "异变", 200)
    assert monster.mutation_count == 200
    assert monster.is_alive and monster.current_hp == 100
    assert sorted(monster.mutation_immunities) == sorted(mutation_immunity_pool_for(monster))

    extra = combat._roll_mutation_immunity(monster)
    assert extra["granted"] == [] and extra["exhausted"] is True

    # 再叠 100 层：仍存活、免疫不再增加
    combat.pay_numeric_cost(monster, "异变", 100)
    assert monster.mutation_count == 300 and monster.is_alive
    assert len(monster.mutation_immunities) == 3


def test_no_collapse_death_and_no_collapse_event():
    _, combat, _, monster = _arena()
    monster.mutation_count = 45
    combat.pay_numeric_cost(monster, "异变", 5)
    assert monster.mutation_count == 50 and monster.is_alive
    died = [event for event in combat.event_stream
            if event.event_type == CombatEventType.ENTITY_DIED]
    assert died == []
    assert "崩溃" not in monster.lethal_counters()


# ---------- 免疫真的生效 ----------

def test_cancer_immunity_blocks_cancer_but_keeps_progress():
    _, combat, _, monster = _arena()
    monster.add_mutation(50)
    monster.mutation_immunities = ["癌变"]
    monster.last_healed_delta = 10 ** 6  # 远超癌变阈值
    assert combat.check_cancer(monster) is None
    assert monster.is_alive


def test_mediocrity_immunity_blocks_mediocrity():
    _, combat, _, monster = _arena()
    monster.mutation_immunities = ["凡庸"]
    monster.no_action_rounds = monster.no_damage_rounds = monster.no_net_change_rounds = 5
    result = combat._apply_mediocrity(monster, "连续五回合未能使战场局面变化")
    assert result and result[0]["immune"] is True
    assert monster.is_alive and monster.no_net_change_rounds == 0


def test_sculpture_immunity_blocks_sculpture():
    from engine.rules_source import special_events
    threshold = special_events.threshold("diaosu")
    state, combat, _, monster = _arena()
    monster.mutation_immunities = ["雕塑"]
    monster.current_mana = 0
    state.current_round = 10
    state.sculpture_check_round = 9
    state.zero_mana_rounds = {monster.runtime_id: threshold - 1}
    results = combat._settle_sculptures(set())
    assert [r.get("monster") for r in results] == []
    assert monster.is_sculptured is False and monster.is_alive

    # 对照：没有免疫的同层数怪物会被雕塑
    state2, combat2, _, plain = _arena(_entity("对照怪"))
    plain.current_mana = 0
    state2.current_round = 10
    state2.sculpture_check_round = 9
    state2.zero_mana_rounds = {plain.runtime_id: threshold - 1}
    assert combat2._settle_sculptures(set())
    assert plain.is_sculptured is True


# ---------- 非怪物迷失 ----------

def test_player_lost_at_own_threshold():
    _, combat, player, _ = _arena()
    threshold = player.mutation_lost_threshold()
    player.mutation_count = threshold - 5
    combat.pay_numeric_cost(player, "异变", 5)
    assert player.mutation_count == threshold
    assert player.is_alive is False and player.current_hp == 0
    assert player._death_ctx["subtype"] == "collapse"
    assert player._death_ctx["source"] == "迷失"


@pytest.mark.parametrize("layers", [0, 49, 50, 149, 150])
def test_monster_never_gets_lost_immunity(layers):
    _, combat, _, monster = _arena()
    monster.mutation_count = layers
    combat.pay_numeric_cost(monster, "异变", 1)
    assert "迷失" not in monster.mutation_immunities
