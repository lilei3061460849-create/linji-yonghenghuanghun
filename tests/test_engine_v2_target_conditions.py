# 层级：实现层
"""One target condition language for abilities, active relics and spell steps."""
import json
from copy import deepcopy

import pytest

from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import DATA_DIR, Registry, SpecError

FIXTURE = {"who": "测试", "what": "配置结算"}


def sample():
    return json.loads((DATA_DIR / "samples/target_conditions.json").read_text(encoding="utf-8"))["entry"]


def battlefield():
    def char(uid, hp, *, side="B", race="race_npc", **kw):
        return Character(uid, uid, race_key=race, faction_key=side, hp=hp,
                         blood_limit=80, mana_limit=10, mana=10, **kw)

    actor = char("发动者", 60, side="A")
    high, near, low = char("等血敌人", 60), char("临界敌人", 55), char("低血敌人", 32, race="race_monster")
    ally = char("低血友方", 20, side="A", creation_controller=actor.uid)
    game = Game([actor, high, near, low, ally], seed=71)
    game.basic.gain_action(actor, 4)
    return game, actor, high, near, low, ally


def install(game, actor, raw):
    spec = game.registry.install_ability(raw)
    game.basic.grant_ability(actor, spec.key, "acquired", **FIXTURE)
    return spec


def relic_spec(target, ops=None):
    return {"key": "trial_target_relic", "name": "试验·目标遗物", "durability": 3,
            "active": {"use": {"target": target, "ops": ops or [{"op": "lose_hp_direct", "amount": 3}]}}}


def equip(game, actor, target, ops=None):
    spec = game.registry.install_relic(relic_spec(target, ops))
    return game.basic.grant_relic(actor, spec.key, **FIXTURE)


def test_pure_data_filters_candidates_rejects_submission_and_rechecks_after_payment():
    game, actor, high, near, low, ally = battlefield()
    spec = install(game, actor, sample())
    candidates = game.legal_targets(actor, spec, 1)
    assert candidates == [near, low]
    print(f"仅数据声明「生命低于自身的敌方」：发动者生命 {actor.hp}，候选 {[(c.name, c.hp) for c in candidates]}")
    for rejected in (high, ally):
        before = (actor.hp, actor.actions, game.ledger.checkpoint())
        sheet = game.use_ability(actor, spec.key, 1, [rejected])
        assert not sheet.valid and (actor.hp, actor.actions, game.ledger.checkpoint()) == before
        print(f"直接提交 {rejected.name}（生命 {rejected.hp}）：拒绝（{sheet.forbid_reason}）；生命/出手 {before[:2]} 不变")
    before_actions = actor.actions
    sheet = game.use_ability(actor, spec.key, 1, [near])
    assert sheet.valid and sheet.failed_target_conditions == {near.uid}
    assert (actor.hp, actor.actions, near.hp) == (55, before_actions - 1, 55)
    assert not sheet.effects
    print(f"临界敌人原本 55 < 60；付生命5后 55 < 55 不成立，目标无效（目标生命55，发动者生命60→{actor.hp}、出手{before_actions}→{actor.actions}）")


def test_only_invalid_targets_fizzle_no_refund_or_price_recalculation():
    game, actor, _, near, low, _ = battlefield()
    spec = install(game, actor, sample())
    sheet = game.use_ability(actor, spec.key, 2, [near, low])
    assert sheet.valid and sheet.x == 2 and sheet.failed_target_conditions == {near.uid}
    assert (actor.hp, near.hp, low.hp) == (50, 55, 29)
    print(f"多目标 X={sheet.x}：付生命10；临界敌人 55→{near.hp}，低血敌人 32→{low.hp}")


def test_before_sheet_listener_can_invalidate_one_preselected_target():
    game, actor, _, near, low, _ = battlefield()
    raw = sample()
    raw["cost"] = [{"resource": "mana", "expr": "X"}, {"resource": "action", "expr": 1}]
    spec = install(game, actor, raw)
    install(game, actor, {
        "key": "trial_interference", "name": "试验·落地前插手", "text": "插手时失去6生命。",
        "timing": "active", "target": {"mode": "explicit", "count": 0}, "ops": [],
        "listen": [{"on": "sheet.before", "if": {"actor_is_owner": True}, "do": [{
            "action": "run_ops", "ops": [{"op": "lose_hp_direct", "target": "self", "amount": 6}],
        }]}],
    })
    sheet = game.use_ability(actor, spec.key, 2, [near, low])
    assert sheet.valid and sheet.failed_target_conditions == {near.uid}
    assert (actor.hp, actor.mana, actor.actions, near.hp, low.hp) == (54, 8, 3, 55, 29)


