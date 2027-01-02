# 层级：实现层
"""总清单 §二：走新引擎的实际基本动作、结算单和回合钩子。"""
from __future__ import annotations

import pytest

from engine_v2.effects import run_op
from engine_v2.acceptance import load_trials
from engine_v2.game import Game
from engine_v2.model import Character


SOURCE = {"who": "试验", "what": "§二锚点"}


def char(uid, side="A", *, blood=61, mana=7, hp=None, race="race_microlight"):
    return Character(uid, uid, race_key=race, faction_key=side, blood_limit=blood,
                     mana_limit=mana, hp=blood if hp is None else hp, mana=mana, points=0)


def grant(game, actor, key):
    game.basic.grant_ability(actor, key, "acquired", **SOURCE)


def crystal(game, actor):
    spec = game.registry.relic("free_crystal")
    return game.basic.grant_relic(actor, spec.key, spec.durability, **SOURCE)


def fix_crystal_draw(patch, game, resource):
    op, = game.registry.relic("free_crystal").active["use"].ops
    pool = op["pool"]
    assert set(pool) == {"hp", "mana_limit", "depletion", "blood_limit", "forget", "mutation", "cooldown"}
    roll = game.rng.randrange
    patch.setattr(game.rng, "randrange", lambda n: pool.index(resource) if n == len(pool) else roll(n))


@pytest.mark.parametrize("blood,mana,points,threshold", [(61, 7, 25, 50), (300, 25, 100, 200)])
def test_lost_uses_own_panel_and_leaves_a_corpse(blood, mana, points, threshold):
    hero, ally, foe = char("试者", blood=blood, mana=mana), char("友人"), char("异阵", "B")
    game = Game([hero, ally, foe])
    game.begin_round()
    assert game.basic.panel_cost(hero) == points and game.special.mutation_threshold(hero) == threshold
    game.basic.change_mutation(hero, threshold - 1, **SOURCE)
    assert hero.alive
    game.basic.change_mutation(hero, 1, **SOURCE)
    assert hero.is_dead and hero.hp == 0 and hero.race_key == "race_monster"
    assert hero not in game.order and hero.faction_key == ally.faction_key and ally.alive and not game.battle_over
    print(f"新引擎 P={points}：{threshold - 1} 层存活，{threshold} 层直接死亡；尸体变怪物、同伴存活")


@pytest.mark.parametrize("points,layers,count", [(50, 25, 0), (100, 50, 1), (300, 150, 3), (51, 26, 0)])
def test_birth_uses_generation_budget_and_seeded_unique_immunities(points, layers, count):
    def sample():
        game = Game([char("持有者")], seed=17)
        m = game.generate_monster("m", "试生成", faction_key="B", points=points)
        history = tuple(d.value for d in game.ledger.draws if d.what == "异变免疫")
        assert m.mana_limit > 0 and game.basic.panel_cost(m) == points
        assert m.mutation == layers and history == m.get("mutation_immunities")
        assert len(set(history)) == count
        # 战始、增强面板、减层都不会重新计出生；只有新跨过间隔才发放。
        game.admit(m)
        game.begin_round()
        game.basic.set_panel(m, "blood_limit", m.blood_limit + 600, **SOURCE)
        assert m.mutation == layers
        game.basic.change_mutation(m, -layers, **SOURCE)
        assert m.get("mutation_immunities") == history
        return history

    history = sample()
    assert history == sample()
    print(f"新引擎 P={points}：出生 {layers} 层／{count} 项免疫；同种子复现 {history}，削层保留")


def test_formula_generation_rejects_panel_that_cannot_fund_positive_limits():
    game = Game([])
    with pytest.raises(ValueError, match="至少3点"):
        game.generate_monster("m", "低预算", faction_key="B", points=2)
    m = game.generate_monster("m", "最小面板", faction_key="B", points=3)
    assert (m.blood_limit, m.mana_limit, m.mutation) == (6, 1, 2)


