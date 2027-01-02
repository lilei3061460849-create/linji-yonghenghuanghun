# 层级：实现层
"""Dual-engine hit receipts: positive settled damage, actual life lost, and follow-up heals."""
from tests.test_engine_v2_migration import grant_target_card, pair as pair, use_secondary
from tests.test_engine_v2_relic_candidates import attach_fixed, attach_stock, give_status, use_held_pair


def test_received_damage_heals_per_hit_not_from_shielded_hits_or_life_costs(pair):
    owner, _, _ = pair.modern
    old, coat = attach_stock(pair, "received_damage_heal")
    pair.set_value(0, "hp", 100)
    pair.give("铸盾")
    pair.give("燃命")
    grant_target_card(pair, 1, "阴阳")
    grant_target_card(pair, 1, "杀伐")
    pair.cast("铸盾", 2, 0)
    hits = {"hit_damages": [3, 1]}
    sheet = use_secondary(pair, "阴阳", 2, params=hits, old_extra=hits)
    assert all(hit.actual_damage == 0 for hit in sheet.effects)
    assert owner.hp == 100 and old.current_uses == coat.durability == 5
    hits = {"hit_damages": [1, 5, 1]}
    before = len(pair.new.ledger.changes)
    sheet = use_secondary(pair, "阴阳", 3, params=hits, old_extra=hits)
    assert [hit.actual_life_loss for hit in sheet.effects] == [1, 5, 1]
    life = [ch.after for ch in pair.new.ledger.changes[before:] if ch.target == owner.name and ch.field_name == "hp"]
    assert life == [99, 100, 95, 98, 97, 98]
    assert owner.hp == 98 and old.current_uses == coat.durability == 2
    pair.cast("燃命", 1)
    use_secondary(pair, "杀伐", 2)
    assert owner.hp == 90 and old.current_uses == coat.durability == 2


def test_damage_receipt_uses_final_cap_and_blocked_heal_still_wears_received_damage_relic(pair):
    owner = pair.modern[0]
    old, coat = attach_stock(pair, "received_damage_heal")
    old_pill, pill = attach_fixed(pair, "life_loss_cap_pill")
    use_held_pair(pair, old_pill, pill)
    give_status(pair, 0, "坏死", 2, payload={"block_heal": True})
    grant_target_card(pair, 1, "阴阳")
    hits = {"hit_damages": [0, 0, 9]}
    sheet = use_secondary(pair, "阴阳", 3, params=hits, old_extra=hits)
    assert [(hit.amount, hit.actual_damage, hit.actual_life_loss) for hit in sheet.effects] == [(0, 0, 0), (0, 0, 0), (9, 1, 1)]
    assert owner.hp == 150 and old.current_uses == coat.durability == 4


def test_self_damage_recovery_requires_original_source_and_follows_received_damage_heal(pair):
    owner, target, _ = pair.modern
    # Reversed pickup order does not reverse the two settlement stages.
    old_serum, serum = attach_stock(pair, "self_damage_heal")
    old_coat, coat = attach_stock(pair, "received_damage_heal")
    pair.set_value(0, "hp", 100)
    pair.give("阴阳")
    before = len(pair.new.ledger.changes)
    hits = {"hit_damages": [6, 0, 0]}
    pair.cast("阴阳", 3, 0, params=hits, legacy_params=hits)
    life = [ch.after for ch in pair.new.ledger.changes[before:] if ch.target == owner.name and ch.field_name == "hp"]
    assert life == [94, 97, 107]
    assert target.hp == 151 and coat.durability == old_coat.current_uses == serum.durability == old_serum.current_uses == 4
    grant_target_card(pair, 1, "阴阳")
    hits = {"hit_damages": [0, 4]}
    use_secondary(pair, "阴阳", 2, params=hits, old_extra=hits)
    assert owner.hp == 105 and coat.durability == old_coat.current_uses == 3
    assert serum.durability == old_serum.current_uses == 4


