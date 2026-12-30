"""动作执行：把数据里的 op 变成对格子的基本动作。

引擎只认这些动词，参数全在数据里。结构性动作（造状态、建组、改种族、
搬状态、停用）在“执行”阶段跑；伤害／回复会先变成结算单上的效果项，
交给监听器改，再落地。
"""
from __future__ import annotations

from typing import Any

from engine_v2.model import Character
from engine_v2.numeric import ValueLink
from engine_v2.registry import SINGLE_TARGET_OPS, eval_expr
from engine_v2.relics import CONTROL_OPS
from engine_v2.targeting import recipients


def resolve_remains(spec: Any, x: int) -> int | None:
    if spec is None or spec == "inf":
        return None
    if isinstance(spec, int):
        return spec
    return eval_expr(str(spec), x)


def resolve_amount(spec: Any, game: Any, sheet: Any, ctx: dict[str, Any]) -> int:
    """数值：可以是整数、X 表达式，或 {"expr": "@ref+..."} 这类引用。"""
    if isinstance(spec, int):
        return spec
    if isinstance(spec, str):
        return _eval_with_refs(spec, game, sheet, ctx)
    if isinstance(spec, dict):
        if "event" in spec:
            return int(game.registry.special_events[spec["event"]][spec["field"]])
        if "ref" in spec:
            base = _ref_value(spec["ref"], ctx)
            extra = spec.get("expr", "A")
            return _eval_with_refs(str(extra), game, sheet, ctx, extra_vars={"A": base})
        return _eval_with_refs(str(spec.get("expr", "0")), game, sheet, ctx)
    return 0


def _ref_value(ref: str, ctx: dict[str, Any]) -> int:
    effect = ctx.get("effect")
    if ref == "effect.amount" and effect is not None:
        return int(effect.amount)
    if ref.startswith("status.values."):
        status = ctx.get("status")
        if status is not None:
            return int(status.values.get(ref.split(".", 2)[2], 0))
    return 0


def _eval_with_refs(expr: str, game: Any, sheet: Any, ctx: dict[str, Any],
                    extra_vars: dict[str, int] | None = None) -> int:
    text = expr
    variables = dict(extra_vars or {})
    for key in ("prev_race", "prev_relic"):
        value = ctx.get(key)
        if value is not None:
            variables[key] = 0
    # 只替换已知变量，表达式其余部分仍交给受限解释器。
    for name, value in variables.items():
        text = text.replace(name, str(int(value)))
    x = getattr(sheet, "x", 0) if sheet is not None else int(ctx.get("x", 0))
    return eval_expr(text, x)


def run_ops(game: Any, sheet: Any, ops: Any, ctx: dict[str, Any]) -> None:
    for op in ops or ():
        run_op(game, sheet, op, ctx)


def _sheet_source_key(sheet: Any) -> str | None:
    ability = getattr(sheet, "ability", None) if sheet is not None else None
    return ability.key if ability is not None else None


def op_targets(game: Any, sheet: Any, op: dict[str, Any], ctx: dict[str, Any]) -> list:
    actor = getattr(sheet, "actor", None)
    selected = ctx.get("targets", sheet.targets if sheet is not None else [])
    # 到期事件仍能在离场的原持有者上清账；全场选择始终使用当前在场名单。
    return recipients(game, op.get("target", "selected"), ctx.get("owner", actor), selected,
                      filter_selected=getattr(sheet, "kind", None) != "event" or "listener" in ctx)