def test_99_layers_redeems_and_100_does_not():
    hero = char("持有者")
    game = Game([hero], seed=17)
    m = game.generate_monster("m", "试救赎", faction_key="B", points=50)
    game.admit(m)
    game.begin_round()
    assert (m.mutation, game.special.mutation_threshold(m)) == (25, 100)
    game.basic.change_mutation(m, 75, **SOURCE)
    hp_line = game.special.redemption_hp_threshold(m)
    game.basic.change_hp(m, hp_line - m.hp, **SOURCE)
    assert m.present and m.alive and game.special.pending_redemption is None
    game.basic.change_mutation(m, -1, **SOURCE)
    assert not m.present and m.alive and not game.battle_over
    assert game.special.pending_redemption["uid"] == m.uid
    print("新引擎 P=50 怪：低血时 100 层不救赎，削至 99 层立即救赎")
    before = hero.get("points")
    assert game.resolve_redemption("终结", recipient=hero) is None
    assert m.is_dead and game.battle_over and hero.get("points") - before == 10


def test_redemption_on_mana_limit_and_queue_revalidation():
    hero = char("持有者")
    m = char("甲", "B", blood=120, mana=2, hp=24, race="race_monster")
    b = char("乙", "B", blood=120, mana=3, hp=25, race="race_monster")
    c = char("丙", "B", blood=120, mana=3, hp=25, race="race_monster")
    game = Game([hero, m, b, c])
    game.begin_round()
    game.basic.change_mutation(m, 49, **SOURCE)
    assert game.special.mutation_threshold(m) == 48 and game.special.pending_redemption is None
    game.basic.set_panel(m, "mana_limit", 3, **SOURCE)
    assert game.special.pending_redemption["uid"] == "甲"
    for other in (b, c):
        game.basic.change_hp(other, -1, **SOURCE)
    assert list(game.special.candidates) == ["乙", "丙"] and b.present and c.present
    with pytest.raises(ValueError, match="先结算救赎"):
        game.begin_round()
    game.basic.change_mutation(b, 52, **SOURCE)
    recruit = game.resolve_redemption("接纳", recipient=hero, name="新员工")
    assert (recruit.race_key, recruit.blood_limit, recruit.hp, recruit.mana_limit) == ("race_microlight", 60, 60, 2)
    assert not recruit.present and b.present and not c.present
    assert game.special.pending_redemption["uid"] == "丙"
    game.resolve_redemption("终结", recipient=hero)
    assert game.special.pending_redemption is None and b.present and b.alive and c.is_dead


@pytest.mark.parametrize("field,value,threshold", [("blood_limit", 60, 48), ("mana_limit", 6, 46)])
def test_lowering_a_limit_checks_after_current_resource_sync(field, value, threshold, monkeypatch):
    hero, foe = char("试者"), char("对手", "B")
    game = Game([hero, foe])
    game.basic.change_mutation(hero, 49, **SOURCE)
    real = game.special.recheck
    seen = []

    def recheck(target, changed, **kwargs):
        if target is hero and changed == field:
            seen.append((hero.hp, hero.mana, game.special.mutation_threshold(hero)))
        real(target, changed, **kwargs)

    monkeypatch.setattr(game.special, "recheck", recheck)
    game.basic.set_panel(hero, field, value, **SOURCE)
    assert seen == ([(60, 7, 48)] if field == "blood_limit" else [(61, 6, 46)])
    assert hero.is_dead and game.special.mutation_threshold(hero) == threshold
    print(f"新引擎 {field}→{value}：异变仍 49，阈值 50→{threshold}，当场迷失")


