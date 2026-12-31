"""Character cycles run independently of world time and action seats."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character

ROUND_EVENTS = frozenset({"round.begin", "round.increase", "round.end"})
_PROGRESS_FIELDS = ("hp", "mana", "blood_limit", "mana_limit", "points", "fake_points", "mutation", "depletion",
                    "race_key", "faction_key", "alive", "present", "return_round", "withdrawal_layers", "role_count")


class CharacterCycles:
    def __init__(self, game: Game) -> None:
        self.game = game

    def blocked(self, char: Character) -> bool:
        return self.game.round_no > 0 and char.get("blocked_cycle_round") == self.game.round_no

    def receives(self, char: Character, event: str, ctx: dict) -> bool:
        if event not in ROUND_EVENTS:
            return True
        local = ctx.get("cycle_owner")
        return char is local if local is not None else not self.blocked(char)

    def _consume(self, char: Character, label: str) -> bool:
        status = next((s for s in char.active_statuses() if s.values.get("skip_cycles", 0) > 0), None)
        if status is None:
            return False
        left = status.values["skip_cycles"] - 1
        if not left:
            self.game.basic.detach_status(char, status, who="世界", what="已用完回合阻断")
        else:
            self.game.basic.set_status_value(char, status, "skip_cycles", left, who="世界", what="消费一次回合阻断")
        self.game.emit(f"  回合阻断：{char.name} 跳过{label}，本次不结算")
        return True

    def begin_world(self) -> None:
        basic = self.game.basic
        for char in self.game.characters:
            if char.alive and char.present:
                basic.set_cell(char, "changed_this_round", False, who="世界", what="开始本回合的进展记录")
                if self._consume(char, "普通回合"):
                    basic.set_cell(char, "blocked_cycle_round", self.game.round_no, who="世界", what="本次普通回合被阻断")

    def advance(self, char: Character, amount: int) -> None:
        game = self.game
        for _ in range(amount):
            if game.battle_over or not game.special.effect_target_available(char):
                break
            if self._consume(char, "额外回合"):
                continue
            extra = {"cycle_owner": char}
            for event in ("round.begin", "round.increase", "round.end"):
                game.open_event(event, subject=char, label=f"{char.name} 额外回合·{event}", extra=extra)
                if not game.special.effect_target_available(char):
                    break
            if not game.special.effect_target_available(char):
                break
            self.settle_progress([char], extra=True)
            if game.special.effect_target_available(char) and not game.battle_over:
                game._tick_durations(char, extra_cycle=True)

    def fingerprint(self) -> tuple:
        """Ignore action budgets and bookkeeping which do not change the battlefield."""
        return tuple((char.uid, tuple(char.get(field) for field in _PROGRESS_FIELDS),
                      tuple((s.kind, s.remains, tuple(sorted(s.values.items())), s.suspended, s.payload.get("source_uid"))
                            for s in char.statuses),
                      tuple((a.key, a.disabled, char.cooldowns.get(a.key, 0)) for a in char.abilities),
                      tuple((g.gid, g.kind) for g in char.groups)) for char in self.game.characters)

    def record_progress(self, char: Character, before: tuple) -> None:
        if not char.get("changed_this_round") and before != self.fingerprint():
            self.game.basic.set_cell(char, "changed_this_round", True, who=char.name, what="本回合改变了战场")

    def settle_progress(self, chars: list[Character], *, extra: bool = False) -> None:
        game = self.game
        ready = []
        for char in chars:
            if not game.special.effect_target_available(char) or (not extra and self.blocked(char)):
                continue
            count = 0 if not extra and char.get("changed_this_round") else char.get("no_net_change_rounds") + 1
            game.basic.set_cell(char, "no_net_change_rounds", count, who="世界", what="连续未改变战场的回合")
            if count >= game.special.stagnation["threshold"]:
                ready.append(char)
        for char in sorted(ready, key=lambda c: c.hp):
            if game.battle_over:
                break
            if game.special.effect_target_available(char):
                game.special.resolve_stagnation(char)