def test_relation_identity_numeric_and_status_conditions_compose():
    game, actor, high, near, low, ally = battlefield()
    raw = sample()
    raw["target"]["conditions"].extend([
        {"kind": "identity", "field": "monster", "value": True},
        {"kind": "number", "field": "blood_limit", "op": ">=", "value": 80},
        {"kind": "number", "field": "mana_limit", "op": "==", "value": "actor"},
        {"kind": "number", "field": "mutation", "op": "==", "value": 0},
        {"kind": "status", "field": "可选记号", "value": True},
        {"kind": "status", "field": "暂停记号", "value": False},
    ])
    spec = install(game, actor, raw)
    assert game.legal_targets(actor, spec, 1) == []
    for char in (near, low):
        game.basic.add_status(char, kind="可选记号", source_key=None, remains=None, **FIXTURE)
    mark = game.basic.add_status(low, kind="暂停记号", source_key=None, remains=2, **FIXTURE)
    assert game.legal_targets(actor, spec, 1) == []
    game.basic.set_status_field(low, mark, "suspended", True, **FIXTURE)
    assert game.legal_targets(actor, spec, 1) == [low]
    raw = sample()
    raw.update(key="trial_creation_target", name="试验·造物目标")
    raw["target"].update(domain="creation", unit="character", conditions=[
        {"kind": "relation", "value": "ally"}, {"kind": "relation", "value": "other"},
        {"kind": "identity", "field": "creation", "value": True},
        {"kind": "identity", "field": "race_key", "value": "race_npc"},
    ])
    assert game.legal_targets(actor, install(game, actor, raw), 1) == [ally]
    assert high.hp == 60


def test_grouped_and_explicit_relic_use_the_same_conditions_at_both_windows():
    game, actor, high, near, low, _ = battlefield()
    game.basic.set_cell(near, "actions", 3, **FIXTURE)
    rules = [{"kind": "relation", "value": "enemy"},
             {"kind": "number", "field": "actions", "op": "<", "value": "actor"}]
    relic = equip(game, actor, {"mode": "enemies", "conditions": rules})
    assert game.legal_relic_targets(actor, relic) == [high, near, low]
    sheet = game.use_relic(actor, relic)
    assert sheet.valid and sheet.failed_target_conditions == {near.uid}
    assert (actor.actions, relic.remaining_uses, high.hp, near.hp, low.hp) == (3, 2, 57, 55, 29)
    game, actor, high, near, low, ally = battlefield()
    relic = equip(game, actor, {"mode": "explicit", "conditions": sample()["target"]["conditions"]})
    assert game.legal_relic_targets(actor, relic) == [near, low]
    for bad in (high, ally):
        assert not game.use_relic(actor, relic, target=bad).valid
    assert relic.remaining_uses == 3 and actor.actions == 4
    assert game.use_relic(actor, relic, target=low).valid and low.hp == 29


def test_relic_rechecks_independently_selected_hits_before_consuming_selection():
    game, actor, _, near, *_ = battlefield()
    relic = equip(game, actor, {"mode": "enemy", "conditions": [
        {"kind": "number", "field": "hp", "op": ">", "value": 50},
    ]}, [{"op": "lose_hp", "times": 2, "part_total": 10}])
    sheet = game.use_relic(actor, relic, target=near)
    assert sheet.valid and near.hp == 50 and sheet.failed_target_conditions == {near.uid}
    assert sheet.selection_cursor == 1 and relic.remaining_uses == 2


def test_spell_joins_step_and_ability_conditions_and_observes_new_hp_after_payment():
    game, actor, high, near, low, _ = battlefield()
    spec = install(game, actor, sample())
    target = {"mode": "caster_enemy", "conditions": [{"kind": "number", "field": "hp", "op": ">", "value": 50}]}
    assert game.define_spell(actor, "试验·条件法术", [{"ability": spec.key, "x": 1, "target": target}])
    game.cast_spell(actor, "试验·条件法术")
    sheet = game.sheets[-1]
    assert sheet.targets == [near] and sheet.valid and sheet.failed_target_conditions == {near.uid}
    assert (actor.hp, actor.actions, high.hp, near.hp, low.hp) == (55, 2, 60, 55, 32)
    game.cast_spell(actor, "试验·条件法术")
    assert (actor.hp, actor.actions) == (55, 2)
    assert not game.sheets[-1].valid