def test_fake_panel_and_overflow_are_excluded_until_their_atomic_revocation(monkeypatch):
    hero = char("试者")
    game = Game([hero])
    game.basic.change_mutation(hero, 49, **SOURCE)
    game.basic.set_cell(hero, "fake_points", 9, **SOURCE)
    game.basic.apply_fake_to_panel(hero, "blood", 5, **SOURCE)
    game.basic.apply_fake_to_panel(hero, "mana", 2, **SOURCE)
    run_op(game, None, {"op": "surge_panel", "field": "blood_limit", "amount": 60,
                        "kind": "试验血限", "remains": 1, "exempt_cap": "hp"}, {"targets": [hero]})
    run_op(game, None, {"op": "surge_panel", "field": "mana_limit", "amount": 4,
                        "kind": "试验法限", "remains": 1}, {"targets": [hero]})
    assert (hero.blood_limit, hero.mana_limit) == (151, 12)
    assert game.special.mutation_threshold(hero) == 50
    seen = []
    real = game.special.recheck

    def recheck(target, changed, **kwargs):
        seen.append((target.hp, target.blood_limit, game.special.mutation_threshold(target)))
        real(target, changed, **kwargs)

    monkeypatch.setattr(game.special, "recheck", recheck)
    for status in list(reversed(hero.statuses)):
        game.end_status(status)
    assert [(hp, limit) for hp, limit, _ in seen] == [(151, 151), (91, 91), (91, 91), (61, 61)]
    assert hero.alive and all(line == 50 for _, _, line in seen)
    game.basic.change_mutation(hero, 1, **SOURCE)
    assert hero.is_dead


def test_morph_into_monster_does_not_generate_and_expiration_checks_immediately():
    hero, caster, foe = char("试者"), char("施法者"), char("对手", "B")
    game = Game([hero, caster, foe])
    grant(game, caster, "morph_race")
    game.begin_round()
    game.basic.change_mutation(hero, 49, **SOURCE)
    sheet = game.use_ability(caster, "morph_race", 1, [hero], params={"races": {hero.name: "怪物"}})
    assert sheet.valid and hero.race_key == "race_monster" and hero.mutation == 49
    game.basic.change_mutation(hero, 1, **SOURCE)
    assert hero.alive and len(hero.get("mutation_immunities")) == 1
    game.open_turn(hero)
    game.close_turn(hero)
    assert hero.is_dead and hero.mutation == 50 and game.special.is_monster(hero)
    print("新引擎：微光者49层→变怪物仍49→叠至50存活→种族到期，保留50并立即迷失")


@pytest.mark.parametrize("resource", ["hp", "mana_limit", "depletion", "blood_limit", "forget", "mutation", "cooldown"])
def test_free_crystal_pays_one_real_cost_then_forces_redemption(resource, monkeypatch):
    hero, monster = char("持有者"), char("垂死怪", "B", blood=100, mana=8, hp=20, race="race_monster")
    game = Game([hero, monster], seed=17)
    grant(game, monster, "dmg_square")
    item = crystal(game, hero)
    game.begin_round()
    game.basic.change_mutation(monster, 200, **SOURCE)
    assert monster.present and game.special.pending_redemption is None

    fix_crystal_draw(monkeypatch, game, resource)
    sheet = game.use_relic(hero, item, target=monster)
    assert sheet.valid and hero.actions == 0 and item.durability == 0
    assert sheet.costs[-1].resource == resource and sheet.costs[-1].paid
    assert game.special.pending_redemption["uid"] == monster.uid and game.special.pending_redemption["forced"]
    assert monster.alive and not monster.present and not game.battle_over
    if resource == "forget":
        assert not monster.abilities and monster.forgotten == ["dmg_square"]
    elif resource == "cooldown":
        assert monster.cooldowns == {"dmg_square": 10}
    else:
        assert monster.get(resource) == {"hp": 10, "mana_limit": 0, "depletion": 10,
                                         "blood_limit": 90, "mutation": 210}[resource]
    print(f"新引擎：自由结晶实付 {resource}10，异变 {monster.mutation} ≥ {game.special.mutation_threshold(monster)}，强制救赎")


