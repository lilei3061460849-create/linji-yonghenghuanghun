"""Validate decision ownership before payment, consume only selections that occur."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character, Status
    from engine_v2.sheet import Sheet


class SelectionControl:
    def __init__(self, game: Game) -> None:
        self.game = game

    def _rules(self, actor: Character, scope: str) -> list[Status]:
        return [status for status in actor.active_statuses()
                if status.payload.get("decision_scope") == scope and status.values.get("uses", 0) > 0
                and (owner := self.game.by_uid(status.payload["source_uid"])) is not None
                and self.game.special.effect_target_available(owner)]

    def grant(self, target: Character, sheet: Sheet, scope: str, count: int) -> None:
        if count <= 0:
            return
        actor = sheet.actor
        basic = self.game.basic
        if scope == "activation":
            for status in target.active_statuses():
                if status.payload.get("decision_scope") != scope:
                    continue
                if status.payload.get("source_uid") == actor.uid:
                    count += status.values["uses"]
                basic.detach_status(target, status, who=actor.name, what=sheet.title())
        basic.add_status(target, kind=f"选择权·{scope}", source_key=sheet.ability.key if sheet.ability else None,
                         remains=None, values={"uses": count}, who=actor.name, what=sheet.title(),
                         payload={"decision_scope": scope, "source_uid": actor.uid})

    def prepare_activation(self, sheet: Sheet) -> None:
        rules = self._rules(sheet.actor, "activation")
        if not rules:
            return
        status = rules[-1]
        raw = sheet.submitted_choice("target_control", "activation")
        if (not isinstance(raw, dict) or raw.get("controller") != status.payload["source_uid"]
                or not isinstance(raw.get("targets"), list) or not raw["targets"]
                or any(not isinstance(uid, str) for uid in raw["targets"])):
            raise ValueError("须由当前选择权持有者提交本次道纹的全部目标")
        if sheet.ability.target.count_for(sheet.x) == 0 or sheet.ability.target.domain == "corpse":
            if raw["targets"] != [sheet.actor.uid]:
                raise ValueError("选择权不扩大自身或无角色目标的道纹范围")
        else:
            targets = [self.game.by_uid(uid) for uid in raw["targets"]]
            if any(t is None for t in targets):
                raise ValueError("选择权持有者提交了不存在的角色")
            sheet.targets = targets
        sheet.activation_control = status

    def selection_count(self, sheet: Sheet, ops: tuple[dict, ...]) -> int:
        if not sheet.targets:
            return 0
        hit_ops = [op for op in ops if "part_total" in op or "fixed_total" in op]
        if not hit_ops:
            return len(sheet.targets)
        count = 0
        for op in hit_ops:
            if "part_total" in op:
                count += max(0, self.game.resolve_amount(op["times"], sheet, {}))
            elif "fixed_hits" in sheet.params:
                count += len(sheet.params["fixed_hits"])
            else:
                count += len(self.game._fixed_hits(self.game.resolve_amount(op["fixed_total"], sheet, {}), None))
        return count * len(sheet.targets)

    def plan(self, sheet: Sheet, count: int) -> None:
        if not count:
            return
        rules = self._rules(sheet.actor, "selection")
        if not rules:
            return
        plan = []
        for rule in rules:
            plan.extend([rule] * min(count - len(plan), rule.values["uses"]))
            if len(plan) == count:
                break
        owners = [rule.payload["source_uid"] for rule in plan]
        raw = sheet.submitted_choice("target_control", "selectors")
        if raw is None:
            raw = [sheet.actor.uid] * len(plan)
        if not isinstance(raw, list) or raw != owners:
            raise ValueError("须按实际选中次序提交每次选择权持有者，行动及代价仍由发动者承担")
        sheet.selection_controls = tuple(plan)
        sheet.selection_count = count

    def _consume(self, actor: Character, status: Status) -> None:
        if status not in actor.active_statuses():
            return
        left = status.values["uses"] - 1
        if left > 0:
            self.game.basic.set_status_value(actor, status, "uses", left, who=actor.name, what="使用一次选择权")
        else:
            self.game.basic.detach_status(actor, status, who=actor.name, what="选择权次数用尽")

    def commit_selection(self, sheet: Sheet) -> None:
        index = sheet.selection_cursor
        sheet.selection_cursor += 1
        if index < len(sheet.selection_controls):
            self._consume(sheet.actor, sheet.selection_controls[index])

    def commit_activation(self, sheet: Sheet) -> None:
        if sheet.activation_control is not None:
            self._consume(sheet.actor, sheet.activation_control)
