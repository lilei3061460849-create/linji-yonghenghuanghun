"""战斗临时角色的通用入场方式：配点、同一出生配置、进入同一队列。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from engine_v2.basic import BLOOD_PER_POINT, POINTS_PER_MANA
from engine_v2.model import Character, Status

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.sheet import Sheet


@dataclass(frozen=True)
class AbilityOrder:
    key: str
    x: int
    targets: tuple[Character, ...] = ()
    params: dict[str, Any] = field(default_factory=dict)


class CreationRules:
    def __init__(self, game: Game) -> None:
        self.game = game
        self._seq = 0

    def plan(self, sheet: Sheet, op: dict[str, Any]) -> tuple[int, int, int]:
        """计算数量、血限、法限；在费用前用同一计算验证配点。"""
        amount = self.game.resolve_amount
        count = amount(op["count"], sheet, {})
        if "budget" in op:
            budget = amount(op["budget"], sheet, {})
            mana = sheet.params.get(op["mana_choice"], 0)
            if type(mana) is not int or not 0 <= POINTS_PER_MANA * mana <= budget:
                raise ValueError(f"造物法限须为 0 至 {budget // POINTS_PER_MANA} 的整数")
            blood = (budget - POINTS_PER_MANA * mana) * BLOOD_PER_POINT
        else:
            blood = amount(op["blood_limit"], sheet, {})
            mana = amount(op["mana_limit"], sheet, {})
        if count < 1 or min(blood, mana) < 0:
            raise ValueError("造物需要正数量与非负面板")
        return count, blood, mana

    def spawn(self, controller: Character, *, blood_limit: int, mana_limit: int,
              name: str | None = None) -> Character:
        game = self.game
        profile = game.registry.creation_profile
        while True:
            self._seq += 1
            uid = f"creation:{self._seq}"
            if game.by_uid(uid) is None:
                break
        char = Character(uid, name or f"{controller.name}·造物{self._seq}", race_key=profile.race,
                         faction_key=controller.faction_key, blood_limit=blood_limit,
                         hp=blood_limit, mana_limit=mana_limit, mana=mana_limit,
                         points=0, creation_controller=controller.uid)
        for key in profile.birth_abilities:
            game.basic.grant_ability(char, key, game.ability_origin(game.registry.abilities[key]),
                                     who=controller.name, what="出生配置")
        for key in profile.birth_relics:
            relic = game.registry.relic(key)
            game.basic.grant_relic(char, key, relic.durability, who=controller.name, what="造物入场遗物")
        game.admit(char)
        if char.alive and char.is_zeroed:
            game.on_zeroed(char, "造物入场血限")
        return char

    def require_control(self, controller: Character, char: Character) -> None:
        if (controller not in self.game.characters or not controller.alive or not controller.present
                or char.creation_controller != controller.uid or char.faction_key != controller.faction_key):
            raise ValueError("指挥须由造物一方的在场指挥者提交")

    def act(self, char: Character,
            decide: Callable[[Character, tuple[AbilityOrder, ...]], AbilityOrder | None] | None) -> Sheet | None:
        """自主行动一手；决策端可用已有性格取舍，执行仍校验角色持有与费用。"""
        game = self.game
        if (char.creation_controller is None or char not in game.characters or not char.alive
                or not char.present or char.actions < 1 or game.battle_over):
            return None
        options = self._routine_orders(char)
        choice = decide(char, options) if decide is not None else next(iter(options), None)
        if choice is None:
            return None
        return game.use_ability(char, choice.key, choice.x, list(choice.targets), params=choice.params)

    def _routine_orders(self, char: Character) -> tuple[AbilityOrder, ...]:
        """无偏好时与通常友方一样先看后天能力，再考虑先天伤害。"""
        game = self.game
        result = []
        for instance in sorted(char.abilities, key=lambda item: item.origin == "innate"):
            if not instance.usable or char.cooldowns.get(instance.key, 0):
                continue
            spec = game.registry.abilities[instance.key]
            # 自动候选只列当前能完整提交的数值伤害或回复；决策端也可显式提供复杂行动。
            ops = {op["op"] for op in spec.ops}
            if ops not in ({"lose_hp"}, {"lose_hp_direct"}, {"gain_hp"}) or spec.target.mode != "explicit" or spec.requires:
                continue
            hostile = ops != {"gain_hp"}
            if not hostile and instance.origin == "innate":
                continue
            for x in range(max(1, char.mana), 0, -1):
                if not game._affordable(char, spec, x):
                    continue
                targets = [c for c in game.legal_targets(char, spec, x)
                           if game.special.effect_target_available(c) and game.is_enemy(char, c) == hostile
                           and (hostile or c.hp < c.blood_limit)]
                targets.sort(key=lambda c: (c.hp, c.uid))
                need = spec.target.count_for(x)
                if 0 < need <= len(targets):
                    result.append(AbilityOrder(spec.key, x, tuple(targets[:need])))
                    break
        return tuple(result)

    def check_merge(self, targets: list[Character]) -> None:
        game = self.game
        if not targets or any(not game.special.effect_target_available(c) for c in targets):
            raise ValueError("合并须提交在场的目标造物")
        leader, *others = targets
        if not others:
            return
        if any(s.payload.get("prev_race") for c in targets for s in c.statuses):
            raise ValueError("种族覆盖的合并归属待裁")
        items = [relic for char in others for relic in char.relics]
        if items and game.relics.locked(leader):
            raise ValueError("接收造物须有可用遗物栏")
        if any(item.bound_uid is not None or item.personality == "obsessed" for item in items):
            raise ValueError("带绑定或排他遗物的合并归属待裁")
        known = {card.key: card for card in leader.abilities}
        temporary = {id(s.payload["transfer_instance"]) for char in game.characters for s in char.statuses
                     if "transfer_instance" in s.payload}
        incoming = sum(not game.registry.relic(item.key).innate for item in items)
        for char in others:
            for card in char.abilities:
                existing = known.get(card.key)
                if card.key in leader.forgotten or (existing is not None and (
                        existing != card or id(card) in temporary or id(existing) in temporary)):
                    raise ValueError("冲突道纹实例的合并归属待裁")
                if existing is None:
                    known[card.key] = card
                    incoming += card.origin != "innate"
        if not game.has_free_page(leader, count=incoming):
            raise ValueError("接收造物须有足够的死者之页")

    def merge(self, targets: list[Character], *, who: str, what: str) -> None:
        game = self.game
        leader, *others = targets
        if not others:
            return
        for key in ("blood_limit", "hp", "mana_limit", "mana", "points", "fake_points", "mutation",
                    "actions", "cooldown", "depletion", "battle_start_blood_limit"):
            game.basic.set_cell(leader, key, sum(c.get(key) for c in targets), who=who, what=what,
                                check_events=False, undo_as_delta=True)
        immunities = tuple(dict.fromkeys(cause for c in targets for cause in c.get("mutation_immunities")))
        game.basic.set_cell(leader, "mutation_immunities", immunities, who=who, what=what)
        for other in others:
            for status in list(other.statuses):
                self._merge_status(other, leader, status, who=who, what=what)
            for ref in list(other.groups):
                if not any(group.gid == ref.gid for group in leader.groups):
                    game.basic.add_group(leader, ref.kind, ref.gid, who=who, what=what)
                game.basic.remove_group(other, ref, who=who, what=what)
            for card in list(other.abilities):
                if not leader.has_ability(card.key):
                    game.basic.move_ability(card, other, leader, who=who, what=what)
            for relic in list(other.relics):
                game.relics.change_holder(relic, other, leader, who=who, what=what)
        for other in others:
            game.leave_battle(other, reason=what, check_end=False)
        if not leader.is_zeroed:
            game.clear_zero(leader)
        game.special.grant_mutation_immunities(leader)
        game.special.recheck(leader, "panel")
        game.check_battle_end()

    def _merge_status(self, source: Character, dest: Character, status: Status, *, who: str, what: str) -> None:
        """同型状态加数量和剩余时长；独立的绑定及不同触发定义整项搬入。"""
        actions = self.game.basic
        numeric_maps = {"revoke", "revoke_current", "overflow_revoke"}
        individual = {"prev_race", "relic_op", "transfer_instance", "disabled_cards"}

        def shape(s: Status) -> tuple:
            return (s.kind, s.source_key, s.suspended, s.listeners, s.on_expire, s.on_threshold,
                    {k: v for k, v in s.payload.items() if k not in numeric_maps})

        per_batch = any(action["action"] == "absorb" for listener in status.listeners
                        for action in listener.get("do", ()))
        existing = (None if per_batch or individual & status.payload.keys() else
                    next((s for s in dest.statuses if shape(s) == shape(status)), None))
        if existing is None:
            actions.move_status(source, dest, status, who=who, what=what)
            return
        for key, value in status.values.items():
            actions.set_status_value(dest, existing, key, existing.values.get(key, 0) + value, who=who, what=what)
        duration = (None if existing.remains is None or status.remains is None else existing.remains + status.remains)
        actions.set_status_field(dest, existing, "remains", duration, who=who, what=what)
        payload = dict(existing.payload)
        for key in sorted(numeric_maps & status.payload.keys()):
            aggregate = dict(payload.get(key, {}))
            for field_name, value in status.payload[key].items():
                aggregate[field_name] = aggregate.get(field_name, 0) + value
            payload[key] = aggregate
        actions.set_status_field(dest, existing, "payload", payload, who=who, what=what)
        actions.detach_status(source, status, who=who, what=what)

    def disperse(self) -> None:
        for char in list(self.game.characters):
            if char.creation_controller is not None and char.alive and char.present:
                self.game.leave_battle(char, reason="战终消散", check_end=False)
