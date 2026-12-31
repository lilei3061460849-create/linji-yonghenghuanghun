"""动作执行：把数据里的 op 变成对格子的基本动作。

引擎只认这些动词，参数全在数据里。结构性动作（造状态、建组、改种族、
搬状态、停用）在“执行”阶段跑；伤害／回复会先变成结算单上的效果项，
交给监听器改，再落地。
"""
from __future__ import annotations

from typing import Any

from engine_v2.cost_layers import apply_reshape, chosen_resource, transfer_payment
from engine_v2.expressions import eval_expr, expression_names
from engine_v2.model import Character
from engine_v2.numeric import CHARACTER_VALUES, RELIC_VALUES, ValueLink, own_relic_op
from engine_v2.registry import SINGLE_TARGET_OPS
from engine_v2.relics import CONTROL_OPS
from engine_v2.targeting import recipients


HP_EFFECTS = {"gain_hp": "heal", "lose_hp": "damage", "lose_hp_direct": "loss", "shift_hp_to": None}


def _acting_relic(sheet: Any, ctx: dict[str, Any]) -> Any:
    listener = ctx.get("listener")
    return listener.relic if listener is not None else getattr(sheet, "relic", None)


def resolve_amount(spec: Any, game: Any, sheet: Any, ctx: dict[str, Any],
                   *, target: Character | None = None) -> int:
    """表达式中的角色数值来自本步对象；没有对象的单据数值才读归属角色。"""
    actor = target or ctx.get("owner") or getattr(sheet, "actor", None)
    expr = spec
    variables: dict[str, int] = {}
    if isinstance(spec, dict):
        if "event" in spec:
            return game.registry.special_events[spec["event"]][spec["field"]]
        if "ref" in spec:
            variables["A"] = _ref_value(spec["ref"], ctx)
        expr = spec.get("expr", "A" if "ref" in spec else "0")
    if expr is None:
        return 0
    names = expression_names(expr)
    if actor is not None:
        variables.update((name, actor.get(name)) for name in (names & CHARACTER_VALUES) - {"panel_points"})
        if "panel_points" in names:
            variables["panel_points"] = game.basic.panel_cost(actor, include_fake=True)
    if "round_no" in names:
        variables["round_no"] = game.round_no
    relic = _acting_relic(sheet, ctx)
    if relic is not None and "durability" in names:
        variables["durability"] = relic.remaining_uses or 0
    x = getattr(sheet, "x", 0) if sheet is not None else int(ctx.get("x", 0))
    return eval_expr(expr, x, variables)


def reads_live_value(spec: Any) -> bool:
    if isinstance(spec, dict):
        spec = spec.get("expr")
    return spec is not None and bool(expression_names(spec) & (CHARACTER_VALUES | RELIC_VALUES))


def _ref_value(ref: str, ctx: dict[str, Any]) -> int:
    effect = ctx.get("effect")
    if ref == "effect.amount" and effect is not None:
        return int(effect.amount)
    if ref.startswith("event."):
        return int(ctx.get(ref.removeprefix("event."), 0))
    if ref.startswith("status.values."):
        status = ctx.get("status")
        if status is not None:
            return int(status.values.get(ref.split(".", 2)[2], 0))
    return 0


def run_ops(game: Any, sheet: Any, ops: Any, ctx: dict[str, Any]) -> None:
    for op in ops or ():
        run_op(game, sheet, op, ctx)


def _sheet_source_key(sheet: Any) -> str | None:
    ability = getattr(sheet, "ability", None) if sheet is not None else None
    return ability.key if ability is not None else None


def op_targets(game: Any, sheet: Any, op: dict[str, Any], ctx: dict[str, Any]) -> list:
    actor = getattr(sheet, "actor", None)
    selected = ctx.get("targets", sheet.targets if sheet is not None else [])
    owner = ctx.get("owner", actor)
    group = op.get("include_source_group")
    if group is not None and selected and owner is not None:
        selected = [*selected, *(char for char in game.characters if char is not owner and any(
            status.payload.get("group") == group and status.payload.get("group_source_uid") == owner.uid
            for status in char.active_statuses()
        ))]
    # 到期事件仍能在离场的原持有者上清账；全场选择始终使用当前在场名单。
    return recipients(game, op.get("target", "self" if own_relic_op(op) else "selected"),
                      owner, selected,
                      filter_selected=getattr(sheet, "kind", None) != "event" or "listener" in ctx)


