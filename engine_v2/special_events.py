"""异变、迷失、救赎、癌变和雕塑：两代引擎读同一份《死者之书》结构化参数。"""
from __future__ import annotations

from contextlib import contextmanager
from fractions import Fraction
from math import ceil
from typing import TYPE_CHECKING

from engine_v2.arithmetic import ceil_div
from engine_v2.model import RelicInstance

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character


def _scaled(value: int, ratio: float) -> int:
    return ceil(value * Fraction(str(ratio)))


class SpecialEvents:
    def __init__(self, game: Game) -> None:
        self.game = game
        self.lost = game.registry.lethal_events["mishi"]
        self.heal_threshold = game.registry.lethal_events["aibian"]
        self.stagnation = game.registry.lethal_events["fanyong"]
        special = game.registry.special_events
        self.redemption = special["jiu_shu"]
        self.sculpture = special["diaosu"]
        self.monster_race = game.registry.race_by_name(self.lost["excluded_entity_types"][0]).key
        self.pending_redemption: dict | None = None
        self.candidates: dict[str, bool] = {}
        self._deferred_redemption: set[str] = set()
        self.sculptures: list[dict] = []
        self.heal_products: list[dict] = []
        self.sculpture_round = 0
        self.zero_mana_rounds: dict[str, int] = {}

    def is_monster(self, char: Character) -> bool:
        return char.race_key == self.monster_race

    @staticmethod
    def suppressed(char: Character) -> bool:
        return any(s.payload.get("suppress_special_events") and not s.suspended for s in char.statuses)

    def mutation_threshold(self, char: Character) -> int:
        points = self.game.basic.panel_cost(char, exclude_overflow=True)
        return _scaled(points, self.lost["threshold_ratio"])

    def birth_layers(self, points: int) -> int:
        return _scaled(points, self.lost["monster_birth_ratio"])

    def grant_mutation_immunities(self, char: Character) -> None:
        if not char.alive or not self.is_monster(char):
            return
        granted = list(char.get("mutation_immunities"))
        pool = self.lost["mutation_immunity_events"]
        # 每满一档才获得一次抽取资格。
        earned = min(len(pool), char.mutation // self.lost["mutation_immunity_interval"])
        count = max(0, earned - sum(name in granted for name in pool))
        for name in self.game.basic.random_pool(pool, who=char.name, what="异变免疫", count=count,
                                               eligible=lambda option: option not in granted):
            self.game.basic.grant_immunity(char, name)
            self.game.emit(f"  异变：{char.name} 获得【{name}】免疫")

    def recheck(self, char: Character, changed: str, *, source_uid: str | None = None) -> None:
        """检查点在基本动作后，复合数值同步和状态台账须已完整落地。"""
        if not char.alive or self.suppressed(char):
            return
        if changed != "hp" and not self.is_monster(char):
            threshold = self.mutation_threshold(char)
            if char.mutation >= threshold:
                self.game.die(char, reason=f"迷失（异变{char.mutation}≥{threshold}）",
                              corpse_race=self.monster_race)
        if changed != "race_key":
            self.check_redemption(char, source_uid=source_uid)

    def record_heal(self, char: Character, applied: int, *, factor: int, excluded: bool) -> int:
        """算本笔实增；放大只影响判定，下一次回复消费一次性叠层。"""
        if not self.game.round_no or self.game.battle_over:
            return 0
        doublings = 0
        for status in char.active_statuses():
            layers = status.values.get("next_heal_doublings", 0)
            if layers > 0:
                doublings += layers
                self.game.basic.detach_status(char, status, who=char.name, what="用完一次回复判定倍率")
        if excluded or applied <= 0 or self.game.basic.hp_cap_exempt(char):
            return 0
        # 只需比较门槛；溢出的倍数没有额外效果，也不应构造无界整数。
        return applied * factor << min(doublings, char.blood_limit.bit_length())

    def resolve_heal_threshold(self, char: Character, counted: int) -> bool:
        if not counted or not self.effect_target_available(char) or self.suppressed(char):
            return False
        name = self.heal_threshold["name"]
        if name in self.game.immune_causes(char):
            return False
        threshold = _scaled(char.blood_limit, self.heal_threshold["threshold_ratio"])
        if not threshold or counted < threshold:
            return False
        self.game.emit(f"【{name}】{char.name} 本笔计入量 {counted}≥{threshold}")
        if not self.is_monster(char):
            return self.game.die(char, cause=name, reason=name)
        if not self.game.leave_battle(char, reason=name, cause=name, check_end=False):
            return False
        key = self.heal_threshold["reward_relic_key"]
        spec = self.game.registry.relic(key)
        owner = self.game.book_owner
        relic = None if owner is None else self.game.basic.grant_relic(owner, key, who="世界", what=f"{name}产物入库")
        self.heal_products.append({"uid": char.uid, "name": spec.name, "holder_uid": owner.uid if relic else None,
                                   "relic": relic if relic else RelicInstance(key, spec.durability)})
        self.game.emit(f"  产物：{spec.name}" + (f"由{owner.name}取得" if relic else "未入持有栏"))
        self.game.check_battle_end()
        return True

    def redemption_hp_threshold(self, char: Character) -> int:
        return _scaled(char.blood_limit, self.redemption["hp_threshold_ratio"])

    def low_hp_monster(self, char: Character) -> bool:
        return (self.is_monster(char) and not char.is_zeroed
                and char.hp <= self.redemption_hp_threshold(char))

    @contextmanager
    def defer_redemption(self, char: Character):
        """复合代价结算期间只延迟该目标，不影响其他角色。"""
        already_deferred = char.uid in self._deferred_redemption
        self._deferred_redemption.add(char.uid)
        try:
            yield
        finally:
            if not already_deferred:
                self._deferred_redemption.discard(char.uid)

    def effect_target_available(self, char: Character) -> bool:
        return char.alive and char.present and char.uid not in self.candidates

    def _can_redeem(self, char: Character, *, force: bool) -> bool:
        return (char in self.game.characters and char.alive and char.present and not char.is_zeroed
                and self.is_monster(char) and not self.suppressed(char) and char.uid not in self._deferred_redemption
                and (force or (self.low_hp_monster(char) and char.mutation < self.mutation_threshold(char))))

    def check_redemption(self, char: Character, *, force: bool = False,
                         source_uid: str | None = None) -> bool:
        """强制入口供遗物代价结算后调用；使用前的低血资格由遗物使用方确认。"""
        if self.game.battle_over or not self._can_redeem(char, force=force):
            return False
        if self.pending_redemption is not None:
            self.candidates[char.uid] = self.candidates.get(char.uid, False) or force
        else:
            self.pending_redemption = {"uid": char.uid, "forced": force,
                                       "blood_limit": char.blood_limit, "mana_limit": char.mana_limit,
                                       "source_uid": source_uid, "mutation": char.mutation}
            self.game.leave_battle(char, reason=self.redemption["name"], check_end=False)
            self.game.emit(f"【救赎】{char.name} 融化离场，待选择：接纳或终结")
        return True

    def resolve_redemption(self, option: str, *, recipient: Character,
                           name: str | None = None) -> Character | None:
        """显式指定接纳／终结者；v2 不假定有固定主角。返回新建的待命员工。"""
        from engine_v2.model import Character

        if self.pending_redemption is None:
            raise ValueError("没有待结算的救赎")
        pending = self.pending_redemption
        char = self.game.by_uid(pending["uid"])
        if recipient not in self.game.characters or not recipient.alive or not recipient.present:
            raise ValueError("须由在场的存活角色结算救赎")
        if option not in ("接纳", "终结"):
            raise ValueError("救赎须选择接纳或终结")
        recruit = None
        if char is not None and char.alive and not char.is_zeroed and not char.present:
            if option == "接纳":
                if not name or not name.strip() or any(c.name == name.strip() for c in self.game.characters):
                    raise ValueError("接纳须提供未被使用的名字")
                blood, mana = (ceil_div(pending[k], 2) for k in ("blood_limit", "mana_limit"))
                race = self.game.registry.race_by_name(self.redemption["redeemed_race"])
                recruit = Character(f"redeemed:{char.uid}", name.strip(), race_key=race.key,
                                    faction_key=recipient.faction_key, blood_limit=blood,
                                    mana_limit=mana, hp=blood, mana=mana, points=0, present=False)
                self.game.basic.add_character(recruit, who=recipient.name, what="救赎：接纳待命员工")
                if race.innate:
                    relic = self.game.registry.relic(race.innate)
                    self.game.basic.grant_relic(recruit, relic.key, relic.durability,
                                                who="世界", what="先天遗物")
            else:
                self.game.die(char, killer_uid=recipient.uid, reason="救赎·终结")
        self.pending_redemption = None
        self.recheck_redemptions()
        self.game.check_battle_end()
        return recruit

    def recheck_redemptions(self) -> None:
        if self.pending_redemption is not None:
            return
        while self.candidates:
            uid = next(iter(self.candidates))
            force = self.candidates.pop(uid)
            char = self.game.by_uid(uid)
            if char is not None and self.check_redemption(char, force=force):
                return
        for char in self.game.characters:
            if self.check_redemption(char):
                return

    def resolve_stagnation(self, char: Character) -> None:
        rule = self.stagnation
        name = rule["name"]
        self.game.basic.set_cell(char, "no_net_change_rounds", 0, who="世界", what=f"{name}清除计数")
        if self.suppressed(char) or name in self.game.immune_causes(char):
            return
        owner = self.game.book_owner
        if self.game.die(char, cause=name, reason=name, check_end=False) and self.is_monster(char):
            if owner is not None and owner.alive and owner.present:
                self.game.basic.grant_relic(owner, rule["reward_relic_key"], who="世界", what=f"{name}产物入库")
        self.game.check_battle_end()

    def settle_round_end(self, recipient: Character | None = None) -> None:
        round_no = self.game.round_no
        if not round_no or self.sculpture_round == round_no or self.game.battle_over:
            return
        previous = self.zero_mana_rounds if self.sculpture_round == round_no - 1 else {}
        self.sculpture_round = round_no
        zero = [c for c in self.game.characters if c.alive and c.present
                and c.mana_limit >= self.sculpture["min_mana_limit"] and c.mana == 0]
        eligible = [c for c in zero if not self.game.cycles.blocked(c)]
        self.zero_mana_rounds = {c.uid: previous.get(c.uid, 0) + (c in eligible) for c in zero}
        products = []
        for char in eligible:
            if (self.zero_mana_rounds[char.uid] >= self.sculpture["threshold"]
                    and char.alive and char.present and not self.suppressed(char)
                    and self.game.leave_battle(char, reason=self.sculpture["name"],
                                               cause=self.sculpture["name"], check_end=False)):
                self.zero_mana_rounds.pop(char.uid)
                durability = max(self.sculpture["durability_min"], _scaled(
                    char.get("battle_start_blood_limit"), self.sculpture["durability_ratio"]))
                products.append((char, durability))
        for char, durability in products:
            self._produce_sculpture(char, durability, recipient)
        self.recheck_redemptions()
        if products:
            self.game.check_battle_end()

    def _produce_sculpture(self, char: Character, durability: int,
                           recipient: Character | None) -> None:
        key = self.sculpture["relic_key"]
        name = f"{char.name}{self.sculpture['name']}"
        relic = RelicInstance(key, durability, label=name)
        holder = None
        if recipient is not None and recipient.alive and recipient.present:
            relic = self.game.basic.grant_relic(recipient, key, durability, who="世界",
                                                what="雕塑产物入库", label=name)
            if relic is not None:
                holder = recipient.uid
            else:
                self.game.emit(f"  {recipient.name} 的持有栏保留原状，产物【{name}】未入库")
        self.sculptures.append({"uid": char.uid, "name": name, "durability": durability,
                                "holder_uid": holder, "relic": relic})
        self.game.emit(f"【雕塑】{char.name} 化为雕塑遗物（耐久 {durability}/{durability}）")

    def checkpoint(self) -> tuple:
        return (self.pending_redemption, dict(self.candidates), list(self.sculptures),
                self.sculpture_round, dict(self.zero_mana_rounds), list(self.heal_products))

    def restore(self, checkpoint: tuple) -> None:
        pending, candidates, sculptures, self.sculpture_round, zero, heal_products = checkpoint
        self.pending_redemption = pending
        self.candidates = dict(candidates)
        self.sculptures = list(sculptures)
        self.zero_mana_rounds = dict(zero)
        self.heal_products = list(heal_products)