def run_op(game: Any, sheet: Any, op: dict[str, Any], ctx: dict[str, Any], *, targets: list | None = None) -> None:
    kind = op["op"]
    x = getattr(sheet, "x", 0) if sheet is not None else int(ctx.get("x", 0))
    actor = getattr(sheet, "actor", None) if sheet is not None else None
    who = ctx.get("who") or (actor.name if actor is not None else "世界")
    if targets is None:
        targets = op_targets(game, sheet, op, ctx)
    if kind in SINGLE_TARGET_OPS and len(targets) != 1:
        # 过滤后的空集不偷换成原选择；残韵等改单也不能使单目标动词静默截断。
        if targets:
            sheet.forbid(f"{kind} 需要固定 1 名角色目标")
        return

    if kind in {"lose_hp", "gain_hp"}:
        amount = resolve_amount(op.get("amount"), game, sheet, ctx)
        for target in targets:
            delta = -amount if kind == "lose_hp" else amount
            before = target.hp
            # 击杀来源＝结算单发动者（lose_hp 才记；gain_hp 无来源）
            source_uid = actor.uid if actor is not None and kind == "lose_hp" else None
            game.basic.change_hp(
                target, delta, who=who,
                what=f"{op.get('note', '到期结算')}{amount}",
                source_uid=source_uid,
            )
            game.emit(f"  结算：{target.name} 命 {target.hp}")
            if kind == "gain_hp":
                applied = target.hp - before
                game.open_event(
                    "heal", subject=target, label=f"{target.name} 受到回复",
                    extra={"amount": amount, "actual": applied},
                )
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

    if kind == "transfer_abilities":
        try:
            source, dest, keys = game.transfers.select(sheet, targets, recipient_domain=op["recipient_domain"])
        except ValueError as exc:
            sheet.forbid(str(exc))
            return
        game.transfers.transfer(sheet, source, dest, keys,
                                remains=resolve_remains(op.get("remains"), x),
                                on_expire=tuple(op.get("on_expire", ())))
        return

    if kind == "return_ability":
        game.transfers.release(ctx["status"])
        return

    if kind == "record_corpses":
        count = resolve_amount(op["count"], game, sheet, ctx)
        for target in targets:
            game.corpses.record_template(target, count=count, who=who, what=sheet.title())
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
        amount = max(1, resolve_amount(op["amount"], game, sheet, ctx))
        for target in dict.fromkeys(targets):
            game.basic.set_cell(target, "role_count", amount, who=who, what="设定角色份数")
        return

    if kind in {"follow_value", "unfollow_value"}:
        field, link = op["field"], ValueLink.from_op(op, x)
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
        layers = resolve_amount(op.get("amount"), game, sheet, ctx)
        for target in targets:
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

    if kind == "random_cost":
        amount = resolve_amount(op["amount"], game, sheet, ctx)
        for target in targets:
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
        delta = resolve_amount(op.get("amount"), game, sheet, ctx)
        for target in targets:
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
        delta = resolve_amount(op.get("amount"), game, sheet, ctx)
        remains = resolve_remains(op.get("remains"), x)
        kind_name = op.get("kind", "超出上限")
        for target in targets:
            if field in target.value_links:
                game.emit(f"  {target.name} 的 {field} 正在跟随另一数值，本次不添加临时上限")
                continue
            before = target.get(field)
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
                remains=remains, payload=payload, values={"boost": applied},
                who=who,
                what=f"{kind_name} 落地（持续{'∞' if remains is None else remains}）",
            )
            game.special.recheck(target, field)
            game.emit(f"  落地：{target.name} {field} +{applied}（到期丢弃超出部分）")
        return

    if kind == "extend_status":
        # 回合数+X（正文：只加有限的持续时间，持续∞不适用）
        status_kind = op.get("status_kind")
        delta = resolve_amount(op.get("amount"), game, sheet, ctx)
        if delta <= 0:
            raise ValueError("extend_status 只做加时（回合数+X）")
        for target in targets:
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

    if kind == "add_resource":
        resource = op.get("resource")
        if resource not in {"points", "fake_points"}:
            raise ValueError(f"add_resource 只认属性点池：{resource}")
        delta = resolve_amount(op.get("amount"), game, sheet, ctx)
        if delta < 0:
            raise ValueError("add_resource 只做获得（失去属性点请写成代价）")
        for target in targets:
            game.basic.add_int(target, resource, delta, who=who,
                               what=op.get("note", "获得属性点"))
            game.emit(f"  结算：{target.name} 的 {resource} +{delta}")
        return

    if kind == "add_status":
        remains = resolve_remains(op.get("remains"), x)
        values = {name: resolve_amount(spec, game, sheet, ctx)
                  for name, spec in op.get("values", {}).items()}
        for target in targets:
            payload = dict(op.get("payload", {}))
            if payload.get("prev_race") == "@prev_race":
                payload["prev_race"] = ctx.get("prev_race", {}).get(target.uid)
            if payload.get("prev_relic") == "@prev_relic":
                payload["prev_relic"] = ctx.get("prev_relic", {}).get(target.uid)
            game.basic.add_status(
                target,
                kind=op["kind"],
                source_key=op.get("source_key") or _sheet_source_key(sheet),
                remains=remains,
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
                f"（持续{'∞' if remains is None else remains}）"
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
                remains=resolve_remains(op.get("remains", "inf"), x),
                payload={"gid": gid, "group": op["group"]},
                listeners=tuple(op.get("listen", ())),
                on_expire=tuple(op.get("on_expire", ())),
                on_threshold=tuple(op.get("on_threshold", ())),
                who=who,
                what=f"{label}#{gid} 成员标记",
            )
        game.emit(f"  执行：{label}#{gid} 成立，成员 " + "、".join(m.name for m in members))
        return

    if kind == "disable_abilities":
        count = eval_expr(str(op.get("count", "X")), x)
        for target in targets:
            chosen = sheet.submitted_choice("abilities", target.uid) if sheet is not None else None
            if chosen is None and sheet is not None:
                chosen = sheet.params.get("abilities")
            if not chosen:
                chosen = [a.key for a in target.abilities if not a.disabled][:count]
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
                remains=resolve_remains(op.get("remains", "inf"), x),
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
        count = eval_expr(str(op.get("count", "X")), x)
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