@pytest.mark.parametrize("hp,resource,zeroed", [(5, "hp", True), (21, "depletion", False)])
def test_free_crystal_does_not_redeem_at_zero_or_if_initial_hp_above_line(hp, resource, zeroed, monkeypatch):
    hero, monster = char("持有者"), char("目标", "B", blood=100, hp=hp, race="race_monster")
    game = Game([hero, monster], seed=17)
    item = crystal(game, hero)
    game.begin_round()
    assert not game.use_relic(hero, item).valid and item.durability == 1 and hero.actions == 1
    with monkeypatch.context() as patch:
        fix_crystal_draw(patch, game, resource)
        assert game.use_relic(hero, item, target=monster).valid
    assert monster.is_zeroed is zeroed and game.special.pending_redemption is None
    game.begin_round()
    assert monster.is_dead is zeroed


def test_sculpture_only_checks_positive_limit_and_streak_resets_at_zero():
    hero, no_mana, mage = char("持有者"), char("零法怪", "B", mana=0, race="race_monster"), char("法师", "B", mana=1)
    game = Game([hero, no_mana, mage])
    game.begin_round()
    game.basic.pay(mage, "mana", 1, **SOURCE)
    game.end_round()
    assert game.special.zero_mana_rounds == {mage.uid: 1}
    game.begin_round()
    game.basic.set_panel(mage, "mana_limit", 0, **SOURCE)
    game.end_round()
    assert not game.special.zero_mana_rounds and mage.present
    game.begin_round()
    game.basic.set_panel(mage, "mana_limit", 1, **SOURCE)
    game.basic.pay(mage, "mana", 1, **SOURCE)
    game.end_round()
    game.end_round()
    assert game.special.zero_mana_rounds == {mage.uid: 1} and mage.present
    game.begin_round()
    game.end_round(relic_recipient=hero)
    assert no_mana.present and not mage.present and mage.alive
    assert len(game.special.sculptures) == 1 and hero.relics[0].label == "法师雕塑"
    print("新引擎：零法限怪四次回终均在场；法师削到0清记录，恢复正法限后再空蓝两回终成雕塑")


def test_sculpture_uses_battle_start_snapshot_and_rewinds_inventory():
    hero, mage, foe = char("持有者"), char("法师", "B", blood=101, mana=1), char("对手", "B")
    game = Game([hero, mage, foe])
    game.begin_round()
    game.basic.pay(mage, "mana", 1, **SOURCE)
    game.end_round(relic_recipient=hero)
    assert mage.present and not hero.relics
    game.begin_round()
    game.basic.set_panel(mage, "blood_limit", 181, **SOURCE)
    game.end_round(relic_recipient=hero)
    created, = hero.relics
    assert created.durability == 6 and created is game.special.sculptures[0]["relic"]
    assert mage.alive and not mage.present and hero.get("points") == 0
    game.rewind_to_round_start()
    assert mage.present and mage.blood_limit == 101 and not hero.relics and not game.special.sculptures
    assert game.special.zero_mana_rounds == {mage.uid: 1}
    game.end_round(relic_recipient=hero)
    assert len(hero.relics) == 1 and hero.relics[0].durability == 6 and not mage.present
    print("新引擎：战始血限101→181，石化依101给6耐久；倒回撤销离场和遗物，重结算只产一件")


