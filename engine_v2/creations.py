"""战斗临时角色的通用入场方式：配点、同一出生配置、进入同一队列。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from engine_v2.basic import BLOOD_PER_POINT, POINTS_PER_MANA
from engine_v2.model import Character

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
            if ops not in ({"lose_hp"}, {"gain_hp"}) or spec.target.mode != "explicit" or spec.requires:
                continue
            hostile = ops == {"lose_hp"}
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

    def disperse(self) -> None:
        for char in list(self.game.characters):
            if char.creation_controller is not None and char.alive and char.present:
                self.game.leave_battle(char, reason="战终消散", check_end=False)
