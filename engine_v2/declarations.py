"""公开声明、逐项裁定与未决中断。程序依据规则和精确先例裁定。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import wraps
from typing import TYPE_CHECKING, Any

from engine_v2.registry import SHEET_PHASES, DeclarationSpec, eval_expr

if TYPE_CHECKING:
    from engine_v2.game import Game
    from engine_v2.model import Character
    from engine_v2.sheet import Sheet


@dataclass(frozen=True)
class Declaration:
    did: str
    spec: DeclarationSpec
    source: str
    owner_uid: str
    target_uids: tuple[str, ...]
    origin_sid: int
    text: str
    ordinal: int
    x: int
    declared_round: int
    scene_target: str | None = None
    judge_sid: int | None = None
    judge_round: int | None = None
    judge_subject_uid: str | None = None
    verdict: bool | None = None
    verdict_source: str | None = None

    @property
    def case(self) -> tuple:
        # 仅机制明确这几项足以确定适用范围时，才开放精确先例复用。
        return (self.spec, self.source, self.owner_uid, self.target_uids,
                self.judge_subject_uid, self.ordinal, self.x, self.text, self.scene_target)


@dataclass(frozen=True)
class DeclarationInput:
    spec: DeclarationSpec
    texts: tuple[str, ...]


class DeclarationPending(ValueError):
    def __init__(self, declarations: tuple[Declaration, ...]) -> None:
        self.declarations = declarations
        super().__init__("请先提交待判声明的裁定：" + "、".join(d.did for d in declarations))


def ruling_boundary(*, resume: bool = False, block_discovery: bool = False):
    """结清本次行动的独立项；下一次顶层提交须等裁定及适用的发现选择。"""
    def decorate(method):
        @wraps(method)
        def entry(game, *args, **kwargs):
            game.require_changes_allowed()
            flow = game.declarations
            if resume and flow.depth:
                raise ValueError("请在当前行动收口后再提交裁定或倒回")
            if not resume and not flow.depth:
                if block_discovery:
                    game.discoveries.require_clear()
                flow.require_clear()
            flow.depth += 1
            try:
                return method(game, *args, **kwargs)
            finally:
                flow.depth -= 1
        return entry
    return decorate


class DeclarationFlow:
    def __init__(self, game: Game) -> None:
        self.game = game
        self.depth = 0
        self._serial = 0
        self._records: dict[str, Declaration] = {}
        self._precedents: dict[tuple, bool] = {}

    @property
    def records(self) -> tuple[Declaration, ...]:
        return tuple(self._records.values())

    @property
    def pending(self) -> tuple[Declaration, ...]:
        return tuple(d for d in self._records.values() if d.judge_sid is not None and d.verdict is None)

    def require_clear(self) -> None:
        pending = self.pending
        if pending:
            raise DeclarationPending(pending)

    @staticmethod
    def prepare(sheet: Sheet, specs: tuple[DeclarationSpec, ...]) -> None:
        supplied = []
        for spec in specs:
            count = eval_expr(spec.count, sheet.x)
            texts = sheet.submitted_choice("declarations", spec.key)
            if (sheet.actor is None or count < 1 or not isinstance(texts, list) or len(texts) != count
                    or any(not isinstance(text, str) or not text.strip() for text in texts)):
                raise ValueError(f"声明 {spec.key} 需要在规定窗口提交 {count} 条完整文本")
            supplied.append(DeclarationInput(spec, tuple(texts)))
        sheet.declaration_inputs = tuple(supplied)

    @staticmethod
    def _matches(d: Declaration, event: str, sid: int | None, subject: Character | None) -> bool:
        return (d.judge_sid is None and d.spec.judge == event
                and (event not in SHEET_PHASES or d.origin_sid == sid)
                and (not d.spec.judge_owner or (subject is not None and subject.uid == d.owner_uid)))

    def needs_event(self, event: str, subject: Character | None) -> bool:
        return any(self._matches(d, event, None, subject) for d in self._records.values())

    def _record(self, d: Declaration, *, what: str) -> None:
        self.game.basic.record_ruling(self._records, d.did, d, who=d.owner_uid, what=what, field="declarations")

    def _publish(self, event: str, sheet: Sheet) -> None:
        inputs = tuple(item for item in sheet.declaration_inputs if item.spec.on == event)
        if not inputs:
            return
        owner = sheet.actor
        if owner is None:
            raise ValueError("公开声明须有作出者")
        sheet.declaration_inputs = tuple(item for item in sheet.declaration_inputs if item.spec.on != event)
        for item in inputs:
            for index, text in enumerate(item.texts, 1):
                self._serial += 1
                d = Declaration(f"d{self._serial}", item.spec, sheet.declaration_source,
                                owner.uid, tuple(t.uid for t in sheet.targets), sheet.sid, text,
                                index, sheet.x, self.game.round_no, scene_target=sheet.scene_target)
                self._record(d, what="公开声明")
                self.game.emit(f"  【声明 {d.did}】{owner.name} 在 {event} 公开：{text!r}")

    def on_event(self, event: str, sheet: Sheet, ctx: dict[str, Any]) -> None:
        if not sheet.valid:
            return
        self._publish(event, sheet)
        subject = ctx.get("subject") or ctx.get("actor") or sheet.actor
        due = [replace(d, judge_sid=sheet.sid, judge_round=self.game.round_no,
                       judge_subject_uid=subject.uid if subject is not None else None)
               for d in self._records.values() if self._matches(d, event, sheet.sid, subject)]
        for d in due:
            self._record(d, what="到达声明判定时点")
        outcomes = []
        for d in due:
            ruling = self._known_ruling(d)
            if ruling is None:
                self.game.emit(f"  声明 {d.did}：待裁定（{event}）")
            else:
                outcomes.append(self._settle(d, *ruling))
        for result in outcomes:
            self._announce(result)

    def _known_ruling(self, d: Declaration) -> tuple[bool, str] | None:
        for text, verdict in d.spec.confirmed:
            if text == d.text:
                return verdict, "rule"
        if d.spec.reuse and d.case in self._precedents:
            return self._precedents[d.case], "precedent"
        return None

    def _submit(self, verdicts: dict[str, bool]) -> tuple[Declaration, ...]:
        pending = {d.did: d for d in self.pending}
        if (not isinstance(verdicts, dict) or not verdicts
                or any(did not in pending or type(value) is not bool for did, value in verdicts.items())):
            raise ValueError("请提交待判声明编号与对应的布尔裁定")
        new_precedents: dict[tuple, tuple[Declaration, bool]] = {}
        for did, verdict in verdicts.items():
            d = pending[did]
            if not d.spec.reuse:
                continue
            saved = new_precedents.get(d.case)
            if saved is not None and saved[1] != verdict:
                raise ValueError("同一先例不能提交相反的裁定")
            new_precedents[d.case] = d, verdict
        for case, (d, verdict) in new_precedents.items():
            # 先例是裁定端已确认的知识，不是本回合的游戏结果。倒回撤销单项判定与效果，
            # 但重打碰到真能套用的精确先例时，仍由程序判，不要求再确认一次。
            self.game.basic.record_ruling(self._precedents, case, verdict, who=d.owner_uid,
                                          what="确认声明先例", field="declaration_precedents", restorable=False)
        outcomes = []
        for did, d in pending.items():
            ruling = (verdicts[did], "submitted") if did in verdicts else self._known_ruling(d)
            if ruling is not None:
                outcomes.append(self._settle(d, *ruling))
        for result in outcomes:
            self._announce(result)
        return tuple(outcomes)

    def _settle(self, d: Declaration, verdict: bool, source: str) -> Declaration:
        result = replace(d, verdict=verdict, verdict_source=source)
        self._record(result, what="声明裁定")
        return result

    def _announce(self, result: Declaration) -> None:
        label = "正确" if result.verdict else "错误"
        self.game.emit(f"  声明 {result.did}：裁定{label}（{result.verdict_source}）")
        if not result.verdict and result.spec.on_false == "kill_targets":
            if self.game.round_no and not self.game.battle_over:
                owner = self.game.by_uid(result.owner_uid)
                for uid in result.target_uids:
                    char = self.game.by_uid(uid)
                    if char is not None and self.game.special.effect_target_available(char):
                        self.game.die(char, killer_uid=owner.uid if owner else None, reason="声明被裁定为说谎")
        self.game.open_event("declaration.judged", subject=self.game.by_uid(result.owner_uid),
                             label=f"声明 {result.did} 裁定", extra={"declaration": result})
