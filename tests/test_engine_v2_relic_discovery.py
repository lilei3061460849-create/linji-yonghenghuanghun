"""Exercise the generic discovery contract on small pools of working items, not official pool parity."""
import pytest

from engine.models import DaoWen, DaoWenInstance, Relic
from engine.world import WorldActorState, WorldState
from engine_v2.discoveries import DiscoveryPending
from engine_v2.game import Game
from engine_v2.registry import SpecError
from tests.test_engine_v2_migration import SOURCE, pair as pair
from tests.test_engine_v2_relic_candidates import attach_stock

FIXED = ("life_loss_cap_pill", "mana_battery", "shield_pierce_crystal")
STOCK = ("incoming_damage_armor", "world_round_lamp")


def install_sample(pair, pool, *, cost, count=1, durability=None, target="self"):
    recipient = {"mode": "explicit", "count": 0 if target == "self" else 1}
    action = {"op": "offer_discovery", "domain": "relic", "target": target, "count": count, "pool": pool}
    if durability is not None:
        action["durability"] = durability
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
    for submit in (
        lambda: game.use_ability(enemy, "阴阳", 1, [owner]),
        lambda: game.use_relic(owner, held),
        lambda: game.skip_turn(owner),
        game.end_round,
        game.begin_round,
        lambda: game.relics.discard(owner, held),
        lambda: game.map_actions.move(world, owner.uid, (2, 3)),
        lambda: game.map_actions.wait(world, owner.uid),
    ):
        with pytest.raises(DiscoveryPending) as error:
            submit()
        assert error.value.offer is pending
    with pytest.raises(ValueError, match="按揭示顺序"):
        game.claim_discovery(owner, ability_offer.key, ability_offer.options[0])
    with pytest.raises(ValueError, match="不支持替换"):
        game.claim_discovery(owner, pending.key, FIXED[1], replace_pickup_seq=held.pickup_seq)
    assert game.ledger.checkpoint() == before and held in owner.relics and world.clock.turn == 0
    game.discard_discovery(owner, pending.key)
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
