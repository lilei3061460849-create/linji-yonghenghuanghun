# 层级：实现层
"""The unified heal primitive gives overflow to one eligible relic window."""
import pytest

from engine_v2.registry import SpecError
from tests.test_engine_v2_migration import SOURCE, grant_target_card, use_secondary
from tests.test_engine_v2_migration import pair as pair
from tests.test_engine_v2_relic_candidates import attach_stock, give_status


def shield(target):
    return sum(batch.values.get("block", 0) for batch in target.active_statuses("格挡"))


def heal_both(pair, index, amount):
    legacy, modern = pair.legacy[index], pair.modern[index]
    result = pair.old.state.apply_heal(legacy, amount)
    applied = pair.new.apply_heal(modern, amount, **SOURCE)
    assert applied == result["actual_heal"] and modern.hp == legacy.current_hp
    assert shield(modern) == legacy.shield
    return result


def test_book_side_overheal_is_converted_once_on_the_recipient_not_the_holder(pair):
    game = pair.new
    owner, friend, enemy = pair.modern
    old = pair.old.state
    old.friends = [pair.legacy[1]]
    old.enemies = [pair.legacy[2]]
    pair.legacy[1].entity_type = "朋友"
    game.basic.set_cell(friend, "faction_key", owner.faction_key, **SOURCE)
    a_old, a = attach_stock(pair, "overheal_to_block")
    b_old, b = attach_stock(pair, "overheal_to_block")
    third_old, third = attach_stock(pair, "overheal_to_block", index=1)
    pair.set_value(1, "hp", 146)
    game.begin_round()
    assert heal_both(pair, 1, 8)["wangyouxiang_block"] == 3 and shield(friend) == 3
    assert (a.durability, b.durability, third.durability) == (
        a_old.current_uses, b_old.current_uses, third_old.current_uses) == (2, 3, 3)
    assert not shield(owner) and not shield(enemy)
    assert heal_both(pair, 0, 4)["wangyouxiang_block"] == 4 and shield(owner) == 4
    assert heal_both(pair, 2, 4)["overheal"] == 4 and shield(enemy) == 0
    game.rewind_to_round_start()
    assert friend.hp == 146 and not shield(friend) and not shield(owner)
    assert (a.durability, b.durability, third.durability) == (1, 3, 3)


def test_other_side_uses_own_relic_and_no_overflow_means_no_wear(pair):
    game = pair.new
    _, enemy, other = pair.modern
    old, item = attach_stock(pair, "overheal_to_block", index=1)
    pair.legacy[1].entity_type = "轮回者"
    pair.legacy[1].relics.remove(old)
    pair.old.state.opponent_relics.append(old)
    pair.set_value(1, "hp", 145)
    assert heal_both(pair, 1, 6)["overheal"] == 0 and enemy.hp == 151
    assert item.durability == old.current_uses == 3
    assert heal_both(pair, 1, 4)["wangyouxiang_block"] == 4
    assert heal_both(pair, 2, 4)["overheal"] == 4 and shield(other) == 0
    assert item.durability == old.current_uses == 2
    give_status(pair, 1, "坏死", 2, payload={"block_heal": True})
    assert heal_both(pair, 1, 8)["overheal"] == 0 and shield(enemy) == 4
    assert item.durability == old.current_uses == 2


def test_later_overheal_listener_only_reads_the_unclaimed_remainder(pair):
    game = pair.new
    owner = pair.modern[0]
    spec = game.registry.install_relic({
        "key": "overflow_test_listener", "name": "溢出测试", "text": "仅供顺序对照。", "durability": 2,
        "listen": [{"on": "heal", "priority": 20, "when": {"subject_is_owner": True},
                    "do": [{"action": "run_ops", "consume_overheal": True,
                            "ops": [{"op": "add_resource", "resource": "points", "target": "self",
                                     "amount": {"ref": "event.overheal_remaining"}}]}]}],
    })
    second = game.basic.grant_relic(owner, spec.key, **SOURCE)  # Earlier acquisition, later priority.
    _, item = attach_stock(pair, "overheal_to_block")
    for _ in range(3):
        game.apply_heal(owner, 2, **SOURCE)
    assert (shield(owner), owner.points, item.durability, second.durability) == (6, 25, 0, 2)
    game.apply_heal(owner, 3, **SOURCE)
    assert (shield(owner), owner.points, item.durability, second.durability) == (6, 28, 0, 1)


def test_overheal_consumption_is_invalid_outside_the_heal_window(pair):
    with pytest.raises(SpecError, match="消费溢出回复"):
        pair.new.registry.install_relic({
            "key": "overflow_invalid", "name": "错误测试", "text": "仅供装载校验。",
            "listen": [{"on": "hp.loss", "do": [{"action": "run_ops", "consume_overheal": True, "ops": []}]}],
        })


def test_overflow_block_absorbs_real_damage_and_expires_after_two_owner_turns(pair):
    game = pair.new
    owner = pair.modern[0]
    legacy = pair.legacy[0]
    old, item = attach_stock(pair, "overheal_to_block")
    grant_target_card(pair, 1, "阴阳")
    assert heal_both(pair, 0, 5)["wangyouxiang_block"] == 5
    parts = {"hit_damages": [3, 0, 0]}
    assert use_secondary(pair, "阴阳", 3, old_extra=parts, params=parts).valid
    assert shield(owner) == legacy.shield == 2 and owner.hp == 151
    for left in (2, 0):
        legacy.tick_status_effects()
        game.close_turn(owner)
        assert shield(owner) == legacy.shield == left
        if left:
            game.begin_round()
    assert item.durability == old.current_uses == 2
