"""Former fixed-spec and limited-stock candidates with actual v1/v2 settlement."""
import pytest

from engine.events import EVENT_CONSUMABLES, TWISTED_TOOL_LIBRARY
from engine.models import Consumable, Relic, StatusEffect
from engine_v2.game import Game
from tests.test_engine_v2_migration import SOURCE, grant_target_card, pair as pair, use_secondary


def use_held_pair(pair, old_item, item, *, old_extra=None, valid=True, **kwargs):
    owner = pair.modern[0]
    pair.old.state.turn_side = "player_side"
    pair.legacy[0].actions_used_this_round = 0
    pair.new.basic.set_cell(owner, "actions", 1, **SOURCE)
    old = pair.old.execute_action("use_relic", {"name": old_item.name, **(old_extra or {})})
    new = pair.new.use_relic(owner, item, **kwargs)
    assert old["success"] == new.valid == valid, (old.get("error"), new.forbid_reason)
    assert old_item.current_uses == item.durability
    pair.assert_panels()
    return new


def test_piercing_crystal_bypasses_shield_but_not_reduction_and_armor_wears_on_commit(pair):
    for name in ("铸盾", "连击", "阴阳", "杀伐"):
        pair.give(name)
    owner, target, _ = pair.modern
    old_armor = Relic("叠鳞甲", "")
    pair.legacy[1].relics[:] = [old_armor]
    armor = pair.new.basic.grant_relic(target, "incoming_damage_armor", **SOURCE)
    old_crystal = Consumable("破障晶", "", 2, 2)
    pair.old.state.consumables[:] = [old_crystal]
    crystal = pair.new.basic.grant_relic(owner, "shield_pierce_crystal", **SOURCE)
    pair.cast("铸盾", 2, 1)
    shield = target.statuses[0]
    pair.cast("连击", 1, 1)  # 完全抵消，未触发减伤或耐久
    assert target.hp == 151 and shield.values["block"] == pair.legacy[1].shield == 3
    assert armor.durability == old_armor.current_uses == 5
    use_held_pair(pair, old_crystal, crystal, old_extra={"target_ref": "enemy:0"}, target=target, valid=False)
    assert crystal.durability == 2 and owner.actions == 1
    for _ in range(2):
        use_held_pair(pair, old_crystal, crystal)
    assert len(owner.active_statuses("贯穿")) == 1 and owner.active_statuses("贯穿")[0].remains == 1
    hits = {"hit_damages": [3, 1]}
    pair.cast("阴阳", 2, 1, params=hits, legacy_params=hits)
    assert target.hp == 149 and shield.values["block"] == pair.legacy[1].shield == 3
    assert armor.durability == old_armor.current_uses == 3  # 3→2, 1→0；真实减伤各扣一次
    pair.cast("杀伐", 2, 1)
    assert target.hp == 145 and armor.durability == old_armor.current_uses == 3  # 直接失血不走减伤
    pair.legacy[0].tick_status_effects()
    pair.new.close_turn(owner)
    pair.cast("连击", 1, 1)
    assert target.hp == 145 and shield.values["block"] == pair.legacy[1].shield == 2
    assert crystal.durability == 0 and crystal in owner.relics


