# 层级：实现层
"""Durability is item-local; a declarative equipped link uses the same ledger as costs."""
import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import SpecError

SOURCE = {"who": "测试", "what": "验证"}


def battle(*, seed=7):
    a, b = [Character(n, n, race_key="race_npc", faction_key=n, blood_limit=hp, hp=hp, mana_limit=3, mana=3)
            for n, hp in (("a", 151), ("b", 201))]
    return Game([a, b], seed=seed), a, b


def install(game, a, **kw):
    spec = game.registry.install_relic({"key": "trial_item", "name": "试验·账本", "durability": 4, **kw})
    item = game.basic.grant_relic(a, spec.key, **SOURCE)
    assert item is not None
    return item


def test_segment_limbs_from_registry_tracks_actual_loss_across_rounds():
    game, a, b = battle()
    item = game.basic.grant_relic(a, "segment_limbs", **SOURCE)
    assert item is not None and item.max_durability == 4
    game.begin_round()
    start = game.order.count(a)
    assert start == a.actions == 4
    assert b.role_count == 1

    def panel():
        return (a.hp, item.durability, a.role_count)

    values = [panel()]
    game.basic.change_hp(a, -19, **SOURCE)
    values.append(panel())
    game.end_round()
    game.basic.change_hp(a, -31, **SOURCE)
    values.append(panel())
    assert game.order.count(a) == 4  # 已排的回合不重发。
    prev_actions = a.actions
    game.begin_round()
    seats_2 = game.order.count(a)
    assert seats_2 == a.actions - prev_actions == 3
    game.basic.change_hp(a, -50, **SOURCE)
    values.append(panel())
    prev_actions = a.actions
    game.end_round()
    game.begin_round()
    seats_3 = game.order.count(a)
    assert seats_3 == a.actions - prev_actions == 2
    for n in (27, 23):
        game.basic.change_hp(a, -n, **SOURCE)
        values.append(panel())
    prev_actions = a.actions
    game.end_round()
    game.begin_round()
    seats_4 = game.order.count(a)
    assert seats_4 == a.actions - prev_actions == 1
    costs = [(ch.before, ch.after, ch.restorable) for ch in game.ledger.changes if ch.field_name == "relic.durability"]
    assert values == [(151, 4, 4), (132, 4, 4), (101, 3, 3), (51, 2, 2), (24, 2, 2), (1, 1, 1)]
    assert costs == [(4, 3, False), (3, 2, False), (2, 1, False)]
    assert tuple(game.bus.hp_loss_totals.values()) == (150,)
    print(f"\n【节肢】从正式 JSON 装载：血限 {a.blood_limit}，上限耐久 {item.max_durability}")
    print(f"（当前生命, 耐久, 角色份数）：{values}")
    print(f"四次回始排队及新增出手：{[start, seats_2, seats_3, seats_4]}；耐久账：{costs}")
    for line in game.log:
        if "累计失血" in line:
            print(line)


def test_single_hit_crosses_thresholds_on_actual_loss_zero_stops_and_rewind_keeps_cost():
    game, a, _ = battle()
    item = game.basic.grant_relic(a, "segment_limbs", **SOURCE)
    game.begin_round()
    game.basic.change_hp(a, -999, **SOURCE)
    assert (a.hp, item.durability, a.role_count) == (0, 1, 1)  # 实扣 151，三档（不是 999/50）。
    assert list(game.bus.hp_loss_totals.values()) == [151]
    game.rewind_to_round_start()
    assert (a.hp, item.durability, a.role_count, game.order.count(a)) == (151, 1, 1, 1)
    assert list(game.bus.hp_loss_totals.values()) == [0]
    game.basic.change_hp(a, -101, **SOURCE)
    assert (a.hp, item.durability, a.role_count) == (50, 0, 1)
    assert item in a.relics and not game.relic_passive(a, item)
    game.basic.change_hp(a, -50, **SOURCE)
    assert (item.durability, tuple(game.bus.hp_loss_totals.values())) == (0, (101,))
    print("\n实扣封顶、倒回与归零：(151,4,4)→(0,1,1)→倒回(151,1,1)→(50,0,1)；归零遗物仍在、暂停监听")


