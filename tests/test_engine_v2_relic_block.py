# 层级：实现层
"""Receipts for shield absorption and a mana payment that leaves zero."""
from tests.test_engine_v2_migration import SOURCE, grant_target_card, use_secondary
from tests.test_engine_v2_migration import pair as pair
from tests.test_engine_v2_relic_candidates import attach_stock
from tests.test_engine_v2_relic_overheal import shield


def test_block_rebound_happens_once_per_hit_even_for_multiple_shield_batches(pair):
    owner = pair.modern[0]
    old, bell = attach_stock(pair, "block_rebound_bell")
    _, second_bell = attach_stock(pair, "block_rebound_bell")
    pair.give("铸盾")
    grant_target_card(pair, 1, "阴阳")
    for _ in range(2):
        pair.cast("铸盾", 1, 0)
    assert shield(owner) == pair.legacy[0].shield == 2
    # Two batches jointly absorb 2, then the new shield absorbs 3 of the next 5.
    parts = {"hit_damages": [2, 5, 0]}
    result = use_secondary(pair, "阴阳", 3, old_extra=parts, params=parts)
    assert [hit.shield_absorptions.get(owner, 0) for hit in result.effects] == [2, 3, 0]
    assert [hit.actual_life_loss for hit in result.effects] == [0, 2, 0]
    assert shield(owner) == pair.legacy[0].shield == 3
    # 现行引擎同名合并为一件（耐久相加）；engine_v2 原型仍分件记账。
    assert (bell.durability, second_bell.durability) == (3, 5)
    assert (old.current_uses, old.max_uses) == (8, 10)


def test_pierce_loss_and_full_hit_interception_are_not_shield_rebounds(pair):
    owner = pair.modern[0]
    old, bell = attach_stock(pair, "block_rebound_bell")
    for name in ("铸盾", "化力"):
        pair.give(name)
    for name in ("阴阳", "断脉", "杀伐"):
        grant_target_card(pair, 1, name)
    pair.cast("铸盾", 2, 0)
    pair.cast("化力", 1, 0)
    # Shield was in force first, but the whole hit is intercepted by the later layer.
    result = use_secondary(pair, "阴阳", 1, old_extra={"hit_damages": [1]}, params={"hit_damages": [1]})
    assert result.effects[0].shield_absorptions == {owner: 1}
    assert not owner.active_statuses("化力") and bell.durability == 5
    use_secondary(pair, "断脉", 1)
    use_secondary(pair, "杀伐", 1)
    assert shield(owner) == pair.legacy[0].shield == 3
    assert bell.durability == old.current_uses == 5


def test_actual_mana_payment_to_zero_is_not_a_panel_clamp_and_rewinds_only_its_shield(pair):
    game = pair.new
    old_holder, foe = pair.legacy[:2]
    owner = pair.modern[0]
    old, bell = attach_stock(pair, "block_rebound_bell")
    pair.give("假钞")
    pair.set_value(0, "mana", 2)
    game.begin_round()
    pair.cast("假钞", 1)
    assert owner.mana == 1 and shield(owner) == old_holder.shield == 0
    assert bell.durability == old.current_uses == 5
    pair.cast("假钞", 1)
    assert owner.mana == 0 and shield(owner) == old_holder.shield == 15
    assert bell.durability == old.current_uses == 4
    assert game.basic.pay(owner, "mana", 0, **SOURCE) == 0
    pair.cast("假钞", 1, valid=False)
    assert len(owner.active_statuses("格挡")) == 1 and bell.durability == 4
    game.rewind_to_round_start()
    assert owner.mana == 0 and shield(owner) == 0 and bell.durability == 4
    # World/battle cleanup and direct panel updates do not pay mana.
    pair.set_value(0, "mana", 3)
    old_holder.mana_limit = 0
    game.basic.set_panel(owner, "mana_limit", 0, **SOURCE)
    assert owner.mana == old_holder.current_mana == 0 and shield(owner) == 0 and bell.durability == 4
    assert old_holder.shield == 15 and foe.shield == 0


def test_enemy_holder_gets_own_shield_for_own_payment_only(pair):
    owner, foe, _ = pair.modern
    old, bell = attach_stock(pair, "block_rebound_bell", index=1)
    grant_target_card(pair, 1, "铸盾")
    pair.set_value(1, "mana", 1)
    use_secondary(pair, "铸盾", 1, target=1)
    assert foe.mana == 0 and shield(foe) == pair.legacy[1].shield == 16
    assert shield(owner) == pair.legacy[0].shield == 0
    assert bell.durability == old.current_uses == 4
