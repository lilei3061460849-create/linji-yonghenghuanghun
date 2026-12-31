"""账本：每笔改动记下改前的值，可倒回到某个检查点。

倒回的口径（本单第四节）：
- 位置／状态／格子的值照账本还原；
- 已经付过的代价不退（法力、生命、出手、耐久、冷却、属性点）——这些条目记成
  `restorable=False`；
- 声明与单项判定按账本撤销；经裁定确认、机制明确可复用的先例不随战场倒回。
- 随机结果重掷：检查点之后的随机抽取记录作废，重新抽取。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Change:
    seq: int
    round_no: int
    who: str
    what: str
    target: str
    field_name: str
    before: Any
    after: Any
    restorable: bool = True
    undo: Callable[[], None] | None = None


@dataclass
class Draw:
    seq: int
    round_no: int
    who: str
    what: str
    value: Any
    seed: int
    result_index: int  # 1-based position in the eligible pool for this draw
    pool_size: int
    first_index: int | None = None  # The unused first roll, when a reroll replaced it.
    stream: str = "battle"  # World draws use the independent seed f"{seed}:world".


@dataclass
class Ledger:
    changes: list[Change] = field(default_factory=list)
    draws: list[Draw] = field(default_factory=list)
    _seq: int = 0
    check_writable: Callable[[], None] | None = field(default=None, repr=False, compare=False, kw_only=True)

    def next_seq(self) -> int:
        if self.check_writable is not None:
            self.check_writable()
        self._seq += 1
        return self._seq

    def record(
        self,
        *,
        round_no: int,
        who: str,
        what: str,
        target: str,
        field_name: str,
        before: Any,
        after: Any,
        restorable: bool = True,
        undo: Callable[[], None] | None = None,
    ) -> Change:
        change = Change(
            seq=self.next_seq(),
            round_no=round_no,
            who=who,
            what=what,
            target=target,
            field_name=field_name,
            before=before,
            after=after,
            restorable=restorable,
            undo=undo,
        )
        self.changes.append(change)
        return change

    def record_draw(self, *, round_no: int, who: str, what: str, value: Any,
                    seed: int, result_index: int, pool_size: int, first_index: int | None = None,
                    stream: str = "battle") -> Draw:
        draw = Draw(seq=self.next_seq(), round_no=round_no, who=who, what=what, value=value, seed=seed,
                    result_index=result_index, pool_size=pool_size, first_index=first_index, stream=stream)
        self.draws.append(draw)
        return draw

    def checkpoint(self) -> tuple[int, int]:
        return (len(self.changes), len(self.draws))

    def rewind(self, checkpoint: tuple[int, int]) -> dict[str, Any]:
        """照账本还原到检查点。不可倒回的条目保留，随机记录作废。"""
        if self.check_writable is not None:
            self.check_writable()
        change_count, draw_count = checkpoint
        undone: list[Change] = []
        kept: list[Change] = []
        for change in reversed(self.changes[change_count:]):
            if change.restorable and change.undo is not None:
                change.undo()
                undone.append(change)
            else:
                kept.append(change)
        del self.changes[change_count:]
        # 已付代价等不可倒回的记录仍留在账本里。
        for change in sorted(kept, key=lambda c: c.seq):
            self.changes.append(change)
        voided = len(self.draws) - draw_count
        del self.draws[draw_count:]
        return {"undone": undone, "kept": kept, "voided_draws": voided}

    def tail(self, n: int = 0) -> list[Change]:
        return self.changes[n:] if n else list(self.changes)
