# 层级：实现层
"""Exercise the generic discovery contract on small pools of working items, not official pool parity."""
import pytest

from engine.models import Consumable, DaoWen, DaoWenInstance, Relic
from engine.world import WorldActorState, WorldState
from engine_v2.discoveries import DiscoveryPending
from engine_v2.game import Game
from engine_v2.registry import SpecError
from tests.test_engine_v2_migration import SOURCE, grant_target_card
from tests.test_engine_v2_migration import pair as pair
from tests.test_engine_v2_relic_candidates import attach_fixed, attach_stock

import pytest
pytestmark = pytest.mark.usefixtures("roomy_death_pages")

FIXED = ("life_loss_cap_pill", "mana_battery", "shield_pierce_crystal")
STOCK = ("incoming_damage_armor", "world_round_lamp")


def install_sample(pair, pool, *, cost, count=1, durability=None, target="self", destroy=False):
    recipient = {"mode": "explicit", "count": 0 if target == "self" else 1}
    action = {"op": "offer_discovery", "domain": "relic", "target": target, "count": count, "pool": pool}
    if durability is not None:
        action["durability"] = durability
    if destroy:
        action["destroy_selected_relic"] = True
    return pair.new.registry.install_ability({
        "key": f"discovery_sample_{pool}", "name": "验收用发现", "text": "验收用；不是正式道纹。", "timing": "active",
        "target": recipient, "cost": [cost, {"resource": "action", "expr": 1}], "ops": [action],
    })


def configure(pair, keys, *, legacy_name, stock=False, durability=None, count=1):
    registry = pair.new.registry
    registry.install_relic_pool("fixture", {"entries": list(keys), "finite_stock": stock, "battle_only": stock,
                                          "allow_claim_overflow": stock})
    sample = install_sample(pair, "fixture", cost={"resource": "points" if stock else "mana",
                                                   "expr": "15*X" if stock else "5*X"},
                            count=count, durability=durability)
    pair.new.basic.grant_ability(pair.modern[0], sample.key, "acquired", **SOURCE)
    pair.legacy[0].dao_wen[legacy_name] = DaoWenInstance(DaoWen(legacy_name, "", "", "", ""))
    pair.new.rng.seed(17)
    pair.old.dice._rng.seed(17)
    return sample


def use(pair, legacy_name, sample, x, *, valid=True):
    owner = pair.modern[0]
    pair.new.basic.set_cell(owner, "actions", 1, **SOURCE)
    pair.legacy[0].actions_used_this_round = 0
    pair.old.state.turn_side = "player_side"
    result = pair.old.execute_action("use_daowen", {"daowen_name": legacy_name, "x": x, "trigger_spell_choices": {}})
    sheet = pair.new.use_ability(owner, sample.key, x, [])
    assert (result["success"] and not result.get("skipped")) == sheet.valid == valid, (result, sheet.forbid_reason)
    pair.assert_panels()
    return sheet


def offer_names(pair, offer):
    return [pair.new.registry.relic(key).name for key in offer.options]


def test_fixed_pool_freezes_terms_and_grants_a_usable_item_after_cross_battle_claim(pair, monkeypatch):
    # X=3 does not adjudicate the outstanding X < printed cap case.
    sample = configure(pair, FIXED, legacy_name="锻造", durability={"current": "X", "maximum": "X"})
    pool = [pair.new.registry.relic(key).name for key in FIXED]
    monkeypatch.setattr(pair.old.combat, "_fixed_spec_consumable_pool", lambda: pool)
    owner, other, _ = pair.modern
    use(pair, "锻造", sample, 3)
    offer, = pair.new.discoveries.pending(owner)
    assert offer_names(pair, offer) == pair.old.state.pending_item_choices and offer.durability_pair == (3, 3)
    pair.new.basic.set_cell(owner, "actions", 1, **SOURCE)
    refused = pair.old.execute_action("use_daowen", {"daowen_name": "锻造", "x": 1})
    assert not refused["success"] and "先从发现候选" in refused["error"]
    with pytest.raises(DiscoveryPending) as blocked:
        pair.new.use_ability(owner, sample.key, 1, [])
    assert blocked.value.offer is offer and owner.actions == 1 and owner.mana == 15
    with pytest.raises(ValueError, match="原接收者"):
        pair.new.claim_discovery(other, offer.key, offer.options[0])
    with pytest.raises(ValueError, match="合法候选"):
        pair.new.claim_discovery(owner, offer.key, "wrong")
    assert pair.new.discoveries.pending(owner) == (offer,)
    for name in ("杀伐", "再生", "破碎", "脆弱", "操纵", "束缚", "迟滞", "穿梭", "铸盾"):
        pair.give(name)
    refused = pair.old.execute_action("choose_discovered_item", {"item_name": "储能电池"})
    assert not refused["success"] and "承载不足" in refused["error"]
    with pytest.raises(ValueError, match="本组仍待领取"):
        pair.new.claim_discovery(owner, offer.key, "mana_battery")
    assert pair.new.discoveries.pending(owner) == (offer,)
    pair.old.state.player.dao_wen.pop("铸盾")
    pair.new.basic.remove_ability(owner, pair.new.registry.spec_for_name("铸盾").key, **SOURCE)
    pair.new.cleanup_battle_end()
    following = Game([owner, other], pair.new.registry, book_owner=owner)
    with pytest.raises(DiscoveryPending):
        following.begin_round()
    result = pair.old.execute_action("choose_discovered_item", {"item_name": "储能电池"})
    assert result["success"], result
    assert following.claim_discovery(owner, offer.key, "mana_battery") == "mana_battery"
    item, = owner.relics
    assert item.max_durability == item.durability == result["result"]["max_durability"] == 3
    following.rewind_to_round_start()
    assert not owner.relics and following.discoveries.pending(owner) == (offer,)
    assert following.claim_discovery(owner, offer.key, "mana_battery") == "mana_battery"
    item, = owner.relics
    following.begin_round()
    following.basic.set_cell(owner, "mana", 3, **SOURCE)
    assert following.use_relic(owner, item).valid
    assert (owner.mana, item.durability, item.battle_only) == (15, 2, False)


