# 层级：实现层
"""Plug in JSON examples to exercise the generic mechanisms, not named content."""
import json
from pathlib import Path

import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import SINGLE_TARGET_OPS, SpecError

SAMPLES = json.loads((Path(__file__).resolve().parents[1]
                      / "engine_v2/data/samples/openness.json").read_text(encoding="utf-8"))
FIXTURE = {"who": "测试", "what": "装入试验"}


def battlefield():
    caster, left, right = [Character(uid, uid, race_key="race_npc", faction_key=side,
                                     blood_limit=30, hp=30, mana_limit=2, mana=2)
                           for uid, side in (("caster", "A"), ("a", "B"), ("b", "B"))]
    return Game([caster, left, right], seed=7), caster, left, right


def install(game, caster, key):
    spec = game.registry.install_ability(next(entry for entry in SAMPLES["entries"] if entry["key"] == key))
    game.basic.grant_ability(caster, spec.key, "acquired", **FIXTURE)
    return spec


def test_all_selected_take_damage_and_panel_change():
    game, caster, left, right = battlefield()
    spec = install(game, caster, "trial_many_fields")
    game.begin_round()

    def panels():
        return [(c.hp, c.mana_limit, c.mana) for c in (left, right)]

    before = panels()
    result = game.use_ability(caster, spec.key, 1, [left, right])
    assert result.valid
    assert panels() == [(27, 3, 3), (27, 3, 3)]
    print(f"多目标 (生命, 法限, 法力)：{before} → {panels()}")


def test_surge_extend_and_disable_apply_and_expire_independently():
    game, caster, left, right = battlefield()
    spec = install(game, caster, "trial_many_statuses")
    cards = [game.basic.grant_ability(char, "heal_square", "acquired", **FIXTURE) for char in (left, right)]
    game.begin_round()
    result = game.use_ability(caster, spec.key, 1, [left, right])
    assert result.valid and all(card.disabled for card in cards)
    assert [(char.blood_limit, char.hp) for char in (left, right)] == [(31, 31)] * 2
    assert [char.statuses[0].remains for char in (left, right)] == [3, 3]
    print("批量状态：两目标血限/生命 30/30→31/31，各加时 2→3，均停用")
    game.close_turn(left)
    assert not cards[0].disabled and cards[1].disabled
    print(f"a 行动完毕后：停用状态 {[card.disabled for card in cards]}")
    game.close_turn(right)
    assert not cards[1].disabled


@pytest.mark.parametrize("op", sorted(SINGLE_TARGET_OPS))
@pytest.mark.parametrize("count", [2, "X"])
def test_single_subject_verbs_reject_multitarget_specs_on_load(op, count):
    game, *_ = battlefield()
    raw = {**SAMPLES["entries"][0], "target": {"mode": "explicit", "count": count}, "ops": [{"op": op}]}
    with pytest.raises(SpecError, match=rf"{op} 需要固定 1 名角色目标") as exc:
        game.registry.install_ability(raw)
    assert raw["key"] not in game.registry.abilities
    if count == 2 and op == "move_status":
        print(f"装载拒绝：{exc.value}")


def test_op_routes_from_one_cast_to_selected_self_other_and_all():
    game, caster, left, right = battlefield()
    spec = install(game, caster, "trial_op_recipients")
    game.begin_round()
    for char in game.characters:
        game.basic.change_hp(char, -2, **FIXTURE)
    assert game.use_ability(caster, spec.key, 1, [left]).valid
    result = [(c.hp, c.mana_limit, c.points) for c in (caster, left, right)]
    assert result == [(29, 3, 25), (26, 2, 26), (29, 2, 26)]
    print(f"同单三人 (生命, 法限, 点)：[(28, 2, 25)]×3 → {result}")


def test_listener_has_same_scopes_self_is_listener_not_cast_actor():
    game, caster, listener, chosen = battlefield()
    install(game, listener, "trial_op_recipients")
    game.basic.grant_ability(caster, "dmg_square", "acquired", **FIXTURE)
    game.begin_round()
    game.basic.change_hp(chosen, -3, **FIXTURE)
    assert game.use_ability(caster, "dmg_square", 1, [chosen]).valid
    assert (caster.mana_limit, listener.mana_limit, chosen.mana_limit) == (2, 3, 2)
    assert (caster.points, listener.points, chosen.points) == (26, 25, 26)
    assert (caster.hp, listener.hp, chosen.hp) == (30, 30, 28)
    print("监听：发起者法限 2→2，监听者 2→3；默认追加给所选者，生命 27→26→28")


