"""事件与监听器。

引擎只提供两样东西：
1. 事件点：`sheet.open`（开单后、付代价前）／`cost.before`（每笔代价付之前）／
   `sheet.before`（代价付完、开始生效前）／`effect.before`（每段效果生效前）／
   `effect.after`（每段效果结算后）／`sheet.after`（整单结束）。
2. 对结算单的动词：改数值、拆分、追加、拦截、禁止、换掉单上的道纹、给人道纹。

哪个能力在哪个事件点做什么，全写在数据里（`listen`），引擎不认识任何具体能力。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from engine_v2.model import Character, Status
from engine_v2.sheet import CostItem, Effect, Sheet

MAX_FIRINGS = 64


@dataclass
class Listener:
    lid: str
    owner: Character
    on: str
    when: dict[str, Any]
    do: tuple[dict[str, Any], ...]
    cost: tuple[dict[str, Any], ...]
    choose: dict[str, Any] | None
    status: Status | None
    source: str


def ceil_share(total: int, parts: int) -> int:
    """每一份各自向上取整。"""
    if parts <= 0:
        return total
    return -(-total // parts)


class EventBus:
    def __init__(self, game: Any) -> None:
        self.game = game

    # ---- 收集 ----------------------------------------------------------
    def collect(self, event: str) -> list[Listener]:
        game = self.game
        ordered = [c for c in game.order if not c.is_dead]
        ordered += [c for c in game.characters if c not in ordered and not c.is_dead]
        out: list[Listener] = []
        for char in ordered:
            for status in char.statuses:
                if status.suspended:
                    continue
                for index, spec in enumerate(status.listeners):
                    if spec.get("on") != event:
                        continue
                    out.append(
                        Listener(
                            lid=f"{char.uid}:status{status.sid}:{index}",
                            owner=char,
                            on=event,
                            when=dict(spec.get("when", {})),
                            do=tuple(spec.get("do", ())),
                            cost=tuple(spec.get("cost", ())),
                            choose=spec.get("choose"),
                            status=status,
                            source=status.kind,
                        )
                    )
            for instance in char.abilities:
                if instance.disabled:
                    continue
                for index, spec in enumerate(game.registry.abilities[instance.key].listen):
                    if spec.get("on") != event:
                        continue
                    out.append(
                        Listener(
                            lid=f"{char.uid}:ability:{instance.key}:{index}",
                            owner=char,
                            on=event,
                            when=dict(spec.get("when", {})),
                            do=tuple(spec.get("do", ())),
                            cost=tuple(spec.get("cost", ())),
                            choose=spec.get("choose"),
                            status=None,
                            source=instance.key,
                        )
                    )
            for relic in char.relics:
                if not relic.usable:
                    continue
                for index, spec in enumerate(game.registry.relic(relic.key).listen):
                    if spec.get("on") != event:
                        continue
                    out.append(
                        Listener(
                            lid=f"{char.uid}:relic:{relic.key}:{index}",
                            owner=char,
                            on=event,
                            when=dict(spec.get("when", {})),
                            do=tuple(spec.get("do", ())),
                            cost=tuple(spec.get("cost", ())),
                            choose=spec.get("choose"),
                            status=None,
                            source=relic.key,
                        )
                    )
        return out

    # ---- 触发 ----------------------------------------------------------
    def fire(self, event: str, sheet: Sheet, ctx: dict[str, Any] | None = None) -> None:
        ctx = dict(ctx or {})
        ctx["event"] = event
        asked: set[tuple[str, Any, Any]] = set()
        for _ in range(MAX_FIRINGS):
            progressed = False
            for listener in self.collect(event):
                if not sheet.valid:
                    return
                effect = ctx.get("effect")
                item = ctx.get("item")
                mark = (
                    listener.lid,
                    getattr(effect, "eid", None),
                    getattr(item, "cid", None),
                )
                if mark in asked:
                    continue
                marker = self._marker(listener)
                if effect is not None and marker in effect.payload.get("done_listeners", ()):
                    continue
                if item is not None and marker in item.done_listeners:
                    continue
                if not self._conditions(listener, sheet, ctx):
                    continue
                asked.add(mark)
                choice = None
                if listener.choose:
                    options = self.game.choice_options(listener, sheet)
                    if not options:
                        continue
                    if self.game.policy is None:
                        continue
                    choice = self.game.policy(listener.owner, sheet, options)
                    if choice is None:
                        continue
                    if tuple(choice) not in options:
                        raise ValueError(
                            f"{listener.owner.name} 选的边不在候选里：{choice}"
                        )
                if self._apply(listener, sheet, ctx, choice):
                    progressed = True
            if not progressed:
                return
        raise RuntimeError("插手次数超过上限：检查数据里的 listen 是否互相触发")

    # ---- 条件 ----------------------------------------------------------
    @staticmethod
    def _marker(listener: Listener) -> str:
        """同一组对同一段效果只处理一次：标记用组号，不用某个成员的监听器编号。"""
        gid = listener.status.payload.get("gid") if listener.status else None
        return f"gid:{gid}" if gid is not None else listener.lid

    def _shares_group(self, listener: Listener, other: Character | None) -> bool:
        if listener.status is None or other is None:
            return False
        gid = listener.status.payload.get("gid")
        if gid is None:
            return False
        return any(ref.gid == gid for ref in other.groups)

    def _conditions(self, listener: Listener, sheet: Sheet, ctx: dict[str, Any]) -> bool:
        when = listener.when
        effect = ctx.get("effect")
        item = ctx.get("item")
        if "effect_kind" in when:
            kinds = when["effect_kind"]
            kinds = [kinds] if isinstance(kinds, str) else list(kinds)
            if effect is None or effect.kind not in kinds:
                return False
        if when.get("effect_target_is_owner") and (effect is None or effect.target is not listener.owner):
            return False
        if when.get("effect_amount_positive") and (effect is None or effect.amount <= 0):
            return False
        if when.get("actor_is_owner") and sheet.actor is not listener.owner:
            return False
        if when.get("owner_not_turn_owner") and self.game.turn_owner is listener.owner:
            return False
        if when.get("listener_owner_is_not_sheet_actor") and listener.owner is sheet.actor:
            return False
        if when.get("effect_target_shares_group_with_owner") and not self._shares_group(
            listener, effect.target if effect else None
        ):
            return False
        if when.get("payer_shares_group_with_owner") and not self._shares_group(
            listener, item.payer if item else None
        ):
            return False
        return True

    def _action_conditions(self, when: dict[str, Any], listener: Listener, sheet: Sheet) -> bool:
        if when.get("listener_owner_is_not_sheet_actor") and listener.owner is sheet.actor:
            return False
        if when.get("actor_is_owner") and sheet.actor is not listener.owner:
            return False
        return True

    # ---- 动手 ----------------------------------------------------------
    def _pay(self, listener: Listener) -> bool:
        game = self.game
        for cost in listener.cost:
            resource = cost["resource"]
            amount = int(cost.get("amount", 1))
            if resource == "action":
                if listener.owner.actions < amount:
                    return False
                game.basic.spend_action(
                    listener.owner, who=listener.owner.name, what="插手代价"
                )
            elif resource == "relic":
                relic = game.relic_with_trait(listener.owner, cost.get("trait"))
                if relic is None or (relic.durability or 0) < amount:
                    return False
                game.basic.pay_relic(
                    listener.owner,
                    relic,
                    amount,
                    who=listener.owner.name,
                    what=f"{game.registry.relic(relic.key).name}耐久 -{amount}",
                )
            else:
                if listener.owner.get(resource) < amount:
                    return False
                game.basic.pay(
                    listener.owner, resource, amount,
                    who=listener.owner.name, what="插手代价",
                )
        return True

    def _apply(
        self,
        listener: Listener,
        sheet: Sheet,
        ctx: dict[str, Any],
        choice: tuple[str, str] | None,
    ) -> bool:
        if not self._pay(listener):
            return False
        sheet.interferences.append(
            {
                "listener": listener.lid,
                "owner": listener.owner.name,
                "event": ctx.get("event"),
                "choice": choice,
            }
        )
        applied = False
        for action in listener.do:
            if "when" in action and not self._action_conditions(action["when"], listener, sheet):
                continue
            applied = self._do(action, listener, sheet, ctx, choice) or applied
        return applied

    def _do(
        self,
        action: dict[str, Any],
        listener: Listener,
        sheet: Sheet,
        ctx: dict[str, Any],
        choice: tuple[str, str] | None,
    ) -> bool:
        game = self.game
        kind = action["action"]
        effect: Effect | None = ctx.get("effect")
        item: CostItem | None = ctx.get("item")

        if kind == "absorb":
            if effect is None or listener.status is None:
                return False
            field = action.get("field", "value")
            avail = listener.status.values.get(field, 0)
            used = min(avail, effect.amount)
            if used <= 0:
                return False
            game.basic.set_status_value(
                listener.owner, listener.status, field, avail - used,
                who=listener.owner.name, what="挡掉一部分",
            )
            game.emit(
                f"  插手（{listener.source}·吸收）：{listener.owner.name} 挡掉 {used}"
                f"（{field} {avail}→{avail - used}），本段 {effect.amount}→{effect.amount - used}"
            )
            effect.amount -= used
            effect.payload["absorbed"] = effect.payload.get("absorbed", 0) + used
            return True

        if kind == "split_effect":
            if effect is None:
                return False
            gid = listener.status.payload.get("gid") if listener.status else None
            members = game.group_members(gid) or [effect.target]
            if len(members) < 2:
                return False
            each = ceil_share(effect.amount, len(members))
            game.emit(
                f"  插手（{listener.source}·平分）：{effect.amount} 由 "
                + "、".join(m.name for m in members)
                + f" 各得 {each}（每一份各自向上取整）"
            )
            first = members[0]
            effect.target = first
            effect.amount = each
            done = tuple(effect.payload.get("done_listeners", ())) + (self._marker(listener),)
            effect.payload["done_listeners"] = done
            for member in members[1:]:
                game.spawn_effect(
                    sheet, kind=effect.kind, target=member, amount=each,
                    source=effect.source, payload={**effect.payload, "done_listeners": done},
                )
            return True

        if kind == "split_cost":
            if item is None or item.paid or item.skipped:
                return False
            if item.resource in set(action.get("exclude", ())):
                return False
            gid = listener.status.payload.get("gid") if listener.status else None
            members = game.group_members(gid) or [item.payer]
            if len(members) < 2:
                return False
            if item.payer not in members:
                return False
            each = ceil_share(item.amount, len(members))
            game.emit(
                f"  插手（{listener.source}·均摊）：{item.resource}{item.amount} 由 "
                + "、".join(m.name for m in members)
                + f" 各付 {each}（每一份各自向上取整；出手不摊）"
            )
            done = tuple(item.done_listeners) + (self._marker(listener),)
            item.payer = members[0]
            item.amount = each
            item.done_listeners = done
            for member in members[1:]:
                child = game.spawn_cost(
                    sheet, payer=member, resource=item.resource, amount=each,
                    trait=item.trait,
                )
                child.done_listeners = done
            return True

        if kind == "add_effect":
            target_ref = action.get("target", "sheet_actor")
            target = {
                "sheet_actor": sheet.actor,
                "listener_owner": listener.owner,
                "effect_target": effect.target if effect else None,
            }.get(target_ref)
            if target is None:
                return False
            amount = game.resolve_amount(action.get("amount"), sheet, ctx)
            if amount <= 0:
                return False
            game.emit(
                f"  插手（{listener.source}）：{listener.owner.name} 追加一段 "
                f"{action.get('kind', 'damage')} {amount} → {target.name}"
            )
            inherited = dict(effect.payload) if effect is not None else {}
            inherited["done_listeners"] = tuple(
                inherited.get("done_listeners", ())
            ) + (self._marker(listener),)
            game.spawn_effect(
                sheet, kind=action.get("kind", "damage"), target=target, amount=amount,
                source=action.get("action", "trigger"), payload=inherited,
            )
            return True

        if kind == "forbid":
            reason = action.get("reason", "被拦截")
            sheet.forbid(reason)
            game.emit(f"  插手（{listener.source}）：{reason} → 整张单无效")
            return True

        if kind == "replace_sheet_ability":
            if choice is None:
                return False
            new_spec = game.registry.spec_for_name(choice[1])
            sheet.original_ability = sheet.ability
            sheet.ability = new_spec
            game.emit(
                f"  插手（{listener.source}·{choice[0]}）：{listener.owner.name} 把"
                f"【{sheet.original_ability.name}】换成【{new_spec.name}】，"
                f"X={sheet.x} 与目标不变，不另付代价"
            )
            return True

        if kind == "grant_ability":
            if choice is None:
                return False
            new_spec = game.registry.spec_for_name(choice[1])
            if listener.owner.has_ability(new_spec.key):
                return False
            if game.acquired_count(listener.owner) >= game.page_limit:
                game.emit(
                    f"  {listener.owner.name} 的页满了：放弃新道纹或自选一张替换，"
                    "引擎不代选（先按放弃处理）。"
                )
                return True
            game.basic.grant_ability(
                listener.owner, new_spec.key, "acquired",
                who=listener.owner.name, what="残韵学会新道纹",
            )
            game.emit(f"  学会：{listener.owner.name} 获得【{new_spec.name}】")
            return True

        if kind == "replace_daowen":
            if choice is None:
                return False
            new_spec = game.registry.spec_for_name(choice[1])
            holder_name = action.get("target", "sheet_actor")
            holder = sheet.actor if holder_name == "sheet_actor" else listener.owner
            old = sheet.original_ability or sheet.ability
            if holder.has_ability(old.key):
                game.basic.remove_ability(
                    holder, old.key, who=listener.owner.name, what="残韵永久替换"
                )
            if not holder.has_ability(new_spec.key):
                game.basic.grant_ability(
                    holder, new_spec.key, "acquired",
                    who=listener.owner.name, what="残韵永久替换",
                )
            game.emit(
                f"  替换：{holder.name} 的【{old.name}】永久变成【{new_spec.name}】"
            )
            return True

        raise ValueError(f"没实现的插手动作：{kind}")
