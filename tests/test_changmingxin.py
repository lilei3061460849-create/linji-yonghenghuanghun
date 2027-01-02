# 层级：规则层
"""§6 造物续火《长明芯》（2026-12-28 定版）验收。

口径：
- 造物召唤时授予功能遗物《长明芯》，常驻被动、无耐久；
- 持有者的【阴阳】**不扣法力但受当前法力封顶**：不扣法力，但 X 仍受当前法力封顶（禁止做成代价 0）；
- [回终]自动发动阴阳 X（X＝法限，受当前法力封顶），目标默认随机敌方、指挥者可指定；
- 聚能方案作废：造物不靠聚能回法力，靠长明芯免扣；
- 召唤 X 由施法者自由分配血限／法限；
- 长明芯按普通遗物可被豪夺／封印／明灭，抢芯方（含轮回者）同样能免费打阴阳，不设防盗。
"""
import pytest

from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import (Entity, GameState, DaoWen, DaoWenInstance,
                           LONG_MING_XIN, LONG_MING_XIN_EFFECT, Relic)

import pytest
pytestmark = pytest.mark.usefixtures("roomy_death_pages")


def _state():
    state = GameState()
    player = Entity(name="贾凡", entity_type="轮回者", blood_limit=60, current_hp=60,
                    mana_limit=10, current_mana=10)
    state.player = player
    state.enemies = []
    state.phase = "in_combat"
    state.combat_subphase = "await_round_start"
    return state, player


def _combat(state):
    combat = CombatEngine(state, DiceEngine(seed=7))
    combat.reset_monster_activation()
    return combat


def _monster(name="靶怪", hp=200):
    return Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp)


def _summon(combat, player, mana_limit=4, blood=4, name="胚兽"):
    creations = combat._spawn_summon_creatures(
        player, 1, {"dao_wen": "召唤", "creation_mana_limit": mana_limit,
                    "creation_blood_limit": blood})
    return creations[0]


def _yinyang_calc(x):
    return {"dao_wen": "阴阳", "cost_type": "消耗", "cost": x, "x": x,
            "hits": x, "hit_damages": [x] * x}


# ==================== 召唤授予 ====================

def test_summon_grants_changmingxin_without_durability():
    state, player = _state()
    combat = _combat(state)
    being = _summon(combat, player)
    relics = [r for r in being.relics if r.name == LONG_MING_XIN]
    assert len(relics) == 1
    assert relics[0].effect == LONG_MING_XIN_EFFECT
    assert relics[0].current_uses is None and relics[0].max_uses is None, "长明芯无耐久"
    assert relics[0].enabled is True


def test_huhuan_creations_also_get_changmingxin():
    state, player = _state()
    combat = _combat(state)
    creations = combat._spawn_huhuan_creations(player, 2)
    assert len(creations) == 2
    for creation in creations:
        assert any(r.name == LONG_MING_XIN for r in creation.relics), creation.name


def test_summon_x_allocation_is_up_to_the_caster():
    """召唤 X 自由分配：法限点数×2，其余换血限（1点=6血限）。"""
    state, player = _state()
    combat = _combat(state)
    being = _summon(combat, player, mana_limit=3, blood=6)
    assert (being.mana_limit, being.blood_limit) == (3, 6)


# ==================== 不扣法力但受当前法力封顶 ====================

def test_changmingxin_holder_casts_yinyang_without_paying_mana():
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    state.enemies.append(target)
    being = _summon(combat, player, mana_limit=4, blood=4)
    mana_before = being.current_mana
    paid, error = combat.pay_daowen_mana(being, _yinyang_calc(4), target)
    assert error is None and paid == 0
    assert being.current_mana == mana_before, "免扣：一分法力都不该扣"


def test_changmingxin_still_caps_x_by_current_mana():
    """不扣法力但受当前法力封顶：X 仍不能超过当前法力。"""
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    being = _summon(combat, player, mana_limit=4, blood=4)
    being.current_mana = 1
    paid, error = combat.pay_daowen_mana(being, _yinyang_calc(4), target)
    assert paid == 0 and error and "无法完整承担法力4" in error


def test_without_changmingxin_yinyang_pays_normally():
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    being = _summon(combat, player, mana_limit=4, blood=4)
    being.relics = [r for r in being.relics if r.name != LONG_MING_XIN]
    paid, error = combat.pay_daowen_mana(being, _yinyang_calc(3), target)
    assert error is None and paid == 3 and being.current_mana == 1


def test_free_yinyang_only_applies_to_yinyang_not_other_daowen():
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    being = _summon(combat, player, mana_limit=4, blood=4)
    calc = {"dao_wen": "化力", "cost_type": "消耗", "cost": 2}
    paid, error = combat.pay_daowen_mana(being, calc, target)
    assert error is None and paid == 2 and being.current_mana == 2


# ==================== [回终]自动续火 ====================

def _round_end_entries(result):
    return [e for e in result["effects"]
            if isinstance(e, dict) and e.get("type") == "changmingxin_yinyang"]


def test_round_end_auto_casts_yinyang_with_mana_limit_as_x():
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    state.enemies.append(target)
    being = _summon(combat, player, mana_limit=3, blood=6)
    combat.round_start()
    result = combat.round_end()
    entries = _round_end_entries(result)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["entity"] == being.name and entry["x"] == 3
    assert entry["target"] == target.name
    damage = sum(e.get("actual_damage", 0) for e in entry["execution"]["effects"])
    assert damage == 9, "未指定分配时每击 X，总和 X²"
    assert target.current_hp == 200 - 9


