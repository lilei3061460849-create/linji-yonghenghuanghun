"""Same-character dependencies between numeric cells (no polling or round hooks)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character, RelicInstance

CHARACTER_VALUES = frozenset({"hp", "mana", "blood_limit", "mana_limit", "role_count", "mutation", "points",
                               "fake_points", "actions", "cooldown", "depletion", "battle_start_blood_limit", "panel_points"})

RELIC_VALUES = frozenset({"durability"})
EVENT_VALUES = frozenset({"crossings", "actual_damage", "actual_life_loss", "overheal_remaining"})

FOLLOW_FIELDS = frozenset({"blood_limit", "mana_limit", "role_count"})
FOLLOW_SOURCES = FOLLOW_FIELDS | {"mutation", "points", "fake_points", "cooldown", "depletion"}


def character_value(game: Game, char: Character, name: str) -> int:
    if name == "panel_points":
        return game.basic.panel_cost(char, include_fake=True)
    return char.get(name)


@dataclass(frozen=True)
class ValueLink:
    source: str
    expr: str | int = "A"
    x: int = 0
    relic: RelicInstance | None = None
    fallback: int = 0

    @classmethod
    def from_op(cls, op: dict, x: int, *, relic: RelicInstance | None = None) -> ValueLink | None:
        if op["op"] == "unfollow_value":
            return None
        return cls(op["source"], op.get("expr", "A"), x, relic)


def with_link(links: dict[str, ValueLink], field: str, link: ValueLink | None) -> dict[str, ValueLink]:
    updated = dict(links)
    if link is None:
        updated.pop(field, None)
        return updated
    updated[field] = link
    source = link.source
    while source in updated:
        if source == field:
            raise ValueError(f"数值跟随形成循环：{field}")
        source = updated[source].source
    return updated


def own_relic_op(op: dict) -> bool:
    """An operation addressing the executing item, not a freely chosen relic slot."""
    return ((op["op"] == "add_durability" and op.get("relics", "source") == "source")
            or (op["op"] == "follow_value" and op.get("source") == "durability"))
