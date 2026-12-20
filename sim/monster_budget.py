"""Shared attribute-point pricing for dungeon monster-panel audits.

The authoritative player-facing budget rule is in ``规则正文.md`` under
``怪物准则``. Keep the audit ceiling and the conversion formula here so the
first-tier and higher-tier audit scripts, tests, and probes cannot drift apart.
Dungeon-index ``属性点`` metadata is a separate quantity.
"""
from __future__ import annotations


TIER1_MONSTER_ATTRIBUTE_BUDGET = 50
BLOOD_LIMIT_PER_ATTRIBUTE_POINT = 6
MANA_LIMIT_PER_ATTRIBUTE_POINT = 2


def panel_cost(blood_limit: int, mana_limit: int) -> int:
    """Return ``ceil(blood_limit / 6) + 2 * mana_limit`` in attribute points."""
    for name, value in (("blood_limit", blood_limit), ("mana_limit", mana_limit)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    blood_points = (blood_limit + BLOOD_LIMIT_PER_ATTRIBUTE_POINT - 1) // BLOOD_LIMIT_PER_ATTRIBUTE_POINT
    mana_points = mana_limit * MANA_LIMIT_PER_ATTRIBUTE_POINT
    return blood_points + mana_points
