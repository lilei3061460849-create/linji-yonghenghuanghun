"""结算单的数据形状：开单时先把“谁、对谁、用什么、多少”写下来。

插手只能发生在结算单上：监听器只能改单上的代价项与效果项，
不能绕过单子直接改角色。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from engine_v2.model import Character
from engine_v2.registry import AbilitySpec

PHASES = ("开单", "付代价", "插手", "执行", "记账", "触发")


@dataclass
class Effect:
    """一段待结算的效果（伤害／回复）。监听器能改它的目标与数值。"""

    eid: int
    kind: str                       # damage / heal
    target: Character
    amount: int
    source: str
    payload: dict[str, Any] = field(default_factory=dict)
    done: bool = False


@dataclass
class CostItem:
    """一笔待付的代价。监听器能把它拆成几笔。"""

    cid: int
    payer: Character
    resource: str                   # mana / hp / cooldown / points / action / relic
    amount: int
    trait: str | None = None
    note: str = ""
    paid: bool = False
    skipped: bool = False
    # 已经处理过这笔代价的监听器（防止自己拆出来的新代价又被自己拆）
    done_listeners: tuple[str, ...] = ()


@dataclass
class Sheet:
    """结算单。"""

    sid: int
    actor: Character
    ability: AbilitySpec
    x: int
    targets: list[Character]
    params: dict[str, Any] = field(default_factory=dict)
    phase: str = "开单"
    original_ability: AbilitySpec | None = None
    effects: list[Effect] = field(default_factory=list)
    costs: list[CostItem] = field(default_factory=list)
    interferences: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    forbid_reason: str | None = None
    valid: bool = True

    def head(self) -> str:
        names = "、".join(t.name for t in self.targets) or "—"
        return f"结算单#{self.sid}：{self.actor.name} → {names} 用【{self.ability.name}】X={self.x}"

    def forbid(self, reason: str) -> None:
        self.valid = False
        self.forbid_reason = reason

    def target_names(self) -> str:
        return "、".join(t.name for t in self.targets) or "—"
