"""尸体是战斗账本的快照记录；角色名单保持独立。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character


@dataclass(frozen=True)
class PanelSnapshot:
    blood_limit: int
    hp: int
    mana_limit: int
    mana: int

    @classmethod
    def capture(cls, char: Character) -> PanelSnapshot:
        return cls(char.blood_limit, char.hp, char.mana_limit, char.mana)


@dataclass(frozen=True)
class Corpse:
    cid: str
    name: str
    source_uid: str
    source: str                # death / template
    reason: str
    race_key: str
    panel: PanelSnapshot       # 死亡判定前、或作为模板时的数值
    pre_zero: PanelSnapshot | None = None
    destroyed: bool = True


class CorpseBook:
    def __init__(self, game: Game) -> None:
        self.game = game
        self._seq = 0
        self._records: dict[str, Corpse] = {}
        self._claimed: dict[str, bool] = {}

    @property
    def records(self) -> tuple[Corpse, ...]:
        return tuple(self._records.values())

    def _add(self, char: Character, *, source: str, reason: str, race_key: str,
             panel: PanelSnapshot, pre_zero: PanelSnapshot | None, who: str) -> Corpse:
        self._seq += 1
        cid = f"corpse:{self._seq}"
        corpse = Corpse(cid, char.name, char.uid, source, reason, race_key, panel, pre_zero)
        self.game.basic.record_ruling(self._records, cid, corpse, who=who,
                                      what=reason, field="corpse.registered")
        return corpse

    def record_death(self, char: Character, *, reason: str, corpse_race: str | None) -> Corpse:
        return self._add(char, source="death", reason=reason, race_key=corpse_race or char.race_key,
                         panel=PanelSnapshot.capture(char), who="世界",
                         pre_zero=char.get("pre_zero_panel") if char.is_zeroed else None)

    def record_template(self, template: Character, *, count: int, who: str, what: str) -> tuple[Corpse, ...]:
        panel = PanelSnapshot.capture(template)
        return tuple(self._add(template, source="template", reason=what, race_key=template.race_key,
                               panel=panel, pre_zero=None, who=who) for _ in range(count))

    def available(self, source: str | None) -> tuple[Corpse, ...]:
        return tuple(c for c in self._records.values() if (source is None or c.source == source)
                     and c.cid not in self._claimed)

    def claim(self, corpse: Corpse, *, who: str, what: str) -> bool:
        if self._records.get(corpse.cid) is not corpse or corpse.cid in self._claimed:
            return False
        self.game.basic.record_ruling(self._claimed, corpse.cid, True, who=who,
                                      what=what, field="corpse.claimed")
        return True
