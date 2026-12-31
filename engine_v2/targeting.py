"""Shared recipient scopes for an operation or a listener's appended effect."""
from __future__ import annotations

import operator
import warnings
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from engine_v2.expressions import SpecError
from engine_v2.numeric import CHARACTER_VALUES, character_value

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character

OP_TARGETS = frozenset({"selected", "self", "all_others", "all", "all_except_selected"})
EVENT_TARGETS = frozenset({"sheet_actor", "listener_owner", "effect_target", "effect_source", "event_actor", "subject"})

_RELATIONS = {"self", "other", "enemy", "ally"}
_IDENTITY_FIELDS = {
    "monster": (bool, lambda game, char: game.special.is_monster(char)),
    "creation": (bool, lambda game, char: char.creation_controller is not None),
    "reincarnator": (bool, lambda game, char: game.is_reincarnator(char)),
    "race_key": (str, lambda game, char: char.race_key),
    "faction_key": (str, lambda game, char: char.faction_key),
}
_COMPARE = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le,
            ">": operator.gt, ">=": operator.ge}
_CONDITION_KEYS = {
    "relation": {"kind", "value"},
    "identity": {"kind", "field", "value"},
    "number": {"kind", "field", "op", "value"},
    "status": {"kind", "field", "value"},
}


@dataclass(frozen=True)
class TargetCondition:
    kind: str
    field: str
    op: str
    value: str | int | bool

    def matches(self, game: Game, actor: Character, target: Character) -> bool:
        if self.kind == "relation":
            if self.value == "self":
                return target is actor
            if self.value == "other":
                return target is not actor
            return game.is_enemy(actor, target) == (self.value == "enemy")
        if self.kind == "identity":
            return _IDENTITY_FIELDS[self.field][1](game, target) == self.value
        if self.kind == "status":
            return bool(target.active_statuses(self.field)) == self.value
        left = character_value(game, target, self.field)
        right = character_value(game, actor, self.field) if self.value == "actor" else self.value
        return _COMPARE[self.op](left, right)


def target_conditions(raw: Any, where: str) -> tuple[TargetCondition, ...]:
    if not isinstance(raw, list):
        raise SpecError(f"{where} 的目标条件须写成 AND 列表")
    conditions = []
    for rule in raw:
        kind = rule.get("kind") if isinstance(rule, dict) else None
        if not isinstance(kind, str) or kind not in _CONDITION_KEYS:
            raise SpecError(f"{where} 的目标条件名未登记：{kind!r}")
        if set(rule) != _CONDITION_KEYS[kind]:
            raise SpecError(f"{where} 的 {kind} 目标条件字段不合法")
        field, op, value = rule.get("field", ""), rule.get("op", ""), rule["value"]
        if kind == "relation":
            valid = isinstance(value, str) and value in _RELATIONS
        elif kind == "identity":
            valid = (isinstance(field, str) and field in _IDENTITY_FIELDS
                     and type(value) is _IDENTITY_FIELDS[field][0] and value != "")
        elif kind == "number":
            if not isinstance(field, str) or field not in CHARACTER_VALUES:
                raise SpecError(f"{where} 的目标数值名未登记：{field!r}")
            valid = isinstance(op, str) and op in _COMPARE and (type(value) is int or value == "actor")
        else:
            valid = isinstance(field, str) and bool(field.strip()) and type(value) is bool
        if not valid:
            raise SpecError(f"{where} 的 {kind} 目标条件值不合法：{rule!r}")
        conditions.append(TargetCondition(kind, field, op, value))
    return tuple(conditions)


class UndeclaredStatusWarning(UserWarning):
    """A status name may be supplied by a host, but has no known declaration at load time."""


def declared_status_kinds(raw: Any) -> set[str]:
    """Collect status producers, including ops nested in a listener or an active mode."""
    if isinstance(raw, dict):
        kinds: set[str] = set()
        if raw.get("op") in ("add_status", "surge_panel") and isinstance(raw.get("kind"), str):
            kinds.add(raw["kind"])
        for value in raw.values():
            kinds.update(declared_status_kinds(value))
        return kinds
    if isinstance(raw, (list, tuple)):
        return set().union(*(declared_status_kinds(value) for value in raw))
    return set()


def warn_undeclared_statuses(conditions: Iterable[TargetCondition], known: Collection[str], where: str) -> None:
    for name in sorted({c.field for c in conditions if c.kind == "status" and c.field not in known}):
        warnings.warn(f"{where}：条件引用未登记的状态名 {name!r}；请检查拼写或宿主状态声明",
                      UndeclaredStatusWarning, stacklevel=3)


def target_selector(raw: Any, where: str) -> tuple[str, tuple[TargetCondition, ...]]:
    """遗物或法术的无条件简写仍可用；扩写同样在 target 下声明 conditions。"""
    if isinstance(raw, str):
        return raw, ()
    if (not isinstance(raw, dict) or set(raw) - {"mode", "conditions"}
            or not isinstance(raw.get("mode"), str)):
        raise SpecError(f"{where} 的目标须声明 mode 和可选 conditions")
    return raw["mode"], target_conditions(raw.get("conditions", []), where)


def conditions_match(game: Game, actor: Character, target: Character,
                     conditions: tuple[TargetCondition, ...]) -> bool:
    return all(rule.matches(game, actor, target) for rule in conditions)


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