def test_round_end_x_is_capped_by_current_mana():
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    state.enemies.append(target)
    being = _summon(combat, player, mana_limit=5, blood=2)
    being.current_mana = 2
    combat.round_start()
    entries = _round_end_entries(combat.round_end())
    assert entries and entries[0]["x"] == 2


def test_round_end_skips_when_no_mana_or_mana_limit():
    state, player = _state()
    combat = _combat(state)
    state.enemies.append(_monster())
    being = _summon(combat, player, mana_limit=0, blood=10)
    assert being.mana_limit == 0 and being.current_mana == 0
    combat.round_start()
    assert _round_end_entries(combat.round_end()) == []


def test_round_end_picks_random_enemy_by_default():
    state, player = _state()
    combat = _combat(state)
    a, b = _monster("怪甲"), _monster("怪乙")
    state.enemies.extend([a, b])
    _summon(combat, player, mana_limit=2, blood=6)
    combat.round_start()
    entries = _round_end_entries(combat.round_end())
    assert entries and entries[0]["target_pick"] == "随机"
    assert entries[0]["target"] in {a.name, b.name}


def test_round_end_target_can_be_designated_by_commander():
    state, player = _state()
    combat = _combat(state)
    a, b = _monster("怪甲"), _monster("怪乙")
    state.enemies.extend([a, b])
    being = _summon(combat, player, mana_limit=2, blood=6)
    combat.round_start()
    entries = _round_end_entries(combat.round_end(
        changmingxin_targets={being.runtime_id: str(b.runtime_id)}))
    assert entries and entries[0]["target"] == "怪乙"
    assert entries[0]["target_pick"] == "指定"
    assert a.current_hp == 200 and b.current_hp < 200


def test_round_end_ignores_designation_to_dead_or_self():
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    state.enemies.append(target)
    being = _summon(combat, player, mana_limit=2, blood=6)
    combat.round_start()
    entries = _round_end_entries(combat.round_end(
        changmingxin_targets={being.runtime_id: str(being.runtime_id)}))
    assert entries and entries[0]["target"] == target.name


# ==================== 抢芯战术 / 可被封印、明灭 ====================

def test_stolen_relic_lets_the_thief_cast_free_yinyang():
    """抢芯→免费打阴阳：长明芯是普通遗物，夺到就生效，不加防盗。"""
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    being = _summon(combat, player, mana_limit=4, blood=4)
    core = next(r for r in being.relics if r.name == LONG_MING_XIN)
    being.relics.remove(core)
    state.relics.append(core)
    assert combat._relic_active(player, LONG_MING_XIN) is True
    paid, error = combat.pay_daowen_mana(player, _yinyang_calc(6), target)
    assert error is None and paid == 0 and player.current_mana == 10


def test_disabled_relic_gives_up_the_discount():
    """【明灭】停用后长明芯不生效，阴阳照常扣法力。"""
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    being = _summon(combat, player, mana_limit=4, blood=4)
    next(r for r in being.relics if r.name == LONG_MING_XIN).enabled = False
    paid, error = combat.pay_daowen_mana(being, _yinyang_calc(3), target)
    assert error is None and paid == 3


def test_sealed_relic_gives_up_the_discount_and_the_round_end_cast():
    state, player = _state()
    combat = _combat(state)
    target = _monster()
    state.enemies.append(target)
    being = _summon(combat, player, mana_limit=3, blood=6)
    # 非玩家持有者的封印记在实体自身（与【封印】同一口径）
    being.sealed_relics[LONG_MING_XIN] = 2
    paid, error = combat.pay_daowen_mana(being, _yinyang_calc(2), target)
    assert error is None and paid == 2
    combat.round_start()
    assert _round_end_entries(combat.round_end()) == []


def test_changmingxin_can_be_haoduoed_through_the_action():
    """真走【豪夺】行动：夺走造物的长明芯。"""
    from engine.api import GameEngine
    from tests.setup_support import finish_initial_daowen

    engine = GameEngine(db_path="/tmp/linji_tests/test_changmingxin.db")
    engine.execute_action("setup_attributes", {"name": "贾凡", "blood_points": 11,
                                              "mana_points": 8})
    finish_initial_daowen(engine)
    engine.state.phase = "in_combat"
    player = engine.state.player
    player.dao_wen["豪夺"] = DaoWenInstance(
        DaoWen(name="豪夺", formula="", cost_type="消耗", cost_formula="5X",
               effect_formula=""), x_value=1)
    rival = Entity(name="对手", entity_type="怪物", blood_limit=100, current_hp=100)
    rival.relics = [Relic(name=LONG_MING_XIN, effect=LONG_MING_XIN_EFFECT,
                          tags=["造物", "功能遗物"])]
    engine.state.enemies.append(rival)
    engine.state.attribute_points = 100
    result = engine.execute_action("use_daowen", {
        "daowen_name": "豪夺", "x": 1, "target": rival.name,
        "relic_name": LONG_MING_XIN})
    assert result["success"], result
    assert not any(r.name == LONG_MING_XIN for r in rival.relics)
    assert any(r.name == LONG_MING_XIN for r in engine.state.relics)
    paid, error = engine.combat.pay_daowen_mana(
        player, _yinyang_calc(2), rival)
    assert error is None and paid == 0, "抢到芯的人也能免费打阴阳"