def test_sculpture_can_block_and_deal_real_damage():
    hero, mage, foe = char("持有者"), char("法师", "B", mana=1), char("对手", "B", mana=20)
    game = Game([hero, mage, foe])
    game.registry.install_ability(next(e for e in load_trials() if e["key"] == "trial_square_hit"))
    grant(game, foe, "trial_square_hit")
    game.begin_round()
    game.basic.pay(mage, "mana", 1, **SOURCE)
    game.end_round(relic_recipient=hero)
    game.begin_round()
    game.end_round(relic_recipient=hero)
    sculpture, = hero.relics
    assert sculpture.durability == 4 and not hero.abilities and game.has_valid_action(hero)
    rejected = game.use_relic(hero, sculpture, mode="damage", target=foe, hit_damages=[17, 0, 0, 0])
    assert not rejected.valid and hero.actions == 2 and sculpture.durability == 4
    assert game.use_relic(hero, sculpture, mode="shield").valid
    protection, = [s for s in hero.statuses if s.kind == "格挡"]
    assert protection.values == {"pool": 20} and protection.remains == 2
    assert game.use_ability(foe, "trial_square_hit", 3, [hero]).valid
    assert hero.hp == hero.blood_limit and protection.values == {"pool": 11}
    sheet = game.use_relic(hero, sculpture, mode="damage", target=foe, hit_damages=[1, 2, 3, 10])
    assert sheet.valid and [effect.amount for effect in sheet.effects] == [1, 2, 3, 10]
    assert foe.hp == foe.blood_limit - 16 and hero.actions == 0 and sculpture.durability == 2
    print("新引擎：雕塑4耐久→格挡20实挡9→自选4段合计16伤害，余2耐久")


def test_sculpture_immunity_blocks_leave_even_after_layers_are_removed():
    hero = char("持有者")
    game = Game([hero], seed=17)
    monster = game.generate_monster("m", "免疫者", faction_key="B", points=300)
    game.admit(monster)
    game.basic.change_mutation(monster, -150, **SOURCE)
    game.begin_round()
    game.basic.pay(monster, "mana", monster.mana, **SOURCE)
    game.end_round(relic_recipient=hero)
    game.begin_round()
    game.end_round(relic_recipient=hero)
    assert monster.alive and monster.present and not hero.relics and not game.special.sculptures


def test_rewind_keeps_mutation_cost_and_rechecks_lost():
    hero, foe = char("试者"), char("对手", "B")
    game = Game([hero, foe])
    game.registry.install_ability({"key": "pay_mutation", "name": "异变代价试验", "text": "试验",
                                  "timing": "active", "cost": [{"resource": "mutation", "expr": 1}],
                                  "target": {"mode": "explicit", "count": 1},
                                  "ops": [{"op": "lose_hp", "amount": 3}]})
    grant(game, hero, "pay_mutation")
    game.basic.change_mutation(hero, 48, **SOURCE)
    game.begin_round()
    run_op(game, None, {"op": "add_mutation", "amount": 1}, {"targets": [hero]})
    sheet = game.use_ability(hero, "pay_mutation", 1, [foe])
    assert not sheet.valid and hero.is_dead and hero.mutation == 50 and foe.hp == foe.blood_limit
    game.rewind_to_round_start()
    assert hero.alive and hero.mutation == 49 and hero.race_key == "race_microlight"
    game.use_ability(hero, "pay_mutation", 1, [foe])
    game.rewind_to_round_start()
    assert hero.is_dead and hero.mutation == 50 and game.special.is_monster(hero)
    print("新引擎：倒回撤普通异变、保留异变代价；保留的代价达阈值时重判即时迷失")


def test_later_morph_layer_keeps_original_race_after_earlier_one_ends():
    hero, caster, foe = char("试者"), char("施法者"), char("对手", "B")
    game = Game([hero, caster, foe])
    grant(game, caster, "morph_race")
    game.begin_round()
    game.basic.change_mutation(hero, 49, **SOURCE)
    game.basic.gain_action(caster, 1)
    for _ in range(2):
        sheet = game.use_ability(caster, "morph_race", 1, [hero], params={"races": {hero.name: "怪物"}})
        assert sheet.valid
    game.basic.change_mutation(hero, 1, **SOURCE)
    first, last = list(hero.statuses)
    game.end_status(first)
    assert hero.alive and game.special.is_monster(hero)
    game.end_status(last)
    assert hero.is_dead and hero.mutation == 50