@pytest.mark.parametrize("scope", ["typo", [], None])
def test_unknown_op_scopes_fail_to_load(scope):
    game, *_ = battlefield()
    raw = {**SAMPLES["entries"][0], "ops": [{"op": "lose_hp", "target": scope}]}
    with pytest.raises(SpecError, match="动作对象没有登记"):
        game.registry.install_ability(raw)


def test_role_slots_flow_through_queue_selection_and_area():
    game, caster, double, single = battlefield()
    many = install(game, double, "trial_role_count")
    named = install(game, caster, "trial_many_fields")
    crowd = install(game, caster, "trial_counted_crowd")
    assert double.role_count == single.role_count == 1
    game.begin_round()
    assert game.use_ability(double, many.key, 1, [double]).valid
    assert (game.order.count(double), double.actions) == (1, 1)
    assert game.legal_targets(caster, named, 1).count(double) == 2
    game.end_round()
    game.begin_round()
    assert (game.order.count(double), double.actions, single.actions) == (2, 3, 2)
    print(f"角色份数：{double.uid} 1→{double.role_count}；席位 1→{game.order.count(double)}；"
          f"次轮增加出手 +{double.actions - 1}（普通角色 +{single.actions - 1}）")
    assert not game.use_ability(caster, named.key, 1, [single, single]).valid
    assert game.use_ability(caster, named.key, 1, [double, double]).valid
    assert (double.hp, double.mana_limit, single.hp) == (24, 4, 30)
    print(f"两份显选同一个实体：(生命, 法限) (30, 2)→{(double.hp, double.mana_limit)}")
    assert game.use_ability(caster, crowd.key, 1, [double]).valid
    assert (caster.points, double.points, single.points) == (25, 27, 26)
    print(f"除自己全场、按份结算：属性点 (25, 25, 25)→{(caster.points, double.points, single.points)}")


def test_role_slots_weight_both_kind_of_splits():
    game, caster, double, single = battlefield()
    count = install(game, double, "trial_role_count")
    pay = install(game, double, "trial_weighted_cost")
    for char in game.characters:
        game.basic.set_panel(char, "mana_limit", 20, **FIXTURE)
    for char, keys in ((caster, ["spread_group", "dmg_square"]), (double, ["shared_cost_group"])):
        for key in keys:
            game.basic.grant_ability(char, key, "acquired", **FIXTURE)
    game.begin_round()
    assert game.use_ability(double, count.key, 1, [double]).valid
    assert game.use_ability(caster, "spread_group", 2, [double, single]).valid
    game.basic.gain_action(caster)
    assert game.use_ability(caster, "dmg_square", 2, [single]).valid
    assert (double.hp, single.hp) == (26, 28)
    print(f"6 伤害平分：每份 2，双份/单份生命 (30, 30)→{(double.hp, single.hp)}")
    assert game.use_ability(double, "shared_cost_group", 1, [single]).valid
    game.basic.gain_action(double)
    assert game.use_ability(double, pay.key, 1, [double]).valid
    assert (double.mana, single.mana) == (14, 17)
    print(f"7 法力均摊：每份 ceil(7/3)=3，双份/单份法力 (20, 20)→{(double.mana, single.mana)}")


def test_role_slots_roll_back_and_mid_round_admit_counts_them():
    game, _, double, _ = battlefield()
    count = install(game, double, "trial_role_count")
    game.begin_round()
    assert game.use_ability(double, count.key, 1, [double]).valid
    game.leave_battle(double)
    assert double not in game.order
    game.admit(double)
    assert game.order[-2:] == [double, double] and double.actions == 3
    game.rewind_to_round_start()
    assert double.present and double.role_count == 1 and game.order.count(double) == double.actions == 1