def test_triggered_spell_with_an_explicit_uid_cannot_bypass_conditions():
    game, actor, high, _, _, _ = battlefield()
    spec = install(game, actor, sample())
    assert game.define_spell(actor, "试验·条件反应", [{"ability": spec.key, "x": 1, "target": f"uid:{high.uid}"}],
                             trigger={"event": "turn.begin"})
    game.open_event("turn.begin", subject=actor)
    assert actor.hp == 60 and high.hp == 60 and not game.sheets[-1].valid


@pytest.mark.parametrize("bad", [
    {"kind": "numbre", "field": "hp", "op": "<", "value": "actor"},
    {"kind": "number", "field": "hit_points", "op": "<", "value": 4},
    {"kind": "number", "field": "hp", "op": "<", "value": True},
    {"kind": "number", "field": "hp", "op": "<", "value": "actor.mana"},
    {"kind": "number", "field": "hp", "op": "not-a-comparison", "value": 4},
    {"kind": "identity", "field": "mystery", "value": True},
    {"kind": "relation", "value": "sideways"},
    {"kind": "status", "field": "持续状态", "value": 1},
    {"kind": "relation", "value": "ally", "typo": True},
])
def test_all_three_loaders_reject_invalid_condition_data(bad):
    game, actor, *_ = battlefield()
    good = sample()
    invalid = deepcopy(good)
    invalid["target"]["conditions"] = [bad]
    with pytest.raises(SpecError):
        game.registry.install_ability(invalid)
    assert good["key"] not in game.registry.abilities
    with pytest.raises(SpecError):
        game.registry.install_relic(relic_spec({"mode": "explicit", "conditions": [bad]}))
    assert "trial_target_relic" not in game.registry.relics
    spec = install(game, actor, good)
    with pytest.raises(SpecError):
        game.define_spell(actor, "试验·错误条件", [{"ability": spec.key, "x": 1,
                                               "target": {"mode": "caster_enemy", "conditions": [bad]}}])
    assert actor.actions == 4 and not actor.spells and not game.sheets


@pytest.mark.parametrize("channel, target_patch", [
    ("action", {"domain": "corpse"}), ("map", {}), ("ruling", {}), ("action", {"count": 0}),
])
def test_conditions_reject_non_character_channels_or_targetless_specs(channel, target_patch):
    raw = sample()
    raw["channel"] = channel
    raw["target"].update(target_patch)
    with pytest.raises(SpecError, match="角色或造物"):
        Registry().install_ability(raw)


def test_invalidated_hit_is_not_reintroduced_by_followup_operations_or_listeners():
    game, actor, _, near, low, _ = battlefield()
    relic = equip(game, actor, {"mode": "enemy", "conditions": [
        {"kind": "number", "field": "hp", "op": ">", "value": 50},
    ]}, [
        {"op": "lose_hp", "times": 2, "part_total": 10},
        {"op": "lose_hp_direct", "amount": 3},
        {"op": "add_status", "kind": "本单记号", "remains": 1},
        {"op": "lose_hp_direct", "target": "all_except_selected", "amount": 2},
    ])
    install(game, actor, {
        "key": "trial_after_relic", "name": "试验·后续选中效果", "text": "仅限本单有效目标。",
        "timing": "active", "target": {"mode": "explicit", "count": 0}, "ops": [],
        "listen": [{"on": "sheet.after", "if": {"actor_is_owner": True}, "do": [
            {"action": "add_effect", "kind": "damage", "amount": 4},
            {"action": "run_ops", "ops": [{"op": "add_status", "kind": "后续记号", "remains": 1}]},
        ]}],
    })
    sheet = game.use_relic(actor, relic, target=near)
    assert sheet.valid and sheet.targets == [near] and sheet.effective_targets == []
    assert near.hp == 50 and not near.active_statuses("本单记号") and not near.active_statuses("后续记号")
    assert low.hp == 30  # 独立的「其它人」范围仍照常生效，不让落选者重新进入。
    assert actor.actions == 3 and relic.remaining_uses == 2


