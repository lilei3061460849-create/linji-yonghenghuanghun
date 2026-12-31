"""道纹实例的时限转移；转移、复制、还原都由账本记下。"""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import AbilityInstance, Character, Status
    from engine_v2.registry import AbilitySpec
    from engine_v2.sheet import Sheet


class AbilityTransfers:
    def __init__(self, game: Game) -> None:
        self.game = game

    def select(self, sheet: Sheet, targets: list[Character], *,
               recipient_domain: str) -> tuple[Character, Character, tuple[str, ...]]:
        if len(targets) != 1:
            raise ValueError("道纹转移须指定一名来源角色")
        source, = targets
        uid = sheet.submitted_choice("targets", "recipient")
        dest = self.game.by_uid(uid) if isinstance(uid, str) else None
        if (dest is None or dest is source or not self.game.special.effect_target_available(dest)
                or (recipient_domain == "creation" and dest.creation_controller is None)):
            raise ValueError("道纹转移须指定一名符合条件的在场接收者")
        keys = sheet.submitted_choice("abilities", source.uid)
        owned = set(source.ability_keys())
        if keys is None and not owned:
            keys = []
        if (not isinstance(keys, list) or len(keys) != min(sheet.x, len(owned))
                or any(not isinstance(k, str) or k not in owned for k in keys) or len(set(keys)) != len(keys)):
            raise ValueError("须显式指定来源角色持有的对应数量道纹")
        acquired = sum(source.ability(key).uses_page for key in keys
                       if not dest.has_ability(key) and key not in dest.forgotten)
        if not self.game.has_free_page(dest, count=acquired):
            raise ValueError("接收者须有足够的死者之页")
        return source, dest, tuple(keys)

    def transfer(self, sheet: Sheet, source: Character, dest: Character, keys: tuple[str, ...], *,
                 remains: int | None, on_expire: tuple[dict, ...]) -> None:
        for key in keys:
            if not self.game.special.effect_target_available(dest):
                return
            instance = source.ability(key)
            if instance is None or dest.has_ability(key) or key in dest.forgotten:
                continue
            who, what = sheet.actor.name, sheet.title()
            retained = self.consume_retention(source, who=who, what=what)
            moved = replace(instance) if retained else instance
            self.game.basic.move_ability(moved, None if retained else source, dest, who=who, what=what)
            self.game.basic.add_status(
                dest, kind="道纹转移", source_key=sheet.ability.key if sheet.ability else None, remains=remains,
                payload={"transfer_instance": moved, "transfer_source": None if retained else source.uid,
                         "finish_at_battle_end": True},
                on_expire=on_expire, who=who, what=f"{what}：登记原持有者",
            )

    def release(self, status: Status) -> None:
        instance: AbilityInstance = status.payload["transfer_instance"]
        origin = self.game.by_uid(status.payload["transfer_source"])
        later = min((s for char in self.game.characters for s in char.statuses
                     if s.payload.get("transfer_instance") is instance and s.sid > status.sid),
                    key=lambda s: s.sid, default=None)
        if later is not None:
            # 连续转移时，接续日后应还原的目的地。
            owner = self.game.by_uid(later.owner_uid)
            self.game.basic.set_status_field(owner, later, "payload",
                                             {**later.payload, "transfer_source": origin.uid if origin else None},
                                             who="世界", what="接续道纹归还记录")
            return
        holder = next((c for c in self.game.characters if c.ability(instance.key) is instance), None)
        if holder is None or holder is origin:
            return
        if origin is not None and (origin.has_ability(instance.key) or instance.key in origin.forgotten):
            origin = None
        self.game.basic.move_ability(instance, holder, origin, who="世界", what="结束道纹转移")

    @staticmethod
    def retention(char: Character) -> Status | None:
        return next((status for status in char.active_statuses()
                     if status.payload.get("retain_transferred_ability")
                     and status.values.get("layers", 0) > 0), None)

    def consume_retention(self, char: Character, *, who: str, what: str) -> bool:
        status = self.retention(char)
        if status is None:
            return False
        left = status.values["layers"] - 1
        self.game.basic.set_status_value(char, status, "layers", left, who=who, what=what)
        if left == 0:
            self.game.basic.remove_status(char, status, who=who, what="保留次数用完")
        return True

    def replace_card(self, char: Character, key: str, dest: AbilitySpec, *, who: str, what: str,
                     archive: bool = False, inherit: bool = False) -> bool:
        source = char.ability(key)
        if source is None or key == dest.key or dest.key in char.forgotten:
            return False
        basic = self.game.basic
        if archive:
            saved = char.get("ability_archive")
            if key not in saved:
                basic.set_cell(char, "ability_archive", {**saved, key: source}, who=who, what=what)
        if not self.consume_retention(char, who=who, what=what):
            basic.remove_ability(char, key, who=who, what=what)
        if not char.has_ability(dest.key):
            result = basic.grant_ability(char, dest.key, self.game.ability_origin(dest), who=who, what=what)
            if inherit:
                delay = char.cooldowns.get(key, 0)
                if delay > char.cooldowns.get(dest.key, 0):
                    basic.set_cell(char, "cooldowns", {**char.cooldowns, dest.key: delay}, who=who, what=what)
                if source.disabled:
                    basic.set_ability_disabled(char, result, True, who=who, what=what)
                    for status in char.statuses:
                        cards = status.payload.get("disabled_cards", ())
                        if any(card is source for card in cards):
                            basic.set_status_field(char, status, "payload", {**status.payload,
                                "disabled_cards": (*cards, result), "disabled": [*status.payload["disabled"], dest.key],
                            }, who=who, what=what)
        return True

    def edit_candidates(self, sheet: Sheet, target: Character, mode: str) -> list[str]:
        if mode == "borrow":
            return [key for key in target.ability_keys()
                    if not sheet.actor.has_ability(key) and key not in sheet.actor.forgotten]
        if sheet.ability is None:
            return []
        dest = sheet.ability.key
        return [key for key in target.ability_keys() if key != dest and dest not in target.forgotten]

    @staticmethod
    def choose_edits(sheet: Sheet, target: Character, candidates: list[str]) -> list[str]:
        raw = sheet.submitted_choice("abilities", target.uid)
        if raw is None and len(candidates) <= sheet.x:
            return candidates
        if (not isinstance(raw, list) or len(raw) != sheet.x
                or any(not isinstance(key, str) or key not in candidates for key in raw)
                or len(raw) != len(set(raw))):
            raise ValueError("须明确提交目标持有的对应数量道纹，不得重复")
        return raw

    def edit_held(self, sheet: Sheet, target: Character, mode: str) -> None:
        candidates = self.edit_candidates(sheet, target, mode)
        who, what = sheet.actor.name, sheet.title()
        if mode == "borrow":
            for key in self.game.basic.random_pool(candidates, count=min(sheet.x, len(candidates)), who=who, what=what):
                spec = self.game.registry.abilities[key]
                self.game.basic.grant_ability(sheet.actor, key, self.game.ability_origin(spec), page_exempt=True,
                                              who=who, what=what)
        elif sheet.ability is not None:
            try:
                selected = self.choose_edits(sheet, target, candidates)
            except ValueError as exc:
                self.game.emit(f"  道纹变化未生效：{exc}")
                return
            for key in selected:
                self.replace_card(target, key, sheet.ability, who=who, what=what, archive=True)

    def restore_archived(self, char: Character, key: str, *, who: str, what: str) -> bool:
        saved = char.get("ability_archive")
        source = saved.get(key)
        if (source is None or key in char.forgotten or char.has_ability(key)
                or (source.uses_page and not self.game.has_free_page(char))):
            return False
        self.game.basic.move_ability(source, None, char, who=who, what=what)
        self.game.basic.set_cell(char, "ability_archive", {k: v for k, v in saved.items() if k != key},
                                 who=who, what=what)
        return True
