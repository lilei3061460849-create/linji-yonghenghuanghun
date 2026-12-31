"""A choice asked by the live resolver, addressed to the actor who owns it."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class SettlementChoice:
    key: str
    holder_id: str
    holder_name: str
    question: str
    options: tuple[str, ...]
    default: str
    context: Mapping[str, str | int]


# The caller routes by holder_id to a human or an NPC policy. None means decline/use the
# advertised default; this never authorizes a reaction on the attacker's behalf.
SettlementChooser = Callable[[SettlementChoice], str | None]


def non_player_settlement_choice(request: SettlementChoice, *, player_id: str | None) -> str | None:
    """Live Web/simulation policy, not a rule-layer default or a preview decision."""
    if request.holder_id != player_id and request.key == "damage_redirect" and "use" in request.options:
        return "use"
    return None