def test_free_crystal_defers_even_an_already_eligible_targets_mutation_change(monkeypatch):
    hero, monster = char("持有者"), char("目标", "B", blood=100, hp=20, race="race_monster")
    game = Game([hero, monster])
    item = crystal(game, hero)
    game.begin_round()
    fix_crystal_draw(monkeypatch, game, "mutation")
    assert game.use_relic(hero, item, target=monster).valid
    assert monster.mutation == 10 and game.special.pending_redemption["forced"]


def test_sculpture_wins_if_both_conditions_hold_at_the_round_boundary():
    hero = char("持有者")
    monster = char("同拍目标", "B", blood=100, mana=1, hp=21, race="race_monster")
    game = Game([hero, monster], seed=1)  # 本样本的后续定型保留产物
    game.begin_round()
    game.basic.pay(monster, "mana", 1, **SOURCE)
    game.end_round(relic_recipient=hero)
    game.begin_round()
    # 重放同拍快照：生命已经落地、事件尚未按先后复核。
    game.basic.change_hp(monster, -1, **SOURCE, check_events=False)
    game.end_round(relic_recipient=hero)
    assert game.special.pending_redemption is None and not monster.present and monster.alive
    assert hero.relics[0].label == "同拍目标雕塑"


@pytest.mark.parametrize("race", ["race_microlight", "race_vampire", "race_dragon", "race_merfolk", "race_npc"])
def test_only_current_monster_race_is_exempt(race):
    hero, foe = char("试者", race=race), char("对手", "B")
    game = Game([hero, foe])
    game.registry.race(race)
    game.basic.change_mutation(hero, 50, **SOURCE)
    assert hero.is_dead and hero.race_key == game.special.monster_race


@pytest.mark.parametrize("open_pages", [0, 1, 2])
def test_simultaneous_sculptures_settle_both_sides_even_with_limited_pages(open_pages, monkeypatch):
    hero = char("持有者")
    first, second = char("正方", mana=1), char("异阵", "B", mana=1)
    game = Game([hero, first, second], seed=17)
    # 本测试核查入库顺序和容量；只固定遗物定型，不影响战斗骰流。另有专项覆盖销毁／排他。
    monkeypatch.setattr(game.world_rng, "randrange", lambda _: game.registry.relic_forms.index("mad"))
    for index in range(game.page_limit - open_pages):
        game.basic.grant_relic(hero, "free_crystal", 0, **SOURCE, label=f"既有遗物{index}")
    game.basic.grant_relic(hero, "resonance_core", 1, **SOURCE)  # 先天不占页
    game.begin_round()
    for target in (first, second):
        game.basic.pay(target, "mana", 1, **SOURCE)
    game.end_round(relic_recipient=hero)
    game.begin_round()
    game.end_round(relic_recipient=hero)
    assert all(c.alive and not c.present for c in (first, second)) and game.battle_over
    assert not game.special.zero_mana_rounds and hero.get("points") == 0
    expected = [c.uid for c in (first, second)]
    assert [product["uid"] for product in game.special.sculptures] == expected
    kept = [product["uid"] for product in game.special.sculptures if product["holder_uid"] == hero.uid]
    assert kept == expected[:open_pages]
    assert sum(r.key == "formed_sculpture" for r in hero.relics) == open_pages
    print(f"新引擎：同拍两方各成一件，空页{open_pages}只保留{len(kept)}，两人都离场且不产点")


def test_mixed_cost_is_kept_and_checked_against_rewound_panel():
    hero, friend, foe = char("试者"), char("同伴"), char("异阵", "B")
    game = Game([hero, friend, foe])
    game.registry.install_ability({"key": "pay_mixed", "name": "双成本试验", "text": "试验", "timing": "active",
                                  "cost": [{"resource": "mutation", "expr": 2}, {"resource": "mana_limit", "expr": 1}],
                                  "target": {"mode": "explicit", "count": 1}, "ops": [{"op": "lose_hp", "amount": 3}]})
    grant(game, hero, "pay_mixed")
    game.basic.change_mutation(hero, 45, **SOURCE)
    game.begin_round()
    game.basic.set_panel(hero, "mana_limit", 8, **SOURCE)
    assert game.use_ability(hero, "pay_mixed", 1, [foe]).valid
    assert (hero.mutation, hero.mana_limit, hero.mana) == (47, 7, 7)
    assert hero.alive and foe.hp == foe.blood_limit - 3
    game.rewind_to_round_start()
    assert (hero.mutation, hero.mana_limit, hero.mana) == (47, 6, 6)
    assert hero.is_dead and friend.alive and foe.hp == foe.blood_limit
    print("新引擎：临时法限+1，实付+2异变、-1法限；倒回后 47 层/法限6/迷失线46，立即迷失")


