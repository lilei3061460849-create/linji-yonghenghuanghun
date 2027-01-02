# 层级：实现层
"""临时造物用同一队列、结算单、遗物栏和倒回账本。"""
import json
from pathlib import Path

import pytest

from engine_v2.creations import AbilityOrder
from engine_v2.game import Game
from engine_v2.model import Character


def new_game(*, creator_side="A"):
    other_side = "B" if creator_side == "A" else "A"
    hero = Character("hero", "甲", race_key="race_microlight", faction_key=creator_side,
                     mana_limit=20, blood_limit=90, hp=90, mana=20, points=25)
    enemy = Character("foe", "乙", race_key="race_microlight", faction_key=other_side,
                      mana_limit=1, blood_limit=90, hp=90, mana=1)
    merchant = Character("merchant", "商人", race_key="race_npc", faction_key=creator_side,
                         mana_limit=0, blood_limit=30, hp=30, mana=0)
    game = Game([hero, enemy, merchant], seed=7)
    sample = Path(__file__).resolve().parents[1] / "engine_v2/data/samples/relic_controls.json"
    seal = game.registry.install_ability(json.loads(sample.read_text(encoding="utf-8"))["entry"]).key
    for key in ("create_from_budget", "create_fixed_batch", "borrow_item", seal,
                "shift_relic_state", "random_volley", "dmg_square"):
        game.basic.grant_ability(hero, key, game.ability_origin(game.registry.abilities[key]),
                                 who="测试", what="持有")
    game.begin_round()
    return game, hero, enemy, merchant


def summon(game, actor, *, x=3, mana=None):
    params = {} if mana is None else {"creation_mana_limit": mana}
    assert game.use_ability(actor, "create_from_budget", x, params=params).valid
    return game.characters[-1]


@pytest.mark.parametrize("side", ["A", "B"])
def test_two_specs_share_birth_pipeline_and_queue(side):
    game, hero, _, _ = new_game(creator_side=side)
    default = summon(game, hero, x=3)
    assert (hero.mana, hero.actions) == (14, 0)
    game.basic.gain_action(hero, 1)
    explicit = summon(game, hero, x=5, mana=2)
    assert hero.mana == 4
    game.basic.gain_action(hero, 1)
    assert game.use_ability(hero, "create_fixed_batch", 2).valid
    fixed = game.characters[-2:]
    born = [default, explicit, *fixed]
    assert game.order[-4:] == born
    assert [(c.mana_limit, c.blood_limit, c.mana, c.hp) for c in born] == [
        (0, 18, 0, 18), (2, 6, 2, 6), (1, 6, 1, 6), (1, 6, 1, 6)]
    assert hero.mana == 2
    assert len({c.uid for c in born}) == len({c.name for c in born}) == 4
    for char in born:
        assert (char.race_key, char.faction_key, char.creation_controller) == ("race_npc", side, hero.uid)
        assert [(i.key, i.origin) for i in char.abilities] == [("random_volley", "innate")]
        assert char.actions == 1 and game.innate_relic(char) is None
        assert [r.key for r in char.relics] == ["everlight_core"] and char.relics[0].durability is None
    assert len({id(c.relics[0]) for c in born}) == 4
    assert game.registry.abilities["create_from_budget"].ops[0]["op"] == game.registry.abilities[
        "create_fixed_batch"].ops[0]["op"] == "admit_creations"


@pytest.mark.parametrize("mana", [True, -1, 2, 1.5, "1"])
def test_illegal_allocation_costs_nothing(mana):
    game, hero, _, _ = new_game()
    checkpoint = game.ledger.checkpoint()
    sheet = game.use_ability(hero, "create_from_budget", 3, params={"creation_mana_limit": mana})
    assert not sheet.valid and game.ledger.checkpoint() == checkpoint and len(game.characters) == 3


def test_entire_even_budget_can_go_to_mana():
    game, hero, _, _ = new_game()
    char = summon(game, hero, x=4, mana=2)
    assert (char.blood_limit, char.hp, char.mana_limit) == (0, 0, 2)
    assert char.alive and char.is_zeroed and char in game.order
    game.begin_round()
    assert char.is_dead and char not in game.order


def test_control_and_autonomy_spend_only_the_creation_action():
    game, hero, enemy, merchant = new_game()
    char = summon(game, hero, x=5, mana=2)
    game.basic.gain_action(hero, 1)
    order = AbilityOrder("random_volley", 2, (enemy,))
    with pytest.raises(ValueError):
        game.command_creation(merchant, char, order)
    with pytest.raises(ValueError):
        game.command_creation(enemy, char, order)
    assert game.command_creation(hero, char, order).valid
    assert (hero.actions, char.actions, char.mana) == (1, 0, 2)
    game.begin_round()
    game.basic.grant_ability(char, "dmg_square", "acquired", who="测试", what="持有")
    discovered = []

    def cautious(actor, options):
        assert actor is char
        discovered.extend(option.key for option in options)
        return options[-1]  # 自行挑免法力的一手

    assert game.act_for_creation(char, decide=cautious).ability.key == "random_volley"
    assert discovered == ["dmg_square", "random_volley"]
    assert (hero.actions, char.actions, char.mana) == (2, 0, 2)
    game.begin_round()
    assert game.act_for_creation(char).ability.key == "dmg_square"
    assert char.mana == 0