def test_disable_resume_and_transfer_rebind_same_item_without_reinitializing():
    game, a, b = battle()
    shift = game.registry.spec_for_name("明灭").key
    game.basic.grant_ability(a, shift, "innate", **SOURCE)
    item = game.basic.grant_relic(a, "segment_limbs", **SOURCE)
    game.begin_round()
    params = {"choices": {"relics": {a.uid: [item.pickup_seq]}}}
    assert game.use_ability(a, shift, 1, [a], params=params).valid

    def panel():
        return (item.durability, a.role_count, b.role_count)

    disabled = panel()
    assert disabled == (4, 1, 1)
    game.basic.change_hp(a, -50, **SOURCE)
    assert panel() == disabled  # 停用期间不累计。
    assert game.use_ability(a, shift, 1, [a], params=params).valid
    resumed = panel()
    assert resumed == (4, 4, 1)
    game.basic.change_hp(a, -38, **SOURCE)  # 仅停用前支付的 12 计入，本笔刚跨首档。
    worn = panel()
    assert worn == (3, 3, 1)
    assert game.relics.discard(a, item)
    assert panel() == (3, 1, 1) and not a.value_links
    assert game.relics.pick_up(b, item)
    assert panel() == (3, 1, 3) and item.max_durability == 4  # 新主血限 201，不重新滚成 5。
    game.rewind_to_round_start()
    assert panel() == (3, 3, 1) and a.relics == [item] and not b.relics
    print(f"\n(耐久, 原主份数, 新主份数)：停用 {disabled}，恢复 {resumed}，跨档 {worn}，移交 (3,1,3)，倒回 {panel()}")


def test_listener_can_read_repair_and_decrease_only_its_own_relic():
    game, a, _ = battle()
    item = install(game, a, listen=[
        {"on": "hp.loss", "every": 10, "do": [{"action": "run_ops", "ops": [
            {"op": "follow_value", "field": "role_count", "source": "durability"},
            {"op": "add_durability", "amount": "durability-5"},
        ]}]},
        {"on": "round.end", "do": [{"action": "run_ops", "ops": [
            {"op": "add_durability", "amount": "durability+1"},
        ]}]},
    ])
    other = game.basic.grant_relic(a, "free_crystal", 4, **SOURCE)
    game.begin_round()
    game.basic.change_hp(a, -10, **SOURCE)
    assert (item.durability, a.role_count, other.durability) == (3, 3, 4)
    game.end_round()
    assert (item.durability, a.role_count, other.durability) == (4, 4, 4)
    changes = [(ch.before, ch.after, ch.restorable) for ch in game.ledger.changes if ch.field_name == "relic.durability"]
    assert changes == [(4, 3, True), (3, 4, True)]
    game.rewind_to_round_start()
    assert (item.durability, a.role_count, other.durability) == (4, 1, 4) and not a.value_links
    print(f"\n监听读取现值，磨损/修复各一次：{changes}；同栏另一件耐久始终 4，效果性改动与新绑定随倒回撤销")


def test_explicit_wear_does_not_consume_fearful_or_obsessed_layers():
    game, a, _ = battle()
    listeners = [{"on": "round.end", "do": [{"action": "run_ops", "ops": [{"op": "add_durability", "amount": -1}]}]}]
    fearful = install(game, a, listen=listeners, fixed_personality="fearful")
    game.begin_round()
    game.end_round()
    assert fearful.durability == 4
    game.registry.install_relic({"key": "protected", "name": "试验·锁栏", "durability": 3,
                                 "listen": listeners, "fixed_personality": "obsessed"})
    obsessed = game.basic.grant_relic(a, "protected", **SOURCE)
    game.end_round()
    assert obsessed.durability is None and obsessed.remaining_uses == 3


