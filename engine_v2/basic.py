"""基本动作：所有改动都得从这里过。

每个动作都：改前记账（before）→ 改 → 留下可还原的 undo。
代价类动作记 `restorable=False`（倒回时不退）。
"""
from __future__ import annotations

from typing import Any, Callable

from engine_v2.model import (
    AbilityInstance,
    Cell,
    Character,
    GroupRef,
    RelicInstance,
    Status,
    write_scope,
)

RESOURCE_CELLS = {
    "mana": "mana",
    "hp": "hp",
    "cooldown": "cooldown",
    "points": "points",
}


class BasicActions:
    """引擎的“基本动作”词表。能力只能拼这些动作。"""

    def __init__(self, game: Any) -> None:
        self.game = game

    # ---- 基础设施 ------------------------------------------------------
    @property
    def ledger(self) -> Any:
        return self.game.ledger

    def _round(self) -> int:
        return self.game.round_no

    def _restore(self, fn: Callable[[], None]) -> None:
        with write_scope(object()):
            fn()

    def _emit(
        self,
        *,
        who: str,
        what: str,
        target: str,
        field_name: str,
        before: Any,
        after: Any,
        mutate: Callable[[], None],
        restore: Callable[[], None] | None,
        restorable: bool = True,
    ) -> None:
        with write_scope(object()):
            mutate()
        change = self.ledger.record(
            round_no=self._round(),
            who=who,
            what=what,
            target=target,
            field_name=field_name,
            before=before,
            after=after,
            restorable=restorable,
            undo=None if restore is None else (lambda: self._restore(restore)),
        )
        return change

    # ---- 格子 ----------------------------------------------------------
    def set_cell(
        self,
        char: Character,
        field_name: str,
        value: Any,
        *,
        who: str,
        what: str,
        restorable: bool = True,
    ) -> None:
        cell: Cell = char.cells[field_name]
        before = cell.get()
        if before == value:
            return None
        return self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name=field_name,
            before=before,
            after=value,
            mutate=lambda: cell.set(value),
            restore=lambda: cell.set(before),
            restorable=restorable,
        )

    def add_int(self, char: Character, field_name: str, delta: int, *, who: str, what: str,
                restorable: bool = True) -> None:
        if delta == 0:
            return None
        return self.set_cell(
            char,
            field_name,
            char.get(field_name) + delta,
            who=who,
            what=what,
            restorable=restorable,
        )

    # ---- 资源与代价 ----------------------------------------------------
    def pay(self, char: Character, resource: str, amount: int, *, who: str, what: str) -> None:
        """付代价。付过的代价倒回不退。"""
        if amount == 0:
            return None
        field_name = RESOURCE_CELLS[resource]
        before = char.get(field_name)
        after = before - amount
        if after < 0:
            raise ValueError(f"{char.name} 付不起 {resource}{amount}")
        return self._emit(
            who=who,
            what=what or f"支付{resource}{amount}",
            target=char.name,
            field_name=field_name,
            before=before,
            after=after,
            mutate=lambda: char.cells[field_name].set(after),
            restore=lambda: char.cells[field_name].set(before),
            restorable=False,
        )

    def spend_action(self, char: Character, *, who: str, what: str = "出手") -> None:
        before = char.actions
        if before < 1:
            raise ValueError(f"{char.name} 没有可用出手")
        return self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="actions",
            before=before,
            after=before - 1,
            mutate=lambda: char.cells["actions"].set(before - 1),
            restore=lambda: char.cells["actions"].set(before),
            restorable=False,
        )

    def gain_action(self, char: Character, n: int = 1, *, what: str = "回始获得出手") -> None:
        before = char.actions
        return self._emit(
            who="世界",
            what=what,
            target=char.name,
            field_name="actions",
            before=before,
            after=before + n,
            mutate=lambda: char.cells["actions"].set(before + n),
            restore=lambda: char.cells["actions"].set(before),
        )

    def change_hp(self, char: Character, delta: int, *, who: str, what: str,
                  restorable: bool = True) -> None:
        """改当前生命：封顶在上限、不低过 0；掉血先吃临时加值；到 0 就是归零。"""
        before = char.hp
        if delta >= 0:
            after = before + delta
            if not self.hp_cap_exempt(char):
                after = min(after, char.blood_limit)
        else:
            after = max(0, before + delta)
        if before == after:
            return None
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="hp",
            before=before,
            after=after,
            mutate=lambda: char.cells["hp"].set(after),
            restore=lambda: char.cells["hp"].set(before),
            restorable=restorable,
        )
        if after < before:
            self.consume_temp_boost(char, before - after, who=who, what=what)
        if after > 0:
            self.game.clear_zero(char)
        if before > 0 and after == 0:
            # 归零：此刻触发（命零要等到下回合开始再判）
            self.game.on_zeroed(char, "生命")

    def hp_cap_exempt(self, char: Character) -> bool:
        """上限封顶的豁免：数据里给状态写 values 之外的 payload.exempt_cap。"""
        return any(
            status.payload.get("exempt_cap") == "hp"
            for status in char.statuses
            if not status.suspended
        )

    def consume_temp_boost(self, char: Character, loss: int, *, who: str, what: str) -> None:
        """“只加当前值”的临时效果（数据里用 clawback 记的那种）最先被消耗。"""
        left = loss
        for status in list(char.statuses):
            if left <= 0:
                return
            boost = status.values.get("clawback", 0)
            if boost <= 0:
                continue
            used = min(boost, left)
            self.set_status_value(
                char, status, "clawback", boost - used,
                who=who, what=f"{what}：临时加值先抵掉 {used}",
            )
            left -= used

    def set_panel(self, char: Character, field: str, value: int, *,
                  who: str, what: str) -> None:
        """改上限（血限／法限）：当前值同步增减，降到 0 就归零。"""
        if field not in {"blood_limit", "mana_limit"}:
            raise ValueError(f"不是上限：{field}")
        before = char.get(field)
        after = max(0, value)
        if after == before:
            return None
        self.set_cell(char, field, after, who=who, what=what)
        delta = after - before
        if field == "blood_limit":
            self.change_hp(char, delta, who=who, what=f"{what}（当前生命同步）")
            if after == 0:
                self.game.on_zeroed(char, "血限")
        else:
            current = char.mana
            target = max(0, min(current + delta, after))
            self.set_cell(char, "mana", target, who=who, what=f"{what}（当前法力同步）")

    # ---- 状态 ----------------------------------------------------------
    def add_status(self, char: Character, *, kind: str, source_key: str | None,
                   remains: int | None, payload: dict[str, Any] | None = None,
                   who: str, what: str,
                   values: dict[str, int] | None = None,
                   listeners: tuple[dict[str, Any], ...] = (),
                   on_expire: tuple[dict[str, Any], ...] = ()) -> Status:
        status = Status(
            sid=self.game.next_status_id(),
            kind=kind,
            source_key=source_key,
            owner_uid=char.uid,
            remains=remains,
            payload=dict(payload or {}),
            values=dict(values or {}),
            listeners=tuple(listeners),
            on_expire=tuple(on_expire),
        )
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="statuses",
            before=f"{len(char.statuses)} 条",
            after=f"{len(char.statuses) + 1} 条（{status.label()}）",
            mutate=lambda: char.statuses.append(status),
            restore=lambda: char.statuses.remove(status),
        )
        self.game.fire_status_gained(char, status)
        return status

    def remove_status(self, char: Character, status: Status, *, who: str, what: str) -> None:
        index = char.statuses.index(status)
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="statuses",
            before=f"{len(char.statuses)} 条",
            after=f"{len(char.statuses) - 1} 条",
            mutate=lambda: char.statuses.remove(status),
            restore=lambda: char.statuses.insert(index, status),
        )

    def move_status(self, src: Character, dst: Character, status: Status, *, who: str,
                    what: str) -> None:
        src_index = src.statuses.index(status)
        self._emit(
            who=who,
            what=f"{what}（{status.label()}）",
            target=f"{src.name}→{dst.name}",
            field_name="statuses",
            before=f"{src.name} 持有",
            after=f"{dst.name} 持有",
            mutate=lambda: (src.statuses.remove(status), dst.statuses.append(status)),
            restore=lambda: (dst.statuses.remove(status), src.statuses.insert(src_index, status)),
        )
        status.owner_uid = dst.uid

    def set_status_value(self, char: Character, status: Status, name: str, value: int,
                         *, who: str, what: str) -> None:
        before = status.values.get(name, 0)
        if before == value:
            return None
        return self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name=f"status.values.{name}",
            before=before,
            after=value,
            mutate=lambda: status.values.__setitem__(name, value),
            restore=lambda: status.values.__setitem__(name, before),
        )

    def pay_relic(self, char: Character, relic: RelicInstance, amount: int, *, who: str,
                  what: str) -> None:
        """扣遗物耐久：代价，倒回不退。"""
        before = relic.durability
        after = (before or 0) - amount
        if after < 0:
            raise ValueError(f"{char.name} 的遗物耐久不足 {amount}")
        return self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="relic.durability",
            before=before,
            after=after,
            mutate=lambda: setattr(relic, "durability", after),
            restore=lambda: setattr(relic, "durability", before),
            restorable=False,
        )

    def set_status_field(self, char: Character, status: Status, field_name: str, value: Any,
                         *, who: str, what: str) -> None:
        before = getattr(status, field_name)
        if before == value:
            return None
        return self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name=f"status.{field_name}",
            before=before,
            after=value,
            mutate=lambda: setattr(status, field_name, value),
            restore=lambda: setattr(status, field_name, before),
        )

    # ---- 能力与遗物 ----------------------------------------------------
    def grant_ability(self, char: Character, key: str, origin: str, *, who: str,
                      what: str) -> AbilityInstance:
        instance = AbilityInstance(key=key, origin=origin)
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="abilities",
            before=f"{len(char.abilities)} 张",
            after=f"{len(char.abilities) + 1} 张（{key}）",
            mutate=lambda: char.abilities.append(instance),
            restore=lambda: char.abilities.remove(instance),
        )
        return instance

    def remove_ability(self, char: Character, key: str, *, who: str, what: str) -> None:
        instance = char.ability(key)
        if instance is None:
            return None
        index = char.abilities.index(instance)
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="abilities",
            before=f"{len(char.abilities)} 张",
            after=f"{len(char.abilities) - 1} 张（去 {key}）",
            mutate=lambda: char.abilities.remove(instance),
            restore=lambda: char.abilities.insert(index, instance),
        )

    def set_ability_disabled(self, char: Character, instance: AbilityInstance, value: bool,
                             *, who: str, what: str) -> None:
        before = instance.disabled
        if before == value:
            return None
        return self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="abilities.disabled",
            before=before,
            after=value,
            mutate=lambda: setattr(instance, "disabled", value),
            restore=lambda: setattr(instance, "disabled", before),
        )

    def grant_relic(self, char: Character, key: str, durability: int | None, *, who: str,
                    what: str) -> RelicInstance:
        instance = RelicInstance(key=key, durability=durability)
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="relics",
            before=f"{len(char.relics)} 件",
            after=f"{len(char.relics) + 1} 件（{key}）",
            mutate=lambda: char.relics.append(instance),
            restore=lambda: char.relics.remove(instance),
        )
        return instance

    def set_relic_field(self, char: Character, relic: RelicInstance, field_name: str, value: Any,
                        *, who: str, what: str, restorable: bool = True) -> None:
        before = getattr(relic, field_name)
        if before == value:
            return None
        return self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name=f"relic.{field_name}",
            before=before,
            after=value,
            mutate=lambda: setattr(relic, field_name, value),
            restore=lambda: setattr(relic, field_name, before),
            restorable=restorable,
        )

    # ---- 组 ------------------------------------------------------------
    def add_group(self, char: Character, kind: str, gid: int, *, who: str, what: str) -> GroupRef:
        ref = GroupRef(gid=gid, kind=kind)
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="groups",
            before="—",
            after=f"{kind}#{gid}",
            mutate=lambda: char.groups.append(ref),
            restore=lambda: char.groups.remove(ref),
        )
        return ref

    # ---- 随机 ----------------------------------------------------------
    def draw(self, *, who: str, what: str, value: int) -> int:
        self.ledger.record_draw(round_no=self._round(), who=who, what=what, value=value)
        return value