def test_finite_stock_claim_and_discard_match_legacy_including_its_page_exception(pair):
    sample = configure(pair, STOCK, legacy_name="交易", stock=True, count="X")
    owner, first, second = pair.modern
    old = pair.old
    old.state.relic_pool_initialized = True
    names = [pair.new.registry.relic(key).name for key in STOCK]
    old.state.relics_pool = [Relic(name, "") for name in names]
    for name in ("杀伐", "再生", "破碎", "脆弱", "操纵", "束缚", "迟滞", "穿梭", "铸盾"):
        pair.give(name)
    pair.set_value(0, "fake_points", 7)
    use(pair, "交易", sample, 2)
    assert (owner.points, owner.fake_points) == (2, 0)  # v1's nominal real_points field still spends fake first
    offer, = pair.new.discoveries.pending(owner)
    assert offer_names(pair, offer) == old.state.pending_relic_choices and offer.remaining == 1
    assert owner.get("relic_discovery_stock")["fixture"] == STOCK and len(old.state.relics_pool) == 2
    pick = STOCK[0]
    assert pair.new.acquired_count(owner) == old.state.player.pages_used == 10
    # v1 D15 exempts this claim from the growth check, but the item still counts as a page.
    assert old.execute_action("choose_discovered_relic", {"relic_name": names[0]})["success"]
    assert pair.new.claim_discovery(owner, offer.key, pick) == pick
    claimed, = owner.relics
    assert claimed.battle_only and "本场" in old.state.relics[0].tags
    assert pair.new.acquired_count(owner) + len(owner.relics) == old.state.player.pages_used == 11
    assert not pair.new.has_free_page(owner)
    following, = pair.new.discoveries.pending(owner)
    assert following.key != offer.key and following.options == STOCK[1:] and following.remaining == 0
    assert offer_names(pair, following) == old.state.pending_relic_choices
    with pytest.raises(ValueError, match="按揭示顺序"):
        pair.new.claim_discovery(owner, offer.key, pick)
    assert old.execute_action("discard_discovered_relic", {})["success"]
    pair.new.discard_discovery(owner, following.key)
    assert not pair.new.discoveries.pending(owner) and owner.get("relic_discovery_stock")["fixture"] == STOCK[1:]
    assert old.state.relics_pool[0].name == names[1]
    pair.new.leave_battle(first, reason="测试战终")
    pair.new.leave_battle(second, reason="测试战终")
    for enemy in pair.legacy[1:]:
        enemy.current_hp = 0
        enemy.is_alive = False
    ended = old.execute_action("battle_end", {})
    assert ended["success"], ended
    assert pair.new.battle_over and not owner.relics and not old.state.relics
    assert owner.get("relic_discovery_stock")["fixture"] == STOCK[1:] and old.state.relics_pool[0].name == names[1]