def test_manual_and_automatic_waiver_caps_and_prepaid_action():
    game, hero, enemy, _ = new_game()
    char = summon(game, hero, x=5, mana=2)
    game.basic.set_cell(char, "mana", 1, who="测试", what="只余一蓝")
    checkpoint = game.ledger.checkpoint()
    assert not game.use_ability(char, "random_volley", 2, [enemy]).valid
    assert game.ledger.checkpoint() == checkpoint
    active = game.use_ability(char, "random_volley", 1, [enemy])
    assert active.valid and (char.actions, char.mana) == (0, 1)
    game.end_round(commander=hero, trigger_targets={char.uid: enemy.uid})
    auto = [s for s in game.sheets if s.automatic]
    assert len(auto) == 1 and auto[0].actor is char and auto[0].x == 1 and auto[0].targets == [enemy]
    assert all(item.skipped for item in auto[0].costs)
    assert (char.actions, char.mana) == (0, 1)
    game.end_round()
    assert [s for s in game.sheets if s.automatic] == auto
    game.begin_round()
    game.basic.set_cell(char, "mana", 0, who="测试", what="空蓝")
    game.end_round()
    assert [s for s in game.sheets if s.automatic] == auto
    game.begin_round()
    game.basic.set_cell(char, "mana_limit", 0, who="测试", what="零限")
    game.basic.set_cell(char, "mana", 1, who="测试", what="超限场景")
    assert not game.use_ability(char, "random_volley", 1, [enemy]).valid
    game.end_round()
    assert [s for s in game.sheets if s.automatic] == auto


def test_random_enemy_is_ledgered_and_rewind_disarms_creation():
    game, hero, enemy, _ = new_game()
    other = Character("foe2", "丙", race_key="race_npc", faction_key=enemy.faction_key,
                      mana_limit=0, blood_limit=40, hp=40, mana=0)
    game.admit(other)
    assert game.use_ability(hero, "create_fixed_batch", 1).valid
    char = game.characters[-1]
    game.end_round()
    sheet, = [s for s in game.sheets if s.automatic]
    draw, = [d for d in game.ledger.draws if d.what == "触发随机敌方"]
    assert (draw.seed, draw.pool_size, draw.value) == (7, 2, sheet.targets[0].uid)
    assert sheet.targets[0] in (enemy, other)
    result = game.rewind_to_round_start()
    assert game.by_uid(char.uid) is None and char not in game.order
    assert not char.relics and not char.abilities and hero.mana == 19
    assert result["voided_draws"] >= 1


def test_changing_relic_hands_changes_the_free_action_and_reuses_controls():
    game, hero, enemy, _ = new_game()
    char = summon(game, hero, x=5, mana=2)
    item = char.relics[0]
    game.page_limit = 1
    assert not game.has_free_page(char)
    game.basic.gain_action(hero, 6)
    params = {"choices": {"relics": {char.uid: [item.pickup_seq]}}}
    assert game.use_ability(hero, "trial_hold_seal", 1, [char], params=params).valid and item.sealed
    before = char.mana
    assert game.use_ability(char, "random_volley", 1, [enemy]).valid and char.mana == before - 1
    game.close_turn(char)
    assert not item.sealed
    game.page_limit = game.acquired_count(hero) + 1
    assert game.use_ability(hero, "borrow_item", 1, [char], params=params).valid
    assert item in hero.relics and item not in char.relics and not game.has_free_page(hero)
    before = hero.mana
    assert game.use_ability(hero, "random_volley", 1, [enemy]).valid and hero.mana == before
    params = {"choices": {"relics": {hero.uid: [item.pickup_seq]}}}
    assert game.use_ability(hero, "shift_relic_state", 1, [hero], params=params).valid and not item.enabled
    assert game.use_ability(hero, "random_volley", 1, [enemy]).valid and hero.mana == before - 1
    assert game.use_ability(hero, "shift_relic_state", 1, [hero], params=params).valid and item.enabled
    game.end_round(commander=hero, trigger_targets={hero.uid: enemy.uid})
    auto, = [s for s in game.sheets if s.automatic]
    assert auto.actor is hero and hero.mana == before - 1
    game.close_turn(hero)
    assert item in char.relics and item not in hero.relics and item.durability is None


def test_real_death_pays_normal_output_and_battle_end_only_disperses_creations():
    game, hero, enemy, merchant = new_game()
    assert game.use_ability(hero, "create_fixed_batch", 2).valid
    killed, live = game.characters[-2:]
    before = enemy.points
    game.die(killed, killer_uid=enemy.uid)
    assert enemy.points == before + 1 and killed.is_dead and not game.battle_over
    available = hero.points
    game.leave_battle(enemy)
    assert game.battle_over and not live.present and live.alive and live not in game.order
    assert merchant.present and merchant.alive and hero.points == available
    assert not game.use_ability(live, "random_volley", 1, [hero]).valid
