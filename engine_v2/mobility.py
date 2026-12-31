"""Temporary absence and advancing a voluntary withdrawal."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character


class FieldMobility:
    def __init__(self, game: Game) -> None:
        self.game = game
        self.completed_withdrawal_uid: str | None = None

    def withdrawal_block(self) -> str | None:
        for char in self.game.characters:
            if char.present and char.alive:
                relic = self.game.relic_with_trait(char, "block_withdrawal", passive=True)
                if relic is not None:
                    return f"【{self.game.registry.relic(relic.key).name}】生效中，不能脱离"
        return None

    def delay(self, char: Character, rounds: int, *, who: str, what: str) -> None:
        if not self.game.special.effect_target_available(char) or rounds < 1:
            return
        due = self.game.round_no + rounds
        self.game.basic.set_cell(char, "return_round", due, who=who, what=what)
        self.game.basic.set_cell(char, "present", False, who=who, what=what)
        self.game.order[:] = [other for other in self.game.order if other is not char]
        self.game.emit(f"  暂离：{char.name} 于第{due}回合回场（不算离场或命零）")

    def has_pending_returns(self) -> bool:
        return any(char.alive and char.get("return_round") > 0 for char in self.game.characters)

    def return_due(self) -> None:
        game = self.game
        ready = sorted((char for char in game.characters if char.alive
                        and 0 < char.get("return_round") <= game.round_no), key=game.sort_key)
        for char in ready:
            game.basic.set_cell(char, "return_round", 0, who="世界", what="暂离期满")
            game.basic.set_cell(char, "present", True, who="世界", what="回场：原阵营原角色")
            game.basic.set_cell(char, "returned_round", game.round_no, who="世界", what="记录回场回合")
            game.emit(f"  回场：{char.name} 回到阵营 {char.faction_key}")

    def advance_withdrawal(self, char: Character, layers: int, *, who: str, what: str) -> None:
        game = self.game
        if layers <= 0 or game.battle_over or not game.special.effect_target_available(char):
            return
        total = char.get("withdrawal_layers") + layers
        game.basic.set_cell(char, "withdrawal_layers", total, who=who, what=what, undo_as_delta=True)
        enemy_limit = max((other.mana_limit for other in game.characters
                           if game.is_enemy(other, char) and game.special.effect_target_available(other)), default=0)
        threshold = max(0, enemy_limit - char.mana_limit)
        game.emit(f"  脱离进度：{char.name} {total}/{threshold}")
        if total < threshold or self.withdrawal_block():
            return
        game.basic.set_cell(char, "withdrawal_layers", 0, who=who, what="达成脱离，清除已用进度")
        if game.book_owner is not None and not game.is_enemy(char, game.book_owner):
            game.end_by_withdrawal()
            self.completed_withdrawal_uid = char.uid  # 只有实际达标的玩家侧脱战可提交地图。
        else:
            game.leave_battle(char, reason="达成脱离")

    def clear_returns(self) -> None:
        for char in self.game.characters:
            if char.get("return_round"):
                self.game.basic.set_cell(char, "return_round", 0, who="世界", what="战斗结束，清除回场登记")
                if char.alive:
                    self.game.basic.set_cell(char, "present", True, who="世界", what="战斗结束，结束暂离")
            if char.get("returned_round"):
                self.game.basic.set_cell(char, "returned_round", 0, who="世界", what="战斗结束，清除回场回合")
