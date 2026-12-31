"""Same-character dependencies between numeric cells (no polling or round hooks)."""
from __future__ import annotations

from dataclasses import dataclass

CHARACTER_VALUES = frozenset({"hp", "mana", "blood_limit", "mana_limit", "role_count", "mutation", "points",
                               "fake_points", "actions", "cooldown", "depletion", "battle_start_blood_limit"})

FOLLOW_FIELDS = frozenset({"blood_limit", "mana_limit", "role_count"})
FOLLOW_SOURCES = FOLLOW_FIELDS | {"mutation", "points", "fake_points", "cooldown", "depletion"}


@dataclass(frozen=True)
class ValueLink:
    source: str
    expr: str | int = "A"
    x: int = 0

    @classmethod
    def from_op(cls, op: dict, x: int) -> ValueLink | None:
        if op["op"] == "unfollow_value":
            return None
        return cls(op["source"], op.get("expr", "A"), x)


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