def test_stock_exhaustion_persists_and_ending_fight_clears_ground_instances_and_offers(pair):
    game = pair.new
    owner, first, second = pair.modern
    # Two groups can be discarded or claimed; the last item isn't reserved by a reveal.
    game.registry.install_relic_pool("fixture", {"entries": [STOCK[0]], "finite_stock": True, "battle_only": True})
    game.registry.install_relic_pool("extra", {"entries": [STOCK[1]], "finite_stock": True, "battle_only": True})
    spec = install_sample(pair, "fixture", cost={"resource": "mana", "expr": 1}, count=2)
    other_spec = install_sample(pair, "extra", cost={"resource": "mana", "expr": 1})
    for ability in (spec, other_spec):
        game.basic.grant_ability(owner, ability.key, "acquired", **SOURCE)
    assert game.use_ability(owner, spec.key, 1, []).valid
    discarded, = game.discoveries.pending(owner)
    game.discard_discovery(owner, discarded.key)
    final, = game.discoveries.pending(owner)
    assert final.options == discarded.options and final.key != discarded.key
    assert game.claim_discovery(owner, final.key, final.options[0]) == STOCK[0]
    assert owner.get("relic_discovery_stock")["fixture"] == () and not game.discoveries.pending(owner)
    item, = owner.relics
    assert game.relics.discard(owner, item) and item in game.relics.ground
    game.basic.set_cell(owner, "actions", 1, **SOURCE)
    before = (owner.mana, owner.actions, len(game.ledger.draws))
    blocked = game.use_ability(owner, spec.key, 1, [])
    assert not blocked.valid and "没有未持有的" in blocked.forbid_reason
    assert before == (owner.mana, owner.actions, len(game.ledger.draws))
    assert game.use_ability(owner, other_spec.key, 1, []).valid
    stale, = game.discoveries.pending(owner)
    game.leave_battle(first, reason="测试战终")
    game.leave_battle(second, reason="测试战终")
    assert not game.relics.ground and not game.discoveries.pending(owner)
    assert owner.get("relic_discovery_stock") == {"fixture": (), "extra": (STOCK[1],)}
    fresh = Game([owner], game.registry, book_owner=owner)
    with pytest.raises(ValueError, match="按揭示顺序"):
        fresh.claim_discovery(owner, stale.key, stale.options[0])
    fresh.begin_round()
    assert not fresh.use_ability(owner, spec.key, 1, []).valid
    assert fresh.discoveries.relic_candidates(owner, "fixture") == ()


def test_pool_rejects_missing_placeholder_duplicate_or_innate_candidates(pair):
    registry = pair.new.registry
    registry.install_relic({"key": "empty_shell", "name": "试验空壳", "text": "占位", "settlement_category": "无"})
    for keys in (["unknown"], ["empty_shell"], ["resonance_core"], [FIXED[0], FIXED[0]]):
        with pytest.raises(SpecError):
            registry.install_relic_pool("wrong", {"entries": keys})
    assert not registry.relic_discovery_pools
    with pytest.raises(SpecError, match="已登记"):
        install_sample(pair, "missing", cost={"resource": "mana", "expr": 5})


def test_rewind_removes_both_claim_and_debit_to_stock_but_never_refunds_cost(pair):
    game = pair.new
    owner, _, _ = pair.modern
    game.registry.install_relic_pool("fixture", {"entries": list(STOCK), "finite_stock": True, "battle_only": True})
    spec = install_sample(pair, "fixture", cost={"resource": "points", "expr": 15})
    game.basic.grant_ability(owner, spec.key, "acquired", **SOURCE)
    game.begin_round()
    assert game.use_ability(owner, spec.key, 1, []).valid
    offer, = game.discoveries.pending(owner)
    assert game.claim_discovery(owner, offer.key, STOCK[0]) == STOCK[0]
    assert owner.get("relic_discovery_stock")["fixture"] == STOCK[1:]
    game.rewind_to_round_start()
    assert not owner.relics and not game.discoveries.pending(owner) and owner.points == 10
    assert game.discoveries.relic_candidates(owner, "fixture") == STOCK
    with pytest.raises(ValueError, match="按揭示顺序"):
        game.claim_discovery(owner, offer.key, STOCK[0])


def test_locked_relic_bar_means_no_stock_debit_even_for_page_override(pair):
    game = pair.new
    owner, _, _ = pair.modern
    registry = game.registry
    registry.install_relic_pool("fixture", {"entries": list(STOCK), "finite_stock": True, "allow_claim_overflow": True})
    registry.install_relic({"key": "locked_fixture", "name": "测试排他", "durability": 7, "fixed_personality": "obsessed"})
    assert game.basic.grant_relic(owner, "locked_fixture", **SOURCE) is not None
    spec = install_sample(pair, "fixture", cost={"resource": "mana", "expr": 1})
    game.basic.grant_ability(owner, spec.key, "acquired", **SOURCE)
    assert game.use_ability(owner, spec.key, 1, []).valid
    offer, = game.discoveries.pending(owner)
    with pytest.raises(ValueError, match="本组仍待领取"):
        game.claim_discovery(owner, offer.key, offer.options[0])
    assert owner.get("relic_discovery_stock")["fixture"] == STOCK and game.discoveries.pending(owner) == (offer,)
    game.discard_discovery(owner, offer.key)
    assert not game.discoveries.pending(owner) and owner.get("relic_discovery_stock")["fixture"] == STOCK