def test_life_loss_cap_is_after_multipliers_and_does_not_mask_limit_sync(pair):
    owner, target, _ = pair.modern
    old_pill = Consumable("定命丸", "", 2, 2)
    pair.old.state.consumables[:] = [old_pill]
    pill = pair.new.basic.grant_relic(owner, "life_loss_cap_pill", **SOURCE)
    use_held_pair(pair, old_pill, pill, old_extra={"target_ref": "enemy:0"}, target=target, valid=False)
    use_held_pair(pair, old_pill, pill)
    use_held_pair(pair, old_pill, pill)
    assert len(owner.active_statuses("固执")) == 1 and pill.durability == 0
    grant_target_card(pair, 1, "阴阳")
    grant_target_card(pair, 1, "杀伐")
    hits = {"hit_damages": [3, 1]}
    use_secondary(pair, "阴阳", 2, old_extra=hits, params=hits)
    assert owner.hp == 149  # 每段减至最多 1，非全单只扣 1
    pair.give("燃命")
    paid = pair.cast("燃命", 3)
    assert [item.actual for item in paid.costs if item.resource == "hp"] == [1]
    assert owner.hp == 148
    pair.old.state.relics[:] = [Relic("第一杯", "")]
    pair.new.basic.add_status(owner, kind="一次失血倍率", source_key=None, remains=1,
                             values={"loss_repeat_once": 1}, **SOURCE)
    use_secondary(pair, "杀伐", 3)
    assert owner.hp == 147 and not owner.active_statuses("一次失血倍率")
    pair.old.combat._apply_blood_limit_change(pair.legacy[0], -6, "试验同步", "down")
    pair.new.basic.set_panel(owner, "blood_limit", 145, **SOURCE)
    pair.assert_panels()
    assert owner.hp == 141  # 同步降面板不是可封顶的明确数值失血
    pair.old.state.relics.clear()
    pair.legacy[0].tick_status_effects()
    pair.new.close_turn(owner)
    use_secondary(pair, "杀伐", 3)
    assert owner.hp == 132 and pill in owner.relics


def attach_fixed(pair, key):
    owner = pair.modern[0]
    spec = pair.new.registry.relic(key)
    cap, text = {**TWISTED_TOOL_LIBRARY, **EVENT_CONSUMABLES}[spec.name]
    old_item = Consumable(spec.name, text, cap, cap)
    pair.old.state.consumables.append(old_item)
    item = pair.new.basic.grant_relic(owner, key, **SOURCE)
    assert (item.durability, item.max_durability) == (cap, cap)
    assert spec.settlement_category is not None and spec.text
    return old_item, item


def test_battery_gains_mana_by_cap_and_still_wears_at_full(pair):
    owner, _, _ = pair.modern
    old_item, item = attach_fixed(pair, "mana_battery")
    pair.set_value(0, "mana", 25)
    for amount in (30, 30, 14):
        if amount == 14:
            pair.set_value(0, "mana", 2)
        use_held_pair(pair, old_item, item)
        assert owner.mana == amount
    use_held_pair(pair, old_item, item, valid=False)
    assert item.durability == 0 and item in owner.relics and owner.actions == 1


@pytest.mark.parametrize(("hp", "blocked", "after", "shield"), [(25, False, 45, 30), (26, False, 46, 0), (30, True, 30, 30)])
def test_blood_pump_checks_current_hp_after_the_heal(pair, hp, blocked, after, shield):
    owner, _, _ = pair.modern
    pair.set_value(0, "hp", hp)
    if blocked:
        pair.legacy[0].add_status(StatusEffect("坏死", 2, value=1))
        pair.new.basic.add_status(owner, kind="坏死", remains=2, source_key=None, payload={"block_heal": True}, **SOURCE)
    old_item, item = attach_fixed(pair, "backup_heal_pump")
    use_held_pair(pair, old_item, item)
    assert owner.hp == after
    assert pair.legacy[0].shield == sum(s.values.get("block", 0) for s in owner.statuses) == shield
    assert item.durability == 2


def test_lamp_cancels_two_positive_damage_hits_not_zero_or_direct_loss(pair):
    old_item, item = attach_fixed(pair, "outgoing_hit_lamp")
    owner, target, _ = pair.modern
    use_held_pair(pair, old_item, item, valid=False)
    assert item.durability == 2 and owner.actions == 1
    use_held_pair(pair, old_item, item, old_extra={"target_ref": "enemy:0"}, target=target)
    grant_target_card(pair, 1, "阴阳")
    grant_target_card(pair, 1, "买命")
    hits = {"hit_damages": [0, 2]}
    use_secondary(pair, "阴阳", 2, old_extra=hits, params=hits)
    assert owner.hp == 151
    assert pair.legacy[1].get_status_value("蒙蔽") == target.statuses[0].values["cancel_outgoing_damage_hits"] == 1
    use_secondary(pair, "买命", 2)
    assert owner.hp == 149 and pair.legacy[1].has_status("蒙蔽")
    hits = {"hit_damages": [1, 1]}
    use_secondary(pair, "阴阳", 2, old_extra=hits, params=hits)
    assert owner.hp == 148 and not target.active_statuses("蒙蔽") and not pair.legacy[1].has_status("蒙蔽")


