"""事件与监听器。

引擎只提供两样东西：
1. 事件点：结算单上的窗口（`sheet.open` / `cost.before` / `sheet.before` /
   `effect.before` / `damage.adjust` / `effect.after` / `sheet.after`），以及不是道纹引起的那些时机
   （`round.begin` / `round.end` / `turn.begin` / `turn.end` / `enemy.turn.end` /
   `hp.zero` / `enter` / `leave` / `status.gain` / `status.expire`）。
2. 对结算单的动词：改数值、拆分、追加、拦截、禁止、换掉单上的道纹、给人道纹。

两条硬口径：
- 效果记来源：`add_effect` 造出来的效果，来源＝触发者（不是原单的发动者）。
- 同一条监听在一次原始结算里最多“触发”一次（只约束会产生新效果的那种监听），
  互相反弹才不会自己弹自己。

哪个能力在哪个事件点做什么，全写在数据里（`listen`），引擎不认识任何具体能力。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from engine_v2.arithmetic import ceil_div
from engine_v2.model import Character, RelicInstance, Status
from engine_v2.numeric import own_relic_op
from engine_v2.registry import ORDERED_EVENTS
from engine_v2.sheet import CostItem, Effect, Sheet
from engine_v2.targeting import OP_TARGETS, recipients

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
    relic: RelicInstance | None = None
    every: int | None = None
    batch_crossings: bool = False
    auto_wear: bool = True
    priority: int = 0
    owner_relic_window: tuple[str, str, int] | None = None


def ceil_share(total: int, parts: int) -> int:
    """每一份各自向上取整。"""
    if parts <= 0:
        return total
    return ceil_div(total, parts)


class EventBus:
    def __init__(self, game: Any) -> None:
        self.game = game
        self.hp_loss_totals: dict[str, int] = {}

    # ---- 收集 ----------------------------------------------------------
    DEAD_MAY_LISTEN = frozenset({"hp.zero", "leave"})

    def collect(self, event: str) -> list[Listener]:
        game = self.game
        allow_dead = event in self.DEAD_MAY_LISTEN
        ordered = [c for c in dict.fromkeys(game.order) if allow_dead or not c.is_dead]
        ordered += [
            c for c in game.characters
            if c not in ordered and (allow_dead or not c.is_dead)
        ]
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
                            every=spec.get("every"),
                            batch_crossings=spec.get("batch_crossings", False),
                            status=status,
                            source=status.kind, priority=spec.get("priority", 0),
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
                            every=spec.get("every"),
                            batch_crossings=spec.get("batch_crossings", False),
                            status=None,
                            source=instance.key, priority=spec.get("priority", 0),
                        )
                    )
            for relic in char.relics:
                if not game.relic_passive(char, relic):
                    continue
                for index, spec in enumerate(game.registry.relic(relic.key).listen):
                    if spec.get("on") != event:
                        continue
                    out.append(
                        Listener(
                            lid=f"{char.uid}:relic:{relic.pickup_seq}:{index}",
                            owner=char,
                            on=event,
                            when=dict(spec.get("when", {})),
                            do=tuple(spec.get("do", ())),
                            cost=tuple(spec.get("cost", ())),
                            choose=spec.get("choose"),
                            every=spec.get("every"),
                            batch_crossings=spec.get("batch_crossings", False),
                            status=None,
                            source=relic.key, priority=spec.get("priority", 0),
                            relic=relic,
                            auto_wear=spec.get("auto_wear", not any(
                                op["op"] == "add_durability" and own_relic_op(op)
                                for action in spec.get("do", ()) if action["action"] == "run_ops"
                                for op in action.get("ops", ())
                            )),
                            owner_relic_window=(char.uid, relic.key, index) if spec.get("once_per_owner") else None,
                        )
                    )
        if event in ORDERED_EVENTS:
            out.sort(key=lambda listener: listener.priority)
        return out

    # ---- 触发 ----------------------------------------------------------
    def fire(self, event: str, sheet: Sheet, ctx: dict[str, Any] | None = None) -> None:
        ctx = dict(ctx or {})
        ctx["event"] = event
        self.game.declarations.on_event(event, sheet, ctx)
        asked: set[tuple[str, Any, Any]] = set()
        settled_relics: set[tuple[tuple[str, str, int], Any, Any]] = set()
        for _ in range(MAX_FIRINGS):
            progressed = False
            for listener in self.collect(event):
                if not self.game.cycles.receives(listener.owner, event, ctx):
                    continue
                if not sheet.valid:
                    return
                if not listener.owner.present and listener.owner is not ctx.get("subject"):
                    continue
                if event in {"damage.applied", "damage.after"} and not self.game.special.effect_target_available(listener.owner):
                    continue
                if listener.relic is not None and not self.game.relic_passive(listener.owner, listener.relic):
                    continue
                effect = ctx.get("effect")
                item = ctx.get("item")
                mark = (
                    listener.lid,
                    getattr(effect, "eid", None),
                    getattr(item, "cid", None),
                )
                relic_window = ((listener.owner_relic_window, mark[1], mark[2])
                                if listener.owner_relic_window is not None else None)
                if mark in asked or (relic_window is not None and relic_window in settled_relics):
                    continue
                marker = self._marker(listener)
                if effect is not None and marker in effect.payload.get("done_listeners", ()):
                    continue
                if item is not None and marker in item.done_listeners:
                    continue
                if event == "enemy.turn.end" and not self._is_enemy_turn(listener, ctx):
                    continue
                if not self._conditions(listener, sheet, ctx):
                    continue
                if self._triggers(listener) and listener.lid in sheet.triggered:
                    continue
                asked.add(mark)
                count = self._hp_loss_crossings(listener, ctx) if listener.every is not None else 1
                if not count:
                    continue
                call_ctx = {**ctx, "crossings": count} if listener.batch_crossings else ctx
                for _ in range(1 if listener.batch_crossings else count):
                    if not sheet.valid:
                        return
                    if listener.relic is not None and not self.game.relic_passive(listener.owner, listener.relic):
                        break
                    if self._attempt(listener, sheet, call_ctx):
                        if relic_window is not None:
                            settled_relics.add(relic_window)
                        progressed = True
            if not progressed:
                return
        raise RuntimeError("插手次数超过上限：检查数据里的 listen 是否互相触发")

    def _hp_loss_crossings(self, listener: Listener, ctx: dict[str, Any]) -> int:
        amount = ctx.get("actual", 0)
        every = listener.every
        if every is None or ctx.get("subject") is not listener.owner or amount <= 0:
            return 0
        before, after = self.game.basic.advance_loss_total(
            self.hp_loss_totals, listener.lid, listener.owner, amount, restorable=ctx.get("restorable", True),
        )
        count = after // every - before // every
        self.game.emit(f"  累计失血（{listener.source}·{listener.owner.name}）：{before}→{after}，"
                       f"每 {every} 点 1 次，本笔 {count} 次（余 {after % every}）")
        return count

    def _attempt(self, listener: Listener, sheet: Sheet, ctx: dict[str, Any]) -> bool:
        choice = None
        if listener.choose:
            options = self.game.choice_options(listener, sheet)
            if not options or self.game.policy is None:
                return False
            choice = self.game.policy(listener.owner, sheet, options)
            if choice is None:
                return False
            if tuple(choice) not in options:
                raise ValueError(f"{listener.owner.name} 选的边不在候选里：{choice}")
        return self._apply(listener, sheet, ctx, choice)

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

    def _is_enemy_turn(self, listener: Listener, ctx: dict[str, Any]) -> bool:
        """敌回终＝敌对的单个角色行动完毕。"""
        actor = ctx.get("actor")
        if actor is None or actor is listener.owner:
            return False
        return self.game.is_enemy(listener.owner, actor)

    @staticmethod
    def _triggers(listener: Listener) -> bool:
        """会产生新效果的那种监听：一次原始结算里只准触发一次。"""
        return any(action.get("action") in {"add_effect", "run_ops"} for action in listener.do)

    def _conditions(self, listener: Listener, sheet: Sheet, ctx: dict[str, Any]) -> bool:
        when = listener.when
        effect = ctx.get("effect")
        item = ctx.get("item")
        actor = ctx.get("actor") or sheet.actor
        if when.get("local_cycle") and ctx.get("cycle_owner") is None:
            return False
        declaration = ctx.get("declaration")
        if "declaration_key" in when and (declaration is None or declaration.spec.key != when["declaration_key"]):
            return False
        if "declaration_verdict" in when and (declaration is None or declaration.verdict is not when["declaration_verdict"]):
            return False
        if "effect_kind" in when:
            kinds = when["effect_kind"]
            kinds = [kinds] if isinstance(kinds, str) else list(kinds)
            if effect is None or effect.kind not in kinds:
                return False
        if when.get("effect_target_is_owner") and (effect is None or effect.target is not listener.owner):
            return False
        if when.get("effect_amount_positive") and (effect is None or effect.amount <= 0):
            return False
        if "damage_source_is_owner" in when and ((ctx.get("damage_source_uid") == listener.owner.uid)
                                                 != when["damage_source_is_owner"]):
            return False
        if (flag := when.get("owner_without_flag")) and listener.owner.status_flag(flag):
            return False
        if when.get("actor_is_owner") and actor is not listener.owner:
            return False
        if when.get("actor_is_enemy") and (actor is None or not self.game.is_enemy(listener.owner, actor)):
            return False
        if when.get("actor_is_not_owner") and actor is listener.owner:
            return False
        if when.get("subject_is_owner") and ctx.get("subject") is not listener.owner:
            return False
        if "subject_representative_is_owner" in when:
            subject, book = ctx.get("subject"), self.game.book_owner
            representative = book if subject is not None and book is not None and not self.game.is_enemy(book, subject) else subject
            if (representative is listener.owner) != when["subject_representative_is_owner"]:
                return False
        if when.get("status_is_own") and ctx.get("status") is not listener.status:
            return False
        if when.get("owner_is_reincarnator") and not self.game.is_reincarnator(listener.owner):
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
        if "nominal_payer_is_owner" in when and (
                item is None or (item.nominal_payer is listener.owner) != when["nominal_payer_is_owner"]):
            return False
        if "payer_is_owner" in when and (
            item is None or (item.payer is listener.owner) != bool(when["payer_is_owner"])
        ):
            return False
        return True

    def _action_conditions(
        self,
        when: dict[str, Any],
        listener: Listener,
        sheet: Sheet,
        ctx: dict[str, Any],
    ) -> bool:
        actor = ctx.get("actor") or sheet.actor
        if when.get("listener_owner_is_not_sheet_actor") and listener.owner is sheet.actor:
            return False
        if when.get("actor_is_owner") and actor is not listener.owner:
            return False
        if when.get("actor_is_enemy") and (
            actor is None or not self.game.is_enemy(listener.owner, actor)
        ):
            return False
        if when.get("actor_is_not_owner") and actor is listener.owner:
            return False
        if when.get("subject_is_owner") and ctx.get("subject") is not listener.owner:
            return False
        if when.get("status_is_own") and ctx.get("status") is not listener.status:
            return False
        return True

    def _effect_targets(
        self,
        ref: str,
        listener: Listener,
        sheet: Sheet,
        ctx: dict[str, Any],
    ) -> list[Character]:
        """追加效果打到谁身上。引擎只认这几种说法，具体用哪个写在数据里。"""
        effect: Effect | None = ctx.get("effect")
        game = self.game
        if ref in OP_TARGETS:
            return recipients(game, ref, listener.owner, sheet.targets_for_scope(ref, ctx.get("targets")))
        one = {
            "sheet_actor": sheet.actor,
            "listener_owner": listener.owner,
            "effect_target": effect.target if effect is not None else None,
            "effect_source": game.by_uid(effect.source_uid) if effect is not None else None,
            "event_actor": ctx.get("actor"),
            "subject": ctx.get("subject"),
        }.get(ref)
        if one is None:
            return []
        return [one]

    # ---- 动手 ----------------------------------------------------------
    def _pay(self, listener: Listener, sheet: Sheet, ctx: dict[str, Any]) -> bool:
        """插手的代价也变成单上的代价项：一样能被均摊、一样进账本。"""
        game = self.game
        start = len(sheet.costs)
        for cost in listener.cost:
            game.spawn_cost(
                sheet,
                payer=listener.owner,
                resource=cost["resource"],
                amount=game.resolve_amount(cost.get("amount", 1), sheet,
                                           {**ctx, "status": listener.status or ctx.get("status"), "listener": listener},
                                           target=listener.owner),
                trait=cost.get("trait"),
                relic=listener.relic if cost["resource"] == "relic" and not cost.get("trait") else None,
                passive=listener.relic is not None,
            )
        return game.pay_cost_items(sheet, start)

    def _apply(
        self,
        listener: Listener,
        sheet: Sheet,
        ctx: dict[str, Any],
        choice: tuple[str, str] | None,
    ) -> bool:
        if not self._pay(listener, sheet, ctx):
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
            if "when" in action and not self._action_conditions(
                action["when"], listener, sheet, ctx
            ):
                continue
            applied = self._do(action, listener, sheet, ctx, choice) or applied
        relic = listener.relic
        if (applied and relic is not None and listener.auto_wear and relic.durability != 0
                and relic in listener.owner.relics and all(cost["resource"] != "relic" for cost in listener.cost)):
            self.game.basic.pay_relic(listener.owner, relic, 1, who=listener.owner.name,
                                      what="被动触发：遗物耐久", passive=True)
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

        if kind == "invoke_ability":
            return game._invoke_triggered_ability(sheet, listener.owner, action["key"], action["up_to"])

        if kind == "adjust_damage":
            # 窗口只由正的格挡剩余开启，内部规则则继续读取上一步的值（包括 0）。
            if effect is None or effect.kind != "damage":
                return False
            delta = game.resolve_amount(action["amount"], sheet,
                                        {**ctx, "status": listener.status, "listener": listener}, target=listener.owner)
            before = effect.amount
            effect.amount = max(0, before + delta)
            if effect.amount != before:
                game.emit(f"  伤害修正（{listener.source}）：{before}→{effect.amount}")
            return effect.amount != before

        if kind == "absorb":
            if effect is None or effect.kind != "damage" or listener.status is None:
                return False
            if effect.payload.get("pierce") or effect.payload.get("source_pierce"):
                return False          # 穿透：伤害无视格挡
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
            totals = effect.shield_absorptions
            totals[listener.owner] = totals.get(listener.owner, 0) + used
            return True

        if kind == "absorb_hit":
            # 正文词条（每层抵一次任意大小的伤害，0 伤害也消耗；持续∞）——数据层监听器
            if (effect is None or listener.status is None or effect.kind != "damage"
                    or effect.payload.get("hit_cancelled")):
                return False
            field = action.get("field", "layers")
            layers = listener.status.values.get(field, 0)
            if layers < 1:
                return False
            game.basic.set_status_value(
                listener.owner, listener.status, field, layers - 1,
                who=listener.owner.name, what="每层抵消 1 次任意大小的伤害",
            )
            game.emit(
                f"  插手（{listener.source}·抵消）：消耗 1 层抵消本段伤害 {effect.amount}"
                f"（{field} {layers}→{layers - 1}）"
            )
            effect.payload["absorbed"] = effect.payload.get("absorbed", 0) + effect.amount
            effect.amount = 0
            effect.payload["hit_cancelled"] = True
            if action.get("remove_empty") and layers == 1:
                game.end_status(listener.status, reason="层数用尽")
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
                    source=effect.source, source_uid=effect.source_uid,
                    payload={**effect.payload, "done_listeners": done},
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
                child.clamp = item.clamp
                child.echoed = item.echoed
            return True

        if kind == "blood_pact":
            # 正文（代价·同担倍付）：你支付资源时，目标额外支付 X 倍相同资源，
            # 按你的名义支付量（item.nominal）计算，不是代付。
            after = ctx["event"] == "cost.after"
            if item is None or item.echoed or item.paid != after or item.skipped:
                return False
            if (item.resource not in {"hp", "mana", "blood_limit", "mana_limit", "points", "fake_points"}
                    or item.resource in action.get("exclude", ())):
                return False
            multiple = game.resolve_amount(action.get("multiple", 1), sheet,
                                           {**ctx, "status": listener.status,
                                            "listener": listener, "owner": listener.owner})
            extra = item.nominal * multiple
            if extra <= 0:
                return False
            linked = listener.status.payload.get("linked_payer") if listener.status else None
            target = game.by_uid(linked) if linked is not None else listener.owner
            if target is None or not target.alive or not target.present:
                return False
            payer = item.nominal_payer or item.payer
            pact = game.spawn_cost(
                sheet, payer=target, resource=item.resource, amount=extra,
                trait=item.trait, note=f"同担倍付：{payer.name} 的名义支付量×{multiple}",
            )
            # 新支付可分摊，但派生支付不能再产生同担回声。
            pact.echoed = True
            pact.clamp = True             # 不足扣至 0（生命不足正常命零）
            game.emit(
                f"  插手（{listener.source}·同担倍付）：{target.name} 额外支付 "
                f"{item.resource}×{multiple}＝{extra}（按 {payer.name} 的名义支付量"
                f"{item.nominal} 算，不足扣至 0、生命不足正常命零）"
            )
            return True

        if kind == "run_ops":
            consume = action.get("consume_overheal", False)
            if consume and ctx.get("overheal_remaining", 0) <= 0:
                return False
            sheet.triggered.add(listener.lid)
            applied = game.run_listener_ops(sheet, listener, action.get("ops", []), ctx)
            if consume and applied:
                ctx["overheal_remaining"] = 0
            return applied

        if kind == "add_effect":
            targets = self._effect_targets(action.get("target", "selected"), listener, sheet, ctx)
            if not targets:
                return False
            amount_ctx = {**ctx, "status": listener.status or ctx.get("status"),
                          "listener": listener, "owner": listener.owner}
            inherited = dict(effect.payload) if effect is not None else {}
            # 独立来源不沿用旧段的吸收、占选、取消与来源修正。
            for field in ("damage_prepared", "source_pierce", "absorbed", "hit_cancelled", "select_hit"):
                inherited.pop(field, None)
            inherited["done_listeners"] = tuple(
                inherited.get("done_listeners", ())
            ) + (self._marker(listener),)
            applied = False
            for target in targets:
                amount = game.resolve_amount(action.get("amount"), sheet, amount_ctx, target=target)
                if amount <= 0:
                    continue
                applied = True
                game.emit(
                    f"  插手（{listener.source}）：{listener.owner.name} 追加一段 "
                    f"{action.get('kind', 'damage')} {amount} → {target.name}"
                    f"（来源＝{listener.owner.name}）"
                )
                game.spawn_effect(
                    sheet, kind=action.get("kind", "damage"), target=target, amount=amount,
                    source=listener.source, source_uid=listener.owner.uid, payload=dict(inherited),
                    uses_selected_target=action.get("target", "selected") == "selected",
                )
            if applied:
                sheet.triggered.add(listener.lid)
            return applied

        if kind == "forbid":
            reason = action.get("reason", "被拦截")
            sheet.forbid(reason)
            game.emit(f"  插手（{listener.source}）：{reason} → 整张单无效")
            return True

        if kind == "replace_sheet_ability":
            if choice is None:
                return False
            new_spec = game.registry.spec_for_name(choice[1])
            if sheet.original_ability is None:
                # 保存最初通过静态校验的限制，不改变连续残韵的留痕与换卡规则。
                sheet.target_conditions += sheet.ability.target.conditions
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
            owner = listener.owner
            if owner.has_ability(new_spec.key) or new_spec.key in owner.forgotten:
                return False
            origin = game.ability_origin(new_spec)
            if origin == "acquired" and not game.has_free_page(owner):
                # 自用的空页条件在选择边时已检查；这里的选择属于对他人插入后的额外获得。
                if owner is sheet.actor:
                    return False
                reply = sheet.submitted_choice("resonance_overflow", owner.uid)
                if reply == {"action": "decline"}:
                    game.emit(f"  {owner.name} 提交放弃额外获得【{new_spec.name}】")
                    return False
                if (isinstance(reply, dict) and set(reply) == {"action", "ability"}
                        and reply["action"] == "replace" and isinstance(reply["ability"], str)):
                    replacing = owner.ability(reply["ability"])
                else:
                    replacing = None
                if replacing is None or not replacing.uses_page:
                    game.emit(f"  {owner.name} 的额外获得保留原页：请明确放弃或指定自身后天道纹")
                    return False
                game.basic.remove_ability(owner, replacing.key, who=owner.name, what="残韵自选腾页")
            game.basic.grant_ability(owner, new_spec.key, origin, who=owner.name, what="残韵学会新道纹")
            game.emit(f"  学会：{owner.name} 获得【{new_spec.name}】")
            return True

        if kind == "replace_daowen":
            if choice is None:
                return False
            new_spec = game.registry.spec_for_name(choice[1])
            holder_name = action.get("target", "sheet_actor")
            holder = sheet.actor if holder_name == "sheet_actor" else listener.owner
            old = sheet.original_ability or sheet.ability
            return game.transfers.replace_card(holder, old.key, new_spec, who=listener.owner.name,
                                               what="残韵永久替换", inherit=True)

        raise ValueError(f"没实现的插手动作：{kind}")
