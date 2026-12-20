"""Ordered runtime ledger for actual target-selection events.

A sequence records only units the caller actually resolves. It deliberately accepts
repeated entities: a repeated hit on the same target is a new selection event, while
copied damage never enters this ledger unless the action explicitly selects again.
"""
from __future__ import annotations

from typing import Any


class SelectionSequence:
    """Collect selection results in resolution order for one action/effect chain."""

    def __init__(self, combat: Any, actor: Any, *, source: str = "",
                 expected_targets: list[Any] | tuple[Any, ...] | None = None):
        self.combat = combat
        self.actor = actor
        self.source = str(source or "")
        self.expected_targets = (None if expected_targets is None
                                 else tuple(expected_targets))
        self.results: list[dict] = []
        self.actual_targets: list[Any] = []

    def select(self, target: Any, *, consume_shelter: bool = True,
               allow_flying_target: bool = False) -> dict:
        """Resolve one candidate and append any legal actual selection without deduping."""
        attempt_index = len(self.results)
        selection_index = len(self.actual_targets)
        if self.expected_targets is not None:
            if attempt_index >= len(self.expected_targets):
                raise ValueError("实际选择单位数超过已提交的有序目标序列")
            if target is not self.expected_targets[attempt_index]:
                raise ValueError(f"实际选择顺序错位：第{attempt_index + 1}个单位与目标序列不符")
        result = self.combat._resolve_selection_event(
            self.actor, target,
            consume_shelter=consume_shelter,
            allow_flying_target=allow_flying_target,
            selection_index=selection_index,
            selection_source=self.source,
            selection_sequence=self,
        )
        self.results.append(result)
        if result.get("selection_occurred"):
            self.actual_targets.append(target)
        return result

    def select_many(self, targets: list[Any] | tuple[Any, ...], *,
                    consume_shelter: bool = True,
                    allow_flying_target: bool = False) -> list[dict]:
        """Resolve an explicit ordered target/hit sequence; duplicates are preserved."""
        if not isinstance(targets, (list, tuple)):
            raise TypeError("实际目标／命中序列必须是有序 list 或 tuple")
        if self.expected_targets is not None and len(self.results) + len(targets) > len(self.expected_targets):
            raise ValueError("实际选择单位数超过已提交的有序目标序列")
        return [self.select(target, consume_shelter=consume_shelter,
                             allow_flying_target=allow_flying_target)
                for target in targets]
