# 层级：实现层
"""Common ability moves: select instances, apply/restore them through one ledger."""
from tests.test_engine_v2_creations import new_game


SRC = {"who": "测试", "what": "初始持有"}


def transfer_game(*, count=1, keys=("dmg_square", "heal_square")):
    game, hero, enemy, merchant = new_game()
    game.basic.grant_ability(hero, "transfer_ability_set", "acquired", **SRC)
    for key in keys:
        game.basic.grant_ability(enemy, key, game.ability_origin(game.registry.abilities[key]), **SRC)
    assert game.use_ability(hero, "create_fixed_batch", count).valid
    game.basic.gain_action(hero, 2)
    return game, hero, enemy, merchant, game.characters[-count:]


def cast(game, caster, origin, dest, x, keys):
    params = {"choices": {"targets": {"recipient": dest.uid}, "abilities": {origin.uid: keys}}}
    return game.use_ability(caster, "transfer_ability_set", x, [origin], params=params)


def test_moves_live_instances_and_actual_battle_end_returns_them():
    game, hero, enemy, _, (char,) = transfer_game()
    card = enemy.ability("dmg_square")
    game.basic.set_ability_disabled(enemy, card, True, **SRC)
    sheet = cast(game, hero, enemy, char, 2, ["dmg_square", "heal_square"])
    assert sheet.valid and (hero.mana, hero.actions) == (9, 1)
    assert enemy.ability_keys() == [] and char.ability("dmg_square") is card and card.disabled
    game.close_turn(char)
    assert char.ability("dmg_square") is card
    assert all(status.remains is None for status in char.statuses)
    game.leave_battle(enemy)
    assert game.battle_over and not char.present
    assert enemy.ability("dmg_square") is card and enemy.has_ability("heal_square")
    assert char.ability_keys() == ["random_volley"]


def test_duplicate_keeps_original_and_retention_copies_one_card():
    game, hero, enemy, _, (char,) = transfer_game(keys=("random_volley", "dmg_square", "heal_square"))
    duplicate = enemy.ability("random_volley")
    original = enemy.ability("heal_square")
    born = char.ability("random_volley")
    game.basic.add_status(enemy, kind="保留", source_key=None, remains=None,
                          payload={"retain_transferred_ability": True}, values={"layers": 1}, **SRC)
    assert cast(game, hero, enemy, char, 3, ["random_volley", "heal_square", "dmg_square"]).valid
    assert enemy.ability("random_volley") is duplicate and char.ability("random_volley") is born
    assert not enemy.statuses
    assert enemy.ability("heal_square") is original and char.ability("heal_square") is not original
    assert not enemy.has_ability("dmg_square") and char.has_ability("dmg_square")
    game.leave_battle(enemy)
    assert enemy.has_ability("dmg_square") and enemy.ability("heal_square") is original
    assert char.ability_keys() == ["random_volley"]


def test_invalid_recipient_bad_selection_and_full_page_cost_nothing():
    game, hero, enemy, merchant, (char,) = transfer_game()
    full = game.ledger.checkpoint()
    assert not cast(game, hero, enemy, merchant, 1, ["heal_square"]).valid
    assert not cast(game, hero, enemy, char, 2, ["heal_square", "heal_square"]).valid
    assert not cast(game, hero, enemy, char, 2, ["heal_square", "unknown"]).valid
    game.page_limit = 2
    assert not cast(game, hero, enemy, char, 2, ["heal_square", "dmg_square"]).valid
    assert game.ledger.checkpoint() == full
    assert not char.has_ability("dmg_square") and enemy.has_ability("dmg_square")


def test_lowering_x_and_rewind_keep_payment_but_restore_the_card():
    game, hero, enemy, _, (char,) = transfer_game(keys=("dmg_square",))
    game.begin_round()
    card = enemy.ability("dmg_square")
    sheet = cast(game, hero, enemy, char, 3, ["dmg_square"])
    assert sheet.valid and sheet.x == 1 and hero.mana == 14
    assert char.ability("dmg_square") is card
    game.rewind_to_round_start()
    assert enemy.ability("dmg_square") is card and char.ability("dmg_square") is None and not char.statuses
    assert hero.mana == 14


def test_successive_moves_restore_to_first_owner():
    game, hero, enemy, _, (first, second) = transfer_game(count=2, keys=("heal_square",))
    card = enemy.ability("heal_square")
    assert cast(game, hero, enemy, first, 1, ["heal_square"]).valid
    assert cast(game, hero, first, second, 1, ["heal_square"]).valid
    assert second.ability("heal_square") is card
    game.leave_battle(enemy)
    assert enemy.ability("heal_square") is card and all(not c.has_ability("heal_square") for c in (first, second))