def test_immunity_draws_rewind_and_kept_cost_rerolls_on_the_real_ledger(monkeypatch):
    hero, monster = char("持有者"), char("目标", "B", race="race_monster")
    game = Game([hero, monster])
    game.basic.change_mutation(monster, 49, **SOURCE)
    game.begin_round()
    draws = iter(["癌变", "雕塑"])
    pool = game.special.lost["mutation_immunity_events"]
    roll = game.rng.randrange
    monkeypatch.setattr(game.rng, "randrange", lambda n: pool.index(next(draws)) if n == len(pool) else roll(n))
    game.basic.change_mutation(monster, 1, **SOURCE)
    assert game.immune_causes(monster) == {"癌变"}
    game.basic.change_mutation(monster, 1, **SOURCE, restorable=False)
    assert monster.mutation == 51
    result = game.rewind_to_round_start()
    assert monster.mutation == 50 and game.immune_causes(monster) == {"雕塑"}
    assert result["voided_draws"] == 2  # 免疫抽取与同面板角色的并列定序各一骰
    assert [draw.value for draw in game.ledger.draws if draw.what == "异变免疫"] == ["雕塑"]
    print("新引擎：49+1临时+1代价→51层；倒回作废首次免疫抽签，保留50层并实际重掷")


def test_morph_restores_the_original_relic_instance_after_staggered_expiry():
    hero, caster, foe = char("试者"), char("施法者"), char("对手", "B")
    game = Game([hero, caster, foe])
    relic = game.basic.grant_relic(hero, "resonance_core", 1, **SOURCE)
    grant(game, caster, "morph_race")
    game.begin_round()
    game.basic.gain_action(caster, 2)
    for kind in ("怪物", "微光者", "怪物"):
        sheet = game.use_ability(caster, "morph_race", 1, [hero], params={"races": {hero.name: kind}})
        assert sheet.valid
    for status in list(hero.statuses):
        game.end_status(status)
    assert hero.race_key == "race_microlight" and hero.alive
    assert game.innate_relic(hero) is relic and relic.durability == 1


def test_heal_event_product_is_exempt_and_recharges_even_at_zero_durability():
    holder, other = char("持有者", blood=12, hp=1), char("对手", "B")
    game = Game([holder, other], book_owner=holder, seed=17)
    reward = game.registry.lethal_events["aibian"]["reward_relic_key"]
    relic = game.basic.grant_relic(holder, reward, **SOURCE)
    game.begin_round()
    assert game.use_relic(holder, relic).valid
    assert holder.alive and holder.hp == 11 and relic.durability == 0
    game.cleanup_battle_end()
    assert relic in holder.relics and relic.durability == 1 and relic.personality == "none"


def test_hp_limit_sync_and_immunity_do_not_naturally_trigger_heal_threshold():
    first, immune = char("持有者", blood=100, hp=1), char("免疫者", "B", blood=100, hp=1)
    game = Game([first, immune])
    game.basic.grant_immunity(immune, game.registry.lethal_events["aibian"]["name"])
    game.begin_round()
    game.basic.set_panel(first, "blood_limit", 601, **SOURCE)
    assert first.alive and first.hp == 502
    assert game.apply_heal(immune, 99, **SOURCE) == 99 and immune.alive