def test_stock_replacement_destroys_exact_instance_preserves_pages_and_rewinds(pair):
    old_item, item = attach_stock(pair, "loss_to_mana_vessel")
    game = pair.new
    owner = pair.modern[0]
    sample = configure(pair, STOCK, legacy_name="交易", stock=True)
    names = [game.registry.relic(key).name for key in STOCK]
    pair.old.state.relic_pool_initialized = True
    pair.old.state.relics_pool = [Relic(name, "") for name in names]
    for name in ("杀伐", "再生", "破碎", "脆弱", "操纵", "束缚", "迟滞", "穿梭"):
        pair.give(name)
    use(pair, "交易", sample, 1)
    assert game.acquired_count(owner) + len(owner.relics) == pair.old.state.player.pages_used == 10
    offer, = game.discoveries.pending(owner)
    checkpoint = game.ledger.checkpoint()
    old = pair.old.execute_action("choose_discovered_relic", {"relic_name": names[0], "replace": "未持有的遗物"})
    assert not old["success"]
    with pytest.raises(ValueError, match="不可替换"):
        game.claim_discovery(owner, offer.key, STOCK[0], replace_pickup_seq=item.pickup_seq + 99)
    with pytest.raises(ValueError, match="合法候选"):
        game.claim_discovery(owner, offer.key, "wrong", replace_pickup_seq=item.pickup_seq)
    assert game.ledger.checkpoint() == checkpoint and list(owner.relics) == [item]
    assert game.discoveries.pending(owner) == (offer,) and game.discoveries.relic_candidates(owner, "fixture") == STOCK
    old = pair.old.execute_action("choose_discovered_relic", {"relic_name": names[0], "replace": old_item.name})
    assert old["success"] and old["result"]["replaced"] == old_item.name
    assert game.claim_discovery(owner, offer.key, STOCK[0], replace_pickup_seq=item.pickup_seq) == STOCK[0]
    assert [relic.key for relic in owner.relics] == [STOCK[0]] and not game.relics.ground
    assert [relic.name for relic in pair.old.state.relics] == names[:1]
    assert game.acquired_count(owner) + len(owner.relics) == pair.old.state.player.pages_used == 10
    assert game.discoveries.relic_candidates(owner, "fixture") == STOCK[1:]
    game.ledger.rewind(checkpoint)
    assert list(owner.relics) == [item] and game.discoveries.pending(owner) == (offer,)
    assert game.discoveries.relic_candidates(owner, "fixture") == STOCK and owner.points == 10


def test_relic_offer_blocks_other_actions_and_ability_claim_until_resolved(pair):
    game = pair.new
    owner, enemy, _ = pair.modern
    _, held = attach_stock(pair, "world_round_lamp")
    ground_item = game.basic.grant_relic(enemy, FIXED[0], **SOURCE)
    assert game.relics.discard(enemy, ground_item)
    strike = grant_target_card(pair, 1, "阴阳")
    assert game.has_valid_action(enemy)
    pair.give("典当")
    cards = [pair.give("慈悲"), pair.give("杀伐")]
    # An ability offer alone is not a global stop; a subsequent relic offer is.
    assert game.use_ability(owner, "典当", 1, [], params={"forget": [card.key for card in cards]}).valid
    ability_offer, = game.discoveries.pending(owner)
    sample = configure(pair, (FIXED[1],), legacy_name="锻造")
    game.basic.set_cell(owner, "actions", 1, **SOURCE)
    assert game.use_ability(owner, sample.key, 1, []).valid
    pending = game.discoveries.blocking_offer()
    world = WorldState.create(width=5, height=5, seed=3)
    world.add_actor(WorldActorState(owner.uid, owner.name, "player", 2, 2, faction="player", mode="manual"))
    before = game.ledger.checkpoint()
    rng_before = game.rng.getstate()
    before_panel = pair.panels()
    assert not game.has_valid_action(enemy)
    for submit in (
        lambda: game.use_ability(enemy, strike.key, 1, [owner]),
        lambda: game.use_relic(owner, held),
        lambda: game.skip_turn(owner),
        game.end_round,
        game.begin_round,
        lambda: game.relics.discard(owner, held),
        lambda: game.relics.pick_up(owner, ground_item),
        lambda: game.map_actions.move(world, owner.uid, (2, 3)),
        lambda: game.map_actions.wait(world, owner.uid),
    ):
        with pytest.raises(DiscoveryPending) as error:
            submit()
        assert error.value.offer is pending
    for submit in (lambda: game.claim_discovery(enemy, pending.key, FIXED[1]),
                   lambda: game.discard_discovery(enemy, pending.key)):
        with pytest.raises(ValueError, match="原接收者"):
            submit()
    for submit in (lambda: game.claim_discovery(owner, ability_offer.key, ability_offer.options[0]),
                   lambda: game.discard_discovery(owner, ability_offer.key)):
        with pytest.raises(ValueError, match="按揭示顺序"):
            submit()
    with pytest.raises(ValueError, match="不支持替换"):
        game.claim_discovery(owner, pending.key, FIXED[1], replace_pickup_seq=held.pickup_seq)
    assert game.ledger.checkpoint() == before and game.rng.getstate() == rng_before and pair.panels() == before_panel
    assert game.discoveries.pending(owner) == (ability_offer, pending) and list(owner.relics) == [held]
    assert list(game.relics.ground) == [ground_item] and world.clock.turn == 0
    game.discard_discovery(owner, pending.key)
    assert game.has_valid_action(enemy)
    assert game.claim_discovery(owner, ability_offer.key, ability_offer.options[0]) == ability_offer.options[0]
    assert game.relics.discard(owner, held)


