"""Shared recipient scopes for an operation or a listener's appended effect."""
from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character

OP_TARGETS = frozenset({"selected", "self", "all_others", "all", "all_except_selected"})
EVENT_TARGETS = frozenset({"sheet_actor", "listener_owner", "effect_target", "effect_source", "event_actor", "subject"})


def role_slots(characters: Iterable[Character]) -> list[Character]:
    """Each seat points to its original character; all seats share its resources."""
    return [char for char in characters for _ in range(char.role_count)]


def recipients(game: Game, selector: str, owner: Character | None, selected: Iterable[Character], *,
               filter_selected: bool = True) -> list[Character]:
    available = game.special.effect_target_available
    if selector == "selected":
        return [char for char in selected if not filter_selected or available(char)]
    if selector == "self":
        return [owner] if owner is not None and available(owner) else []
    if selector in {"all", "all_others", "all_except_selected"}:
        excluded = {owner} if selector == "all_others" else set(selected) if selector == "all_except_selected" else set()
        return role_slots(char for char in game.characters if available(char) and char not in excluded)
    raise ValueError(f"未知动作对象：{selector}")
