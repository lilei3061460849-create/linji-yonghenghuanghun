"""道纹实例的时限转移；转移、复制、还原都由账本记下。"""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import AbilityInstance, Character, Status
    from engine_v2.sheet import Sheet


class AbilityTransfers:
    def __init__(self, game: Game) -> None:
        self.game = game

    def select(self, sheet: Sheet, *, recipient_domain: str) -> tuple[Character, Character, tuple[str, ...]]:
        if len(sheet.targets) != 1:
            raise ValueError("道纹转移须指定一名来源角色")
        source, = sheet.targets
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
        acquired = sum(source.ability(key).origin != "innate" for key in keys
                       if not dest.has_ability(key) and key not in dest.forgotten)
        used = self.game.acquired_count(dest) + sum(not self.game.registry.relic(r.key).innate for r in dest.relics)
        if acquired and not self.game.special.is_monster(dest) and used + acquired > self.game.page_limit:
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
            retention = next((status for status in source.active_statuses()
                              if status.payload.get("retain_transferred_ability")
                              and status.values.get("layers", 0) > 0), None)
            moved = replace(instance) if retention is not None else instance
            who, what = sheet.actor.name, sheet.title()
            if retention is not None:
                left = retention.values["layers"] - 1
                self.game.basic.set_status_value(source, retention, "layers", left, who=who, what=what)
                if left == 0:
                    self.game.basic.remove_status(source, retention, who=who, what="保留次数用完")
            self.game.basic.move_ability(moved, source if retention is None else None, dest, who=who, what=what)
            self.game.basic.add_status(
                dest, kind="道纹转移", source_key=sheet.ability.key, remains=remains,
                payload={"transfer_instance": moved, "transfer_source": source.uid if retention is None else None,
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
