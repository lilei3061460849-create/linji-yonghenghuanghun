# 层级：规则层
"""规则层 · G1 不分敌我单人排队（规则正文·战斗行动）。"""
from __future__ import annotations

import pytest

from engine.models import Entity
from sim.build_learner import round_start_relic_choices
from tests.setup_support import begin_round, grant_extra_actions
from tests.test_priority_universal import _open_map_battle

pytestmark = pytest.mark.usefixtures("roomy_death_pages")


def _foe(name, mana, blood=40, hp=None):
    return Entity(name, "怪物", blood_limit=blood, current_hp=blood if hp is None else hp,
                  mana_limit=mana, current_mana=mana)


def _battle(tmp_path, *foes):
    """轮回者法限固定为 10，敌人按参数进场后回始排队。"""
    e = _open_map_battle(tmp_path, "queue", start_round=False)
    e.state.player.mana_limit = e.state.player.current_mana = 10
    e.state.enemies[:] = list(foes)
    for foe in foes:
        foe.relics = []
    started = begin_round(e, relic_choices=round_start_relic_choices(e), priority=None)
    assert started["success"], started
    return e


def _names(e):
    return [x.name for x in e.combat.turn_queue()]


def _skip(e, entity):
    ref = next(r for r, x in e.combat._combat_entity_refs().items() if x is entity)
    return e.execute_action("skip", {"actor_ref": ref})


def test_queue_ignores_sides_and_sorts_by_mana_blood_hp(tmp_path):
    e = _battle(tmp_path, _foe("高法", 20), _foe("低血", 5, blood=30), _foe("残血", 5, hp=10),
                _foe("满血", 5))
    assert _names(e) == ["高法", e.state.player.name, "满血", "残血", "低血"]
    assert e.combat.current_actor().name == "高法"


def test_only_current_actor_acts_and_skip_ends_only_itself(tmp_path):
    first, second = _foe("先手", 30), _foe("次手", 20)
    e = _battle(tmp_path, first, second)
    assert not _skip(e, e.state.player)["success"]
    assert _skip(e, first)["success"]
    assert e.combat.current_actor() is second        # 同侧队友照常轮到，没有被一起结束
    assert not _skip(e, first)["success"]
    assert _skip(e, second)["success"]
    assert e.combat.current_actor() is e.state.player
    assert _skip(e, e.state.player)["success"]
    assert e.state.combat_subphase == "await_round_end"


def test_actor_uses_all_its_actions_before_next(tmp_path):
    foe = _foe("敌", 5, blood=500)
    e = _battle(tmp_path, foe)
    player = e.state.player
    grant_extra_actions(player, 1)
    name = next(iter(n for n in ("杀伐", "阴阳") if n in player.dao_wen))
    for _ in range(2):
        assert e.combat.current_actor() is player
        result = e.execute_action("use_daowen", {"daowen_name": name, "x": 1,
                                                 "target_ref": "enemy:0"})
        assert result["success"], result
    assert e.combat.current_actor() is foe


def test_monster_phase_prepares_only_the_current_monster(tmp_path):
    e = _battle(tmp_path, _foe("先手", 30), _foe("次手", 20))
    prepared = e.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    assert [a["actor_ref"] for a in prepared["result"]["actors"]] == ["enemy:0"]


def test_newcomer_goes_to_the_tail(tmp_path):
    e = _battle(tmp_path, _foe("敌", 5))
    e.state.enemies.append(_foe("援军", 99))
    assert _names(e)[-1] == "援军"


def test_full_tie_rotates_each_round(tmp_path):
    e = _battle(tmp_path, _foe("甲", 20), _foe("乙", 20))
    first = _names(e)[:2]
    assert sorted(first) == ["乙", "甲"]
    e.combat.build_turn_order()
    assert _names(e)[:2] == first[::-1]
    e.combat.build_turn_order()
    assert _names(e)[:2] == first


def test_spell_window_goes_to_next_hostile_after_the_caster(tmp_path):
    early, late = _foe("前敌", 30), _foe("后敌", 5)
    e = _battle(tmp_path, early, late)
    player = e.state.player
    assert e._spell_window_holder(player) is late
    assert e._spell_window_holder(late) is None
