# 层级：实现层
"""Selected creations combine in place via the shared panel, status and item ledger."""
from tests.test_engine_v2_ability_transfers import cast, transfer_game
from tests.test_engine_v2_creations import new_game


FIXTURE = {"who": "测试", "what": "合并夹具"}


def merge_game():
    game, caster, foe, merchant = new_game()
    game.basic.grant_ability(caster, "merge_creation_set", "acquired", **FIXTURE)
    assert game.use_ability(caster, "create_fixed_batch", 2).valid
    first, second = game.characters[-2:]
    game.basic.gain_action(caster)
    return game, caster, foe, merchant, first, second


def stack(game, char, layers, remains):
    return game.basic.add_status(char, kind="试验层数", source_key=None, remains=remains,
                                 payload={"stack_field": "layers"}, values={"layers": layers}, **FIXTURE)


def block(game, char, value, remains):
    return game.basic.add_status(char, kind="格挡", source_key=None, remains=remains,
                                 values={"pool": value}, listeners=({"on": "effect.before",
                                 "do": [{"action": "absorb", "field": "pool"}]},), **FIXTURE)


def set_fields(game, char, **values):
    for key, value in values.items():
        game.basic.set_cell(char, key, value, **FIXTURE)


def test_sums_panel_statuses_relics_with_no_kill_and_one_round_end_cast():
    game, caster, foe, merchant, absorbed, receiver = merge_game()
    set_fields(game, absorbed, blood_limit=30, hp=30, mana_limit=2, mana=1, points=2, mutation=2)
    set_fields(game, receiver, blood_limit=20, hp=15, mana_limit=3, mana=2, points=1, mutation=3)
    first = stack(game, absorbed, 2, 2)
    second = stack(game, receiver, 3, 3)
    shield1 = block(game, absorbed, 3, 1)
    shield2 = block(game, receiver, 4, 2)
    own_core, foreign_core = receiver.relics[0], absorbed.relics[0]
    item = game.basic.grant_relic(absorbed, "free_crystal", 2, **FIXTURE)
    assert item is not None
    roster = tuple(game.characters)
    mana, points = caster.mana, caster.points
    sheet = game.use_ability(caster, "merge_creation_set", 3, [receiver, absorbed])
    assert sheet.valid and sheet.x == 2 and caster.mana == mana - 10 and caster.actions == 0
    assert (receiver.blood_limit, receiver.hp, receiver.mana_limit, receiver.mana) == (50, 45, 5, 3)
    assert (receiver.points, receiver.mutation, receiver.actions) == (3, 5, 2)
    assert receiver.creation_controller == caster.uid
    assert tuple(game.characters) == roster and receiver in game.order and merchant in game.order
    assert absorbed.alive and not absorbed.present and absorbed not in game.order
    assert not game.corpses.records and not game.battle_over and caster.points == points
    assert not absorbed.statuses and first not in receiver.statuses
    assert second.values == {"layers": 5} and second.remains == 5
    assert shield1.owner_uid == receiver.uid and (shield1.remains, shield2.remains) == (1, 2)
    assert (shield1.values, shield2.values) == ({"pool": 3}, {"pool": 4})
    assert list(receiver.relics) == [own_core, foreign_core, item] and not absorbed.relics
    assert item.durability == 2 and receiver.ability_keys() == ["random_volley"]
    game.close_turn(receiver)
    assert shield1 not in receiver.statuses and shield2.remains == 1 and second.remains == 4
    game.end_round(commander=caster, trigger_targets={receiver.uid: foe.uid})
    auto, = [s for s in game.sheets if s.automatic]
    assert auto.actor is receiver and auto.x == 3 and receiver.mana == 3


def test_merge_rewind_restores_owner_lists_resources_and_keeps_prices():
    game, caster, foe, _, receiver, absorbed = merge_game()
    layers = stack(game, receiver, 2, 2)
    donor = stack(game, absorbed, 3, None)
    expiry = game.basic.add_status(absorbed, kind="过手后到期", source_key=None, remains=1,
                                   on_expire=({"op": "add_mutation", "amount": 1},), **FIXTURE)
    core = absorbed.relics[0]
    item = game.basic.grant_relic(absorbed, "free_crystal", 2, **FIXTURE)
    assert item is not None
    game.begin_round()
    assert game.use_ability(caster, "merge_creation_set", 2, [receiver, absorbed]).valid
    assert layers.values["layers"] == 5 and layers.remains is None
    assert expiry.owner_uid == receiver.uid
    game.close_turn(receiver)
    assert receiver.mutation == 1 and expiry not in receiver.statuses
    # 另一个已付代价发生在同一个被合并格子及移动后的遗物实例上。
    game.basic.pay(receiver, "mana", 1, **FIXTURE)
    game.basic.pay_relic(receiver, item, 1, **FIXTURE)
    game.rewind_to_round_start()
    assert (receiver.blood_limit, receiver.hp, receiver.mana_limit, receiver.mana) == (6, 6, 1, 0)
    assert (layers.values, layers.remains, receiver.mutation) == ({"layers": 2}, 2, 0)
    assert absorbed.alive and absorbed.present and absorbed in game.order and absorbed.mana == 1
    assert list(absorbed.statuses) == [donor, expiry] and expiry.owner_uid == absorbed.uid
    assert (expiry.remains, expiry.last_tick_round) == (1, None)
    assert list(absorbed.relics) == [core, item] and item.durability == 1
    assert caster.mana == 8 and not game.corpses.records
    game.close_turn(absorbed)
    assert absorbed.mutation == 1 and receiver.mutation == 0


def test_merge_checks_distinct_explicit_creations_and_pages_before_payment():
    game, caster, foe, merchant, one, two = merge_game()
    checkpoint = game.ledger.checkpoint()
    for targets in ([], [one, one], [one, foe], [one, merchant]):
        assert not game.use_ability(caster, "merge_creation_set", 2, targets).valid
    game.page_limit = 1
    assert not game.use_ability(caster, "merge_creation_set", 2, [one, two]).valid
    assert game.ledger.checkpoint() == checkpoint and one.present and two.present and caster.mana == 18


def test_merge_preserves_original_borrowed_instances_for_real_battle_end():
    game, caster, foe, _, (receiver, absorbed) = transfer_game(count=2, keys=("heal_square",))
    game.basic.grant_ability(caster, "merge_creation_set", "acquired", **FIXTURE)
    original = foe.ability("heal_square")
    assert cast(game, caster, foe, absorbed, 1, ["heal_square"]).valid
    assert game.use_ability(caster, "merge_creation_set", 2, [receiver, absorbed]).valid
    assert receiver.ability("heal_square") is original
    assert absorbed.ability("heal_square") is None and not absorbed.statuses
    game.leave_battle(foe)
    assert game.battle_over and foe.ability("heal_square") is original and not receiver.present


def test_single_explicit_target_lowers_x_and_leaves_same_creation():
    game, caster, _, _, one, two = merge_game()
    game.leave_battle(two)
    before = (tuple(game.order), one.hp, one.mana, tuple(one.relics), tuple(game.corpses.records))
    sheet = game.use_ability(caster, "merge_creation_set", 3, [one])
    assert sheet.valid and sheet.x == 1 and caster.mana == 13
    assert before == (tuple(game.order), one.hp, one.mana, tuple(one.relics), tuple(game.corpses.records))
