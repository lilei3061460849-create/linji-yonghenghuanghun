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
        # Keep attempts parallel to results.  This preserves entity identity even when
        # several entities share a display name or a runtime id was reassigned after
        # loading a battle snapshot.
        self.attempted_targets: list[Any] = []
        self.actual_targets: list[Any] = []

    @property
    def last_result(self) -> dict | None:
        return self.results[-1] if self.results else None

    @property
    def last_attempted_target(self) -> Any:
        return self.attempted_targets[-1] if self.attempted_targets else None

    @property
    def first_actual_result(self) -> dict | None:
        return next((result for result in self.results
                     if result.get("selection_occurred")), None)

    def expect_targets(self, targets: list[Any] | tuple[Any, ...]) -> None:
        """Bind the caller's explicit ordered target plan before any selection occurs."""
        if not isinstance(targets, (list, tuple)):
            raise TypeError("实际目标／命中序列必须是有序 list 或 tuple")
        planned = tuple(targets)
        if self.results:
            raise ValueError("已有选择事件的账本不能再绑定预期目标")
        if (self.expected_targets is not None
                and (len(self.expected_targets) != len(planned)
                     or any(actual is not expected for actual, expected
                            in zip(self.expected_targets, planned)))):
            raise ValueError("目标选择序列已绑定了不同的预期目标")
        self.expected_targets = planned

    def last_result_for(self, target: Any) -> dict | None:
        """Return the most recent attempt for ``target`` by object identity."""
        return next((result for attempted, result in reversed(
            list(zip(self.attempted_targets, self.results))) if attempted is target), None)

    def was_actually_selected(self, target: Any) -> bool:
        """Whether this sequence contains a legal actual selection of this entity."""
        return any(actual is target for actual in self.actual_targets)

    def results_for(self, target: Any) -> list[dict]:
        """Return all attempts for ``target`` by object identity, in resolution order."""
        return [result for attempted, result in zip(self.attempted_targets, self.results)
                if attempted is target]

    def snapshot(self, ref_for) -> dict:
        """Return a storage-safe snapshot whose entity links are stable reference keys."""
        return {
            "actor_ref": ref_for(self.actor),
            "source": self.source,
            "expected_target_refs": (
                None if self.expected_targets is None
                else [ref_for(target) for target in self.expected_targets]
            ),
            "attempted_target_refs": [ref_for(target) for target in self.attempted_targets],
            "actual_target_refs": [ref_for(target) for target in self.actual_targets],
            "results": [dict(result) for result in self.results],
        }

    @classmethod
    def restore(cls, combat: Any, refs: dict[str, Any], snapshot: dict) -> "SelectionSequence":
        """Restore a saved sequence against the caller's current entity-reference table."""
        actor = refs.get(snapshot.get("actor_ref"))
        if actor is None:
            raise ValueError("暂停选择序列的行动者不在当前战斗实体表中")
        expected_refs = snapshot.get("expected_target_refs")
        expected_targets = (None if expected_refs is None
                            else [refs.get(ref) for ref in expected_refs])
        if expected_targets is not None and any(target is None for target in expected_targets):
            raise ValueError("暂停选择序列包含不在当前战斗实体表中的预期目标")
        sequence = cls(combat, actor, source=snapshot.get("source", ""),
                       expected_targets=expected_targets)
        sequence.attempted_targets = [
            refs.get(ref) for ref in snapshot.get("attempted_target_refs", [])
        ]
        sequence.actual_targets = [
            refs.get(ref) for ref in snapshot.get("actual_target_refs", [])
        ]
        sequence.results = [dict(result) for result in snapshot.get("results", [])]
        if len(sequence.attempted_targets) != len(sequence.results):
            raise ValueError("暂停选择序列的尝试账本与结果数不一致")
        if any(target is None for target in sequence.attempted_targets + sequence.actual_targets):
            raise ValueError("暂停选择序列包含不在当前战斗实体表中的目标")
        expected_actuals = [
            target for target, result in zip(sequence.attempted_targets, sequence.results)
            if result.get("selection_occurred")
        ]
        if (len(expected_actuals) != len(sequence.actual_targets)
                or any(actual is not expected for actual, expected in
                       zip(sequence.actual_targets, expected_actuals))):
            raise ValueError("暂停选择序列的实际目标与逐次选择结果不一致")
        if "actual_target_refs" in snapshot:
            actual_refs = [refs.get(ref) for ref in snapshot["actual_target_refs"]]
            if (len(actual_refs) != len(expected_actuals)
                    or any(actual is not expected for actual, expected in
                           zip(actual_refs, expected_actuals))):
                raise ValueError("暂停选择序列的实际目标引用与选择结果不一致")
        return sequence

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
        self.attempted_targets.append(target)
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