def test_replacement_cannot_use_bound_or_locked_items(pair):
    game = pair.new
    owner = pair.modern[0]
    game.registry.install_relic({"key": "bound_fixture", "name": "测试绑定", "fixed_personality": "paranoid"})
    bound = game.basic.grant_relic(owner, "bound_fixture", **SOURCE)
    game.registry.install_relic_pool("finite", {"entries": [STOCK[0]], "finite_stock": True})
    sample = install_sample(pair, "finite", cost={"resource": "mana", "expr": 1})
    game.basic.grant_ability(owner, sample.key, "acquired", **SOURCE)
    assert game.use_ability(owner, sample.key, 1, []).valid
    offer, = game.discoveries.pending(owner)
    with pytest.raises(ValueError, match="不可替换"):
        game.claim_discovery(owner, offer.key, STOCK[0], replace_pickup_seq=bound.pickup_seq)
    game.registry.install_relic({"key": "lock_fixture", "name": "测试锁栏", "fixed_personality": "obsessed"})
    locked = game.basic.grant_relic(owner, "lock_fixture", **SOURCE)
    with pytest.raises(ValueError, match="不可替换"):
        game.claim_discovery(owner, offer.key, STOCK[0], replace_pickup_seq=locked.pickup_seq)
    assert tuple(owner.relics) == (bound, locked) and not game.relics.ground
    assert game.discoveries.pending(owner) == (offer,) and game.discoveries.relic_candidates(owner, "finite") == STOCK[:1]


def test_shared_stock_matches_legacy_after_permanent_then_battle_only_acquisition(pair):
    game = pair.new
    owner = pair.modern[0]
    game.registry.install_relic_pool("run_stock", {"entries": list(STOCK), "finite_stock": True})
    game.registry.install_relic_pool("trade_alias", {"stock_from": "run_stock", "battle_only": True,
                                                    "allow_claim_overflow": True})
    permanent = install_sample(pair, "run_stock", cost={"resource": "mana", "expr": 0})
    trade = install_sample(pair, "trade_alias", cost={"resource": "points", "expr": "15*X"})
    for card in (permanent, trade):
        game.basic.grant_ability(owner, card.key, "acquired", **SOURCE)
    pair.legacy[0].dao_wen["交易"] = DaoWenInstance(DaoWen("交易", "", "", "", ""))
    names = [game.registry.relic(key).name for key in STOCK]
    old = pair.old
    old.state.relic_pool_initialized = True
    old.state.relics_pool = [Relic(name, "") for name in names]
    old.dice._rng.seed(17)
    game.rng.seed(17)
    assert old._offer_relic_discovery("测试事件")["success"]
    assert game.use_ability(owner, permanent.key, 1, []).valid
    first, = game.discoveries.pending(owner)
    assert not first.battle_only and offer_names(pair, first) == old.state.pending_relic_choices
    assert old.execute_action("choose_discovered_relic", {"relic_name": names[0]})["success"]
    assert game.claim_discovery(owner, first.key, STOCK[0]) == STOCK[0]
    assert [(r.key, r.battle_only) for r in owner.relics] == [(STOCK[0], False)]
    assert game.discoveries.relic_candidates(owner, "trade_alias") == STOCK[1:]
    use(pair, "交易", trade, 1)
    second, = game.discoveries.pending(owner)
    assert second.battle_only and offer_names(pair, second) == old.state.pending_relic_choices == names[1:]
    assert old.execute_action("choose_discovered_relic", {"relic_name": names[1]})["success"]
    assert game.claim_discovery(owner, second.key, STOCK[1]) == STOCK[1]
    assert not old.state.relics_pool and owner.get("relic_discovery_stock") == {"run_stock": ()}

    # The traded item disappears at battle cleanup; the shared inventory does not refill.
    game.cleanup_battle_end()
    old._clear_battle_only_relics()
    assert [r.key for r in owner.relics] == [STOCK[0]] and [r.name for r in old.state.relics] == names[:1]
    following = Game(pair.modern, game.registry, book_owner=owner)
    following.begin_round()
    before = following.ledger.checkpoint()
    assert not following.use_ability(owner, permanent.key, 1, []).valid
    assert not following.use_ability(owner, trade.key, 1, []).valid
    assert following.ledger.checkpoint() == before and not old._offer_relic_discovery("另一个事件")["success"]