def test_loss_threshold_counts_paid_hp_cross_round_and_caps_overkill():
    game, caster, holder, other = battlefield()
    tick = install(game, holder, "trial_loss_counter")
    hit = install(game, caster, "trial_loss_hit")
    game.begin_round()
    assert game.use_ability(caster, hit.key, 7, [other]).valid and other.hp == 23
    assert game.use_ability(caster, hit.key, 7, [holder]).valid
    assert (holder.hp, holder.points) == (23, 25)
    game.end_round()
    game.begin_round()
    assert game.use_ability(holder, tick.key, 1, [holder]).valid
    assert (holder.hp, holder.points) == (18, 26)
    assert game.use_ability(caster, hit.key, 100, [holder]).valid
    assert (holder.hp, holder.points, holder.alive) == (0, 28, True)
    assert list(game.bus.hp_loss_totals.values()) == [30]
    print("累计失血 (生命, 属性点)：(30, 25)→(23, 25)→(18, 26)→(0, 28)；"
          "跨回合 7+5，余 2；名义伤害 100 实扣 18，再触发 2 次")


def test_loss_counter_rewinds_damage_but_keeps_actual_life_cost():
    game, caster, holder, _ = battlefield()
    tick = install(game, holder, "trial_loss_counter")
    hit = install(game, caster, "trial_loss_hit")
    game.begin_round()
    assert game.use_ability(caster, hit.key, 7, [holder]).valid
    assert game.use_ability(holder, tick.key, 1, [holder]).valid
    assert (holder.hp, holder.points) == (18, 26)
    game.rewind_to_round_start()
    assert (holder.hp, holder.points) == (25, 25)
    assert list(game.bus.hp_loss_totals.values()) == [5]
    assert game.use_ability(caster, hit.key, 5, [holder]).valid
    assert (holder.hp, holder.points) == (20, 26)
    print("失血倒回：(生命, 点, 累计) (18, 26, 12)→(25, 25, 5)；再失 5→(20, 26, 10)")


def test_loss_listener_from_relic_consumes_per_crossing_and_ignores_blocked_damage():
    game, caster, holder, _ = battlefield()
    trial = next(row for row in SAMPLES["entries"] if row["key"] == "trial_loss_counter")
    relic = game.registry.install_relic({"key": "trial_counter_relic", "name": "试验遗物·刻度", "durability": 2,
                                       "listen": trial["listen"]})
    actual = game.basic.grant_relic(holder, relic.key, relic.durability, **FIXTURE)
    guards = Path(__file__).resolve().parents[1] / "engine_v2/data/samples/trial_abilities.json"
    spec = game.registry.install_ability(next(row for row in json.loads(guards.read_text())["entries"]
                                              if row["key"] == "trial_block"))
    game.basic.grant_ability(holder, spec.key, "acquired", **FIXTURE)
    hit = install(game, caster, "trial_loss_hit")
    game.begin_round()
    assert game.use_ability(holder, spec.key, 2, [holder]).valid
    assert game.use_ability(caster, hit.key, 2, [holder]).valid
    assert (holder.hp, actual.durability, game.bus.hp_loss_totals) == (30, 2, {})
    assert game.use_ability(caster, hit.key, 22, [holder]).valid
    assert (holder.hp, holder.points, actual.durability) == (8, 27, 0)


@pytest.mark.parametrize("on,every", [("hp.loss", 0), ("hp.loss", True), ("hp.loss", "X"), ("turn.end", 5)])
def test_invalid_loss_threshold_fails_to_load(on, every):
    game, *_ = battlefield()
    raw = {**SAMPLES["entries"][0], "listen": [{"on": on, "every": every, "do": []}]}
    with pytest.raises(SpecError, match="every 只用于 hp.loss"):
        game.registry.install_ability(raw)


def test_live_value_link_updates_immediately_through_real_panel_setter():
    game, caster, holder, other = battlefield()
    follow = install(game, caster, "trial_value_follow")
    change = install(game, caster, "trial_edit_source")
    release = install(game, caster, "trial_unfollow")
    game.begin_round()
    assert game.use_ability(caster, change.key, 4, [holder]).valid

    def values():
        return holder.mutation, holder.mana_limit, holder.mana

    results = [values()]
    assert game.use_ability(caster, follow.key, 1, [holder]).valid
    results.append(values())
    assert game.use_ability(caster, change.key, 6, [holder]).valid
    results.append(values())
    assert game.use_ability(caster, change.key, 1, [holder]).valid
    results.append(values())
    assert game.use_ability(caster, change.key, 1, [holder]).valid
    results.append(values())
    assert results == [(1, 2, 2), (1, 1, 1), (4, 4, 4), (2, 2, 2), (0, 0, 0)]
    assert game.round_no == 1 and (other.mutation, other.mana_limit) == (0, 2)
    assert (holder.name, "mana_limit", 4, 2) in [(c.target, c.field_name, c.before, c.after)
                                                for c in game.ledger.changes]
    assert game.use_ability(caster, release.key, 1, [holder]).valid
    assert game.use_ability(caster, change.key, 5, [holder]).valid
    assert values() == (2, 0, 0)
    print("即时跟随 (异变, 法限, 法力)：" + "→".join(map(str, results)) + f"；解除再加异变→{values()}")


