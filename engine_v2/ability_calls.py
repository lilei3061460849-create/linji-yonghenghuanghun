"""Invoke the ordinary executor with an instance permission, or replay a recorded effect."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from engine_v2.arithmetic import ceil_div
from engine_v2.registry import expression_names
from engine_v2.sheet import Sheet

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import AbilityInstance, Character
    from engine_v2.registry import AbilitySpec


@dataclass(frozen=True)
class CoolingCall:
    holder: Character
    card: AbilityInstance
    x: int
    targets: tuple[Character, ...]
    params: dict[str, Any]


# These operations require additional board objects or independent decisions. History alone
# cannot authorize them (nor can a caller smuggle those decisions through the replay).
_REPLAY_REQUIRES_MORE = frozenset({
    "toggle_relics", "take_relic", "seal_relic", "reset_relic_durability", "make_group",
    "edit_held_abilities", "disable_abilities", "reshape_cost_layers", "invoke_ability",
    "move_status", "remove_statuses", "transfer_abilities", "record_corpses", "admit_creations",
    "merge_creations", "set_race", "offer_discovery", "replace_with_discovery",
})


class AbilityCalls:
    def __init__(self, game: Game) -> None:
        self.game = game

    def holders(self, parent: Sheet, op: dict, targets: list[Character]) -> list[Character]:
        group = op.get("share_group")
        extra = [char for char in self.game.characters if char is not parent.actor
                 and self.game.special.effect_target_available(char) and any(
                     s.payload.get("group") == group and s.payload.get("group_source_uid") == parent.actor.uid
                     for s in char.active_statuses())] if group is not None else []
        if extra:
            targets = [char for char in targets if char is not parent.actor] + extra
        return list(dict.fromkeys(targets))

    def prepare(self, parent: Sheet, op: dict, targets: list[Character]) -> None:
        if not targets or parent.call_depth >= 16:
            raise ValueError("派生发动需要有效对象且不得形成无限调用")
        if op["mode"] == "history":
            source, = targets
            possible = [spec for key in source.get("used_abilities")
                        if (spec := self.game.registry.abilities.get(key)) is not None and self._can_replay(spec)]
            chosen = parent.submitted_choice("invocations", "history")
            if chosen is None and len(possible) == 1:
                chosen = possible[0].key
            spec = next((spec for spec in possible if spec.key == chosen), None)
            if spec is None:
                raise ValueError("须选择该角色本场已发动、且无需额外选择的一种道纹")
            parent.call_plans[id(op)] = spec
            return
        holders = self.holders(parent, op, targets)
        raw = parent.submitted_choice("invocations", "cooling")
        if not holders or not isinstance(raw, dict) or set(raw) != {holder.uid for holder in holders}:
            raise ValueError("须为每名持有者提交其冷却道纹调用列表")
        maximum = ceil_div(parent.x, len(holders))
        plans = []
        for holder in holders:
            entries = raw[holder.uid]
            if not isinstance(entries, list) or len(entries) != maximum:
                raise ValueError(f"{holder.name} 须预选 {maximum} 种不同的冷却道纹")
            seen: set[str] = set()
            calls = []
            for entry in entries:
                call = self._cooling_call(parent, holder, entry)
                if call.card.key in seen:
                    raise ValueError("不能重复选择同种道纹")
                seen.add(call.card.key)
                calls.append(call)
            plans.append(tuple(calls))
        parent.call_plans[id(op)] = tuple(plans)

    def _cooling_call(self, parent: Sheet, holder: Character, entry: dict) -> CoolingCall:
        if not isinstance(entry, dict):
            raise ValueError("派生发动须提交道纹、正整数 X 和目标")
        key, x, uids, params = (entry.get(k) for k in ("ability", "x", "targets", "params"))
        if (type(x) is not int or x < 1 or not isinstance(key, str) or not isinstance(uids, list)
                or any(not isinstance(uid, str) for uid in uids) or (params is not None and not isinstance(params, dict))):
            raise ValueError("派生发动须提交道纹、正整数 X 和目标")
        spec = self.game.registry.abilities.get(key)
        card = holder.ability(key)
        if spec is None or card is None or card.disabled or holder.cooldowns.get(key, 0) <= 0:
            raise ValueError(f"{holder.name} 未持有相应的可用冷却实例")
        targets = tuple(self.game.by_uid(uid) for uid in uids)
        if any(t is None for t in targets):
            raise ValueError("提交的目标不存在")
        test = Sheet(0, holder, spec, x, list(targets), params=dict(params or {}), automatic=True,
                     call_depth=parent.call_depth + 1, cooldown_permission=card)
        if not self.game._preflight_ability(test):
            raise ValueError(test.forbid_reason or "派生发动校验失败")
        return CoolingCall(holder, card, x, targets, dict(params or {}))

    @staticmethod
    def _can_replay(spec: AbilitySpec) -> bool:
        return (spec.channel == "action" and spec.target.domain == "character" and spec.target.mode == "explicit"
                and not expression_names(spec.target.count) and spec.target.count_for(1) in (0, 1)
                and not (spec.requires or spec.declarations) and not any(
                    op["op"] in _REPLAY_REQUIRES_MORE or op.get("choose_status") or op.get("payment_options")
                    for op in spec.ops))

    def execute(self, parent: Sheet, op: dict, targets: list[Character]) -> None:
        plan = parent.call_plans.get(id(op))
        if plan is None:
            return  # A late replacement may not invent a new, unvalidated choice.
        if op["mode"] == "history":
            spec = plan
            if not targets:
                return
            target, = targets
            child = Sheet(self.game.next_sheet_id(), parent.actor, spec, parent.x,
                          [target] if spec.target.count_for(parent.x) else [], kind="replay", automatic=True)
            self.game.sheets.append(child)
            # The outer activation already selected the recipient and paid. The replay only
            # materializes the original effect operations, keeping their real source and type.
            self.game._execute(child)
            if child.valid:
                self.game._record_ability_use(child)
                self.game.emit(f"  按本场记录重放【{spec.name}】X={child.x}（不重复付代价）")
            return
        live = set(self.holders(parent, op, targets))
        quota = max(0, parent.x)
        share = ceil_div(quota, len(plan))
        for entries in plan:
            if quota <= 0:
                break
            limit = min(quota, share)
            quota -= limit                  # 不把离场、失效的持有者份额转给别人。
            for call in entries[:limit]:
                holder = call.holder
                if holder not in live or not self.game.special.effect_target_available(holder):
                    break
                child = self.game._use_ability(holder, call.card.key, call.x, list(call.targets),
                                               params=call.params, automatic=True,
                                               cooldown_permission=call.card, call_depth=parent.call_depth + 1)
                if not child.valid:
                    self.game.emit(f"  派生发动中断：{child.forbid_reason}")
                    return
