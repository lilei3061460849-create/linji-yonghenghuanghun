# 层级：实现层
"""A registered reroll changes the following eligible roll, not the whole action."""
import pytest

from engine.dice import DiceEngine
from engine.models import RELIC_PERSONALITIES
from engine.world import WorldActorState, WorldState
from engine_v2.game import Game
from engine_v2.registry import SpecError
from tests.test_engine_v2_migration import SOURCE
from tests.test_engine_v2_migration import pair as pair
from tests.test_engine_v2_relic_candidates import use_held_pair
from tests.test_engine_v2_relic_discovery import FIXED, configure, offer_names, use


def attach_tally(pair, game=None):
    owner = pair.modern[0]
    old = pair.old
    old._init_relic_pool()
    item = next(relic for relic in old.state.relics_pool if relic.name == "逆命筹")
    old.state.relics_pool.remove(item)
    old.state.relics.append(item)
    tally = (game or pair.new).basic.grant_relic(owner, "next_roll_tally", **SOURCE)
    assert (item.current_uses, item.max_uses) == (tally.durability, tally.max_durability) == (1, 1)
    return item, tally


def test_reroll_matches_legacy_discovery_replacing_only_one_dice_result(pair, monkeypatch):
    old, tally = attach_tally(pair)
    game = pair.new
    owner = pair.modern[0]
    sample = configure(pair, FIXED, legacy_name="锻造", durability={"current": "X", "maximum": "X"})
    names = [game.registry.relic(key).name for key in FIXED]
    monkeypatch.setattr(pair.old.combat, "_fixed_spec_consumable_pool", lambda: names)
    use_held_pair(pair, old, tally)
    assert owner.actions == 0 and pair.legacy[0].actions_used_this_round == 1
    assert game.reroll_credits.get() == pair.old.dice.rerolls_pending == 1
    use_held_pair(pair, old, tally, valid=False)
    assert game.reroll_credits.get() == pair.old.dice.rerolls_pending == 1
    cursor = len(game.ledger.draws)
    use(pair, "锻造", sample, 3)
    offer, = game.discoveries.pending(owner)
    assert offer_names(pair, offer) == pair.old.state.pending_item_choices
    draws = game.ledger.draws[cursor:]
    old_draws = pair.old.dice.get_history()[-3:]
    assert [d["rerolled"] for d in old_draws] == [True, False, False]
    assert [(d.first_index, d.result_index, d.pool_size) for d in draws] == [
        (3, 2, 3), (None, 2, 2), (None, 1, 1)]
    assert [d.result_index for d in draws] == [d["selected_index"] + 1 for d in old_draws]
    assert game.reroll_credits.get() == pair.old.dice.rerolls_pending == 0


def test_outside_use_and_world_activity_do_not_spend_an_action_or_consume_a_reroll(pair):
    owner, first, second = pair.modern
    game = Game(pair.modern, pair.new.registry, book_owner=owner, seed=17)
    old, tally = attach_tally(pair, game=game)
    pair.old.state.phase = "pre_battle"
    game.basic.set_cell(owner, "actions", 0, **SOURCE)
    result = pair.old.execute_action("use_relic", {"name": old.name})
    assert result["success"] and "action_cost" not in result
    assert game.has_valid_action(owner)
    sheet = game.use_relic(owner, tally)
    assert sheet.valid and [(c.resource, c.actual) for c in sheet.costs] == [("relic", 1)] and owner.actions == 0
    assert not game.has_valid_action(owner)
    world = WorldState.create(width=5, height=5, seed=3)
    world.add_actor(WorldActorState(owner.uid, owner.name, "player", 2, 2, faction="player", mode="manual"))
    assert game.map_actions.wait(world, owner.uid, 1) == 1
    assert not pair.old.dice.world_roll("测试世界", [1, 2])["rerolled"]
    assert game.reroll_credits.get() == pair.old.dice.rerolls_pending == 1
    # Avoid round-order ties consuming a roll when we test the next combat draw.
    for index, char in enumerate((first, second), 1):
        game.basic.set_panel(char, "mana_limit", 30 - index, **SOURCE)
    game.cleanup_battle_end()
    following = Game(pair.modern, game.registry, book_owner=owner, seed=17)
    following.begin_round()
    assert following.reroll_credits.get() == 1
    visible = following.ledger.checkpoint()
    assert following.basic.random_pool([1], count=2, **SOURCE) == []
    assert following.ledger.checkpoint() == visible
    assert following.basic.random_pool([1, 2], legacy_sample=True, **SOURCE)
    assert following.reroll_credits.get() == 1
    chosen = following.basic.random_slot([first.uid], **SOURCE)
    assert chosen == first.uid
    draw = following.ledger.draws[-1]
    assert (draw.first_index, draw.result_index, draw.pool_size) == (1, 1, 1)
    assert following.reroll_credits.get() == 0  # Even a same-result reroll is used.
    assert following.rewind_to_round_start()["voided_draws"] == 2
    assert following.reroll_credits.get() == 1 and tally.remaining_uses == 0
    following.basic.random_int(6, 9, **SOURCE)
    assert following.ledger.draws[-1].first_index is not None and following.reroll_credits.get() == 0


def test_credits_from_this_round_roll_back_but_item_wear_does_not(pair):
    game = pair.new
    owner, first, second = pair.modern
    for index, target in enumerate((first, second), 1):
        game.basic.set_panel(target, "mana_limit", 30 - index, **SOURCE)
    _, a = attach_tally(pair)
    b = game.basic.grant_relic(owner, "next_roll_tally", **SOURCE)
    game.begin_round()
    for item in (a, b):
        game.basic.set_cell(owner, "actions", 1, **SOURCE)
        assert game.use_relic(owner, item).valid
    assert game.reroll_credits.get() == 2
    for _ in range(3):
        game.basic.random_int(2, 5, **SOURCE)
    assert [d.first_index is not None for d in game.ledger.draws[-3:]] == [True, True, False]
    assert game.rewind_to_round_start()["voided_draws"] == 3
    assert game.reroll_credits.get() == a.durability == b.durability == 0


def test_world_style_personality_roll_does_not_use_next_roll_credit(pair):
    game = pair.new
    owner = pair.modern[0]
    _, item = attach_tally(pair)
    assert game.use_relic(owner, item).valid
    battle_rng = game.rng.getstate()
    for _ in range(game.registry.suspicion_battles):
        game.relics.battle_end()
    draw = game.ledger.draws[-1]
    previous = DiceEngine(seed=game.seed).world_roll("性格对照", list(RELIC_PERSONALITIES))
    assert game.registry.relic_personalities[item.personality] == previous["selected"]
    assert draw.stream == "world" and draw.first_index is None
    assert game.rng.getstate() == battle_rng and game.reroll_credits.get() == 1


def test_reroll_data_requires_positive_count_and_unambiguous_mode(pair):
    for amount, mode, error in ((0, {}, "正整数次数"), (True, {}, "正整数次数"),
                                (1, {"combat_only": True, "free_outside_battle": True}, "不可同时登记")):
        with pytest.raises(SpecError, match=error):
            pair.new.registry.install_relic({
                "key": "invalid_reroll_fixture", "name": "重投试验", "text": "仅供装载校验。",
                "active": {"use": {"target": "self", "ops": [{"op": "queue_rerolls", "amount": amount}], **mode}},
            })