def test_spike_stacks_duration_and_bonus_only_after_nonzero_unblocked_damage(pair):
    _, target, _ = pair.modern
    old_armor = Relic("叠鳞甲", "")
    pair.legacy[1].relics.append(old_armor)
    armor = pair.new.basic.grant_relic(target, "incoming_damage_armor", **SOURCE)
    for _ in range(2):
        old_item, item = attach_fixed(pair, "incoming_damage_spike")
        use_held_pair(pair, old_item, item, old_extra={"target_ref": "enemy:0"}, target=target)
    status, = target.active_statuses("加害")
    old_status, = pair.legacy[1].get_status_effects("加害")
    assert (status.remains, status.values["bonus"]) == (old_status.remaining_rounds, old_status.value) == (4, 2)
    for name in ("铸盾", "连击", "杀伐"):
        pair.give(name)
    pair.cast("铸盾", 1, 1)
    pair.cast("连击", 1, 1)
    assert target.hp == 151 and armor.durability == old_armor.current_uses == 5
    pair.cast("连击", 1, 1)  # 正的格挡余量先经甲减到 0，加害仍在同一调整窗口
    assert target.hp == 149 and armor.durability == old_armor.current_uses == 4
    pair.cast("杀伐", 2, 1)
    assert target.hp == 145 and armor.durability == old_armor.current_uses == 4


def test_needle_preserves_nominal_cost_and_ceil_halves_active_mana_cost(pair):
    _, target, _ = pair.modern
    for _ in range(2):
        old_item, item = attach_fixed(pair, "mana_discount_needle")
        use_held_pair(pair, old_item, item, old_extra={"target_ref": "enemy:0"}, target=target)
    status, = target.active_statuses("愤怒")
    assert status.remains == pair.legacy[1].get_status_effects("愤怒")[0].remaining_rounds == 4
    grant_target_card(pair, 1, "慈悲")
    pair.set_value(1, "mana", 2)
    sheet = use_secondary(pair, "慈悲", 3, target=1)
    cost = next(cost for cost in sheet.costs if cost.resource == "mana")
    assert (cost.nominal, cost.amount, cost.actual, target.mana) == (3, 2, 2, 0)


def attach_stock(pair, key, *, index=0):
    spec = pair.new.registry.relic(key)
    assert spec.name in dict(pair.old.RELIC_DEFS)
    assert spec.settlement_category is not None
    old_item = Relic(spec.name, spec.text)
    bar = pair.old.state.relics if index == 0 else pair.legacy[index].relics
    bar.append(old_item)
    item = pair.new.basic.grant_relic(pair.modern[index], key, **SOURCE)
    assert (item.durability, item.max_durability) == (old_item.current_uses, old_item.max_uses)
    return old_item, item