def test_shared_stock_alias_cannot_fork_or_reference_a_reusable_pool(pair):
    registry = pair.new.registry
    registry.install_relic_pool("stock", {"entries": list(STOCK), "finite_stock": True})
    registry.install_relic_pool("repeatable", {"entries": list(FIXED)})
    for raw in ({"stock_from": "missing"}, {"stock_from": "repeatable"}, {"stock_from": []},
                {"stock_from": "stock", "entries": list(STOCK)}, {"stock_from": "stock", "finite_stock": True}):
        with pytest.raises(SpecError, match="共用库存"):
            registry.install_relic_pool("bad", raw)
    first = registry.install_relic_pool("first", {"stock_from": "stock"})
    second = registry.install_relic_pool("second", {"stock_from": "first", "battle_only": True})
    assert first.stock_key == second.stock_key == "stock" and second.entries == STOCK
    assert not first.battle_only and second.battle_only


def test_nonplayer_forge_fixture_does_not_draw_until_legal_and_grants_immediately(pair, monkeypatch):
    game = pair.new
    owner, enemy, _ = pair.modern
    game.registry.install_relic_pool("forging_fixture", {"entries": list(FIXED)})
    sample = install_sample(pair, "forging_fixture", cost={"resource": "mana", "expr": "5*X"},
                            durability={"current": "X", "maximum": "X"})
    game.basic.grant_ability(enemy, sample.key, "acquired", **SOURCE)
    pair.legacy[1].dao_wen["锻造"] = DaoWenInstance(DaoWen("锻造", "", "", "", ""))
    monkeypatch.setattr(pair.old.combat, "_fixed_spec_consumable_pool", lambda: [game.registry.relic(key).name for key in FIXED])
    pair.old.dice._rng.seed(17)
    game.rng.seed(17)
    pair.old.state.turn_side = "opponent_side"
    request = {"actor_ref": "enemy:0", "daowen_name": "锻造", "x": 3, "trigger_spell_choices": {}}
    pair.set_value(1, "mana", 14)
    before = game.ledger.checkpoint()
    assert not pair.old.execute_action("use_daowen", request)["success"]
    assert not game.use_ability(enemy, sample.key, 3, []).valid
    assert game.ledger.checkpoint() == before and not enemy.relics and not pair.legacy[1].consumables
    pair.set_value(1, "mana", 15)
    assert pair.old.execute_action("use_daowen", request)["success"]
    assert game.use_ability(enemy, sample.key, 3, []).valid
    pair.assert_panels()
    old_item, = pair.legacy[1].consumables
    item, = enemy.relics
    assert old_item.name == game.registry.relic(item.key).name
    assert (item.durability, item.max_durability) == (old_item.current_uses, old_item.max_uses) == (3, 3)
    assert not game.discoveries.pending(enemy) and not game.discoveries.pending(owner)
    assert not pair.old.state.pending_item_choices and enemy.mana == 0


def test_redemption_can_precede_claim_without_consuming_the_offer(pair):
    game = pair.new
    owner, enemy, _ = pair.modern
    game.registry.install_relic_pool("relics", {"entries": list(STOCK), "finite_stock": True, "battle_only": True})
    spec = game.registry.install_ability({
        "key": "test_pending_redemption_and_discovery", "name": "试验待决", "text": "仅供待决测试。",
        "timing": "active", "target": {"mode": "explicit", "count": 1},
        "cost": [{"resource": "action", "expr": 1}],
        "ops": [{"op": "offer_discovery", "domain": "relic", "target": "self", "pool": "relics", "count": 1},
                {"op": "lose_hp_direct", "amount": 125}],
    })
    game.basic.grant_ability(owner, spec.key, "acquired", **SOURCE)
    game.basic.set_cell(enemy, "race_key", "race_monster", **SOURCE)
    assert game.use_ability(owner, spec.key, 1, [enemy]).valid
    offer, = game.discoveries.pending(owner)
    assert game.special.pending_redemption["uid"] == enemy.uid
    before = game.ledger.checkpoint()
    with pytest.raises(ValueError, match="先结算救赎"):
        game.claim_discovery(owner, offer.key, STOCK[0])
    with pytest.raises(ValueError, match="先结算救赎"):
        game.discard_discovery(owner, offer.key)
    assert game.ledger.checkpoint() == before and not owner.relics
    assert game.discoveries.relic_candidates(owner, "relics") == STOCK
    game.resolve_redemption("终结", recipient=owner)
    assert enemy.is_dead and not game.battle_over and not game.special.pending_redemption
    assert game.claim_discovery(owner, offer.key, STOCK[0]) == STOCK[0]
    assert not game.discoveries.pending(owner)


