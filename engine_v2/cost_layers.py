"""Reduce or convert currently owned reversible costs without replaying payment."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character
    from engine_v2.sheet import Sheet

PANEL_COSTS = ("blood_limit", "mana_limit")
REVERSIBLE_COSTS = ("blood_limit", "depletion", "mana_limit", "mutation")
TRANSFERABLE_RESOURCES = frozenset({*PANEL_COSTS, "hp", "mana", "points", "fake_points"})


def owned_layers(target: Character, resource: str) -> int:
    if resource in PANEL_COSTS:
        return target.get("panel_cost_layers").get(resource, 0)
    return max(0, target.get(resource))


def plan_reshape(sheet: Sheet, target: Character, *, mode: str,
                 preflight: bool = False) -> tuple[dict[str, int], str | None]:
    destination = None
    if mode == "convert":
        raw = sheet.submitted_choice("cost_layers", "convert")
        if (not isinstance(raw, dict) or raw.get("from") not in REVERSIBLE_COSTS
                or raw.get("to") not in REVERSIBLE_COSTS or raw["from"] == raw["to"]):
            raise ValueError("须指定两种不同的可逆代价作为来源和目的")
        source, destination = raw["from"], raw["to"]
        amount = min(sheet.x, owned_layers(target, source))
        if preflight and not amount:
            raise ValueError("目标没有可转换的代价层数")
        reductions = {source: amount}
    else:
        raw = sheet.submitted_choice("cost_layers", "reduce")
        if not isinstance(raw, dict) or not raw or any(kind not in REVERSIBLE_COSTS for kind in raw):
            raise ValueError("须选择已有的可逆代价及其层数")
        reductions = {kind: sheet.x if count is None and len(raw) == 1 else count for kind, count in raw.items()}
        if any(type(count) is not int or count <= 0 for count in reductions.values()) or sum(reductions.values()) > sheet.x:
            raise ValueError("每项须为正整数，总层数不得超过X")
        if preflight and any(count > owned_layers(target, kind) for kind, count in reductions.items()):
            raise ValueError("目标没有这么多所选代价层数")
    if preflight and any(kind in target.value_links for kind in (*reductions, destination)):
        raise ValueError("正在跟随其他数值的上限不能变更代价层数")
    return reductions, destination


def apply_reshape(game: Game, sheet: Sheet, target: Character, *, mode: str, who: str) -> None:
    reductions, destination = plan_reshape(sheet, target, mode=mode)
    for resource in REVERSIBLE_COSTS:
        amount = min(reductions.get(resource, 0), owned_layers(target, resource))
        if not amount or resource in target.value_links:
            continue
        applied = game.basic.adjust_cost_layers(target, resource, -amount, who=who, what=sheet.title())
        if not game.special.effect_target_available(target):
            return
        if destination is not None:
            game.basic.adjust_cost_layers(target, destination, -applied, who=who, what=sheet.title())


def chosen_resource(sheet: Sheet, default: str) -> str:
    choice = sheet.submitted_choice("payment", "resource")
    if choice is None:
        choice = default
    if not isinstance(choice, str) or choice not in TRANSFERABLE_RESOURCES:
        raise ValueError("须选择有效的资源类支付途径")
    return choice


def transfer_payment(game: Game, sheet: Sheet, target: Character, resource: str, amount: int, *, who: str) -> None:
    actor = sheet.actor
    if actor is None or resource in target.value_links:
        return
    start = len(sheet.costs)
    item = game.spawn_cost(sheet, payer=target, resource=resource, amount=amount)
    item.clamp = item.echoed = True  # 强制支付可分摊，但不抵扣、也不触发再次同担倍付。
    if not game.pay_cost_items(sheet, start) or not game.special.effect_target_available(actor):
        return
    paid = sum(item.actual for item in sheet.costs[start:])
    if not paid:
        return
    what = f"{sheet.title()}：获得实付的 {resource} {paid}"
    if resource == "hp":
        game.apply_heal(actor, paid, who=who, what=what)
    elif resource in PANEL_COSTS:
        game.basic.set_panel(actor, resource, actor.get(resource) + paid, who=who, what=what)
    else:
        game.basic.change_pool(actor, resource, paid, who=who, what=what)
