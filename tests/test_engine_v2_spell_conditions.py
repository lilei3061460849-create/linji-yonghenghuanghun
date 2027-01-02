# 层级：实现层
"""A spell's event subject and its step targets are independently checked."""

import json
import warnings
from shutil import copytree

import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import DATA_DIR, Registry, SpecError
from engine_v2.targeting import UndeclaredStatusWarning
from tests.test_engine_v2_target_conditions import FIXTURE, battlefield, relic_spec, sample


def _fighters():
    owner = Character("p", "持有人", race_key="race_npc", faction_key="A",
                      blood_limit=60, hp=20, mana_limit=4, mana=4)
    foe = Character("e", "对手", race_key="race_npc", faction_key="B",
                    blood_limit=60, hp=60, mana_limit=4, mana=4)
    ally = Character("a", "友方", race_key="race_npc", faction_key="A",
                     blood_limit=60, hp=25, mana_limit=4, mana=4)
    game = Game([owner, foe, ally], seed=9)
    game.begin_round()
    key = game.registry.spec_for_name("再生").key
    game.basic.grant_ability(owner, key, "acquired", **FIXTURE)
    return game, owner, foe, ally, key


@pytest.mark.parametrize("condition", [
    {"subject_is_owner": True},
    {"conditions": [{"kind": "relation", "value": "self"}]},
])
def test_only_owner_hp_loss_triggers_the_spell(condition):
    game, owner, foe, ally, key = _fighters()
    assert game.define_spell(owner, "本人失血后再生", [{"ability": key, "x": 2}],
                             trigger={"event": "hp.loss", **condition})
    left = owner.actions
    game.basic.change_hp(foe, -1, **FIXTURE)
    game.basic.change_hp(ally, -1, **FIXTURE)
    assert (foe.hp, ally.hp, owner.hp, owner.mana) == (59, 24, 20, 4)
    game.basic.change_hp(owner, -1, **FIXTURE)
    assert (owner.hp, owner.mana, owner.actions) == (23, 2, left)


def test_spell_trigger_combines_relation_and_live_values_of_the_event_subject():
    game, owner, foe, ally, key = _fighters()
    conditions = [{"kind": "relation", "value": "enemy"},
                  {"kind": "number", "field": "hp", "op": "<", "value": 50}]
    assert game.define_spell(owner, "低血敌人失血后为自己再生", [{"ability": key, "x": 2}],
                             trigger={"event": "hp.loss", "conditions": conditions})
    conditions.clear()  # Caller edits cannot change the registered conditions.
    game.basic.change_hp(ally, -1, **FIXTURE)
    game.basic.change_hp(foe, -10, **FIXTURE)
    assert (foe.hp, owner.hp, owner.mana) == (50, 20, 4)
    game.basic.change_hp(foe, -1, **FIXTURE)
    assert (foe.hp, owner.hp, owner.mana) == (49, 24, 2)


def test_event_without_a_subject_does_not_use_the_actor_as_a_substitute():
    game, owner, _, _, key = _fighters()
    assert game.define_spell(owner, "缺主体的回终", [{"ability": key, "x": 2}],
                             trigger={"event": "round.end", "subject_is_owner": True})
    game.open_event("round.end", actor=owner)
    assert (owner.hp, owner.mana) == (20, 4)
    game.open_event("round.end", subject=owner)
    assert (owner.hp, owner.mana) == (24, 2)


@pytest.mark.parametrize("trigger, error, message", [
    ("hp.loss", ValueError, "须声明为对象"),
    ({"event": ["hp.loss"]}, ValueError, "时机没有登记"),
    ({"event": "hp.loss", "subject_is_owenr": True}, ValueError, "subject_is_owenr"),
    ({"event": "hp.loss", "subject_is_owner": "true"}, ValueError, "须是布尔值"),
    ({"event": "hp.loss", "conditions": {"kind": "relation"}}, SpecError, "AND 列表"),
    ({"event": "hp.loss", "conditions": [{"kind": "realtion", "value": "self"}]}, SpecError, "realtion"),
])
def test_malformed_trigger_is_rejected_before_definition_cost(trigger, error, message):
    game, owner, _, _, key = _fighters()
    before = (owner.actions, owner.mana, game.ledger.checkpoint())
    with pytest.raises(error, match=message):
        game.define_spell(owner, "错误触发条件", [{"ability": key, "x": 2}], trigger=trigger)
    assert (owner.actions, owner.mana, game.ledger.checkpoint()) == before
    assert not owner.spells


def test_status_spelling_is_diagnosed_at_each_entry_point():
    game, actor, *_ = battlefield()
    bad = {"kind": "status", "field": "格擋", "value": True}
    raw = sample()
    raw["target"]["conditions"].append(bad)
    with pytest.warns(UndeclaredStatusWarning, match="格擋"):
        game.registry.install_ability(raw)
    with pytest.warns(UndeclaredStatusWarning, match="格擋"):
        game.registry.install_relic(relic_spec({"mode": "enemy", "conditions": [bad]}))
    key = game.registry.spec_for_name("杀伐").key
    game.basic.grant_ability(actor, key, "acquired", **FIXTURE)
    with pytest.warns(UndeclaredStatusWarning, match="步骤1.*格擋"):
        assert game.define_spell(actor, "错误步骤状态", [{"ability": key, "x": 1,
                                "target": {"mode": "caster_enemy", "conditions": [bad]}}])
    with pytest.warns(UndeclaredStatusWarning, match="触发主体.*格擋"):
        assert game.define_spell(actor, "错误触发状态", [{"ability": key, "x": 1}],
                                 trigger={"event": "turn.begin", "conditions": [bad]})


def test_status_diagnostics_resolve_forward_references_in_loaded_data(tmp_path):
    data = tmp_path / "data"
    copytree(DATA_DIR, data)
    file = data / "relics.json"
    payload = json.loads(file.read_text(encoding="utf-8"))
    modes = next(r["active"] for r in payload["relics"] if r["key"] == "shield_pierce_crystal")
    modes["use"]["target"] = {"mode": "self", "conditions": [
        {"kind": "status", "field": "化力", "value": False},  # Declared by a later-loaded ability.
        {"kind": "status", "field": "化劦", "value": False},
    ]}
    file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    with warnings.catch_warnings(record=True) as recorded:
        warnings.simplefilter("always", UndeclaredStatusWarning)
        Registry(data_dir=data)
    messages = [str(w.message) for w in recorded if w.category is UndeclaredStatusWarning]
    assert len(messages) == 1 and "破障晶" in messages[0] and "化劦" in messages[0]