def test_battle_end_is_not_blocked_by_an_offer_from_the_same_sheet(pair):
    game = pair.new
    owner, *enemies = pair.modern
    game.registry.install_relic_pool("relics", {"entries": list(STOCK), "finite_stock": True, "battle_only": True})
    spec = game.registry.install_ability({
        "key": "test_offer_then_finish_battle", "name": "试验战终", "text": "仅供战终测试。",
        "timing": "active", "target": {"mode": "explicit", "count": 0},
        "cost": [{"resource": "action", "expr": 1}],
        "ops": [{"op": "offer_discovery", "domain": "relic", "target": "self", "pool": "relics", "count": 1},
                {"op": "execute_at_hp_threshold", "target": "all_others", "at_most": 151}],
    })
    game.basic.grant_ability(owner, spec.key, "acquired", **SOURCE)
    assert game.use_ability(owner, spec.key, 1, []).valid
    assert all(e.is_dead for e in enemies) and game.battle_over
    assert owner.get("discovery_sequence") == 1  # 确实登记过一组，不是跳过了发现。
    assert not game.discoveries.pending(owner) and not owner.relics
    assert owner.get("relic_discovery_stock") == {"relics": STOCK}


def test_battle_only_discovery_cannot_survive_withdrawal_into_the_next_battle(pair):
    game = pair.new
    owner, *enemies = pair.modern
    game.registry.install_relic_pool("trade_lifetime_fixture", {
        "entries": list(STOCK), "finite_stock": True, "battle_only": True,
    })
    spec = install_sample(pair, "trade_lifetime_fixture", cost={"resource": "points", "expr": "15*X"})
    game.basic.grant_ability(owner, spec.key, "acquired", **SOURCE)
    permanent = game.basic.grant_relic(owner, "mana_battery", **SOURCE)
    assert game.use_ability(owner, spec.key, 1, []).valid
    offer, = game.discoveries.pending(owner)
    assert offer.battle_only and game.claim_discovery(owner, offer.key, STOCK[0]) == STOCK[0]
    assert [(r.key, r.battle_only) for r in owner.relics] == [(permanent.key, False), (STOCK[0], True)]
    game.end_by_withdrawal()
    assert game.battle_result == "脱战" and owner.relics == [permanent]
    assert not game.discoveries.pending(owner)
    following = Game([owner, *enemies], game.registry, book_owner=owner)
    assert following.discoveries.relic_candidates(owner, "trade_lifetime_fixture") == STOCK[1:]
    assert owner.relics == [permanent]


def reforge_sample(pair, monkeypatch):
    game = pair.new
    owner = pair.modern[0]
    game.registry.install_relic_pool("forge_fixture", {"entries": list(FIXED)})
    spec = install_sample(pair, "forge_fixture", cost={"resource": "mana", "expr": "3*X"},
                          target="selected", durability={"current": "X", "maximum": "X"}, destroy=True)
    game.basic.grant_ability(owner, spec.key, "acquired", **SOURCE)
    pair.legacy[0].dao_wen["回炉"] = DaoWenInstance(DaoWen("回炉", "", "", "", ""))
    names = [game.registry.relic(key).name for key in FIXED]
    monkeypatch.setattr(pair.old.combat, "_fixed_spec_consumable_pool", lambda: names)
    return spec


