"""结算单的数据形状：开单时先把“谁、对谁、用什么、多少”写下来。

插手只能发生在结算单上：监听器只能改单上的代价项与效果项，
不能绕过单子直接改角色。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from engine_v2.model import AbilityInstance, Character, RelicInstance, Status
from engine_v2.registry import AbilitySpec

if TYPE_CHECKING:
    from engine_v2.corpses import Corpse
    from engine_v2.declarations import DeclarationInput
    from engine_v2.targeting import TargetCondition

PHASES = ("开单", "付代价", "插手", "执行", "记账", "触发")


@dataclass
class Effect:
    """一段待结算的效果（伤害／回复）。监听器能改它的目标与数值。"""

    eid: int
    kind: str                       # damage / heal
    target: Character
    amount: int
    source: str                     # 造成它的道纹／状态／事件（显示用）
    source_uid: str | None = None   # 是谁造成的（触发产生的效果＝触发者）
    payload: dict[str, Any] = field(default_factory=dict)
    uses_selected_target: bool = False
    done: bool = False
    actual_damage: int = 0      # 格挡、修正与封顶后的待扣伤害（可以大于剩余生命）。
    actual_life_loss: int = 0   # 生命格子的实扣量，不减后续的回复。
    shield_absorptions: dict[Character, int] = field(default_factory=dict)  # 实耗格挡；不把整段抵消层计入。


@dataclass
class CostItem:
    """一笔待付的代价。监听器能把它拆成几笔。"""

    cid: int
    payer: Character
    resource: str                   # mana / hp / points / action / relic / …
    amount: int
    nominal_payer: Character | None = None
    echoed: bool = False
    nominal: int = 0                # 名义支付量（数据里写的 X，同担倍付按它算倍数）
    clamp: bool = False             # 强加的代价：资源不足扣至 0（生命不足正常命零）
    trait: str | None = None
    note: str = ""
    relic: RelicInstance | None = None
    passive: bool = False             # 遗物被动代价
    paid: bool = False
    actual: int = 0                  # 实付（排除抵扣与未付份额）
    skipped: bool = False
    # 已经处理过这笔代价的监听器（防止自己拆出来的新代价又被自己拆）
    done_listeners: tuple[str, ...] = ()


@dataclass
class Sheet:
    """结算单。"""

    sid: int
    actor: Character | None
    ability: AbilitySpec | None     # 事件单没有道纹，用 label 说话
    x: int
    targets: list[Character]
    params: dict[str, Any] = field(default_factory=dict)
    phase: str = "开单"
    kind: str = "ability"           # ability / event / relic
    relic: RelicInstance | None = None
    relic_hp_factor: int = 1
    label: str = ""                 # 事件单的名字（回终、命零……）
    event: str | None = None        # 这张单是哪个事件点开的
    subject: Character | None = None  # 事件的主角（命零的人、行动完毕的人、状态的主人）
    # 同一条监听在这张原始结算里最多“触发”一次（只约束会产生新效果的监听）
    triggered: set[str] = field(default_factory=set)
    original_ability: AbilitySpec | None = None
    effects: list[Effect] = field(default_factory=list)
    costs: list[CostItem] = field(default_factory=list)
    interferences: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    random_pools: dict[str, tuple[str, ...]] = field(default_factory=dict)
    hit_parts: tuple[int, ...] | None = None
    opening_target_flags: set[tuple[str, str]] = field(default_factory=set)
    allow_airborne_target: bool = False
    status_choices: dict[tuple[str, str], tuple[int, ...]] = field(default_factory=dict)
    declaration_inputs: tuple[DeclarationInput, ...] = ()
    declaration_source: str = ""
    scene_target: str | None = None
    activation_control: Status | None = None
    selection_controls: tuple[Status, ...] = ()
    selection_count: int = 0
    selection_cursor: int = 0
    spell_actions: int = 0
    cooldown_permission: AbilityInstance | None = None
    call_depth: int = 0
    call_plans: dict[int, Any] = field(default_factory=dict)
    frozen_choices: dict[str, tuple[AbilityInstance, ...]] = field(default_factory=dict)
    discovery_removals: dict[tuple[int, str], tuple[RelicInstance, int]] = field(default_factory=dict)
    forbid_reason: str | None = None
    valid: bool = True
    automatic: bool = False
    corpse_targets: tuple[Corpse, ...] = ()
    target_conditions: tuple[TargetCondition, ...] = ()  # 遗物／法术附加条件，及改写前的原始限制
    failed_target_conditions: set[str] = field(default_factory=set)

    def targets_for_scope(self, scope: str, targets: list[Character] | None = None) -> list[Character]:
        targets = self.targets if targets is None else targets
        failed = self.failed_target_conditions
        if failed and scope == "selected":
            return [target for target in targets if target.uid not in failed]
        if failed and scope == "all_except_selected" and targets is not self.targets:
            # 落选者不能重新作为「未选择的人」吃到本单效果。
            return [*targets, *(target for target in self.targets if target.uid in failed and target not in targets)]
        return targets

    @property
    def effective_targets(self) -> list[Character]:
        return self.targets_for_scope("selected")

    def allows_hit_batch(self, target: Character, op: dict[str, Any]) -> bool:
        flag = op.get("opening_target_flag")
        return flag is None or (target.uid, flag) in self.opening_target_flags

    def submitted_choice(self, channel: str, key: str) -> Any:
        """统一提交形状：params.choices[channel][key]。"""
        choices = self.params.get("choices")
        data = choices.get(channel) if isinstance(choices, dict) else None
        return data.get(key) if isinstance(data, dict) else None

    def title(self) -> str:
        """这张单在账本／日志里的名字。"""
        if self.ability is not None:
            return self.ability.name
        return self.label or "事件"

    def head(self) -> str:
        names = "、".join(t.name for t in self.targets) or "—"
        return f"结算单#{self.sid}：{self.actor.name} → {names} 用【{self.title()}】X={self.x}"

    def describe(self) -> str:
        """事件单的一行说明。"""
        if self.kind == "event":
            who = self.subject.name if self.subject is not None else "全场"
            return f"{self.title()}（{who}）"
        return f"{self.actor.name if self.actor else '—'} 用【{self.title()}】X={self.x}"

    def forbid(self, reason: str) -> None:
        self.valid = False
        self.forbid_reason = reason

    def target_names(self) -> str:
        return "、".join(t.name for t in self.targets) or "、".join(c.cid for c in self.corpse_targets) or "—"