def test_loss_vessel_uses_actual_loss_and_batches_crossings_into_one_wear(pair):
    owner, enemy, other = pair.modern
    old_item, item = attach_stock(pair, "loss_to_mana_vessel")
    grant_target_card(pair, 1, "阴阳")
    grant_target_card(pair, 1, "杀伐")
    pair.give("燃命")
    pair.set_value(0, "mana", 0)
    hits = {"hit_damages": [7, 0, 0]}
    use_secondary(pair, "阴阳", 3, old_extra=hits, params=hits)
    assert (owner.hp, owner.mana, item.durability) == (144, 0, old_item.current_uses) == (144, 0, 5)
    pair.cast("燃命", 1)  # HP payment: 7 + 4 rolls over once, plus 1 mana from the ability itself.
    assert (owner.hp, owner.mana, item.durability) == (140, 2, old_item.current_uses) == (140, 2, 4)
    use_secondary(pair, "杀伐", 5)  # 25 direct loss crosses two bands in one debit.
    assert (owner.hp, owner.mana, item.durability) == (115, 4, old_item.current_uses) == (115, 4, 3)
    pair.set_value(0, "mana", 30)
    use_secondary(pair, "杀伐", 2)
    use_secondary(pair, "杀伐", 3)  # Nine points left in the remainder.
    assert owner.mana == 30 and item.durability == old_item.current_uses == 2
    assert pair.legacy[0].hp_lost_this_battle == 49 and pair.legacy[0].chenglu_paid == 40
    pair.old.combat.reset_monster_activation()
    pair.new = Game([owner, enemy, other], pair.new.registry, book_owner=owner)
    pair.new.begin_round()
    pair.set_value(1, "mana", 30)
    pair.set_value(0, "mana", 2)
    use_secondary(pair, "杀伐", 1)
    assert owner.mana == 2 and item.durability == old_item.current_uses == 2
    assert pair.legacy[0].hp_lost_this_battle == 1 and pair.legacy[0].chenglu_paid == 0


def test_mana_gear_doubles_positive_gain_before_the_cap_and_wears_only_on_real_gain(pair):
    owner, _, _ = pair.modern
    old_gear, gear = attach_stock(pair, "mana_gain_gear")
    old_battery, battery = attach_fixed(pair, "mana_battery")
    pair.set_value(0, "mana", 4)
    use_held_pair(pair, old_battery, battery)
    assert (owner.mana, gear.durability, old_gear.current_uses) == (28, 4, 4)
    use_held_pair(pair, old_battery, battery)
    assert (owner.mana, gear.durability, old_gear.current_uses) == (30, 3, 3)
    use_held_pair(pair, old_battery, battery)
    assert (owner.mana, gear.durability, old_gear.current_uses) == (30, 3, 3)
    pair.give("阴阳")
    pair.cast("阴阳", 2, 1)
    assert owner.mana == 28 and gear.durability == old_gear.current_uses == 3
    pair.new.start_battle()  # Replenishing the whole pool is not a gain action.
    assert (owner.mana, gear.durability) == (30, 3)


def test_life_loss_vessel_and_mana_gear_pay_once_each_per_credit(pair):
    owner, _, _ = pair.modern
    old_vessel, vessel = attach_stock(pair, "loss_to_mana_vessel")
    old_gear, gear = attach_stock(pair, "mana_gain_gear")
    pair.set_value(0, "mana", 0)
    grant_target_card(pair, 1, "杀伐")
    use_secondary(pair, "杀伐", 5)
    assert owner.hp == 126 and owner.mana == 4
    assert vessel.durability == old_vessel.current_uses == gear.durability == old_gear.current_uses == 4


def assert_status_names(pair, idx, expected):
    assert [s.kind for s in pair.modern[idx].statuses] == [s.name for s in pair.legacy[idx].status_effects] == expected


def give_status(pair, idx, kind, rounds, *, values=None, value=1, payload=None):
    pair.legacy[idx].status_effects.append(StatusEffect(kind, -1 if rounds is None else rounds, value=value))
    return pair.new.basic.add_status(pair.modern[idx], kind=kind, remains=rounds, source_key=None,
                                     values=values, payload=payload, **SOURCE)


def test_cleanser_selects_each_enemy_once_and_keeps_ally_and_expired_states(pair):
    old_item, item = attach_fixed(pair, "enemy_effect_cleanser")
    give_status(pair, 0, "试验友方状态", None)
    give_status(pair, 1, "试验有限状态", 2)
    give_status(pair, 1, "试验无限状态", None)
    give_status(pair, 1, "试验过期状态", 0)
    give_status(pair, 2, "试验受保护状态", 2)
    pair.give("庇护")
    pair.cast("庇护", 1, 2)
    sheet = use_held_pair(pair, old_item, item)
    assert sheet.selection_cursor == 2 and item.durability == 1
    assert_status_names(pair, 0, ["试验友方状态"])
    assert_status_names(pair, 1, ["试验过期状态"])
    assert_status_names(pair, 2, ["试验受保护状态"])
    use_held_pair(pair, old_item, item)
    assert_status_names(pair, 1, ["试验过期状态"])
    assert_status_names(pair, 2, [])
    assert item.durability == 0


