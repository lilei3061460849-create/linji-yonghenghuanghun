"""怪物阶段事务与现行提交契约回归。

怪物阶段只接受 prepare 所列的单个合法道纹行动。旧 attack_actions 字段即使
为空也必须拒绝；非法提交不得在资源、生命、出手记录或事件流留下副作用。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance
from tests.setup_support import finish_initial_daowen, hand_priority_to_enemy


def _arena(seed: int = 1):
    """开战并推进到第 2 回合，怪物持有可结算的【烁金】。"""
    import tempfile

    save_dir = tempfile.mkdtemp(prefix="txn")
    engine = GameEngine(db_path=os.path.join(save_dir, "g.db"), rng_seed=seed,
                        save_dir=save_dir)
    started = engine.execute_action("setup_attributes", {
        "name": "L", "blood_points": 19, "mana_points": 6,
    })
    assert started["success"], started
    assert finish_initial_daowen(engine)
    assert engine.execute_action("setup_choose_resonance", {
        "resonance_type": "反转",
    })["success"]
    setup = engine.execute_action("setup_choose_region", {"region": "罪孽都市"})
    assert setup["success"], setup
    engine.state.energy = 0
    assert engine.execute_action("battle_start", {"relic_choices": {}})["success"]

    # 本测试钉的是事务，不依赖随机怪物数量或具体能力。
    engine.state.enemies[:] = engine.state.enemies[:1]
    engine.state.monster_reinforcements = []
    monster = engine.state.enemies[0]
    monster.attribute_points = 100
    monster.dao_wen.clear()
    assert engine.execute_action("round_start", {"relic_choices": {}})["success"]
    hand_priority_to_enemy(engine)
    prep1 = engine.execute_action("prepare_monster_phase", {})
    assert prep1["success"], prep1
    assert prep1.get("skipped") is True, prep1
    assert engine.execute_action("round_end", {})["success"]

    monster.dao_wen["烁金"] = DaoWenInstance(
        DaoWen(name="烁金", formula="", cost_type="", cost_formula="",
               effect_formula=""),
        x_value=2,
    )
    assert engine.execute_action("round_start", {"relic_choices": {}})["success"]
    hand_priority_to_enemy(engine)
    prepared = engine.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    return engine, monster, prepared


def _snapshot(engine):
    """记录可对比的战斗状态；失败恢复后从 state 重新读取实体。"""
    monster = engine.state.enemies[0]
    return {
        "round_used": sorted(engine.combat._monster_round_used(monster)),
        "activated": sorted(engine.combat._monster_activated.get(id(monster), set())),
        "x": {key: value.x_value for key, value in monster.dao_wen.items()},
        "monster_attribute_points": monster.attribute_points,
        "player_attribute_points": engine.state.attribute_points,
        "player_hp": engine.state.player.current_hp,
        "player_mana": engine.state.player.current_mana,
        "player_shield": engine.state.player.shield,
        "monster_actions_used": monster.actions_used_this_round,
        "events": [(event.event_type.value, event.actor_name, event.target_name)
                   for event in engine.state.combat_events],
    }


def _actors(prepared):
    return {actor["actor_ref"]: actor for actor in prepared["result"]["actors"]}


def _valid_choice(actor_ref: str) -> dict:
    return {
        "actor_ref": actor_ref,
        "daowen": {
            "name": "烁金",
            "trigger_spell_choices": {},
            "target_ref": "player:0",
        },
    }


@pytest.mark.parametrize("legacy_attacks", [[], [{"hits": []}]])
def test_retired_attack_actions_are_rejected_without_side_effects(legacy_attacks):
    engine, _, prepared = _arena()
    actor_ref = next(iter(_actors(prepared)))
    before = _snapshot(engine)
    choice = {**_valid_choice(actor_ref), "attack_actions": legacy_attacks}

    with pytest.raises(ValueError, match="attack_actions"):
        engine.combat.resolve_monster_phase([choice], prepared["result"])

    assert _snapshot(engine) == before


def test_invalid_daowen_choice_has_no_side_effects():
    engine, _, prepared = _arena()
    actor_ref = next(iter(_actors(prepared)))
    before = _snapshot(engine)
    choice = {
        "actor_ref": actor_ref,
        "daowen": {"name": "不存在的道纹", "trigger_spell_choices": {}},
    }

    with pytest.raises(ValueError):
        engine.combat.resolve_monster_phase([choice], prepared["result"])

    assert _snapshot(engine) == before


def test_repeated_daowen_this_round_is_legal():
    """同回合重复发动同一道纹合法；没有独立攻击字段参与提交。"""
    engine, monster, prepared = _arena()
    actor_ref = next(iter(_actors(prepared)))
    engine.state.attribute_points = 100
    monster.attribute_points = 100
    engine.combat._monster_round_used(monster).add("烁金")
    before = _snapshot(engine)

    engine.combat.resolve_monster_phase([_valid_choice(actor_ref)], prepared["result"])

    after = _snapshot(engine)
    assert after != before
    assert engine.state.attribute_points < before["player_attribute_points"]


def test_api_level_rejects_retired_attack_field_without_side_effects():
    """正式提交边界也拒绝旧普攻字段，且失败事务不改变战斗状态。"""
    engine, _, prepared = _arena()
    actor_ref = next(iter(_actors(prepared)))
    before = _snapshot(engine)
    result = engine.execute_action("resolve_monster_phase", {
        "token": prepared["result"]["token"],
        "choices": [{**_valid_choice(actor_ref), "attack_actions": []}],
    })

    assert result["success"] is False
    assert "attack_actions" in result["error"]
    assert _snapshot(engine) == before


def test_legal_submission_uses_one_daowen_action_and_can_repeat():
    """合法提交只包含一个道纹对象，依实际代价结算并允许同回合重复。"""
    engine, monster, prepared = _arena()
    actor_ref = next(iter(_actors(prepared)))
    engine.state.attribute_points = 100
    monster.attribute_points = 100
    from tests.setup_support import grant_extra_actions
    grant_extra_actions(monster, 1)

    first = engine.combat.resolve_monster_phase(
        [_valid_choice(actor_ref)], prepared["result"])
    assert "烁金" in engine.combat._monster_round_used(monster)
    assert monster.attribute_points == 100
    assert engine.state.attribute_points == 80
    assert any(row.get("daowen_activated") == "烁金" for row in first)

    prepared_again = engine.combat.prepare_monster_phase()
    second = engine.combat.resolve_monster_phase(
        [_valid_choice(actor_ref)], prepared_again)
    assert any(row.get("daowen_activated") == "烁金" for row in second)
    assert engine.state.attribute_points == 60