def test_reforge_fixture_creates_offer_after_destruction_and_allows_another_copy(pair, monkeypatch):
    game = pair.new
    owner = pair.modern[0]
    old_battery, battery = attach_fixed(pair, "mana_battery")
    old_crystal, crystal = attach_fixed(pair, "shield_pierce_crystal")
    spec = reforge_sample(pair, monkeypatch)
    game.page_limit = 3
    assert not game.has_free_page(owner)
    game.begin_round()
    game.rng.seed(17)
    pair.old.dice._rng.seed(17)
    request = {"daowen_name": "回炉", "x": 3, "target_ref": "player:0", "trigger_spell_choices": {}}
    before = game.ledger.checkpoint(), game.rng.getstate(), len(pair.old.dice.get_history())
    assert not pair.old.execute_action("use_daowen", request)["success"]
    request["item_name"] = old_crystal.name
    assert not game.use_ability(owner, spec.key, 3, [owner]).valid
    assert not game.use_ability(owner, spec.key, 3, [owner],
                                params={"choices": {"relics": {owner.uid: [crystal.pickup_seq + 99]}}}).valid
    assert (game.ledger.checkpoint(), game.rng.getstate(), len(pair.old.dice.get_history())) == before
    assert list(owner.relics) == [battery, crystal] and pair.old.state.consumables == [old_battery, old_crystal]
    params = {"choices": {"relics": {owner.uid: [crystal.pickup_seq]}}}
    old = pair.old.execute_action("use_daowen", request)
    assert old["success"], old
    assert game.use_ability(owner, spec.key, 3, [owner], params=params).valid
    offer, = game.discoveries.pending(owner)
    assert offer_names(pair, offer) == pair.old.state.pending_item_choices
    assert offer.durability_pair == (3, 3) and not offer.battle_only
    assert list(owner.relics) == [battery] and pair.old.state.consumables == [old_battery]
    assert not game.relics.ground and owner.mana == 21
    pair.assert_panels()
    assert pair.old.execute_action("choose_discovered_item", {"item_name": old_battery.name})["success"]
    assert game.claim_discovery(owner, offer.key, battery.key) == battery.key
    same, newer = owner.relics
    assert same is battery and newer is not same and newer.key == same.key
    # 现行引擎同名合并为一件（耐久相加）；engine_v2 原型仍分件记账。
    assert [(item.durability, item.max_durability) for item in owner.relics] == [(3, 3), (3, 3)]
    assert [(item.current_uses, item.max_uses) for item in pair.old.state.consumables] == [(6, 6)]
    game.rewind_to_round_start()
    assert list(owner.relics) == [battery, crystal] and owner.relics[1] is crystal
    assert owner.mana == 21 and not game.discoveries.pending(owner)
    assert not game.ledger.draws[before[0][1]:]


def test_reforge_fixture_nonplayer_uses_the_page_freed_by_destruction(pair, monkeypatch):
    game = pair.new
    owner, enemy, _ = pair.modern
    spec = reforge_sample(pair, monkeypatch)
    item = game.basic.grant_relic(enemy, "shield_pierce_crystal", **SOURCE)
    pair.legacy[1].consumables.append(Consumable("破障晶", "", 2, 2))
    game.page_limit = 1
    assert not game.has_free_page(enemy)
    game.rng.seed(17)
    pair.old.dice._rng.seed(17)
    result = pair.old.execute_action("use_daowen", {"daowen_name": "回炉", "x": 3, "target_ref": "enemy:0",
                                                   "item_name": "破障晶", "trigger_spell_choices": {}})
    assert result["success"], result
    params = {"choices": {"relics": {enemy.uid: [item.pickup_seq]}}}
    assert game.use_ability(owner, spec.key, 3, [enemy], params=params).valid
    new, = enemy.relics
    old, = pair.legacy[1].consumables
    assert new is not item and game.registry.relic(new.key).name == old.name
    assert (new.durability, new.max_durability) == (old.current_uses, old.max_uses) == (3, 3)
    assert not game.has_free_page(enemy) and not game.discoveries.pending(owner) and not game.discoveries.pending(enemy)
    assert not pair.old.state.pending_item_choices


def test_reforge_fixture_does_not_substitute_a_moved_instance_after_payment(pair, monkeypatch):
    game = pair.new
    owner, enemy, _ = pair.modern
    _, first = attach_fixed(pair, "mana_battery")
    _, second = attach_fixed(pair, "mana_battery")
    spec = reforge_sample(pair, monkeypatch)
    real_pay = game.pay_cost_items

    def move_selected(sheet, start):
        result = real_pay(sheet, start)
        if result:
            game.relics.change_holder(first, owner, enemy, **SOURCE)
            game.relics.change_holder(first, enemy, owner, **SOURCE)  # 新的持有履历，不能偷换原选择。
        return result

    monkeypatch.setattr(game, "pay_cost_items", move_selected)
    params = {"choices": {"relics": {owner.uid: [first.pickup_seq]}}}
    rng = game.rng.getstate()
    before_draws = list(game.ledger.draws)
    assert game.use_ability(owner, spec.key, 3, [owner], params=params).valid
    assert list(owner.relics) == [second, first] and owner.mana == 21
    assert not game.discoveries.pending(owner) and game.rng.getstate() == rng and game.ledger.draws == before_draws


def test_destroying_for_discovery_must_be_a_single_fixed_spec_group(pair):
    registry = pair.new.registry
    registry.install_relic_pool("forge_fixture", {"entries": list(FIXED)})
    registry.install_relic_pool("trade_fixture", {"entries": list(STOCK), "finite_stock": True})
    pair_uses = {"current": "X", "maximum": "X"}
    for pool, target, count, wear in (("trade_fixture", "selected", 1, pair_uses),
                                      ("forge_fixture", "self", 1, pair_uses),
                                      ("forge_fixture", "selected", 2, pair_uses),
                                      ("forge_fixture", "selected", 1, None)):
        with pytest.raises(SpecError, match="先销毁"):
            install_sample(pair, pool, cost={"resource": "mana", "expr": 1}, count=count, durability=wear,
                           target=target, destroy=True)
