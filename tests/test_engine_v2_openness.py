"""Plug in JSON examples to exercise the generic mechanisms, not named content."""
import json
from pathlib import Path

import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import SINGLE_TARGET_OPS, SpecError

SAMPLES = json.loads((Path(__file__).resolve().parents[1]
                      / "engine_v2/data/samples/openness.json").read_text(encoding="utf-8"))
FIXTURE = {"who": "测试", "what": "装入试验"}


def battlefield():
    caster, left, right = [Character(uid, uid, race_key="race_npc", faction_key=side,
                                     blood_limit=30, hp=30, mana_limit=2, mana=2)
                           for uid, side in (("caster", "A"), ("a", "B"), ("b", "B"))]
    return Game([caster, left, right], seed=7), caster, left, right


def install(game, caster, key):
    spec = game.registry.install_ability(next(entry for entry in SAMPLES["entries"] if entry["key"] == key))
    game.basic.grant_ability(caster, spec.key, "acquired", **FIXTURE)
    return spec


def test_all_selected_take_damage_and_panel_change():
    game, caster, left, right = battlefield()
    spec = install(game, caster, "trial_many_fields")
    game.begin_round()

    def panels():
        return [(c.hp, c.mana_limit, c.mana) for c in (left, right)]

    before = panels()
    result = game.use_ability(caster, spec.key, 1, [left, right])
    assert result.valid
    assert panels() == [(27, 3, 3), (27, 3, 3)]
    print(f"多目标 (生命, 法限, 法力)：{before} → {panels()}")


def test_surge_extend_and_disable_apply_and_expire_independently():
    game, caster, left, right = battlefield()
    spec = install(game, caster, "trial_many_statuses")
    cards = [game.basic.grant_ability(char, "heal_square", "acquired", **FIXTURE) for char in (left, right)]
    game.begin_round()
    result = game.use_ability(caster, spec.key, 1, [left, right])
    assert result.valid and all(card.disabled for card in cards)
    assert [(char.blood_limit, char.hp) for char in (left, right)] == [(31, 31)] * 2
    assert [char.statuses[0].remains for char in (left, right)] == [3, 3]
    print("批量状态：两目标血限/生命 30/30→31/31，各加时 2→3，均停用")
    game.close_turn(left)
    assert not cards[0].disabled and cards[1].disabled
    print(f"a 行动完毕后：停用状态 {[card.disabled for card in cards]}")
    game.close_turn(right)
    assert not cards[1].disabled


@pytest.mark.parametrize("op", sorted(SINGLE_TARGET_OPS))
@pytest.mark.parametrize("count", [2, "X"])
def test_single_subject_verbs_reject_multitarget_specs_on_load(op, count):
    game, *_ = battlefield()
    raw = {**SAMPLES["entries"][0], "target": {"mode": "explicit", "count": count}, "ops": [{"op": op}]}
    with pytest.raises(SpecError, match=rf"{op} 需要固定 1 名角色目标") as exc:
        game.registry.install_ability(raw)
    assert raw["key"] not in game.registry.abilities
    if count == 2 and op == "move_status":
        print(f"装载拒绝：{exc.value}")


def test_op_routes_from_one_cast_to_selected_self_other_and_all():
    game, caster, left, right = battlefield()
    spec = install(game, caster, "trial_op_recipients")
    game.begin_round()
    for char in game.characters:
        game.basic.change_hp(char, -2, **FIXTURE)
    assert game.use_ability(caster, spec.key, 1, [left]).valid
    result = [(c.hp, c.mana_limit, c.points) for c in (caster, left, right)]
    assert result == [(29, 3, 25), (26, 2, 26), (29, 2, 26)]
    print(f"同单三人 (生命, 法限, 点)：[(28, 2, 25)]×3 → {result}")


def test_listener_has_same_scopes_self_is_listener_not_cast_actor():
    game, caster, listener, chosen = battlefield()
    install(game, listener, "trial_op_recipients")
    game.basic.grant_ability(caster, "dmg_square", "acquired", **FIXTURE)
    game.begin_round()
    game.basic.change_hp(chosen, -3, **FIXTURE)
    assert game.use_ability(caster, "dmg_square", 1, [chosen]).valid
    assert (caster.mana_limit, listener.mana_limit, chosen.mana_limit) == (2, 3, 2)
    assert (caster.points, listener.points, chosen.points) == (26, 25, 26)
    assert (caster.hp, listener.hp, chosen.hp) == (30, 30, 28)
    print("监听：发起者法限 2→2，监听者 2→3；默认追加给所选者，生命 27→26→28")


@pytest.mark.parametrize("scope", ["typo", [], None])
def test_unknown_op_scopes_fail_to_load(scope):
    game, *_ = battlefield()
    raw = {**SAMPLES["entries"][0], "ops": [{"op": "lose_hp", "target": scope}]}
    with pytest.raises(SpecError, match="动作对象没有登记"):
        game.registry.install_ability(raw)
