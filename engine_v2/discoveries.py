"""Ordered, holder-bound discovery offers. Draws, ownership and stock share the ledger."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character, RelicInstance
    from engine_v2.sheet import Sheet


@dataclass(frozen=True)
class DiscoveryOffer:
    key: str
    source: str
    options: tuple[str, ...]
    pool: str | None = None  # None: ability discovery
    remaining: int = 0
    durability_pair: tuple[int, int] | None = None
    battle_only: bool = False


class DiscoveryPending(ValueError):
    def __init__(self, offer: DiscoveryOffer) -> None:
        self.offer = offer
        super().__init__(f"须先领取或放弃待选遗物：{offer.key}（{offer.source}）")


class DiscoveryRules:
    def __init__(self, game: Game) -> None:
        self.game = game

    @staticmethod
    def pending(holder: Character) -> tuple[DiscoveryOffer, ...]:
        return holder.get("pending_discoveries")

    def blocking_offer(self) -> DiscoveryOffer | None:
        holder = self.game.book_owner
        return None if holder is None or not holder.alive else next(
            (offer for offer in self.pending(holder) if offer.pool is not None), None)

    def require_clear(self) -> None:
        if offer := self.blocking_offer():
            raise DiscoveryPending(offer)

    def _set_pending(self, holder: Character, offers: tuple[DiscoveryOffer, ...], what: str) -> None:
        self.game.basic.set_cell(holder, "pending_discoveries", offers, who=holder.name, what=what)

    def _draw(self, holder: Character, source: str, pool: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(self.game.basic.random_pool(pool, count=min(len(pool), 3), who=holder.name,
                                                 what=f"{source} 发现候选"))

    def _queue(self, holder: Character, offer: DiscoveryOffer) -> None:
        serial = holder.get("discovery_sequence") + 1
        self.game.basic.set_cell(holder, "discovery_sequence", serial, who=holder.name,
                                 what="发现编号不随倒回复用", restorable=False)
        entry = replace(offer, key=f"discovery:{holder.uid}:{serial}")
        self._set_pending(holder, (*self.pending(holder), entry), "登记待领发现")

    def candidates(self, holder: Character) -> tuple[str, ...]:
        registry = self.game.registry
        owned = set(holder.ability_keys())
        names = set(registry.discovery_common)
        region = registry.discovery_regions.get(self.game.region, ())
        if any(key in owned for name in region if (key := registry.discovery_ability_keys.get(name)) is not None):
            names.update(region)
        return tuple(key for name in sorted(names) if (key := registry.discovery_ability_keys.get(name)) is not None
                     and key not in owned and key not in holder.forgotten)

    def _grant_ability(self, holder: Character, key: str, source: str) -> None:
        spec = self.game.registry.abilities[key]
        self.game.basic.grant_ability(holder, key, self.game.ability_origin(spec), who=holder.name,
                                      what=f"{source}：领取发现")

    def open_abilities(self, sheet: Sheet, holder: Character, count: int) -> None:
        for _ in range(count):
            pool = self.candidates(holder)
            interactive = holder is self.game.book_owner
            if not pool or (not interactive and not self.game.has_free_page(holder)):
                break
            options = self._draw(holder, sheet.title(), pool)
            if interactive:
                self._queue(holder, DiscoveryOffer("", sheet.title(), options))
            else:
                self._grant_ability(holder, options[0], sheet.title())

    def _stock(self, key: str) -> tuple[str, ...]:
        spec = self.game.registry.relic_discovery_pools[key]
        if spec.stock_key is None:
            return spec.entries
        owner = self.game.book_owner
        if owner is None:
            return ()
        # Empty stock and uninitialized stock are different, even across battles.
        return owner.get("relic_discovery_stock").get(spec.stock_key, spec.entries)

    def _set_stock(self, key: str, entries: tuple[str, ...], *, what: str) -> None:
        owner = self.game.book_owner
        assert owner is not None
        self.game.basic.set_cell(owner, "relic_discovery_stock", {**owner.get("relic_discovery_stock"), key: entries},
                                 who=owner.name, what=what)

    def relic_candidates(self, holder: Character, pool: str) -> tuple[str, ...]:
        spec = self.game.registry.relic_discovery_pools[pool]
        if not spec.finite_stock:
            # 固定规格是模板，可再次领取同规格的另一实例；同一次揭示仍不重复。
            return spec.entries
        owned = {relic.key for relic in holder.relics}
        return tuple(key for key in self._stock(pool) if key not in owned)

    def _relic_terms(self, sheet: Sheet, holder: Character, op: dict) -> tuple[int, tuple[int, int] | None]:
        count = self.game.resolve_amount(op["count"], sheet, {}, target=holder)
        if count < 1:
            raise ValueError("须至少有一组发现")
        if (durability := op.get("durability")) is None:
            return count, None
        current, cap = (self.game.resolve_amount(durability[k], sheet, {}, target=holder) for k in ("current", "maximum"))
        if not 0 <= current <= cap or cap == 0:
            raise ValueError("发现的当前耐久与上限不合法")
        return count, (current, cap)

    def _check_relics(self, holder: Character, pool: str, *, removing: RelicInstance | None = None) -> None:
        if not self.game.special.effect_target_available(holder):
            raise ValueError("遗物接收者当前不可用")
        spec = self.game.registry.relic_discovery_pools[pool]
        if spec.battle_only and not self.game.battle_in_progress:
            raise ValueError("该遗物池仅在本场战斗可发现")
        if holder is self.game.book_owner:
            self.require_clear()
        if not self.relic_candidates(holder, pool):
            raise ValueError("没有未持有的可发现遗物")
        if holder is not self.game.book_owner and not self.game.relics.can_acquire(holder, removing=removing):
            raise ValueError("遗物接收者没有可用承载")

    def prepare_relics(self, sheet: Sheet, holder: Character, op: dict) -> None:
        self._relic_terms(sheet, holder, op)
        removing = None
        if op.get("destroy_selected_relic"):
            removing, = self.game.relics.selected(sheet, "destroy_for_discovery", holder)
            sheet.discovery_removals[id(op), holder.uid] = (removing, removing.pickup_seq)
        self._check_relics(holder, op["pool"], removing=removing)

    def open_relics(self, sheet: Sheet, holder: Character, op: dict) -> None:
        pool = op["pool"]
        removing = None
        try:
            count, durability = self._relic_terms(sheet, holder, op)
            if op.get("destroy_selected_relic"):
                choice = sheet.discovery_removals.get((id(op), holder.uid))
                if (choice is None or sheet.actor is None or choice[0].pickup_seq != choice[1]
                        or not self.game.relics.can_operate("destroy_for_discovery", sheet.actor, holder, choice[0])):
                    raise ValueError("开单时选择的遗物不再可销毁")
                removing = choice[0]
            self._check_relics(holder, pool, removing=removing)
        except ValueError as exc:
            # An intervening effect may have changed eligibility after the preflight.
            self.game.emit(f"  发现未生成：{exc}")
            return
        source = sheet.title()
        if removing is not None:
            self.game.relics.destroy(sheet.actor, holder, removing, who=sheet.actor.name, what=f"{source}：销毁原遗物")
        spec = self.game.registry.relic_discovery_pools[pool]
        stock_owner = self.game.book_owner
        if (spec.stock_key is not None and stock_owner is not None
                and spec.stock_key not in stock_owner.get("relic_discovery_stock")):
            self._set_stock(spec.stock_key, spec.entries, what="初始化本轮回的发现库存")
        for i in range(count):
            candidates = self.relic_candidates(holder, pool)
            interactive = holder is self.game.book_owner
            if (not candidates or not self.game.special.effect_target_available(holder)
                    or (not interactive and not self.game.relics.can_acquire(holder))):
                break
            options = self._draw(holder, source, candidates)
            offer = DiscoveryOffer("", source, options, pool, count - i - 1, durability, spec.battle_only)
            if interactive:
                self._queue(holder, offer)
                break  # Draw the next group only after accepting or declining this one.
            self._grant_relic(holder, offer, options[0])

    def _grant_relic(self, holder: Character, offer: DiscoveryOffer, key: str, *,
                     replacing: RelicInstance | None = None) -> None:
        pool = offer.pool
        assert pool is not None
        spec = self.game.registry.relic_discovery_pools[pool]
        item = self.game.basic.grant_relic(holder, key, who=holder.name, what=f"{offer.source}：领取发现",
                                          durability_pair=offer.durability_pair, battle_only=offer.battle_only,
                                          allow_page_overflow=spec.allow_claim_overflow and holder is self.game.book_owner,
                                          replacing=replacing)
        if item is None:
            raise ValueError("遗物栏无法接收；本组仍待领取")
        if spec.stock_key is not None:
            self._set_stock(spec.stock_key, tuple(k for k in self._stock(pool) if k != key), what="领取后扣减发现库存")

    def _current(self, holder: Character, key: str) -> DiscoveryOffer:
        if holder is not self.game.book_owner or not holder.alive:
            raise ValueError("只有仍存活的原接收者可领取发现")
        if self.game.special.pending_redemption is not None:
            raise ValueError("须先结算救赎")
        offer = self.blocking_offer() or next(iter(self.pending(holder)), None)
        if offer is None or offer.key != key:
            raise ValueError("须按揭示顺序处理当前发现")
        if offer.battle_only and not self.game.battle_in_progress:
            raise ValueError("本场发现已关闭")
        return offer

    def _advance(self, holder: Character, offer: DiscoveryOffer, what: str) -> None:
        self._set_pending(holder, tuple(item for item in self.pending(holder) if item is not offer), what)
        if offer.pool is not None and offer.remaining and (not offer.battle_only or self.game.battle_in_progress):
            options = self._draw(holder, offer.source, self.relic_candidates(holder, offer.pool))
            if options:
                self._queue(holder, replace(offer, options=options, remaining=offer.remaining - 1))

    def claim(self, holder: Character, offer_key: str, choice: str, *,
              replace_pickup_seq: int | None = None) -> str | None:
        offer = self._current(holder, offer_key)
        replacing = None
        if replace_pickup_seq is not None:
            if offer.pool is None or not self.game.registry.relic_discovery_pools[offer.pool].finite_stock:
                raise ValueError("这组发现不支持替换遗物")
            replacing = next((item for item in holder.relics if type(replace_pickup_seq) is int
                              and item.pickup_seq == replace_pickup_seq), None)
            if replacing is None or not self.game.relics.can_replace(holder, replacing):
                raise ValueError("所选遗物不可替换；本组仍待领取")
        candidates = self.candidates(holder) if offer.pool is None else self.relic_candidates(holder, offer.pool)
        valid = tuple(key for key in offer.options if key in candidates)
        if not valid:
            self._advance(holder, offer, "已无合法候选：作废本组发现")
            return None
        if choice not in valid:
            raise ValueError("所选已不在合法候选中；本组仍待领取")
        if offer.pool is None:
            if not self.game.has_free_page(holder):
                raise ValueError("死者之页不足；本组仍待领取")
            self._grant_ability(holder, choice, offer.source)
        else:
            self._grant_relic(holder, offer, choice, replacing=replacing)
        self._advance(holder, offer, "消耗已领取的发现组")
        return choice

    def discard(self, holder: Character, offer_key: str) -> None:
        offer = self._current(holder, offer_key)
        if offer.pool is None:
            raise ValueError("该类发现不能主动放弃")
        self._advance(holder, offer, "放弃本组发现，不扣库存")

    def expire_battle_only(self) -> None:
        for holder in self.game.characters:
            pending = self.pending(holder)
            keep = tuple(offer for offer in pending if not offer.battle_only)
            if pending != keep:
                self._set_pending(holder, keep, "清除本场未领取的发现")
