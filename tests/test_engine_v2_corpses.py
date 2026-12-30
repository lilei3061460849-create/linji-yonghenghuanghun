"""尸体账：模板记录与真实生死记录分离，面板快照不跟随活动对象。"""
from dataclasses import FrozenInstanceError

import pytest

from engine_v2.corpses import PanelSnapshot
from engine_v2.game import Game
from engine_v2.model import Character


def battle():
    actor = Character("a", "甲", race_key="race_microlight", faction_key="A",
                      blood_limit=66, hp=66, mana_limit=20, mana=20)
    targets = [Character(f"b{i}", "同名乙", race_key="race_microlight", faction_key="B",
                         blood_limit=18, hp=5, mana_limit=4, mana=4) for i in (1, 2)]
    game = Game([actor, *targets], seed=3)
    for key in ("register_corpse_templates", "dmg_square"):
        game.basic.grant_ability(actor, key, "acquired", who="测试", what="持有")
    game.begin_round()
    return game, actor, *targets


def test_creating_corpse_templates_only_writes_the_ledger_and_is_undoable():
    game, actor, template, enemy = battle()
    game.basic.pay(template, "mana", 2, who=template.name, what="预付法力")
    order = list(game.order)
    roster = list(game.characters)
    points = actor.points
    assert game.use_ability(actor, "register_corpse_templates", 2, [template]).valid
    assert (actor.mana, actor.actions, actor.points) == (14, 0, points)
    first, second = game.corpses.records
    assert first.cid != second.cid and first.name == second.name
    assert all(c.destroyed and c.source == "template" and c.source_uid == template.uid for c in (first, second))
    assert first.panel == second.panel == PanelSnapshot(18, 5, 4, 2)
    assert game.order == order and game.characters == roster and not game.battle_over
    assert not any(s.event in ("hp.zero", "leave") for s in game.sheets)
    with pytest.raises(FrozenInstanceError):
        first.panel.hp = 0
    game.basic.change_hp(template, -2, who=actor.name, what="测试模板后续失血")
    assert first.panel.hp == 5
    game.basic.gain_action(actor, 1)
    assert not game.use_ability(actor, "dmg_square", 1, [first]).valid
    assert (actor.mana, actor.actions) == (14, 1)
    game.rewind_to_round_start()
    assert not game.corpses.records and actor.mana == 14 and actor.points == points
    assert game.characters == roster and enemy.alive


def test_zero_and_formal_death_carry_different_immutable_panel_sources():
    game, actor, target, _ = battle()
    game.basic.pay(target, "mana", 2, who=target.name, what="预付法力")
    assert game.use_ability(actor, "dmg_square", 3, [target]).valid
    assert target.is_zeroed and target.alive and not game.corpses.records
    assert [c.after for c in game.ledger.changes if c.field_name == "pre_zero_panel"] == [PanelSnapshot(18, 5, 4, 2)]
    game.basic.pay(target, "mana", 1, who=target.name, what="归零后仍可支付")
    game.begin_round()
    corpse, = game.corpses.records
    assert corpse.pre_zero == PanelSnapshot(18, 5, 4, 2)
    assert corpse.panel == PanelSnapshot(18, 0, 4, 1)
    assert corpse.source == "death" and corpse.destroyed and corpse.source_uid == target.uid
    assert target.is_dead and target not in game.order and actor.points == 28 and not game.battle_over
    assert [c.after for c in game.ledger.changes if c.field_name == "corpse.registered"] == [corpse]
    game.rewind_to_round_start()
    assert not game.corpses.records and target.alive and target.is_zeroed and target in game.order
    assert actor.points == 25
    game.judge_deaths()
    newer, = game.corpses.records
    assert newer.cid != corpse.cid and newer.pre_zero == corpse.pre_zero


def test_limit_reduction_captures_panel_before_sync_and_new_zero_replaces_old_snapshot():
    game, actor, target, _ = battle()
    game.basic.set_panel(target, "blood_limit", 14, who=actor.name, what="降血限")
    assert (target.blood_limit, target.hp) == (14, 1)
    game.basic.set_panel(target, "blood_limit", 10, who=actor.name, what="降限归零")
    assert target.get("pre_zero_panel") == PanelSnapshot(14, 1, 4, 4)
    game.basic.change_hp(target, 3, who=actor.name, what="拉起")
    assert target.get("pre_zero_panel") is None
    game.basic.change_hp(target, -3, who=actor.name, what="再次归零")
    game.begin_round()
    corpse, = game.corpses.records
    assert corpse.pre_zero == PanelSnapshot(10, 3, 4, 4) and corpse.panel.hp == 0


def test_direct_death_uses_live_panel_and_corpse_race_and_leave_produces_no_record():
    game, actor, target, other = battle()
    game.die(target, corpse_race="race_monster", reason="事件死亡")
    corpse, = game.corpses.records
    assert corpse.pre_zero is None and corpse.panel == PanelSnapshot(18, 5, 4, 4)
    assert corpse.race_key == target.race_key == "race_monster" and target.hp == 0
    assert game.die(target)
    assert game.corpses.records == (corpse,)
    points = actor.points
    game.leave_battle(other)
    assert game.battle_over and other.alive and actor.points == points and game.corpses.records == (corpse,)


def test_template_on_the_losing_side_does_not_delay_actual_battle_end():
    game, actor, target, other = battle()
    game.use_ability(actor, "register_corpse_templates", 1, [target])
    game.leave_battle(other)
    game.die(target)
    assert game.battle_over and game.battle_result == "胜方阵营 A"
    assert [c.source for c in game.corpses.records] == ["template", "death"]