def test_value_link_chain_reconciles_after_a_retained_mutation_cost():
    game, caster, holder, _ = battlefield()
    bind = install(game, caster, "trial_follow_chain")
    change = install(game, caster, "trial_edit_source")
    pay = install(game, holder, "trial_mutation_cost")
    game.begin_round()
    assert game.use_ability(caster, change.key, 7, [holder]).valid
    assert game.use_ability(caster, bind.key, 1, [holder]).valid
    assert (holder.mutation, holder.mana_limit, holder.role_count) == (4, 4, 2)
    game.end_round()
    game.begin_round()
    assert game.use_ability(caster, change.key, 1, [holder]).valid
    assert (holder.mutation, holder.mana_limit, holder.role_count) == (2, 2, 1)
    assert game.use_ability(holder, pay.key, 1, [holder]).valid
    assert (holder.mutation, holder.mana_limit, holder.role_count) == (4, 4, 2)
    game.rewind_to_round_start()
    assert (holder.mutation, holder.mana_limit, holder.mana, holder.role_count) == (6, 6, 6, 3)
    assert game.order.count(holder) == 3
    print("跟随链倒回：本轮 (异变, 法限, 份数) (4, 4, 2)→(2, 2, 1)→(4, 4, 2)；"
          "保留异变代价后 (6, 6, 3)，重排三席")


def test_bound_value_cannot_be_bought_or_directly_overwritten():
    game, caster, holder, _ = battlefield()
    follow = install(game, caster, "trial_value_follow")
    change = install(game, caster, "trial_edit_source")
    sample = SAMPLES["entries"][0]
    pay = game.registry.install_ability({**sample, "key": "trial_limit_cost", "ops": [],
                                         "cost": [{"resource": "action"}, {"resource": "mana_limit"}],
                                         "target": {"mode": "explicit", "count": 1}})
    game.basic.grant_ability(holder, pay.key, "acquired", **FIXTURE)
    game.begin_round()
    assert game.use_ability(caster, change.key, 7, [holder]).valid
    assert game.use_ability(caster, follow.key, 1, [holder]).valid
    assert not game.use_ability(holder, pay.key, 1, [holder]).valid
    game.basic.set_panel(holder, "mana_limit", 15, **FIXTURE)
    assert (holder.mana_limit, holder.mana, holder.actions) == (4, 4, 1)


def test_follow_cycle_is_rejected_before_pay():
    game, caster, holder, _ = battlefield()
    sample = SAMPLES["entries"][0]
    spec = game.registry.install_ability({**sample, "key": "trial_cycle", "target": {"mode": "explicit", "count": 1},
                                         "ops": [
        {"op": "follow_value", "field": "mana_limit", "source": "role_count"},
        {"op": "follow_value", "field": "role_count", "source": "mana_limit"},
    ]})
    game.basic.grant_ability(caster, spec.key, "acquired", **FIXTURE)
    game.begin_round()
    result = game.use_ability(caster, spec.key, 1, [holder])
    assert not result.valid and "形成循环" in (result.forbid_reason or "")
    assert caster.actions == 1 and not holder.value_links and holder.mana_limit == 2


@pytest.mark.parametrize("override", [{"field": "name"}, {"source": "uid"}, {"source": "mana_limit"}, {"expr": "B"}])
def test_follow_requires_numeric_non_self_reference_and_restricted_formula(override):
    game, *_ = battlefield()
    sample = next(row for row in SAMPLES["entries"] if row["key"] == "trial_value_follow")
    with pytest.raises(SpecError, match="跟随"):
        game.registry.install_ability({**sample, "ops": [{**sample["ops"][0], **override}]})


