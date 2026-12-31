"""遗物持有、性格与操作守卫；持有变更和性格判定走基本动作。"""
from __future__ import annotations

from typing import TYPE_CHECKING

from engine_v2.arithmetic import ceil_div
from engine_v2.model import GuardedList, RelicInstance
from engine_v2.numeric import ValueLink

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character, Status
    from engine_v2.registry import RelicSpec
    from engine_v2.sheet import Sheet


CONTROL_OPS = frozenset({"toggle_relics", "take_relic", "seal_relic", "reset_relic_durability"})


class RelicRules:
    def __init__(self, game: Game) -> None:
        self.game = game
        self.ground: list[RelicInstance] = GuardedList("ground_relics")
        self._pickup_seq = max((r.pickup_seq for c in game.characters for r in c.relics), default=0)

    def _spec(self, relic: RelicInstance) -> RelicSpec:
        return self.game.registry.relic(relic.key)

    @staticmethod
    def can_control(operator: Character | None, holder: Character, relic: RelicInstance) -> bool:
        return (not relic.displaced and relic in holder.relics
                and (relic.personality != "paranoid"
                     or (operator is not None and operator.uid == relic.bound_uid)))

    @staticmethod
    def locked(holder: Character) -> bool:
        return any(relic.personality == "obsessed" for relic in holder.relics)

    def can_acquire(self, holder: Character, *, innate: bool = False, allow_page_overflow: bool = False,
                    removing: RelicInstance | None = None) -> bool:
        return (holder.alive and not self.locked(holder)
                and (innate or allow_page_overflow or self.game.has_free_page(holder, removing=removing)))

    def _set(self, holder: Character, relic: RelicInstance, field: str, value, *, what: str) -> None:
        self.game.basic._set_relic_field(holder, relic, field, value, who="世界", what=what)

    def _set_profile(self, holder: Character, relic: RelicInstance, form: str, battles: int, *, what: str) -> None:
        self._set(holder, relic, "profiles", {**relic.profiles, holder.uid: (form, battles)}, what=what)
        self._set(holder, relic, "personality", form, what=what)
        self._set(holder, relic, "battles", battles, what=what)
        if form == "paranoid":
            self._set(holder, relic, "bound_uid", relic.bound_uid or holder.uid, what=what)
        elif form == "obsessed":
            self._set(holder, relic, "enabled", True, what=what)
            self._set(holder, relic, "sealed", False, what=what)
            for other in list(holder.relics):
                if other is relic or other.personality == "paranoid" or "keep_on_exclusion" in self._spec(other).traits:
                    continue
                self.game.basic._move_relic(other, holder.relics, self.ground, who=holder.name,
                                            target=holder.name, what="性格定型：排他落地")
        elif form == "denial":
            self.game.basic._move_relic(relic, holder.relics, None, who=holder.name,
                                        target=holder.name, what="性格定型：按实例销毁")

    def _enter(self, holder: Character, relic: RelicInstance, source: list[RelicInstance] | None,
               *, who: str, what: str) -> RelicInstance:
        self.game.basic._move_relic(relic, source, holder.relics, who=who, target=holder.name, what=what)
        self._pickup_seq += 1
        self._set(holder, relic, "pickup_seq", self._pickup_seq, what="登记拾取顺序")
        if relic.bound_uid is not None:
            form, battles = "paranoid", relic.battles
        elif self._spec(relic).fixed_personality is not None:
            form, battles = self._spec(relic).fixed_personality, 0
        else:
            default_form = "none" if "no_personality" in self._spec(relic).traits else "suspicion"
            form, battles = relic.profiles.get(holder.uid, (default_form, 0))
        self._set_profile(holder, relic, form, battles, what="绑定持有者性格")
        if relic in holder.relics:
            self._bind_equipped_values(holder, relic, who=who)
        return relic

    def _bind_equipped_values(self, holder: Character, relic: RelicInstance, *, who: str) -> None:
        ops = self._spec(relic).on_equip
        if not ops:
            return
        basic = self.game.basic
        links = holder.value_links
        try:
            for op in ops:
                link = ValueLink.from_op(op, 0, relic=relic)
                links = basic.plan_value_link(holder, links, op["field"], link)
        except ValueError as exc:
            self.game.emit(f"  持有效果未绑定：{exc}")
            return
        basic.apply_value_links(holder, links, who=who)

    def _new_instance(self, holder: Character, spec: RelicSpec, durability: int | str | None = None,
                      *, label: str = "", durability_pair: tuple[int, int] | None = None,
                      battle_only: bool = False) -> RelicInstance:
        if durability_pair is not None:
            current, cap = durability_pair
            if durability is not None or type(current) is not int or type(cap) is not int or not 0 <= current <= cap:
                raise ValueError("当前耐久与耐久上限必须是有序的非负整数")
            return RelicInstance(spec.key, current, label=label, max_durability=cap, battle_only=battle_only)
        def read(value: int | str | None) -> int | None:
            return None if value is None else max(0, self.game.resolve_amount(value, None, {}, target=holder))

        cap = read(spec.durability)
        current = cap if durability is None or durability == spec.durability else read(durability)
        return RelicInstance(spec.key, current, label=label,
                             max_durability=None if current is None else max(cap or 0, current), battle_only=battle_only)

    def can_replace(self, holder: Character, relic: RelicInstance) -> bool:
        spec = self._spec(relic)
        return (not self.locked(holder) and self.can_control(holder, holder, relic)
                and relic.personality != "paranoid" and relic.borrowed_from is None
                and not spec.innate and "undroppable" not in spec.traits)

    def grant(self, holder: Character, key: str, durability: int | str | None,
              *, who: str, what: str, label: str = "", durability_pair: tuple[int, int] | None = None,
              battle_only: bool = False, allow_page_overflow: bool = False,
              replacing: RelicInstance | None = None) -> RelicInstance | None:
        spec = self.game.registry.relic(key)
        if replacing is not None and not self.can_replace(holder, replacing):
            return None
        if not self.can_acquire(holder, innate=spec.innate, allow_page_overflow=allow_page_overflow or replacing is not None):
            return None
        relic = self._new_instance(holder, spec, durability, label=label,
                                   durability_pair=durability_pair, battle_only=battle_only)
        if replacing is not None:
            self.game.basic._move_relic(replacing, holder.relics, None, who=who, target=holder.name, what="领取发现：替换遗物")
        return self._enter(holder, relic, None, who=who, what=what)

    def change_holder(self, relic: RelicInstance, src: Character, dst: Character, *, who: str, what: str) -> None:
        """把同一实例交给新持有者，沿用已有的持有者履历。"""
        self._enter(dst, relic, src.relics, who=who, what=what)

    def discard(self, holder: Character, relic: RelicInstance) -> bool:
        self.game.discoveries.require_clear()
        self.game.declarations.require_clear()
        if (not self.can_control(holder, holder, relic) or relic.personality == "paranoid"
                or "undroppable" in self._spec(relic).traits):
            return False
        self.game.basic._move_relic(relic, holder.relics, self.ground, who=holder.name,
                                    target=holder.name, what="丢弃遗物")
        return True

    def pick_up(self, holder: Character, relic: RelicInstance) -> bool:
        self.game.discoveries.require_clear()
        self.game.declarations.require_clear()
        if (relic not in self.ground or (relic.bound_uid is not None and relic.bound_uid != holder.uid)
                or not self.can_acquire(holder, innate=self._spec(relic).innate)):
            return False
        self._enter(holder, relic, self.ground, who=holder.name, what="拾取遗物")
        return True

    def finite_items(self, operator: Character | None, holder: Character) -> list[RelicInstance]:
        return [relic for relic in holder.relics if relic.durability is not None and self.can_control(operator, holder, relic)]

    def affected_by_status(self, holder: Character, relic: RelicInstance, effect: str) -> bool:
        return any(status.payload.get(effect) and (relic.personality != "paranoid"
                   or status.payload.get("operator_uid") == relic.bound_uid) for status in holder.active_statuses())

    def active_hp_factor(self, holder: Character, relic: RelicInstance) -> int:
        """One active-use window; costs and unrelated follow-up sheets do not scale."""
        return max((status.values.get("relic_hp_factor", 1) for status in holder.active_statuses()
                    if relic.personality != "paranoid" or status.payload.get("operator_uid") == relic.bound_uid),
                   default=1)

    def destroy(self, operator: Character | None, holder: Character, relic: RelicInstance, *, who: str, what: str) -> None:
        if self.can_control(operator, holder, relic) and relic.durability is not None:
            self.game.basic._move_relic(relic, holder.relics, None, who=who, target=holder.name, what=what)

    def can_operate(self, op: str, operator: Character, holder: Character, relic: RelicInstance) -> bool:
        if not self.can_control(operator, holder, relic):
            return False
        if op in {"toggle_relics", "seal_relic"}:
            return relic.personality != "obsessed"
        if op == "reset_relic_durability":
            return relic.durability is not None
        if op == "destroy_for_discovery":
            spec = self._spec(relic)
            return (relic.durability is not None and bool(spec.active) and relic.borrowed_from is None
                    and not spec.innate and "undroppable" not in spec.traits)
        if op == "take_relic":
            return (operator is not holder and relic.personality != "paranoid" and not relic.sealed
                    and relic.borrowed_from is None and self.can_acquire(operator, innate=self._spec(relic).innate))
        return False

    def available(self, op: str, actor: Character, holder: Character) -> list[RelicInstance]:
        return [r for r in holder.relics if self.can_operate(op, actor, holder, r)]

    def selected(self, sheet: Sheet, op: str, holder: Character, *, preflight: bool = False) -> list[RelicInstance]:
        if sheet.actor is None:
            raise ValueError("遗物操作需要提交操作者")
        count = min(sheet.x, sum(not relic.displaced for relic in holder.relics)) if op == "toggle_relics" else 1
        choice = sheet.submitted_choice("relics", holder.uid)
        options = {r.pickup_seq: r for r in self.available(op, sheet.actor, holder)}
        if (count < 1 or not isinstance(choice, list) or len(choice) != count
                or any(type(key) is not int or key not in options for key in choice) or len(set(choice)) != count):
            raise ValueError("须显式指定对应数量且可操作的遗物实例")
        if preflight and op == "toggle_relics":
            sheet.x = count
        return [options[key] for key in choice]

    def operate(self, sheet: Sheet, op: str, holder: Character, relic: RelicInstance) -> None:
        actor = sheet.actor
        if actor is None or not self.can_operate(op, actor, holder, relic):
            return
        if op == "toggle_relics":
            self._set(holder, relic, "enabled", not relic.enabled, what=sheet.title())
            return
        if op == "take_relic":
            self._set(holder, relic, "borrowed_from", holder.uid, what=sheet.title())
            self._enter(actor, relic, holder.relics, who=actor.name, what=sheet.title())
            affected = actor
        else:
            if relic.sealed:
                for owner in self.game.characters:
                    for status in owner.statuses:
                        if status.payload.get("relic_op") == op and status.payload.get("relic") is relic:
                            if status.remains is not None and status.remains < sheet.x:
                                self.game.basic.set_status_field(owner, status, "remains", sheet.x,
                                                                 who=actor.name, what=sheet.title())
                            return
            self._set(holder, relic, "sealed", True, what=sheet.title())
            affected = holder
        self.game.basic.add_status(
            affected, kind=sheet.title(), source_key=sheet.ability.key if sheet.ability else None,
            remains=sheet.x, payload={"relic_op": op, "relic": relic},
            on_expire=({"op": "release_relic"},), who=actor.name, what="登记遗物持续",
        )

    def release(self, status: Status) -> None:
        relic = status.payload["relic"]
        holder = next((c for c in self.game.characters if relic in c.relics), None)
        if status.payload["relic_op"] == "seal_relic":
            owner = holder or self.game.by_uid(status.owner_uid)
            if owner is not None:
                self._set(owner, relic, "sealed", False, what="解除遗物封印")
            return
        original = self.game.by_uid(relic.borrowed_from)
        source = holder.relics if holder is not None else self.ground if relic in self.ground else None
        if original is not None and source is not None:
            self._set(original, relic, "borrowed_from", None, what="归还遗物")
            if holder is not original:
                # 归还是复原原持有栏，同步旧主的性格与排他。
                self._enter(original, relic, source, who="世界", what="归还遗物")

    def swap_race_relic(self, holder: Character, *, who: str) -> RelicInstance | None:
        old = self.game.innate_relic(holder)
        if old is not None:
            self._set(holder, old, "displaced", True, what="保留换下的种族遗物")
        spec = self.game.registry.race(holder.race_key)
        if spec.innate is not None:
            # 种族置换与到期复原是身份变化，独立于取得新战利品。
            relic = self.game.registry.relic(spec.innate)
            self._enter(holder, self._new_instance(holder, relic), None, who=who, what="置换种族遗物")
        return old

    def remove_race_overlay(self, holder: Character, item: RelicInstance | None, *, who: str) -> None:
        if item is not None and item in holder.relics and "innate_race_relic" in self._spec(item).traits:
            self.game.basic._move_relic(item, holder.relics, None, who=who,
                                        target=holder.name, what="收起临时种族遗物")

    def restore_race_relic(self, holder: Character, prior: RelicInstance | None, *, who: str) -> None:
        self.remove_race_overlay(holder, self.game.innate_relic(holder), who=who)
        if prior is not None and prior in holder.relics:
            self._set(holder, prior, "displaced", False, what="换回保留的种族遗物")

    def mana_gain_boost(self, holder: Character) -> tuple[RelicInstance | None, int]:
        """The largest active factor applies once, not once per copy."""
        chosen, factor = None, 1
        for relic in holder.relics:
            boost = self._spec(relic).mana_gain_factor
            if boost > factor and self.game.relic_passive(holder, relic):
                chosen, factor = relic, boost
        return chosen, factor

    def expire_battle_only(self) -> None:
        basic = self.game.basic
        for holder in self.game.characters:
            for relic in tuple(holder.relics):
                if relic.battle_only:
                    basic._move_relic(relic, holder.relics, None, who="世界", target=holder.name, what="本场遗物到期")
        for relic in tuple(self.ground):
            if relic.battle_only:
                basic._move_relic(relic, self.ground, None, who="世界", target="地面", what="本场遗物到期")

    def battle_end(self) -> None:
        registry = self.game.registry
        for holder in self.game.characters:
            for relic in holder.relics:
                percent = self._spec(relic).battle_end_repair_percent
                if percent and relic.durability is not None and relic.max_durability > relic.durability:
                    gain = ceil_div((relic.max_durability - relic.durability) * percent, 100)
                    self.game.basic.change_relic_durability(holder, relic, gain, who="世界", what="战终恢复已损耐久")
        pending = sorted(((relic, c) for c in self.game.characters for relic in c.relics
                          if relic.personality == "suspicion"), key=lambda pair: pair[0].pickup_seq)
        for relic, holder in pending:
            if relic not in holder.relics:
                continue
            battles = relic.battles + 1
            self._set_profile(holder, relic, "suspicion", battles, what="战终：猜疑场次 +1")
            if battles >= registry.suspicion_battles:
                name = relic.label or self._spec(relic).name
                form, = self.game.basic.random_pool(registry.relic_forms, who=holder.name, what=f"定型：{name}", world=True)
                self._set_profile(holder, relic, form, battles, what="战终：性格定型")
                self.game.emit(f"  定型：{holder.name} 的【{name}】→【{registry.relic_personalities[form]}】")