def choose_payment_resource(sheet: Any, op: dict[str, Any]) -> str:
    choice = sheet.submitted_choice("payment", "resource")
    if choice is None:
        choice = op["default_payment"]
    if not isinstance(choice, str) or choice not in op["payment_options"]:
        raise ValueError("所选支付方式不合法")
    return choice


def select_statuses(sheet: Any, target: Character, *, finite_only: bool) -> list:
    """提交持有者当前状态实例编号，数量及候选在支付前检查。"""
    candidates = {s.sid: s for s in target.active_statuses() if not finite_only or (s.remains or 0) > 0}
    raw = sheet.submitted_choice("statuses", target.uid)
    if raw is None:
        if finite_only and len(candidates) != 1:
            raise ValueError("须明确选择一种可延长的有限持续状态")
        return list(candidates.values())
    if (not isinstance(raw, list) or not raw or any(type(sid) is not int or sid not in candidates for sid in raw)
            or len(set(raw)) != len(raw) or (finite_only and len(raw) != 1)):
        raise ValueError("所选状态数量错误、重复或不在有效候选中")
    return [candidates[sid] for sid in raw]


def run_op(game: Any, sheet: Any, op: dict[str, Any], ctx: dict[str, Any], *, targets: list | None = None) -> None:
    kind = op["op"]
    x = getattr(sheet, "x", 0) if sheet is not None else int(ctx.get("x", 0))
    actor = getattr(sheet, "actor", None) if sheet is not None else None
    who = ctx.get("who") or (actor.name if actor is not None else "世界")
    def value(key: str, target: Character, default: Any = None) -> int:
        return resolve_amount(op.get(key, default), game, sheet, ctx, target=target)

    def remains(target: Character) -> int | None:
        spec = op.get("remains")
        return None if spec is None or spec == "inf" else value("remains", target)

    if targets is None:
        targets = op_targets(game, sheet, op, ctx)
    if kind in SINGLE_TARGET_OPS and len(targets) != 1:
        # 过滤后的空集不偷换成原选择；残韵等改单也不能使单目标动词静默截断。
        if targets:
            sheet.forbid(f"{kind} 需要固定 1 名角色目标")
        return

    if kind in HP_EFFECTS:
        for target in targets:
            amount = (max(op.get("minimum", 0), value("to", target)) - target.hp
                      if kind == "shift_hp_to" else value("amount", target))
            what = f"{op.get('note', '到期结算')}{amount}"
            if kind == "gain_hp" or (kind == "shift_hp_to" and amount > 0):
                params = op.get("effect_payload", {})
                game.apply_heal(target, amount, who=who, what=what, threshold_factor=params.get("threshold_factor", 1),
                                excluded=params.get("exclude_heal_threshold", False))
            else:
                delta = amount if kind == "shift_hp_to" else -amount
                game.basic.change_hp(target, delta, who=who, what=what, source_uid=ctx.get("source_uid", actor.uid if actor is not None else None))
                game.emit(f"  结算：{target.name} 命 {target.hp}")
        return

    if kind == "align_vitals":
        origin = ctx.get("owner", actor)
        if op.get("from") == "status_source":
            status = ctx.get("status")
            origin = game.by_uid(status.payload.get("source_uid")) if status is not None else None
        for target in dict.fromkeys(targets):
            if op.get("from"):
                if origin is None or origin is target or not game.special.effect_target_available(origin):
                    continue
                hp, blood = origin.hp, origin.blood_limit
            else:
                hp = value("hp", target) if "hp" in op else None
                blood = value("blood_limit", target) if "blood_limit" in op else None
            if game.special.effect_target_available(target):
                game.basic.align_vitals(target, hp=hp, blood_limit=blood, who=who, what=sheet.title())
        return

    if kind == "execute_at_hp_threshold":
        pending = [target for target in dict.fromkeys(targets) if target.hp <= value("at_most", target)]
        for target in pending:
            if game.special.effect_target_available(target):
                game.die(target, reason=sheet.title(), killer_uid=ctx.get("source_uid"), check_end=False)
        if pending:
            game.check_battle_end()
        return

    if kind == "merge_creations":
        if targets != sheet.targets:
            game.emit("  合并所选目标已变动，本步结束")
            return
        try:
            game.creations.check_merge(targets)
        except ValueError as exc:
            game.emit(f"  合并中止：{exc}")
            return
        game.creations.merge(targets, who=who, what=sheet.title())
        return

    if kind == "edit_held_abilities":
        for target in dict.fromkeys(targets):
            game.transfers.edit_held(sheet, target, op["mode"])
        return

    if kind == "transfer_abilities":
        try:
            source, dest, keys = game.transfers.select(sheet, targets, recipient_domain=op["recipient_domain"])
        except ValueError as exc:
            sheet.forbid(str(exc))
            return
        game.transfers.transfer(sheet, source, dest, keys,
                                remains=remains(source),
                                on_expire=tuple(op.get("on_expire", ())))
        return

    if kind == "return_ability":
        game.transfers.release(ctx["status"])
        return

    if kind == "record_corpses":
        for target in targets:
            game.corpses.record_template(target, count=value("count", target), who=who, what=sheet.title())
        return

    if kind == "admit_creations":
        count, blood, mana = game.creations.plan(sheet, op)
        if op.get("from_corpses"):
            for corpse in sheet.corpse_targets:
                if game.corpses.claim(corpse, who=who, what=sheet.title()):
                    game.creations.spawn(actor, blood_limit=blood, mana_limit=mana,
                                         name=corpse.name + op.get("name_suffix", ""))
        else:
            for _ in range(count):
                game.creations.spawn(actor, blood_limit=blood, mana_limit=mana)
        return

    if kind == "set_role_count":
        for target in dict.fromkeys(targets):
            game.basic.set_cell(target, "role_count", max(1, value("amount", target)), who=who, what="设定角色份数")
        return

    if kind in {"add_durability", "destroy_relics", "reset_relic_durability"}:
        operator = ctx.get("owner") or actor
        for target in dict.fromkeys(targets):
            if kind == "add_durability" and own_relic_op(op):
                relics = [_acting_relic(sheet, ctx)]
            elif kind == "reset_relic_durability":
                try:
                    relics = game.relics.selected(sheet, kind, target)
                except ValueError as exc:
                    sheet.forbid(str(exc))
                    return
            else:
                relics = game.relics.finite_items(operator, target)
            for relic in relics:
                if kind == "add_durability":
                    game.basic.change_relic_durability(target, relic, value("amount", target), who=who,
                                                       what=op.get("note", "改变遗物耐久"),
                                                       passive=own_relic_op(op) and ctx.get("listener") is not None,
                                                       operator=operator)
                elif kind == "reset_relic_durability":
                    low = max(0, value("min", target))
                    high = max(low, value("max", target))
                    rolled = game.basic.random_int(low, high, who=who, what="抽取遗物耐久")
                    game.basic.reset_relic_durability(target, relic, rolled, who=who, what="重置遗物耐久与上限")
                elif relic.durability <= value("at_most", target):
                    game.relics.destroy(operator, target, relic, who=who, what="销毁遗物")
        return

    if kind in {"follow_value", "unfollow_value"}:
        relic = _acting_relic(sheet, ctx) if own_relic_op(op) else None
        field, link = op["field"], ValueLink.from_op(op, x, relic=relic)
        try:
            planned = {target: game.basic.plan_value_link(target, target.value_links, field, link)
                       for target in dict.fromkeys(targets)}
        except ValueError as exc:
            sheet.forbid(str(exc))
            return
        for target, links in planned.items():
            game.basic.apply_value_links(target, links, who=who)
        return

    if kind == "add_mutation":
        for target in targets:
            layers = value("amount", target)
            game.basic.change_mutation(target, layers, who=who, what=f"异变 {layers:+d}")
        return

    if kind == "random_pool":
        owner = ctx.get("owner") or actor
        held: set[str] = set()
        if op.get("exclude_held"):
            if owner is None:
                raise ValueError("持有条件需要一个池的归属角色")
            if op["exclude_held"] == "abilities":
                held = {instance.key for instance in owner.abilities} | set(owner.forgotten)
            elif op["exclude_held"] == "relics":
                held = {instance.key for instance in owner.relics}
        key = op["key"]
        picks = game.basic.random_pool(op["pool"], who=owner.name if owner else who, what=key,
                                       count=op.get("count", 1), eligible=lambda value: value not in held)
        game.basic.record_pool_offer(sheet, key, tuple(picks), who=who)
        return

    if kind == "queue_rerolls":
        game.basic.change_reroll_credits(op["amount"], who=who, what="登记后续随机重投")
        return

    if kind == "offer_discovery":
        for target in dict.fromkeys(targets):
            if op["domain"] == "ability":
                game.discoveries.open_abilities(sheet, target, max(0, value("count", target)))
            else:
                game.discoveries.open_relics(sheet, target, op)
        return

    if kind == "invoke_ability":
        game.calls.execute(sheet, op, targets)
        return

    if kind == "delegate_selection":
        for target in dict.fromkeys(targets):
            game.controls.grant(target, sheet, op["scope"], value("amount", target))
        return

    if kind == "advance_character_cycle":
        for target in dict.fromkeys(targets):
            game.cycles.advance(target, value("amount", target))
        return

    if kind in {"suspend_presence", "advance_withdrawal"}:
        apply = game.mobility.delay if kind == "suspend_presence" else game.mobility.advance_withdrawal
        for target in dict.fromkeys(targets):
            apply(target, value("amount", target), who=who, what=sheet.title())
        return

    if kind == "reshape_cost_layers":
        for target in dict.fromkeys(targets):
            apply_reshape(game, sheet, target, mode=op["mode"], who=who)
        return

    if kind == "transfer_payment":
        resource = chosen_resource(sheet, op["default_payment"])
        for target in dict.fromkeys(targets):
            transfer_payment(game, sheet, target, resource, value("amount", target), who=who)
        return

    if kind == "random_cost":
        for target in targets:
            amount = value("amount", target)
            eligible = op.get("force_low_hp_redemption", False) and game.special.low_hp_monster(target)
            resource, = game.basic.random_pool(op["pool"], who=target.name, what=f"{sheet.title()} 随机代价")
            item = game.spawn_cost(sheet, payer=target, resource=resource, amount=amount)
            item.clamp = True
            # 只延迟该目标的救赎；归零和迷失按各自规则先结算。
            with game.special.defer_redemption(target):
                game.pay_cost_items(sheet, len(sheet.costs) - 1)
            if item.paid:
                game.special.check_redemption(target, force=eligible, source_uid=sheet.actor.uid)
        return

    if kind == "add_panel":
        field = op.get("field")
        if field not in {"blood_limit", "mana_limit"}:
            raise ValueError(f"add_panel 改的不是上限：{field}")
        for target in targets:
            delta = value("amount", target)
            game.basic.set_panel(
                target, field, target.get(field) + delta,
                who=who, what=f"{op.get('note', '改上限')} {delta:+d}",
                source_uid=sheet.actor.uid if sheet is not None else None,
            )
            game.emit(f"  结算：{target.name} {field} {target.get(field)}")
        return

    if kind == "surge_panel":
        # 超出上限型临时上限（正文「临时效果（超出上限型）」）：加上限＋记撤销；
        # 到期丢弃超出部分（remove_status 的 overflow_revoke 钩子），可选封顶豁免与覆盖标记
        field = op.get("field")
        if field not in {"blood_limit", "mana_limit"}:
            raise ValueError(f"surge_panel 改的不是上限：{field}")
        kind_name = op.get("kind", "超出上限")
        for target in targets:
            if field in target.value_links:
                game.emit(f"  {target.name} 的 {field} 正在跟随另一数值，本次不添加临时上限")
                continue
            before = target.get(field)
            delta, span = value("amount", target), remains(target)
            game.basic.set_panel(
                target, field, before + delta, who=who,
                what=f"{op.get('note', kind_name)} +{delta}", check_events=False,
            )
            applied = target.get(field) - before
            payload: dict = {"overflow_revoke": {field: applied}}
            if op.get("exempt_cap"):
                payload["exempt_cap"] = op["exempt_cap"]
            if op.get("override_kind"):
                payload["override_kind"] = op["override_kind"]
            game.basic.add_status(
                target, kind=kind_name, source_key=_sheet_source_key(sheet),
                remains=span, payload=payload, values={"boost": applied},
                who=who,
                what=f"{kind_name} 落地（持续{'∞' if span is None else span}）",
            )
            game.special.recheck(target, field)
            game.emit(f"  落地：{target.name} {field} +{applied}（到期丢弃超出部分）")
        return

    if kind == "clear_statuses":
        for target in dict.fromkeys(targets):
            for status in tuple(target.statuses):
                if status.remains is None or status.remains > 0:
                    game.end_status(status, reason="清除持续效果")
        return

    if kind == "remove_statuses" or (kind == "extend_status" and op.get("choose_status")):
        for target in dict.fromkeys(targets):
            picked = sheet.status_choices.get((kind, target.uid), ())
            by_id = {s.sid: s for s in target.active_statuses()}
            for sid in picked[:x] if kind == "remove_statuses" else picked:
                if (status := by_id.get(sid)) is None or status not in target.statuses:
                    continue  # 原实例已到期，不转扣同名新实例。
                if kind == "remove_statuses":
                    game.end_status(status, reason="移除持续效果")
                elif (status.remains or 0) > 0:
                    game.basic.set_status_field(target, status, "remains", status.remains + value("amount", target),
                                                who=who, what="延长所选状态")
        return

    if kind == "extend_status":
        # 回合数+X（正文：只加有限的持续时间，持续∞不适用）
        status_kind = op.get("status_kind")
        for target in targets:
            delta = value("amount", target)
            if delta <= 0:
                continue
            for status in target.statuses:
                if status.kind == status_kind and status.remains is not None:
                    game.basic.set_status_field(
                        target, status, "remains", status.remains + delta,
                        who=who, what=f"{op.get('note', '回合数+X')}：{status_kind} 持续 +{delta}",
                    )
                    game.emit(
                        f"  结算：{target.name} 的 {status_kind} 持续 "
                        f"{status.remains - delta}→{status.remains}"
                    )
        return

    if kind in {"add_resource", "lose_resource"}:
        resource = op["resource"]
        for target in targets:
            amount = value("amount", target)
            if amount <= 0:
                continue
            if kind == "lose_resource":
                if resource == "points":
                    fake = min(amount, target.fake_points)
                    game.basic.change_pool(target, "fake_points", -fake, who=who, what="假点优先失去")
                    amount -= fake
                amount = -min(amount, max(0, target.get(resource)))
            game.basic.change_pool(target, resource, amount, who=who, what=op.get("note", "资源变更"))
        return

    if kind == "add_status":
        origin = ctx.get("owner", actor)
        for target in targets:
            if op.get("exclude_source") and target is origin:
                continue
            span = remains(target)
            values = {name: resolve_amount(spec, game, sheet, ctx, target=target)
                      for name, spec in op.get("values", {}).items()}
            payload = dict(op.get("payload", {}))
            if payload.get("source_uid") == "@actor":
                payload["source_uid"] = origin.uid if origin is not None else None
            if payload.get("operator_uid") == "@actor":
                payload["operator_uid"] = ctx.get("source_uid")
            if op.get("payment_options"):
                payload["blocked_payment"] = choose_payment_resource(sheet, op)
            if payload.get("linked_payer") == "@selected":
                selected = ctx.get("targets", sheet.targets)
                if len(selected) != 1:
                    continue
                payload["linked_payer"] = selected[0].uid
            if payload.get("prev_race") == "@prev_race":
                payload["prev_race"] = ctx.get("prev_race", {}).get(target.uid)
            if payload.get("prev_relic") == "@prev_relic":
                payload["prev_relic"] = ctx.get("prev_relic", {}).get(target.uid)
            if op.get("replace_same_kind"):
                for status in tuple(target.statuses):
                    if status.kind == op["kind"]:
                        game.end_status(status, reason="同名状态刷新")
            game.basic.add_status(
                target,
                kind=op["kind"],
                source_key=op.get("source_key") or _sheet_source_key(sheet),
                remains=span,
                payload=payload,
                values=values,
                listeners=tuple(op.get("listen", ())),
                on_expire=tuple(op.get("on_expire", ())),
                on_threshold=tuple(op.get("on_threshold", ())),
                who=who,
                what=f"{op['kind']}落地",
            )
            if payload.get("prev_race"):
                game.special.recheck(target, "race_key")
            game.emit(
                f"  落地：{target.name} 获得 {op['kind']}"
                f"（持续{'∞' if span is None else span}）"
            )
        return

    if kind == "make_group":
        members = list(dict.fromkeys(targets))
        owner = ctx.get("owner", actor)
        if op.get("include_self") and owner is not None and owner not in members:
            members.insert(0, owner)
        gid = game.next_group_id()
        label = game.registry.group_label(op["group"])
        for member in members:
            game.basic.add_group(member, op["group"], gid, who=who, what=f"{label}#{gid}")
            game.basic.add_status(
                member,
                kind=f"{label}#{gid}",
                source_key=_sheet_source_key(sheet),
                remains=remains(member),
                payload={"gid": gid, "group": op["group"], "group_source_uid": owner.uid if owner is not None else None},
                listeners=tuple(op.get("listen", ())),
                on_expire=tuple(op.get("on_expire", ())),
                on_threshold=tuple(op.get("on_threshold", ())),
                who=who,
                what=f"{label}#{gid} 成员标记",
            )
        game.emit(f"  执行：{label}#{gid} 成立，成员 " + "、".join(m.name for m in members))
        return

    if kind == "disable_abilities":
        for target in targets:
            count = max(0, value("count", target, "X"))
            chosen = sheet.submitted_choice("abilities", target.uid) if sheet is not None else None
            if chosen is None and sheet is not None:
                chosen = sheet.params.get("abilities")
            if not chosen:
                chosen = [a.key for a in target.abilities if not a.disabled][:count]
            if op.get("exact_count"):
                cards = tuple(card for card in sheet.frozen_choices.get(target.uid, ())
                              if target.ability(card.key) is card)
            else:
                cards = tuple(a for a in target.abilities if a.key in chosen)
            if not cards:
                continue
            keys = [card.key for card in cards]
            held = {s.sid for state in target.statuses for s in state.payload.get("disabled_statuses", ())}
            suspended = tuple(s for s in target.statuses
                              if s.source_key in keys and (not s.suspended or s.sid in held))
            for instance in cards:
                game.basic.set_ability_disabled(target, instance, True, who=who, what="停用")
                game.emit(f"  执行：{target.name} 的【{game.registry.abilities[instance.key].name}】被停用")
            game.basic.add_status(
                target, kind="停用", source_key=_sheet_source_key(sheet),
                remains=remains(target),
                payload={"disabled": keys, "disabled_cards": cards, "disabled_statuses": suspended,
                         "finish_at_battle_end": True},
                who=who, what="停用状态",
            )
            for status in suspended:
                game.basic.set_status_field(target, status, "suspended", True, who=who, what="效果一起暂停")
        return

    if kind == "move_status":
        src, = targets
        receiver = sheet.params.get("receiver")
        if not isinstance(receiver, Character) or receiver not in game.characters or not receiver.alive:
            sheet.forbid("须指定一名合法的状态接收者")
            return
        count = max(0, value("count", src, "X"))
        wanted = (sheet.params.get("statuses") if sheet is not None else None) or []
        chosen = [s for s in src.statuses if s.sid in wanted]
        if not chosen:
            chosen = list(src.statuses[:count])
        for status in chosen:
            game.basic.move_status(src, receiver, status, who=who, what="搬状态")
            game.emit(
                f"  执行：{status.label()} 由 {src.name} 搬到 {receiver.name}"
                "（保留剩余回合与效果数据）"
            )
        return

    if kind in CONTROL_OPS:
        holder, = targets
        try:
            selected = game.relics.selected(sheet, kind, holder)
        except ValueError as exc:
            sheet.forbid(str(exc))
            return
        for relic in selected:
            game.relics.operate(sheet, kind, holder, relic)
        return

    if kind == "release_relic":
        game.relics.release(ctx["status"])
        return

    if kind == "set_race":
        races = (sheet.params.get("races") if sheet is not None else None) or {}
        if not isinstance(races, dict) or any(not isinstance(races.get(t.name), str)
                                              or races[t.name] not in game.registry.races_by_name for t in targets):
            sheet.forbid("须为改种族动作的每名对象提交合法种族")
            return
        prev: dict[str, Any] = {}
        for target in targets:
            race = game.registry.race_by_name(races[target.name])
            prev[target.uid] = target.race_key
            game.basic.set_cell(
                target, "race_key", race.key, who=who, what="改种族",
                check_events=not op.get("defer_check", False),
            )
            game.emit(f"  执行：{target.name} 种族 {prev[target.uid]}→{race.key}")
        ctx["prev_race"] = prev
        return

    if kind == "swap_innate_relic":
        prev: dict[str, Any] = {}
        for target in targets:
            prev[target.uid] = game.relics.swap_race_relic(target, who=who)
        ctx["prev_relic"] = prev
        return

    if kind == "revert_race":
        status = ctx.get("status")
        owner = ctx.get("owner")
        if status is not None and owner is not None and owner.alive and status.payload.get("prev_race"):
            game.basic.set_cell(
                owner, "race_key", status.payload["prev_race"],
                who=who, what="到期换回原种族", check_events=False,
            )
            game.emit(f"  换回：{owner.name} 种族回到 {status.payload['prev_race']}")
        return

    if kind == "restore_innate_relic":
        status = ctx.get("status")
        owner = ctx.get("owner")
        if status is None or owner is None or not owner.alive:
            return
        game.relics.restore_race_relic(owner, status.payload.get("prev_relic"), who=who)
        game.emit(f"  换回：{owner.name} 的先天遗物换回（置换不算丢弃）")
        return

    raise ValueError(f"没实现的 op：{kind}")