def test_single_subject_op_can_use_self_even_when_sheet_selects_two():
    game, caster, left, right = battlefield()
    sample = SAMPLES["entries"][0]
    spec = game.registry.install_ability({**sample, "ops": [{"op": "move_status", "target": "self"}]})
    game.basic.grant_ability(caster, spec.key, "acquired", **FIXTURE)
    status = game.basic.add_status(caster, kind="试验状态", source_key=None, remains=2, **FIXTURE)
    game.begin_round()
    assert game.use_ability(caster, spec.key, 1, [left, right], params={"receiver": right}).valid
    assert status.owner_uid == right.uid and right.statuses == [status]
    assert not caster.statuses and not left.statuses


def test_nested_actions_and_relics_share_load_validation():
    game, *_ = battlefield()
    op = {"op": "seal_relic", "target": "all"}
    raw = {**SAMPLES["entries"][0], "ops": [
        {"op": "add_status", "kind": "试验状态", "on_expire": [op]},
    ]}
    with pytest.raises(SpecError, match="到期.*seal_relic 需要固定 1 名角色目标"):
        game.registry.install_ability(raw)
    with pytest.raises(SpecError, match="seal_relic 需要固定 1 名角色目标"):
        game.registry.install_relic({"key": "trial_bad_relic", "name": "试验遗物", "durability": 2,
                                    "active": {"use": {"target": "self", "ops": [op]}}})
    with pytest.raises(SpecError, match="监听动作.*seal_relic 需要固定 1 名角色目标"):
        game.registry.install_ability({**raw, "ops": [], "listen": [
            {"on": "sheet.after", "do": [{"action": "run_ops", "ops": [op]}]},
        ]})


def test_role_slots_grant_turns_without_duplicate_listener_collection():
    game, _, double, other = battlefield()
    spec = install(game, double, "trial_role_count")
    mark = game.registry.install_ability({**SAMPLES["entries"][0], "key": "trial_turn_marks", "ops": [],
                                         "listen": [{"on": "turn.begin", "when": {"subject_is_owner": True}, "do": [
        {"action": "run_ops", "ops": [{"op": "add_resource", "target": "self", "resource": "points", "amount": 1}]},
    ]}]})
    game.basic.grant_ability(double, mark.key, "acquired", **FIXTURE)
    game.begin_round()
    assert game.use_ability(double, spec.key, 1, [double]).valid
    game.end_round()
    game.begin_round()
    positions = []
    for char in game.order:
        game.open_turn(char)
        if char is double:
            positions.append(game.queue_position(char))
        game.close_turn(char)
    assert len(positions) == 2 and positions[0] < positions[1]
    assert (double.points, other.points) == (27, 25)


def test_same_data_can_combine_loss_count_follow_and_role_consumers():
    game, caster, holder, _ = battlefield()
    chain = install(game, caster, "trial_follow_chain")
    edit = install(game, caster, "trial_edit_source")
    hit = install(game, caster, "trial_loss_hit")
    raw = next(row for row in SAMPLES["entries"] if row["key"] == "trial_loss_counter")
    loss = game.registry.install_ability({**raw, "key": "trial_shedding", "cost": [], "listen": [{
        "on": "hp.loss", "every": 5, "do": [{"action": "run_ops", "ops": [
            {"op": "add_mutation", "target": "self", "amount": -2},
        ]}],
    }]})
    game.basic.grant_ability(holder, loss.key, "acquired", **FIXTURE)
    game.begin_round()
    assert game.use_ability(caster, edit.key, 8, [holder]).valid
    assert game.use_ability(caster, chain.key, 1, [holder]).valid
    assert (holder.hp, holder.mutation, holder.mana_limit, holder.role_count) == (30, 5, 5, 3)
    assert game.use_ability(caster, hit.key, 7, [holder]).valid
    assert (holder.hp, holder.mutation, holder.mana_limit, holder.role_count) == (23, 3, 3, 2)
    assert game.legal_targets(caster, hit, 1).count(holder) == 2
    game.end_round()
    game.begin_round()
    assert game.order.count(holder) == 2
    print("纯数据拼接：实失 7（每5触发一次），(生命, 异变, 法限, 份数) (30, 5, 5, 3)→(23, 3, 3, 2)；"
          "余2；新显选与次轮队列均读2份")
