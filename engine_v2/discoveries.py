"""Open and redeem ordered offers. All draws and grants use the regular ledger."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character
    from engine_v2.sheet import Sheet


@dataclass(frozen=True)
class DiscoveryOffer:
    key: str
    holder_uid: str
    sheet: Sheet = field(repr=False)

    @property
    def options(self) -> tuple[str, ...]:
        return self.sheet.random_pools.get(self.key, ())


class DiscoveryRules:
    def __init__(self, game: Game) -> None:
        self.game = game
        self._offers: dict[str, DiscoveryOffer] = {}
        self._sequence = 0

    def pending(self, holder: Character) -> tuple[DiscoveryOffer, ...]:
        return tuple(offer for offer in self._offers.values() if offer.holder_uid == holder.uid and offer.options)

    def manages(self, key: str) -> bool:
        return key in self._offers

    def candidates(self, holder: Character) -> tuple[str, ...]:
        registry = self.game.registry
        owned = set(holder.ability_keys())
        names = set(registry.discovery_common)
        region = registry.discovery_regions.get(self.game.region, ())
        if any(key in owned for name in region if (key := registry.discovery_ability_keys.get(name)) is not None):
            names.update(region)
        return tuple(key for name in sorted(names) if (key := registry.discovery_ability_keys.get(name)) is not None
                     and key not in owned and key not in holder.forgotten)

    def open_abilities(self, sheet: Sheet, holder: Character, count: int) -> None:
        for _ in range(count):
            pool = self.candidates(holder)
            if not pool:
                break
            interactive = holder is self.game.book_owner
            if not interactive and not self.game.has_free_page(holder):
                break
            options = tuple(self.game.basic.random_pool(pool, count=min(len(pool), 3), who=holder.name,
                                                        what=f"{sheet.title()} 发现候选"))
            if interactive:
                self._sequence += 1
                key = f"discovery:{self._sequence}"
                offer = DiscoveryOffer(key, holder.uid, sheet)
                self.game.basic.record_pool_offer(sheet, key, options, who=holder.name)
                self.game.basic.record_ruling(self._offers, key, offer, who=holder.name,
                                             what="登记待领发现", field="discoveries")
            else:
                self._grant(holder, options[0], sheet.title())

    def _grant(self, holder: Character, key: str, source: str) -> None:
        spec = self.game.registry.abilities[key]
        self.game.basic.grant_ability(holder, key, self.game.ability_origin(spec), who=holder.name,
                                      what=f"{source}：领取发现")

    def claim(self, holder: Character, offer_key: str, choice: str) -> str | None:
        if holder not in self.game.characters or not holder.alive:
            raise ValueError("只有仍存活的原接收者可领取发现")
        pending = self.pending(holder)
        if not pending or pending[0].key != offer_key:
            raise ValueError("须按揭示顺序处理当前发现")
        offer = pending[0]
        candidates = set(self.candidates(holder))
        valid = tuple(key for key in offer.options if key in candidates)
        if not valid:
            self.game.basic.record_pool_offer(offer.sheet, offer.key, (), who=holder.name)
            return None  # 全组过期，跳过而不是替玩家重掷或选择。
        if choice not in valid or not self.game.has_free_page(holder):
            raise ValueError("所选已不在合法候选中，或死者之页不足；本组仍待领取")
        self.game.basic.record_pool_offer(offer.sheet, offer.key, (), who=holder.name)
        self._grant(holder, choice, offer.sheet.title())
        return choice
