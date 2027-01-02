# 层级：实现层
"""Event tools can use separate, preflighted modes without a per-item branch."""
import pytest

from engine.models import Consumable, Relic
from engine_v2.game import Game
from engine_v2.registry import SpecError
from tests.test_engine_v2_migration import SOURCE, grant_target_card, use_secondary
from tests.test_engine_v2_migration import pair as pair
from tests.test_engine_v2_relic_candidates import use_held_pair


def equip_nail(pair, game=None):
    game = game or pair.new
    old = Consumable("镇魂铁钉", "束缚", 3, 3)
    pair.old.state.consumables.append(old)
    item = game.basic.grant_relic(pair.modern[0], "soul_shackle_nail", **SOURCE)
    assert (item.durability, item.max_durability) == (3, 3)
    return old, item


def use_nail(pair, old, item, *, index=1, zero=False, valid=True):
    return use_held_pair(pair, old, item, valid=valid,
                         old_extra={"target_ref": "player:0" if index == 0 else f"enemy:{index - 1}", "zero_mana": zero},
                         target=pair.modern[index], mode="zero_mana" if zero else "use")


def enemy_runner(pair):
    foe = pair.modern[1]
    pair.legacy[1].entity_type = "轮回者"
    pair.new.basic.set_cell(foe, "reincarnator", True, **SOURCE)
    return foe


def test_base_mode_shackles_innate_abilities_without_blocking_acquired_actions(pair):
    game = pair.new
    owner, foe, _ = pair.modern
    old, item = equip_nail(pair)
    use_held_pair(pair, old, item, valid=False)  # 显式目标必填
    use_nail(pair, old, item, zero=True, valid=False)  # 靶子是怪物
    assert (owner.actions, item.durability) == (1, 3)
    result = use_nail(pair, old, item)
    assert [(c.resource, c.actual) for c in result.costs] == [("action", 1), ("relic", 1)]
    status, = foe.active_statuses("束缚")
    assert status.remains == 2 and pair.legacy[1].has_status("束缚")
    grant_target_card(pair, 1, "召唤")
    grant_target_card(pair, 1, "杀伐")
    assert not use_secondary(pair, "召唤", 1, target=None).valid
    assert use_secondary(pair, "杀伐", 1).valid and owner.hp == 150
    pair.legacy[1].tick_status_effects()
    game.close_turn(foe)
    assert status.remains == 1
    game.begin_round()
    pair.legacy[1].tick_status_effects()
    game.close_turn(foe)
    assert not foe.active_statuses("束缚") and not pair.legacy[1].has_status("束缚")


def test_zero_mode_pays_two_even_if_sheltered_and_fails_preflight_at_one(pair):
    game = pair.new
    owner = pair.modern[0]
    foe = enemy_runner(pair)
    old, item = equip_nail(pair)
    grant_target_card(pair, 1, "庇护")
    assert use_secondary(pair, "庇护", 1, target=1).valid
    assert use_nail(pair, old, item, zero=True).valid
    assert not foe.active_statuses("束缚") and not pair.legacy[1].has_status("束缚")
    assert not foe.active_statuses("庇护") and item.durability == 1 and foe.mana > 0
    game.basic.set_cell(owner, "actions", 1, **SOURCE)
    previous = (foe.mana, game.ledger.checkpoint())
    refused = use_nail(pair, old, item, zero=True, valid=False)
    assert "耐久不足" in refused.forbid_reason
    assert not refused.costs and owner.actions == item.durability == 1
    assert (foe.mana, game.ledger.checkpoint()) == previous
    assert use_nail(pair, old, item).valid
    assert foe.mana == previous[0] and item.durability == 0


def test_mana_zero_is_resource_loss_not_payment_and_rewinds_without_refund(pair):
    game = pair.new
    foe = enemy_runner(pair)
    old, item = equip_nail(pair)
    old_bell = Relic("避风铃", "")
    pair.old.state.opponent_relics.append(old_bell)
    bell = game.basic.grant_relic(foe, "block_rebound_bell", **SOURCE)
    game.begin_round()
    assert use_nail(pair, old, item, zero=True).valid
    assert foe.mana == pair.legacy[1].current_mana == 0
    assert item.durability == 1 and bell.durability == old_bell.current_uses == 5
    assert not foe.active_statuses("格挡") and pair.legacy[1].shield == 0
    game.rewind_to_round_start()
    assert foe.mana == 30 and item.durability == 1 and not foe.active_statuses("束缚")


def test_event_tool_can_target_the_book_owner_outside_combat_without_an_action(pair):
    owner = pair.modern[0]
    game = Game(pair.modern, pair.new.registry, book_owner=owner, seed=17)
    pair.old.state.phase = "pre_battle"
    old, item = equip_nail(pair, game)
    game.basic.set_cell(owner, "actions", 0, **SOURCE)
    original = pair.old.execute_action("use_relic", {"name": old.name, "target_ref": "player:0", "zero_mana": True})
    assert original["success"] and "action_cost" not in original
    sheet = game.use_relic(owner, item, target=owner, mode="zero_mana")
    assert sheet.valid and [(c.resource, c.actual) for c in sheet.costs] == [("relic", 2)]
    assert owner.mana == owner.actions == 0 and item.durability == old.current_uses == 1


@pytest.mark.parametrize("cost", [0, -2, True, 1.5, "X"])
def test_mode_wear_requires_positive_integer(pair, cost):
    with pytest.raises(SpecError, match="主动耐久代价须为正整数"):
        pair.new.registry.install_relic({"key": "bad_mode", "name": "测试用法", "durability": 3,
            "active": {"use": {"target": "self", "durability_cost": cost, "ops": []}}})
