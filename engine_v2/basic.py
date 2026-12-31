"""基本动作：所有改动都得从这里过。

每个动作都：改前记账（before）→ 改 → 留下可还原的 undo。
代价类动作记 `restorable=False`（倒回时不退）。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable, Sequence, TypeVar

from engine_v2.arithmetic import ceil_div
from engine_v2.corpses import PanelSnapshot
from engine_v2.cost_layers import PANEL_COSTS, owned_layers
from engine_v2.numeric import ValueLink, with_link
from engine_v2.registry import eval_expr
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
    "fake_points": "fake_points",
    "depletion": "depletion",
}

_Draw = TypeVar("_Draw")

# 属性点计价（正文「属性」）：1 属性点＝6 血限，2 属性点＝1 法限。
BLOOD_PER_POINT = 6
POINTS_PER_MANA = 2
PANEL_FIELDS = {"blood_limit", "mana_limit"}


@dataclass(frozen=True)
class LifeDebit:
    amount: int  # 待扣数值，尚未按可扣的生命池截断。
    lost: int    # 生命格子本次实际减少量；不含后续回复。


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
        self.game.require_changes_allowed()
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
        check_events: bool = True,
        undo_as_delta: bool = False,
        _defer_followers: bool = False,
    ) -> None:
        if field_name in char.value_links:
            value = self._followed_value(char, field_name)
        if field_name == "role_count" and (type(value) is not int or value < 1):
            raise ValueError("角色份数须为正整数")
        cell: Cell = char.cells[field_name]
        before = cell.get()
        if before == value:
            return None
        if field_name == "mutation" and check_events:
            return self.change_mutation(char, value - before, who=who, what=what, restorable=restorable)
        def undo() -> None:
            # 撤销白给的上限/当前资源增量，不覆盖之后实际支付的代价。
            if undo_as_delta or field_name in PANEL_FIELDS or field_name in {"hp", "mana"}:
                reverted = cell.get() - (value - before)
                cell.set(reverted if field_name == "points" else max(0, reverted))
            else:
                cell.set(before)

        change = self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name=field_name,
            before=before,
            after=value,
            mutate=lambda: cell.set(value),
            restore=undo,
            restorable=restorable,
        )
        if not _defer_followers:
            self._update_followers(char, field_name, who=who, check_events=check_events)
        if check_events and field_name in {"hp", "race_key"}:
            self.game.special.recheck(char, field_name)
        return change

    def add_character(self, char: Character, *, who: str, what: str) -> None:
        self._emit(who=who, what=what, target=char.name, field_name="characters",
                   before="未登记", after="已登记",
                   mutate=lambda: self.game.characters.append(char),
                   restore=lambda: self.game.characters.remove(char))

    def change_mutation(self, char: Character, layers: int, *, who: str, what: str,
                        restorable: bool = True) -> None:
        if type(layers) is not int:
            raise ValueError("异变层数必须是整数")
        if not layers or not char.alive:
            return
        cell = char.cells["mutation"]
        before = char.mutation
        # 按增量撤销：期间支付过的异变代价仍留在同一个格子。
        self._emit(who=who, what=what, target=char.name, field_name="mutation",
                   before=before, after=before + layers, mutate=lambda: cell.set(cell.get() + layers),
                   restore=lambda: cell.set(cell.get() - layers), restorable=restorable)
        self._update_followers(char, "mutation", who=who, check_events=False)
        if layers > 0:
            self.game.special.grant_mutation_immunities(char)
        self.game.special.recheck(char, "mutation")

    def grant_immunity(self, char: Character, cause: str) -> None:
        cell = char.cells["mutation_immunities"]
        before = cell.get()
        if cause not in before:
            self._emit(who="世界", what="结算异变免疫", target=char.name,
                       field_name="mutation_immunities", before=before, after=(*before, cause),
                       mutate=lambda: cell.set((*cell.get(), cause)),
                       restore=lambda: cell.set(tuple(c for c in cell.get() if c != cause)))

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

    def adjust_cost_layers(self, char: Character, resource: str, amount: int, *,
                           who: str, what: str, restorable: bool = True) -> int:
        """只变更实有可逆层数。正数新增，负数取消；可撤销的效果不退后付的代价。"""
        if resource in char.value_links or not char.alive:
            return 0
        amount = max(-owned_layers(char, resource), amount)
        if resource in PANEL_COSTS:
            amount = min(amount, char.get(resource))
            if amount:
                cell = char.cells["panel_cost_layers"]
                before = owned_layers(char, resource)

                def update(delta: int) -> None:
                    cell.set({**cell.get(), resource: cell.get().get(resource, 0) + delta})

                self._emit(who=who, what=what, target=char.name, field_name=f"cost_layers.{resource}",
                           before=before, after=before + amount, mutate=lambda: update(amount),
                           restore=lambda: update(-amount), restorable=restorable)
                self.set_panel(char, resource, char.get(resource) - amount, who=who, what=what,
                               restorable=restorable)
        elif resource == "depletion":
            self.set_cell(char, resource, char.depletion + amount, who=who, what=what,
                          restorable=restorable, undo_as_delta=True)
        elif resource == "mutation":
            self.change_mutation(char, amount, who=who, what=what, restorable=restorable)
        else:
            raise ValueError("该代价没有可逆层数")
        return amount

    # ---- 数值跟随 -------------------------------------------------------
    @staticmethod
    def plan_value_link(char: Character, links: dict[str, ValueLink], field: str,
                        link: ValueLink | None) -> dict[str, ValueLink]:
        if link is not None and field in PANEL_FIELDS and any(
            field in (status.payload.get(tag) or {}) for status in char.statuses
            for tag in ("revoke", "overflow_revoke")
        ):
            raise ValueError(f"{char.name} 的 {field} 有待撤销加值，须先结束该状态再绑定")
        if link is not None and link.relic is not None:
            old = links.get(field)
            fallback = old.fallback if old is not None and old.relic is not None else char.get(field)
            link = replace(link, fallback=fallback)
        return with_link(links, field, link)

    def apply_value_links(self, char: Character, links: dict[str, ValueLink], *, who: str) -> None:
        self.set_cell(char, "value_links", links, who=who, what="设置数值跟随关系")
        self.refresh_value_links(char, who=who)

    def _followed_value(self, char: Character, field: str) -> int:
        link = char.value_links[field]
        if link.relic is not None and not self.game.relic_passive(char, link.relic):
            return link.fallback
        if link.source == "durability":
            source = link.relic.remaining_uses or 0
        else:
            source = char.get(link.source)
        return max(1 if field == "role_count" else 0, eval_expr(link.expr, link.x, {"A": source}))

    def _write_followed_field(self, char: Character, field: str, value: int, *, who: str, what: str,
                              check_events: bool = True) -> None:
        if field in PANEL_FIELDS:
            self.set_panel(char, field, value, who=who, what=what, check_events=check_events)
        else:
            self.set_cell(char, field, value, who=who, what=what, check_events=check_events)

    def detach_relic_links(self, char: Character, relic: RelicInstance, *, who: str) -> None:
        detached = {field: link for field, link in char.value_links.items() if link.relic is relic}
        if not detached:
            return
        self.set_cell(char, "value_links", {field: link for field, link in char.value_links.items() if field not in detached},
                      who=who, what="遗物离开持有栏：解除数值跟随")
        for field, link in detached.items():
            self._write_followed_field(char, field, link.fallback, who=who, what="恢复遗物跟随前的数值")

    def _update_followers(self, char: Character, source: str, *, who: str, check_events: bool) -> None:
        for field, link in char.value_links.items():
            if link.source != source or char.value_links.get(field) is not link:
                continue
            what = f"跟随数值 {field} ← {source}"
            value = self._followed_value(char, field)
            self._write_followed_field(char, field, value, who=who, what=what, check_events=check_events)

    def refresh_value_links(self, char: Character, *, who: str, check_events: bool = True) -> None:
        # 先更新非跟随字段的出边，沿依赖链同步。倒回只根据仍存在的绑定和不退的代价重算。
        roots = dict.fromkeys(link.source for link in char.value_links.values() if link.source not in char.value_links)
        for source in roots:
            self._update_followers(char, source, who=who, check_events=check_events)

    def change_pool(self, char: Character, resource: str, delta: int, *, who: str, what: str) -> None:
        """效果性的资源池写入，不透支，也不抹掉已有的真实属性点负债。"""
        if resource not in {"mana", "points", "fake_points"}:
            raise ValueError(f"不支持效果性调整的资源：{resource}")
        before = char.get(resource)
        boost, factor = self.game.relics.mana_gain_boost(char) if resource == "mana" and delta > 0 else (None, 1)
        after = max(min(0, before), before + delta * factor)
        if resource == "mana" and delta > 0 and not self.cap_exempt(char, "mana"):
            after = max(before, min(after, char.mana_limit))
        if after != before:
            self.set_cell(char, resource, after, who=who, what=what, undo_as_delta=True)
            if boost is not None and boost in char.relics:
                self.pay_relic(char, boost, 1, who=char.name, what="实际获得法力：遗物耐久", passive=True)
            self.game.emit(f"  结算：{char.name} {resource} {before}→{after}")

    # ---- 资源与代价 ----------------------------------------------------
    def pay(self, char: Character, resource: str, amount: int, *, who: str, what: str) -> int:
        """支付并返回实付；付过的代价倒回不退。"""
        if amount == 0:
            return 0
        field_name = RESOURCE_CELLS[resource]
        before = char.get(field_name)
        after = before - amount
        if after < 0:
            raise ValueError(f"{char.name} 付不起 {resource}{amount}")
        if resource == "hp":
            # 生命代价＝失去生命：走 change_hp，归零/命零语义照走；
            # 来源不记＝死于自己支付的代价，无击杀者（产出消散）。
            return -self.change_hp(char, -amount, who=who, what=what or f"支付生命{amount}", restorable=False)
        self._emit(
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
        self._update_followers(char, field_name, who=who, check_events=True)
        if resource == "mana" and before > 0 and after == char.mana == 0 and char.alive and char.present:
            self.game.open_event("mana.payment_zero", subject=char, label=f"{char.name} 实付后法力归零",
                                 extra={"actual": amount})
        return amount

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
                  restorable: bool = True, source_uid: str | None = None,
                  check_events: bool = True, pre_zero: PanelSnapshot | None = None,
                  apply_loss_cap: bool = True, after_debit: Callable[[LifeDebit], None] | None = None) -> int:
        """改当前生命并返回本笔实际差值；来源专有的落地窗口先于统一失血监听。"""
        before = char.hp
        debit = 0
        if delta >= 0:
            after = before + delta
            if not self.hp_cap_exempt(char):
                after = min(after, char.blood_limit)
        else:
            statuses = char.active_statuses()
            floor = max((status.values.get("hp_floor", 0) for status in statuses), default=0)
            floor = min(before, floor) if char.alive else 0
            if before > floor:
                repeat = 0
                for status in statuses:
                    extra = status.values.get("loss_repeat_once", 0)
                    if extra > 0:
                        self.detach_status(char, status, who=who, what="用毕：下一笔实际失血复制")
                        repeat += extra
                debit = -delta * (1 + repeat)
                if apply_loss_cap:
                    cap = min((s.values["hp_loss_cap"] for s in statuses if "hp_loss_cap" in s.values), default=debit)
                    debit = min(debit, max(0, cap))
                if floor > 0:
                    debit = min(debit, before - floor)
            after = max(0, before - debit)
        if before == after:
            if after_debit is not None:
                after_debit(LifeDebit(amount=0, lost=0))
            return 0
        if before > 0 and after == 0 and pre_zero is None:
            pre_zero = PanelSnapshot.capture(char)
        self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name="hp",
            before=before,
            after=after,
            mutate=lambda: char.cells["hp"].set(after),
            restore=lambda: char.cells["hp"].set(max(0, char.hp - (after - before))),
            restorable=restorable,
        )
        if after < before:
            self.consume_temp_boost(char, before - after, who=who, what=what)
        if after > 0:
            self.game.clear_zero(char)
        if before > 0 and after == 0:
            # 归零：此刻触发（命零要等到下回合开始再判）；击杀来源一并记下
            self.game.on_zeroed(char, "生命", killer_uid=source_uid, pre_zero=pre_zero, restorable=restorable)
        loss = before - after
        if after_debit is not None:
            after_debit(LifeDebit(amount=debit, lost=loss))
        if loss > 0 and self.game.round_no and not self.game.battle_over and char.alive and char.present:
            self.game.open_event("hp.loss", subject=char, actor=self.game.by_uid(source_uid),
                                 label=f"{char.name} 实际失去生命{loss}",
                                 extra={"actual": loss, "restorable": restorable})
        if check_events:
            self.game.special.recheck(char, "hp", source_uid=source_uid)
        return after - before

    def advance_loss_total(self, totals: dict[str, int], key: str, char: Character, amount: int, *,
                           restorable: bool) -> tuple[int, int]:
        before = totals.get(key, 0)
        after = before + amount
        # 只撤销被倒回的那笔失血；同一阈值账里的实付生命代价不退。
        self._emit(who=char.name, what=key, target=char.name, field_name="hp.loss.total",
                   before=before, after=after, mutate=lambda: totals.__setitem__(key, after),
                   restore=lambda: totals.__setitem__(key, totals[key] - amount), restorable=restorable)
        return before, after

    def hp_cap_exempt(self, char: Character) -> bool:
        """上限封顶的豁免：数据里给状态写 values 之外的 payload.exempt_cap。"""
        return self.cap_exempt(char, "hp")

    @staticmethod
    def cap_exempt(char: Character, resource: str) -> bool:
        for status in reversed(char.active_statuses()):
            if status.payload.get("enforce_cap") == resource:
                return False
            if status.payload.get("exempt_cap") == resource:
                return True
        return False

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
                  who: str, what: str, source_uid: str | None = None,
                  check_events: bool = True, restorable: bool = True) -> None:
        """改上限（血限／法限）：当前值同步增减，降到 0 就归零。"""
        if field not in {"blood_limit", "mana_limit"}:
            raise ValueError(f"不是上限：{field}")
        before = char.get(field)
        after = self._followed_value(char, field) if field in char.value_links else max(0, value)
        if after == before:
            return None
        delta = after - before
        pre_zero = (PanelSnapshot.capture(char) if field == "blood_limit"
                    and (after == 0 or char.hp + delta <= 0) else None)
        self.set_cell(char, field, after, who=who, what=what, restorable=restorable, _defer_followers=True)
        if field == "blood_limit":
            self._update_followers(char, field, who=who, check_events=False)
            self.change_hp(char, delta, who=who, what=f"{what}（当前生命同步）",
                           check_events=False, source_uid=source_uid, restorable=restorable,
                           pre_zero=pre_zero, apply_loss_cap=False)
            if after == 0:
                self.game.on_zeroed(char, "血限", killer_uid=source_uid, pre_zero=pre_zero, restorable=restorable)
        else:
            current = char.mana
            target = current + delta if self.cap_exempt(char, "mana") else min(current + delta, after)
            self.set_cell(char, "mana", max(0, target), who=who, what=f"{what}（当前法力同步）",
                          restorable=restorable)
            self._update_followers(char, field, who=who, check_events=False)
        if check_events:
            self.game.special.recheck(char, field, source_uid=source_uid)

    def align_vitals(self, char: Character, *, who: str, what: str,
                     hp: int | None = None, blood_limit: int | None = None) -> None:
        """同时对齐生命和血限；不是失血或回复，只按最终面板复核事件。"""
        before = PanelSnapshot.capture(char)
        if blood_limit is not None:
            self.set_cell(char, "blood_limit", max(0, blood_limit), who=who, what=what, check_events=False)
        current = max(0, hp) if hp is not None else char.hp
        if not self.hp_cap_exempt(char):
            current = min(current, char.blood_limit)
        self.set_cell(char, "hp", current, who=who, what=what, check_events=False)
        if char.is_zeroed:
            if before.hp > 0 and before.blood_limit > 0:
                self.game.on_zeroed(char, "生命" if current == 0 else "血限", pre_zero=before)
        else:
            self.game.clear_zero(char)
        self.game.special.recheck(char, "panel")

    # ---- 状态 ----------------------------------------------------------
    def add_status(self, char: Character, *, kind: str, source_key: str | None,
                   remains: int | None, payload: dict[str, Any] | None = None,
                   who: str, what: str,
                   values: dict[str, int] | None = None,
                   listeners: tuple[dict[str, Any], ...] = (),
                   on_expire: tuple[dict[str, Any], ...] = (),
                   on_threshold: tuple[dict[str, Any], ...] = ()) -> Status:
        payload = dict(payload or {})
        # 覆盖（正文「伤害与状态·覆盖」）：后生效的覆盖先生效的，
        # 不按 X 大小、来源资源类型或是否为 ∞ 赋予额外优先级。
        override_kind = payload.get("override_kind")
        if override_kind:
            for other in char.statuses:
                if other.kind == override_kind and not other.suspended:
                    self.set_status_field(char, other, "suspended", True, who=who,
                                          what=f"被 {kind} 覆盖（后生效覆盖先生效）")
                    self.game.emit(f"  覆盖：{char.name} 的 {other.label()} 被 {kind} 覆盖（暂停）")
        # 同名设定效果可延长既有状态；快照选择首次或最新施加时的底账。
        merge = payload.get("duration_merge")
        existing = next((s for s in reversed(char.active_statuses()) if s.kind == kind), None) if merge else None
        if existing is not None:
            total = None if remains is None or existing.remains is None else remains + existing.remains
            self.set_status_field(char, existing, "remains", total, who=who, what=f"{kind} 持续合并")
            self.set_status_field(char, existing, "payload", payload, who=who, what=f"{kind} 刷新来源")
            if merge == "latest":
                self.set_status_field(char, existing, "values", dict(values or {}), who=who, what=f"{kind} 更新快照")
            elif merge == "sum":
                for field, added in (values or {}).items():
                    self.set_status_value(char, existing, field, existing.values.get(field, 0) + added,
                                          who=who, what=f"{kind} 合并数值")
            # 两种相反的上限约束以最后施加者为准，同名合并也要重新排顺序。
            if char.statuses[-1] is not existing:
                index = char.statuses.index(existing)

                def move_status_to(position: int) -> None:
                    char.statuses.remove(existing)
                    char.statuses.insert(position, existing)

                last = len(char.statuses) - 1
                self._emit(who=who, what=f"{kind} 更新施加顺序", target=char.name, field_name="statuses.order",
                           before=index, after=last, mutate=lambda: move_status_to(last),
                           restore=lambda: move_status_to(index))
            return existing
        # 层数（正文「伤害与状态·层数」）：同名层数相加，用一次少一层
        stack_field = payload.get("stack_field")
        if stack_field:
            existing = next(
                (s for s in char.statuses
                 if s.kind == kind and s.payload.get("stack_field") == stack_field),
                None,
            )
            if existing is not None:
                amount = int((values or {}).get(stack_field, 1))
                self.set_status_value(
                    char, existing, stack_field,
                    existing.values.get(stack_field, 0) + amount,
                    who=who, what=f"{kind} 层数相加 +{amount}",
                )
                return existing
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
            on_threshold=tuple(on_threshold),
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
        # 通用撤销钩子：状态 payload 里带 revoke 的（如假属性点加面板），移除时
        # 上限按增量撤销；当前值按“实际加过的量”全额扣回
        # （正文「伤害与状态·临时效果（改上限）」：撤销时按上限同步，当前值全额扣回，
        #   因此归零即命零——上限已被扣到 0 的，撤销后当前值也扣到 0，走归零/命零）。
        revoke = status.payload.get("revoke")
        if isinstance(revoke, dict):
            for field_name, amount in revoke.items():
                if field_name not in PANEL_FIELDS or not amount:
                    continue
                amount = int(amount)
                before = char.get(field_name)
                label = "血限" if field_name == "blood_limit" else "法限"
                pre_zero = PanelSnapshot.capture(char) if field_name == "blood_limit" and 0 < before <= amount else None
                self.set_cell(char, field_name, max(0, before - amount), who=who,
                              what=f"{what}：撤销上限加成（{label} -{amount}）")
                if pre_zero is not None:
                    self.game.on_zeroed(char, "血限", pre_zero=pre_zero)
            for cur_field, amount in (status.payload.get("revoke_current") or {}).items():
                if not amount:
                    continue
                if cur_field == "hp":
                    self.change_hp(char, -int(amount), who=who,
                                   what=f"{what}：当前生命全额扣回", check_events=False)
                elif cur_field == "mana":
                    self.set_cell(char, "mana", max(0, char.mana - int(amount)), who=who,
                                  what=f"{what}：当前法力全额扣回")
        # 超出上限型（正文「伤害与状态·临时效果（超出上限型）」）：到期丢弃超出部分，
        # 不适用「只清剩下的」和「全额扣回」——当前值只压回恢复后的上限。
        overflow = status.payload.get("overflow_revoke")
        if isinstance(overflow, dict):
            for field_name, amount in overflow.items():
                if field_name not in PANEL_FIELDS or not amount:
                    continue
                amount = int(amount)
                before = char.get(field_name)
                new_limit = max(0, before - amount)
                label = "血限" if field_name == "blood_limit" else "法限"
                pre_zero = PanelSnapshot.capture(char) if field_name == "blood_limit" and new_limit == 0 else None
                self.set_cell(char, field_name, new_limit, who=who,
                              what=f"{what}：撤销上限加成（{label} -{amount}）")
                cur_field = "hp" if field_name == "blood_limit" else "mana"
                cur = char.get(cur_field)
                if cur > new_limit:
                    if cur_field == "hp":
                        self.change_hp(char, new_limit - cur, who=who,
                                       what=f"{what}：到期丢弃超出部分", check_events=False, pre_zero=pre_zero)
                    else:
                        self.set_cell(char, "mana", new_limit, who=who,
                                      what=f"{what}：到期丢弃超出部分")
                if pre_zero is not None and before:
                    self.game.on_zeroed(char, "血限", pre_zero=pre_zero)
        self.detach_status(char, status, who=who, what=what)
        cap = status.payload.get("exempt_cap")
        if cap in {"hp", "mana"} and not self.cap_exempt(char, cap):
            limit = char.blood_limit if cap == "hp" else char.mana_limit
            if char.get(cap) > limit:
                if cap == "hp":
                    self.change_hp(char, limit - char.hp, who=who, what=f"{what}：到期丢弃超出生命")
                else:
                    self.set_cell(char, "mana", limit, who=who, what=f"{what}：到期丢弃超出法力")
        if revoke or overflow or status.payload.get("suppress_special_events"):
            self.game.special.recheck(char, "panel")

    def detach_status(self, char: Character, status: Status, *, who: str, what: str) -> None:
        """记账移出状态；已经并入别的状态的数值留在新实例上。"""
        index = char.statuses.index(status)
        self._emit(
            who=who, what=what, target=char.name, field_name="statuses",
            before=f"{len(char.statuses)} 条", after=f"{len(char.statuses) - 1} 条",
            mutate=lambda: char.statuses.remove(status),
            restore=lambda: char.statuses.insert(index, status),
        )

    def move_status(self, src: Character, dst: Character, status: Status, *, who: str,
                    what: str) -> None:
        src_index = src.statuses.index(status)

        def move() -> None:
            src.statuses.remove(status)
            dst.statuses.append(status)
            status.owner_uid = dst.uid

        def restore() -> None:
            dst.statuses.remove(status)
            src.statuses.insert(src_index, status)
            status.owner_uid = src.uid

        self._emit(
            who=who,
            what=f"{what}（{status.label()}）",
            target=f"{src.name}→{dst.name}",
            field_name="statuses",
            before=f"{src.name} 持有",
            after=f"{dst.name} 持有",
            mutate=move,
            restore=restore,
        )

    def set_status_value(self, char: Character, status: Status, name: str, value: int,
                         *, who: str, what: str) -> None:
        had_value = name in status.values
        before = status.values.get(name, 0)
        if before == value:
            return None

        def restore() -> None:
            if had_value:
                status.values[name] = before
            else:
                status.values.pop(name)

        change = self._emit(
            who=who,
            what=what,
            target=char.name,
            field_name=f"status.values.{name}",
            before=before,
            after=value,
            mutate=lambda: status.values.__setitem__(name, value),
            restore=restore,
        )
        # 通用层数阈值：每跨过一个倍数触发一次 on_threshold；异变有独立跨战账本。
        threshold = status.payload.get("threshold")
        if threshold:
            # 分别数完整阈值档位，差值就是实际越过的档数。
            crossed = (value // threshold) - (before // threshold)
            for _ in range(max(0, crossed)):
                self.game.fire_status_threshold(char, status)
        return change

    def pay_relic(self, char: Character, relic: RelicInstance, amount: int, *, who: str,
                  what: str, passive: bool = False) -> None:
        """扣有限耐久的代价，倒回保留实际扣除。"""
        before = relic.durability_for(passive=passive)
        if before is None or amount <= 0:
            return None
        if before < amount:
            raise ValueError(f"{char.name} 的遗物耐久不足 {amount}")
        return self._write_relic_durability(char, relic, before - amount, who=who, what=what, restorable=False)

    def change_relic_durability(self, char: Character, relic: RelicInstance, delta: int, *, who: str,
                                what: str, passive: bool = False, operator: Character | None = None) -> None:
        """效果性磨损或修复不是代价；不改变耐久上限，也不改变真正的无限耐久。"""
        if (not self.game.relics.can_control(operator or char, char, relic) or relic.durability is None
                or (delta < 0 and passive and relic.durability_for(passive=True) is None)):
            return None
        after = min(relic.max_durability, max(0, relic.remaining_uses + delta))
        return self._write_relic_durability(char, relic, after, who=who, what=what, restorable=True)

    def reset_relic_durability(self, char: Character, relic: RelicInstance, cap: int, *, who: str, what: str) -> None:
        prior_cap = relic.max_durability
        self._set_relic_field(char, relic, "max_durability", cap, who=who, what=what)
        self._write_relic_durability(char, relic, cap, who=who, what=what, restorable=True, undo_cap=prior_cap)

    def _write_relic_durability(self, char: Character, relic: RelicInstance, after: int, *, who: str,
                                what: str, restorable: bool, undo_cap: int | None = None) -> None:
        before = relic.remaining_uses
        if after == before:
            return None

        def restore() -> None:
            # 按实际差额撤销效果，不能抹掉其后发生的实付耐久。
            undone = relic.remaining_uses - (after - before)
            relic.remaining_uses = min(relic.max_durability if undo_cap is None else undo_cap, max(0, undone))

        change = self._emit(
            who=who, what=what, target=char.name, field_name="relic.durability",
            before=before, after=after, mutate=lambda: setattr(relic, "remaining_uses", after),
            restore=restore, restorable=restorable,
        )
        if any(link.relic is relic for link in char.value_links.values()):
            self.refresh_value_links(char, who=who)
        return change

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
                      what: str, page_exempt: bool = False) -> AbilityInstance | None:
        if key in char.forgotten:
            # 失忆X（正文）：本次轮回永久失去，无法再次获得。
            self._emit(who=who, what=f"{what}：{char.name} 已失忆 {key}，无法再次获得",
                       target=char.name, field_name="abilities",
                       before=f"{len(char.abilities)} 张",
                       after=f"{len(char.abilities)} 张（失忆，拒绝获得 {key}）",
                       mutate=lambda: None, restore=lambda: None)
            return None
        instance = AbilityInstance(key=key, origin=origin, page_exempt=page_exempt)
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

    def remove_ability(self, char: Character, key: str, *, who: str, what: str,
                       restorable: bool = True) -> None:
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
            restorable=restorable,
        )

    def move_ability(self, instance: AbilityInstance, source: Character | None, dest: Character | None,
                     *, who: str, what: str) -> None:
        index = (next(i for i, item in enumerate(source.abilities) if item is instance)
                 if source is not None else 0)

        def move() -> None:
            if source is not None:
                source.abilities.pop(index)
            if dest is not None:
                dest.abilities.append(instance)

        def restore() -> None:
            if dest is not None:
                dest.abilities.pop(next(i for i, item in enumerate(dest.abilities) if item is instance))
            if source is not None:
                source.abilities.insert(index, instance)

        self._emit(who=who, what=what, target=instance.key, field_name="abilities.holder",
                   before=source.uid if source is not None else None,
                   after=dest.uid if dest is not None else None, mutate=move, restore=restore)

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

    def grant_relic(self, char: Character, key: str, durability: int | str | None = None, *, who: str,
                    what: str, label: str = "", durability_pair: tuple[int, int] | None = None,
                    battle_only: bool = False, allow_page_overflow: bool = False,
                    replacing: RelicInstance | None = None) -> RelicInstance | None:
        return self.game.relics.grant(char, key, durability, who=who, what=what, label=label,
                                     durability_pair=durability_pair, battle_only=battle_only,
                                     allow_page_overflow=allow_page_overflow, replacing=replacing)

    def _move_relic(self, relic: RelicInstance, source: list[RelicInstance] | None,
                    dest: list[RelicInstance] | None, *, who: str, target: str, what: str) -> None:
        index = source.index(relic) if source is not None else 0
        old_holder = next((char for char in self.game.characters if char.relics is source), None)

        def move() -> None:
            if source is not None:
                source.pop(index)
            if dest is not None:
                dest.append(relic)

        def restore() -> None:
            if dest is not None:
                dest.remove(relic)
            if source is not None:
                source.insert(index, relic)

        self._emit(who=who, what=what, target=target, field_name="relics",
                   before=relic.key if source is not None else None,
                   after=relic.key if dest is not None else None, mutate=move, restore=restore)
        if old_holder is not None and source is not dest:
            self.detach_relic_links(old_holder, relic, who=who)

    def _set_relic_field(self, char: Character, relic: RelicInstance, field_name: str, value: Any,
                        *, who: str, what: str, restorable: bool = True) -> None:
        before = getattr(relic, field_name)
        if before == value:
            return None
        change = self._emit(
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
        if (field_name in {"enabled", "sealed", "displaced", "personality", "bound_uid"}
                and any(link.relic is relic for link in char.value_links.values())):
            self.refresh_value_links(char, who=who)
        return change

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

    def remove_group(self, char: Character, ref: GroupRef, *, who: str, what: str) -> None:
        index = char.groups.index(ref)
        self._emit(who=who, what=what, target=char.name, field_name="groups",
                   before=f"{ref.kind}#{ref.gid}", after="—",
                   mutate=lambda: char.groups.remove(ref), restore=lambda: char.groups.insert(index, ref))

    def record_ruling(self, records: dict, key: Any, value: Any, *, who: str, what: str, field: str,
                      restorable: bool = True) -> None:
        exists = key in records
        before = records.get(key)

        def restore() -> None:
            if exists:
                records[key] = before
            else:
                records.pop(key, None)

        self._emit(who=who, what=what, target=str(key), field_name=field, before=before, after=value,
                   restorable=restorable, mutate=lambda: records.__setitem__(key, value), restore=restore)

    # ---- 属性点池（正文「属性」） ----------------------------------------
    def exchange_points(self, char: Character, kind: str, units: int, *,
                        who: str, what: str = "属性点兑换面板") -> None:
        """真实属性点兑换面板：血限 1 点一档（+6 血限），法限 2 点一档（+1 法限）。

        兑换仅限战前（正文「属性」）；引擎只提供动词，时机由局外调用方控制。
        当前值同步：血限按「实际增加X点血限当前生命同步+X」；法限只同步不补满。
        """
        if units < 1:
            raise ValueError("兑换档数至少 1")
        if kind == "blood":
            cost, panel, delta, label = units, "blood_limit", BLOOD_PER_POINT * units, "血限"
        elif kind == "mana":
            cost, panel, delta, label = POINTS_PER_MANA * units, "mana_limit", units, "法限"
        else:
            raise ValueError(f"不是面板档位：{kind}")
        if panel in char.value_links:
            raise ValueError(f"{panel} 正在跟随另一数值，不能兑换该面板")
        if char.get("points") < cost:
            raise ValueError(
                f"{char.name} 属性点不够兑换：要 {cost} 点，池里只有 {char.get('points')}"
            )
        self.pay(char, "points", cost, who=who, what=f"{what}（{label}档 {cost} 点）")
        self.set_panel(char, panel, char.get(panel) + delta, who=who,
                       what=f"{what}：{label} +{delta}")

    def gain_fake_points(self, char: Character, n: int, *, who: str,
                         what: str = "获得假属性点") -> None:
        if n < 0:
            raise ValueError("假属性点只做获得（失去请走代价）")
        self.add_int(char, "fake_points", n, who=who, what=what)

    def apply_fake_to_panel(self, char: Character, kind: str, units: int, *,
                            who: str, what: str = "假属性点加面板") -> None:
        """假属性点加到面板：不占出手，只同步上限与当前值、不补满当前法力。

        撤销语义挂在状态 payload.revoke 上：这条状态被移除时按上限同步、
        当前值全额扣回，因此归零即命零（走通用归零/命零机制）。
        """
        if units < 1:
            raise ValueError("假属性点档数至少 1")
        if kind == "blood":
            add, panel, label = BLOOD_PER_POINT * units, "blood_limit", "血限"
        elif kind == "mana":
            if units % POINTS_PER_MANA:
                raise ValueError("法限档须偶数点（2 属性点＝1 法限）")
            add, panel, label = units // POINTS_PER_MANA, "mana_limit", "法限"
        else:
            raise ValueError(f"不是面板档位：{kind}")
        if panel in char.value_links:
            raise ValueError(f"{panel} 正在跟随另一数值，不能加临时面板")
        self.pay(char, "fake_points", units, who=who, what=f"{what}（花 {units} 假点）")
        cur_field = "hp" if kind == "blood" else "mana"
        cur_before = char.get(cur_field)
        self.set_panel(char, panel, char.get(panel) + add, who=who,
                       what=f"{what}：{label} +{add}（不占出手）", check_events=False)
        actual_gain = char.get(cur_field) - cur_before
        self.add_status(
            char, kind="假点加成", source_key=None, remains=None,
            values={panel: add},
            payload={"revoke": {panel: add}, "revoke_current": {cur_field: actual_gain}},
            who=who, what=f"{what}：记录撤销时要扣回的增量",
        )
        self.game.special.recheck(char, panel)

    def panel_cost(self, char: Character, *, include_fake: bool = False,
                   exclude_overflow: bool = False) -> int:
        """面板折算值＝⌈血限÷6⌉＋法限×2（对照表 #16）。

        include_fake=False（默认）：不计假属性点加到面板的增量（产出/Σ 快照口径）；
        include_fake=True：按当前生效血限与法限（还债上限口径）。
        exclude_overflow=True：取迷失所需的基础账本，不计超出上限型状态带来的增量。
        """
        fake = {} if include_fake else self._fake_panel_boost(char)
        blood = char.blood_limit - fake.get("blood_limit", 0)
        mana = char.mana_limit - fake.get("mana_limit", 0)
        if exclude_overflow:
            boosts = [s.payload.get("overflow_revoke", {}) for s in char.statuses]
            blood -= sum(boost.get("blood_limit", 0) for boost in boosts)
            mana -= sum(boost.get("mana_limit", 0) for boost in boosts)
        return ceil_div(max(blood, 0), BLOOD_PER_POINT) + POINTS_PER_MANA * max(mana, 0)

    def debt_limit(self, char: Character) -> int:
        """负债上限＝⌈生效血限÷6＋生效法限×2⌉（《死者之书·还债》）。"""
        return self.panel_cost(char, include_fake=True)

    def _fake_panel_boost(self, char: Character) -> dict[str, int]:
        boost: dict[str, int] = {}
        for status in char.statuses:
            if status.suspended:
                continue
            revoke = status.payload.get("revoke")
            if isinstance(revoke, dict):
                for field_name, amount in revoke.items():
                    if field_name in PANEL_FIELDS:
                        boost[field_name] = boost.get(field_name, 0) + int(amount)
        return boost

    def clear_fake_points(self, char: Character, *, who: str,
                          what: str = "战终：假属性点归零") -> None:
        """假池清零＋撤销以假点加到面板的增量。

        战终接线在批3（战终判定）；「谁的假池不归零」由调用方按角色数据判断（正文：战终假池归零只对玩家侧）。
        """
        for status in [s for s in char.statuses
                       if isinstance(s.payload.get("revoke"), dict)]:
            self.remove_status(char, status, who=who, what=what)
        if char.get("fake_points"):
            self.set_cell(char, "fake_points", 0, who=who, what=what)

    # ---- 随机 ----------------------------------------------------------
    def change_reroll_credits(self, delta: int, *, who: str, what: str) -> None:
        cell = self.game.reroll_credits
        before = cell.get()
        if type(delta) is not int or before + delta < 0:
            raise ValueError("重投次数不能为负或非整数")
        if delta != 0:
            after = before + delta
            self._emit(who=who, what=what, target="轮回", field_name=cell.name,
                       before=before, after=after, mutate=lambda: cell.set(after), restore=lambda: cell.set(before))

    def _roll_index(self, draw: Callable[[], int], *, who: str, rerollable: bool = True) -> tuple[int, int | None]:
        first = draw()
        if rerollable and self.game.reroll_credits.get() > 0:
            self.change_reroll_credits(-1, who=who, what="本次随机使用一次重投")
            return draw(), first
        return first, None

    def _record_draw(self, *, who: str, what: str, value: _Draw, index: int, size: int,
                     first_index: int | None = None, world: bool = False) -> None:
        self.ledger.record_draw(round_no=self._round(), who=who, what=what, value=value,
                                seed=self.game.seed, result_index=index + 1, pool_size=size,
                                first_index=None if first_index is None else first_index + 1,
                                stream="world" if world else "battle")

    def random_pool(self, candidates: Sequence[_Draw], *, who: str, what: str, count: int = 1,
                    eligible: Callable[[_Draw], bool] | None = None, legacy_sample: bool = False,
                    world: bool = False) -> list[_Draw]:
        """先过滤再抽取，保持候选顺序，无放回。抽满 count 才启动掷骰。"""
        if type(count) is not int or count < 0:
            raise ValueError("随机池须指定非负整数抽取数")
        pool: list[_Draw] = []
        for value in candidates:
            if (eligible is None or eligible(value)) and value not in pool:
                pool.append(value)
        if len(pool) < count:
            return []
        selected: list[_Draw] = []
        rng = self.game.world_rng if world else self.game.rng
        # 失忆沿用原先整批 sample 的骰流，不属于逐次自动重投。
        batch = iter(rng.sample(pool, count)) if legacy_sample else None
        for _ in range(count):
            if batch is None:
                index, first = self._roll_index(lambda: rng.randrange(len(pool)), who=who, rerollable=not world)
            else:
                index, first = pool.index(next(batch)), None
            self._record_draw(who=who, what=what, value=pool[index], index=index, size=len(pool),
                              first_index=first, world=world)
            selected.append(pool.pop(index))
        return selected

    def random_slot(self, slots: Sequence[_Draw], *, who: str, what: str) -> _Draw:
        """按位置抽一份；多份可以同时指向同一个角色。"""
        size = len(slots)
        index, first = self._roll_index(lambda: self.game.rng.randrange(size), who=who)
        value = slots[index]
        self._record_draw(who=who, what=what, value=value, index=index, size=size, first_index=first)
        return value

    def random_int(self, low: int, high: int, *, who: str, what: str) -> int:
        """范围含两端，每个整数对应一个池位置。"""
        size = high - low + 1
        index, first = self._roll_index(lambda: self.game.rng.randrange(size), who=who)
        value = low + index
        self._record_draw(who=who, what=what, value=value, index=index, size=size, first_index=first)
        return value

    def record_pool_offer(self, sheet: Any, key: str, options: tuple[str, ...], *, who: str) -> None:
        offers = sheet.random_pools
        before = offers.get(key)

        def restore() -> None:
            if before is None:
                offers.pop(key, None)
            else:
                offers[key] = before

        self._emit(who=who, what=key, target=f"结算单#{sheet.sid}", field_name="random_pools",
                   before=before, after=options, mutate=lambda: offers.__setitem__(key, options),
                   restore=restore)
