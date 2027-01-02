# 层级：实现层
"""Data-only numerics, including errors rejected before any combat sheet is opened."""
import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import SpecError

FIXTURE = {"who": "测试", "what": "装载数据"}


def battlefield():
    caster, a, b = [Character(uid, uid, race_key="race_npc", faction_key=side,
                              blood_limit=151, hp=151, mana_limit=cap, mana=cap, role_count=roles)
                    for uid, side, cap, roles in (("caster", "A", 4, 1), ("a", "B", 2, 4), ("b", "B", 5, 1))]
    return Game([caster, a, b], seed=7), caster, a, b


def raw(**overrides):
    return {"key": "trial_live_formula", "name": "试验·现值", "text": "数据试验", "timing": "active",
            "target": {"mode": "explicit", "count": 0}, "ops": [], **overrides}


def install(game, holder, **overrides):
    spec = game.registry.install_ability(raw(**overrides))
    game.basic.grant_ability(holder, spec.key, "acquired", **FIXTURE)
    return spec.key


def test_hp_loss_listener_can_decrement_current_role_count_directly():
    game, _, a, b = battlefield()
    install(game, a, listen=[{"on": "hp.loss", "every": 50, "do": [{"action": "run_ops", "ops": [
        {"op": "set_role_count", "target": "self", "amount": "role_count-1"},
    ]}]}])
    game.begin_round()
    values = [(a.hp, a.role_count)]
    for _ in range(3):
        game.basic.change_hp(a, -50, **FIXTURE)
        values.append((a.hp, a.role_count))
    assert values == [(151, 4), (101, 3), (51, 2), (1, 1)] and b.role_count == 1
    print(f"现值表达式 role_count-1：{values}")


def test_character_values_are_per_recipient_and_refreshed_after_hp_steps():
    game, caster, a, b = battlefield()
    key = install(game, caster, target={"mode": "explicit", "count": 2}, ops=[
        {"op": "lose_hp", "amount": "mana_limit+role_count"},
        {"op": "gain_hp", "amount": {"expr": "(blood_limit-hp)/2"}},
        {"op": "add_panel", "field": "mana_limit", "amount": "role_count"},
    ])
    game.basic.set_panel(b, "mana_limit", 3, **FIXTURE)
    game.begin_round()
    assert game.use_ability(caster, key, 1, [a, b]).valid
    assert [(c.hp, c.mana_limit) for c in (a, b)] == [(148, 6), (149, 4)]
    print("按当前对象 (生命, 法限)：a (151,2)→(148,6)，b (151,3)→(149,4)")


@pytest.mark.parametrize("patch", [
    {"ops": [{"op": "set_role_count", "target": "self", "amount": "role_cout-1"}]},
    {"ops": [{"op": "set_role_count", "amount": "0*unknown+1"}]},
    {"ops": [{"op": "set_role_count", "amount": "hp+"}]},
    {"ops": [{"op": "set_role_count", "amount": "object.hp"}]},
    {"ops": [{"op": "set_role_count", "amount": "f(hp)"}]},
    {"ops": [{"op": "lose_hp", "random_total": "hp+unknown", "times": "X"}]},
    {"ops": [{"op": "surge_panel", "field": "mana_limit", "remains": "ukn"}]},
    {"ops": [{"op": "add_status", "kind": "数据状态", "values": {"layers": "mana_limit+M"}}]},
    {"ops": [{"op": "record_corpses", "count": "typo"}]},
    {"ops": [{"op": "gain_hp", "amount": "X", "clawback": {"on_expire": [
        {"op": "lose_hp", "amount": {"ref": "status.values.clawback", "expr": "AX"}},
    ]}}]},
    {"ops": [{"op": "add_status", "kind": "数据状态", "on_threshold": [{"op": "lose_hp", "amount": "oops"}]}]},
    {"ops": [{"op": "lose_hp", "amount": {"ref": "whatever.amount"}}]},
    {"ops": [{"op": "lose_hp", "amount": {"event": "diaosu", "field": "not_a_field"}}]},
    {"cost": [{"resource": "mana", "expr": "role_count"}]},
    {"target": {"mode": "explicit", "count": "what"}},
    {"cooldown": "afterwards"},
    {"listen": [{"on": "hp.loss", "every": 50, "do": [{"action": "run_ops", "ops": [
        {"op": "set_role_count", "target": "self", "amount": "role_cout-1"},
    ]}]}]},
    {"listen": [{"on": "sheet.after", "cost": [{"resource": "hp", "amount": "typo"}], "do": []}]},
    {"listen": [{"on": "sheet.after", "do": [{"action": "add_effect", "kind": "heal", "amount": "abc"}]}]},
    {"declarations": [{"key": "trial", "count": "bogus", "on": "sheet.open", "judge": "sheet.after"}]},
])
def test_bad_numeric_specs_do_not_enter_registry(patch):
    game, *_ = battlefield()
    with pytest.raises(SpecError) as exc:
        game.registry.install_ability(raw(**patch))
    assert "试验·现值" in str(exc.value) and raw()["key"] not in game.registry.abilities and not game.sheets


def test_bad_formula_is_rejected_in_active_relic_and_spell_definition():
    game, caster, *_ = battlefield()
    with pytest.raises(SpecError, match="未知量"):
        game.registry.install_relic({"name": "试验遗物", "key": "temp", "durability": 3, "active": {"use": {
            "target": "self", "ops": [{"op": "gain_hp", "amount": "未知量"}],
        }}})
    key = install(game, caster)
    game.begin_round()
    with pytest.raises(SpecError, match="misspelled"):
        game.define_spell(caster, "试验法术", [{"ability": key, "x": "count+misspelled"}])
    assert caster.actions == 1 and not caster.spells