@pytest.mark.parametrize("kw", [
    {"durability": "blood_lmit/50"},
    {"durability": "X"},
    {"on_equip": [{"op": "follow_value", "field": "role_count", "source": "durability", "expr": "A+typo"}]},
    {"on_equip": [{"op": "follow_value", "field": "role_count", "source": "durability", "target": "all"}]},
    {"listen": [{"on": "hp.loss", "every": 50, "do": [{"action": "run_ops", "ops": [
        {"op": "add_durability", "amount": "durabilty-1"},
    ]}]}]},
    {"active": {"use": {"target": "self", "ops": [{"op": "add_status", "kind": "test", "remains": 1,
                                                    "on_expire": [{"op": "gain_hp", "amount": "durability"}]}]}}},
])
def test_invalid_relic_numeric_scope_or_name_is_rejected_on_load(kw):
    game, a, _ = battle()
    with pytest.raises(SpecError, match="试验·账本"):
        install(game, a, **kw)
    assert not a.relics and "trial_item" not in game.registry.relics


def test_ability_amount_cannot_refer_to_unselected_relic():
    game, *_ = battle()
    with pytest.raises(SpecError, match="durability"):
        game.registry.install_ability({"key": "not_relic", "name": "试验·不选遗物", "text": "试验",
                                       "timing": "active", "target": {"mode": "explicit", "count": 0},
                                       "ops": [{"op": "add_durability", "amount": "durability-1"}]})


def test_active_relic_reads_own_post_payment_durability_on_another_target():
    game, a, b = battle()
    item = install(game, a, active={"use": {"target": "explicit", "ops": [
        {"op": "lose_hp", "amount": "durability+mana_limit"},
    ]}})
    game.basic.set_panel(b, "mana_limit", 2, **SOURCE)
    game.basic.grant_relic(b, "free_crystal", 999, **SOURCE)
    game.begin_round()
    assert game.use_relic(a, item, target=b).valid
    assert (b.hp, item.durability, a.actions) == (196, 3, 0)


def test_segment_limbs_takes_each_role_slot_of_real_area_effect():
    game, a, b = battle()
    item = game.basic.grant_relic(a, "segment_limbs", **SOURCE)
    game.basic.set_panel(a, "mana_limit", 5, **SOURCE)
    spec = game.registry.spec_for_name("冲击")
    game.basic.grant_ability(a, spec.key, "acquired", **SOURCE)
    game.begin_round()
    for x, expected in [(2, (111, 4, 4)), (1, (91, 3, 3)), (1, (76, 3, 3))]:
        seats = a.role_count
        sheet = game.use_ability(a, spec.key, x, [b])
        assert sheet.valid
        assert [(e.kind, e.target, e.amount) for e in sheet.effects] == [("loss", a, x * 5)] * seats
        assert (a.hp, item.durability, a.role_count) == expected and b.hp == 201
    print("\n正式群体效果冲击：受 4/4/3 份，生命 151→111→91→76；第二单跨档只影响下一单的份数")


def test_segment_limbs_does_not_carry_partial_loss_to_next_start_battle():
    game, a, _ = battle(seed=17)  # 战终定型偏执，后续仍按实际耐久磨损。
    item = game.basic.grant_relic(a, "segment_limbs", **SOURCE)
    game.start_battle()
    game.begin_round()
    game.basic.change_hp(a, -49, **SOURCE)
    assert (item.durability, tuple(game.bus.hp_loss_totals.values())) == (4, (49,))
    game.cleanup_battle_end()
    game.start_battle()
    assert game.bus.hp_loss_totals == {}
    game.begin_round()
    game.basic.change_hp(a, -1, **SOURCE)
    assert (item.durability, tuple(game.bus.hp_loss_totals.values())) == (4, (1,))
    game.basic.change_hp(a, -49, **SOURCE)
    assert (item.durability, a.role_count, tuple(game.bus.hp_loss_totals.values())) == (3, 3, (50,))
    print("\n同一实例第二次战始：上一战 49 不累计；新战 1+49 才付一次，耐久 4→3")