def test_field_damage_heals_both_factions_per_hit_but_does_not_wear_while_healing_is_forbidden(pair):
    owner, target, other = pair.modern
    old_a, a = attach_stock(pair, "field_damage_heal")
    old_b, b = attach_stock(pair, "field_damage_heal", index=2)
    pair.set_value(0, "hp", 100)
    pair.set_value(2, "hp", 95)
    pair.give("阴阳")
    hits = {"hit_damages": [1, 6, 2]}
    pair.cast("阴阳", 3, 1, params=hits, legacy_params=hits)
    assert (owner.hp, target.hp, other.hp) == (104, 142, 99)
    assert a.durability == old_a.current_uses == b.durability == old_b.current_uses == 2
    give_status(pair, 2, "坏死", 2, payload={"block_heal": True})
    hits = {"hit_damages": [0, 4]}
    pair.cast("阴阳", 2, 1, params=hits, legacy_params=hits)
    assert (owner.hp, target.hp, other.hp) == (105, 138, 99)
    assert a.durability == old_a.current_uses == 1 and b.durability == old_b.current_uses == 2


def test_field_heal_uses_final_damage_not_life_pool_clamped_loss(pair):
    owner, _, other = pair.modern
    old_b, b = attach_stock(pair, "field_damage_heal", index=2)
    pair.set_value(0, "hp", 3)
    pair.set_value(2, "hp", 100)
    grant_target_card(pair, 1, "阴阳")
    hits = {"hit_damages": [9, 0, 0]}
    sheet = use_secondary(pair, "阴阳", 3, params=hits, old_extra=hits)
    hit = sheet.effects[0]
    assert hit.actual_damage == 9 and hit.actual_life_loss == 3
    assert owner.hp == 0 and other.hp == 102 and b.durability == old_b.current_uses == 4
    assert owner.is_zeroed and owner.alive


def test_received_damage_heal_can_recover_from_zero_before_v2_death_judgment(pair):
    owner = pair.modern[0]
    old, coat = attach_stock(pair, "received_damage_heal")
    pair.set_value(0, "hp", 3)
    grant_target_card(pair, 1, "阴阳")
    hits = {"hit_damages": [9, 0, 0]}
    sheet = use_secondary(pair, "阴阳", 3, params=hits, old_extra=hits)
    assert sheet.effects[0].actual_life_loss == 3
    assert owner.hp == 5 and old.current_uses == coat.durability == 4
    # Same heal and wear. v2 follows the rulebook's next-round death judgment; legacy can mark death at the hit.
    assert owner.alive and not owner.is_zeroed and not pair.legacy[0].is_alive
    pair.new.begin_round()
    assert owner.alive


def test_damage_notifications_keep_the_loss_total_before_field_recovery(pair):
    owner = pair.modern[0]
    old_vessel, vessel = attach_stock(pair, "loss_to_mana_vessel")
    old_pouch, pouch = attach_stock(pair, "field_damage_heal")
    pair.set_value(0, "mana", 0)
    grant_target_card(pair, 1, "阴阳")
    hits = {"hit_damages": [8, 0, 0]}
    use_secondary(pair, "阴阳", 3, params=hits, old_extra=hits)
    hits = {"hit_damages": [2, 0]}
    before = len(pair.new.ledger.changes)
    use_secondary(pair, "阴阳", 2, params=hits, old_extra=hits)
    life_and_mana = [(ch.field_name, ch.after) for ch in pair.new.ledger.changes[before:]
                     if ch.target == owner.name and ch.field_name in {"mana", "hp"}]
    assert life_and_mana == [("hp", 143), ("mana", 1), ("hp", 144)]
    assert (owner.hp, owner.mana) == (144, 1)
    assert vessel.durability == old_vessel.current_uses == 4 and pouch.durability == old_pouch.current_uses == 3