def test_automatic_enemy_selection_does_not_bypass_flight_and_can_be_empty(pair):
    for idx in (1, 2):
        pair.legacy[idx].is_flying = True
        give_status(pair, idx, "飞行", 1, payload={"airborne": True})
    old_item, item = attach_fixed(pair, "enemy_effect_cleanser")
    sheet = use_held_pair(pair, old_item, item)
    assert sheet.valid and not sheet.targets and item.durability == 1
    for idx in (1, 2):
        assert_status_names(pair, idx, ["飞行"])


def test_jammer_blocks_monster_abilities_until_world_round_end_not_a_personal_close(pair):
    old_item, item = attach_fixed(pair, "enemy_ability_jammer")
    owner, *enemies = pair.modern
    for idx in (1, 2):
        grant_target_card(pair, idx, "杀伐")
        assert pair.new.has_valid_action(enemies[idx - 1])
    pair.give("燃命")
    sheet = use_held_pair(pair, old_item, item)
    assert sheet.selection_cursor == 2 and item.durability == 1
    pair.old.state.turn_side = "opponent_side"
    pair.old.state.current_round = 2
    expected = pair.old.execute_action("prepare_monster_phase", {})
    assert expected["success"] and expected["result"]["actors"] == [] and expected["result"]["skipped"]
    for idx, enemy in enumerate(enemies, 1):
        assert_status_names(pair, idx, ["干扰"])
        assert not pair.new.has_valid_action(enemy)
        rejected = pair.new.use_ability(enemy, "杀伐", 1, [owner])
        assert not rejected.valid and enemy.actions == 1 and enemy.mana == 30
        pair.new.close_turn(enemy)
        assert enemy.status_flag("block_ability_activation")
    assert not owner.status_flag("block_ability_activation")
    pair.new.end_round()
    for idx, enemy in enumerate(enemies, 1):
        pair.legacy[idx].tick_status_effects()
        assert_status_names(pair, idx, [])
        assert pair.new.has_valid_action(enemy)


def test_airborne_tool_checks_explicit_main_parts_and_only_adds_fixed_series_for_actual_flight(pair):
    old_item, item = attach_fixed(pair, "airborne_bonus_tool")
    owner, target, _ = pair.modern
    grant_target_card(pair, 1, "飞行")  # Holding the ability does not mean the target is flying.
    selected = {"target_ref": "enemy:0"}
    bad = [6] * 5
    use_held_pair(pair, old_item, item, old_extra={**selected, "hit_damages": bad}, target=target,
                  hit_damages=bad, valid=False)
    assert item.durability == 3 and target.hp == 151 and owner.actions == 1
    parts = [0, 5, 0, 3, 0]
    sheet = use_held_pair(pair, old_item, item, old_extra={**selected, "hit_damages": parts}, target=target,
                          hit_damages=parts)
    assert [e.amount for e in sheet.effects] == parts and sheet.selection_cursor == 5 and target.hp == 143
    pair.give("庇护")
    pair.cast("庇护", 1, 1)
    pair.legacy[1].is_flying = True
    give_status(pair, 1, "飞行", 2, payload={"airborne": True})
    sheet = use_held_pair(pair, old_item, item, old_extra={**selected, "hit_damages": parts}, target=target,
                          hit_damages=parts)
    assert [e.amount for e in sheet.effects] == parts + [4] * 4 and sheet.selection_cursor == 9
    assert sheet.effects[0].payload["selection_blocked"] and target.hp == 119 and item.durability == 1
    assert_status_names(pair, 1, ["飞行"])
    assert pair.legacy[1].is_flying and not owner.status_flag("airborne")