@pytest.mark.parametrize("failure", ["original", "replacement"])
def test_resonance_rewrite_checks_both_the_declared_and_replacement_target_conditions(failure):
    game, actor, _, near, *_ = battlefield()
    raw = sample()
    if failure == "replacement":
        raw["target"]["conditions"] = [{"kind": "relation", "value": "enemy"}]
    original = install(game, actor, raw)
    raw = sample()
    raw.update(key="trial_rewritten", name="试验·替换道纹", ops=[{"op": "lose_hp_direct", "amount": 11}])
    if failure == "original":
        raw["target"]["conditions"] = [{"kind": "relation", "value": "enemy"}]
    modified = game.registry.install_ability(raw)
    game.registry.add_edge("反转", original.name, modified.name)
    core = game.basic.grant_relic(near, "resonance_core", **FIXTURE)
    game.basic.gain_action(near, 1)
    game.set_resonance_policy(lambda owner, sheet, options: ("反转", modified.name) if owner is near else None)
    sheet = game.use_ability(actor, original.key, 1, [near])
    assert sheet.valid and sheet.original_ability is original and sheet.ability is modified
    assert sheet.failed_target_conditions == {near.uid} and sheet.x == 1 and near.hp == 55
    assert (actor.hp, actor.actions, near.actions, core.remaining_uses) == (55, 3, 0, 2)


def test_history_replay_uses_live_conditions_without_repaying_the_recorded_cost():
    game, actor, _, near, _, ally = battlefield()
    raw = sample()
    raw["target"]["count"] = 1
    original = install(game, near, raw)
    game.basic.gain_action(near, 1)
    assert game.use_ability(near, original.key, 1, [ally]).valid
    assert (near.hp, ally.hp) == (50, 17)
    replay = game.registry.spec_for_name("重演")
    game.basic.grant_ability(actor, replay.key, "acquired", **FIXTURE)
    game.basic.change_hp(actor, -12, **FIXTURE)
    sheet = game.use_ability(actor, replay.key, 1, [near], params={"choices": {"invocations": {"history": original.key}}})
    child = game.sheets[-1]
    assert sheet.valid and child.kind == "replay" and child.failed_target_conditions == {near.uid}
    assert not child.costs and not child.effects
    assert (actor.hp, actor.mana, actor.actions, near.hp) == (48, 0, 3, 50)


@pytest.mark.parametrize("count, can_match", [("X - 1", False), ("X - X", True)])
def test_dynamic_zero_count_with_conditions_is_not_a_use_without_a_target(count, can_match):
    game, actor, _, near, *_ = battlefield()
    raw = sample()
    raw["target"]["count"] = count
    if not can_match:
        raw["target"]["conditions"] = [{"kind": "number", "field": "hp", "op": "<", "value": 0}]
    spec = install(game, actor, raw)
    assert not game.legal_targets(actor, spec, 1) and not game.has_valid_action(actor)
    for targets in ([], [near]):
        sheet = game.use_ability(actor, spec.key, 1, targets)
        assert not sheet.valid and not sheet.costs and actor.hp == 60 and actor.actions == 4


def test_derived_activation_validates_submission_and_rechecks_after_its_own_cost():
    game, actor, high, near, *_ = battlefield()
    original = install(game, actor, sample())
    game.basic.set_cell(actor, "cooldowns", {original.key: 3}, **FIXTURE)
    catalyst = game.registry.spec_for_name("催化")
    game.basic.grant_ability(actor, catalyst.key, "acquired", **FIXTURE)

    def invoke(target):
        params = {"choices": {"invocations": {"cooling": {actor.uid: [
            {"ability": original.key, "x": 1, "targets": [target.uid]},
        ]}}}}
        return game.use_ability(actor, catalyst.key, 1, [actor], params=params)

    assert not invoke(high).valid and actor.actions == 4 and actor.hp == 60
    sheet = invoke(near)
    child = game.sheets[-1]
    assert sheet.valid and child.valid and child.automatic and child.ability is original
    assert child.failed_target_conditions == {near.uid} and not child.effects
    assert (actor.hp, actor.actions, high.hp, near.hp, actor.cooldowns[original.key]) == (55, 3, 60, 55, 3)
