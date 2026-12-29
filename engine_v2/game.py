"""引擎小样：结算单 + 账本 + 排队 + 持续层。

结构（对应本单第一节）：
- 角色只是格子（见 `model.py`），没有主角。
- 能力只是数据（见 `registry.py`），引擎代码不写任何名字。
- 每件事先开结算单：谁、对谁、用什么、多少 → 付代价 → 插手 → 执行 → 记账 → 触发。
- 账本记改前的值；所有改动走基本动作（见 `basic.py`）。
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from engine_v2.basic import BasicActions
from engine_v2.ledger import Ledger
from engine_v2.model import Character, Status
from engine_v2.registry import AbilitySpec, Registry, eval_expr

PHASES = ("开单", "付代价", "插手", "执行", "记账", "触发")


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
    resonance: tuple[str, str] | None = None      # （残韵类型, 插手者名）
    original_ability: AbilitySpec | None = None
    paid: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    valid: bool = True

    def head(self) -> str:
        names = "、".join(t.name for t in self.targets) or "—"
        return f"结算单#{self.sid}：{self.actor.name} → {names} 用【{self.ability.name}】X={self.x}"


class Game:
    """一场对局。"""

    def __init__(
        self,
        characters: Iterable[Character],
        registry: Registry | None = None,
        *,
        seed: int | None = None,
        echo: Callable[[str], None] | None = None,
    ) -> None:
        self.characters = list(characters)
        self.registry = registry or Registry()
        self.rng = random.Random(seed)
        self.ledger = Ledger()
        self.basic = BasicActions(self)
        self.round_no = 0
        self.order: list[Character] = []
        self.sheets: list[Sheet] = []
        self.log: list[str] = []
        self.echo = echo
        self.resonance_policy: Callable[..., Any] | None = None
        self._status_seq = 0
        self._group_seq = 0
        self._sheet_seq = 0
        self._tie_orders: dict[tuple[int, int, int], list[str]] = {}
        self._round_checkpoint: tuple[int, int] = self.ledger.checkpoint()
        self._turn_owner: Character | None = None

    # ---- 日志 ----------------------------------------------------------
    def emit(self, text: str) -> None:
        self.log.append(text)
        if self.echo is not None:
            self.echo(text)

    def next_status_id(self) -> int:
        self._status_seq += 1
        return self._status_seq

    def next_group_id(self) -> int:
        self._group_seq += 1
        return self._group_seq

    def next_sheet_id(self) -> int:
        self._sheet_seq += 1
        return self._sheet_seq

    # ---- 排队 ----------------------------------------------------------
    @staticmethod
    def sort_key(char: Character) -> tuple[int, int, int]:
        return (-char.mana_limit, -char.blood_limit, -char.hp)

    def compute_order(self, *, first_round: bool = False) -> list[Character]:
        alive = [c for c in self.characters if not c.is_dead]
        buckets: dict[tuple[int, int, int], list[Character]] = {}
        for char in alive:
            buckets.setdefault(self.sort_key(char), []).append(char)
        order: list[Character] = []
        for key in sorted(buckets):
            members = sorted(buckets[key], key=lambda c: c.uid)
            if len(members) == 1:
                order.extend(members)
                continue
            if first_round or key not in self._tie_orders:
                uids = [c.uid for c in members]
                self.rng.shuffle(uids)
                self._tie_orders[key] = uids
                self.emit(
                    "[并列定序] 三项全同的 "
                    + "、".join(c.name for c in members)
                    + " → 首回合随机定序："
                    + "、".join(uids)
                )
            uids = self._tie_orders[key]
            shift = (max(1, self.round_no) - 1) % len(uids)
            rotated = uids[shift:] + uids[:shift]
            by_uid = {c.uid: c for c in members}
            order.extend(by_uid[uid] for uid in rotated if uid in by_uid)
        return order

    def queue_position(self, char: Character) -> int:
        if char in self.order:
            return self.order.index(char)
        return len(self.order)

    # ---- 回合 ----------------------------------------------------------
    def begin_round(self) -> None:
        self.round_no += 1
        self._round_checkpoint = self.ledger.checkpoint()
        self.order = self.compute_order(first_round=self.round_no == 1)
        self.emit(f"【第{self.round_no}回合·回始】排队顺序：" + " → ".join(
            f"{c.name}(法限{c.mana_limit}/血限{c.blood_limit}/命{c.hp})" for c in self.order
        ))
        for char in self.order:
            self.basic.gain_action(char, 1, what="回始获得出手1")
        self.emit("【回始】各自获得 1 次出手：" + "，".join(
            f"{c.name} 出手{c.actions}" for c in self.order
        ))

    def open_turn(self, actor: Character) -> None:
        self._turn_owner = actor
        self.emit(f"【{actor.name}·行动】{actor.sheet_line()}")

    def close_turn(self, actor: Character) -> None:
        self._turn_owner = None
        self.emit(f"【{actor.name}·行动完毕】该角色的“持续X”减 1（本回合一次）")
        self._tick_durations(actor)

    def _tick_durations(self, actor: Character) -> None:
        for status in list(actor.statuses):
            if status.remains is None:
                continue
            if status.payload.get("ticked_round") == self.round_no:
                continue
            left = status.remains - 1
            self.basic.set_status_field(
                actor, status, "remains", left, who="世界",
                what=f"行动完毕递减（{status.label()}）",
            )
            status.payload["ticked_round"] = self.round_no
            self.emit(f"  持续递减：{status.label()}")
            if left <= 0:
                self.end_status(status, reason="到期")

    # ---- 有效操作 ------------------------------------------------------
    def legal_targets(self, actor: Character, spec: AbilitySpec, x: int) -> list[Character]:
        alive = [c for c in self.characters if not c.is_dead]
        if spec.target.exclude_self:
            alive = [c for c in alive if c is not actor]
        return alive

    def has_valid_action(self, actor: Character) -> bool:
        if actor.is_dead or actor.actions < 1:
            return False
        for instance in actor.abilities:
            if instance.disabled:
                continue
            spec = self.registry.abilities[instance.key]
            for x in range(1, max(1, actor.mana) + 3):
                if self._affordable(actor, spec, x) and len(
                    self.legal_targets(actor, spec, x)
                ) >= spec.target.count_for(x):
                    return True
        return False

    def _affordable(self, actor: Character, spec: AbilitySpec, x: int) -> bool:
        for cost in spec.costs:
            if cost.amount(x) > actor.get(cost.resource):
                return False
        return True

    # ---- 结算单主流程 --------------------------------------------------
    def use_ability(
        self,
        actor: Character,
        key_or_name: str,
        x: int,
        targets: list[Character] | None = None,
        *,
        params: dict[str, Any] | None = None,
    ) -> Sheet:
        spec = (
            self.registry.abilities[key_or_name]
            if key_or_name in self.registry.abilities
            else self.registry.spec_for_name(key_or_name)
        )
        targets = list(targets or [])
        sheet = Sheet(
            sid=self.next_sheet_id(),
            actor=actor,
            ability=spec,
            x=x,
            targets=targets,
            params=dict(params or {}),
        )
        self.sheets.append(sheet)
        self.emit(f"  结算单#{sheet.sid} 开单：{actor.name} 用【{spec.name}】X={x}"
                  f" → {'、'.join(t.name for t in targets) or '—'}")
        if x < 1:
            sheet.valid = False
            self.emit("  X=0：拒绝发动，不支付代价、不消耗出手、不产生结算。")
            return sheet
        if actor.is_dead:
            sheet.valid = False
            self.emit("  无效：发动者不在场。")
            return sheet
        instance = actor.ability(spec.key)
        if instance is None:
            sheet.valid = False
            self.emit(f"  无效：{actor.name} 没有这张道纹。")
            return sheet
        if instance.disabled:
            sheet.valid = False
            self.emit(f"  无效：【{spec.name}】已被停用（停用类效果），不能生效。")
            return sheet
        if actor.actions < 1:
            sheet.valid = False
            self.emit("  无效：没有可用出手。")
            return sheet
        need = spec.target.count_for(x)
        if len(targets) != need or len({t.uid for t in targets}) != len(targets):
            sheet.valid = False
            self.emit(f"  无效：目标不合规（需要 {need} 个互不重复的目标，实给 {len(targets)} 个）。")
            return sheet
        if any(t not in self.characters for t in targets):
            sheet.valid = False
            self.emit("  无效：目标不合法（不在这一场里）。")
            return sheet
        if any(t.is_dead for t in targets):
            sheet.valid = False
            self.emit("  无效：目标不合法（已不在场）。")
            return sheet
        if spec.target.mode == "mapped":
            races = sheet.params.get("races") or {}
            if len(races) != need or any(t.name not in races for t in targets):
                sheet.valid = False
                self.emit("  无效：每个目标必须写明种族。")
                return sheet

        if not self._pay_cost(sheet):
            sheet.valid = False
            return sheet
        sheet.phase = "插手"
        self._resonance_window(sheet)
        sheet.phase = "执行"
        self._execute(sheet)
        sheet.phase = "触发"
        self._trigger(sheet)
        return sheet

    # ---- 付代价 --------------------------------------------------------
    def _shared_cost_members(self, payer: Character) -> list[Character]:
        gids = {ref.gid for ref in payer.in_group("shared_cost")}
        if not gids:
            return [payer]
        members = [
            c for c in self.characters
            if not c.is_dead and any(ref.gid in gids for ref in c.in_group("shared_cost"))
        ]
        return members or [payer]

    def _pay_cost(self, sheet: Sheet) -> bool:
        payer = sheet.actor
        for cost in sheet.ability.costs:
            amount = cost.amount(sheet.x)
            if amount <= 0:
                continue
            members = self._shared_cost_members(payer)
            if len(members) > 1:
                shares = self._split(amount, members)
                self.emit(
                    f"  {self.registry.group_label('shared_cost')}均摊资源代价 {cost.resource}{amount} → "
                    + "、".join(f"{m.name} 付 {v}" for m, v in shares)
                    + "（出手不摊）"
                )
                for member, share in shares:
                    if member.get(cost.resource) < share:
                        self.emit(f"  付不起：{member.name} 的 {cost.resource} 不足 {share}")
                        return False
                for member, share in shares:
                    self.basic.pay(
                        member, cost.resource, share, who=payer.name,
                        what=f"{sheet.ability.name} 代价（均摊）",
                    )
                sheet.paid[cost.resource] = amount
            else:
                if payer.get(cost.resource) < amount:
                    self.emit(
                        f"  付不起：{cost.resource} 需要 {amount}，"
                        f"{payer.name} 只有 {payer.get(cost.resource)}"
                    )
                    return False
                before = payer.get(cost.resource)
                self.basic.pay(
                    payer, cost.resource, amount, who=payer.name,
                    what=f"{sheet.ability.name} 代价",
                )
                sheet.paid[cost.resource] = amount
                self.emit(f"  付代价：{cost.resource} {before}→{payer.get(cost.resource)}")
        before_actions = payer.actions
        self.basic.spend_action(payer, who=payer.name, what=f"{sheet.ability.name} 出手")
        self.emit(f"  付代价：出手 {before_actions}→{payer.actions}")
        sheet.phase = "付代价完成"
        return True

    # ---- 残韵插手 ------------------------------------------------------
    def set_resonance_policy(self, policy: Callable[..., Any] | None) -> None:
        self.resonance_policy = policy

    def resonance_options(self, responder: Character, sheet: Sheet) -> list[tuple[str, str]]:
        options: list[tuple[str, str]] = []
        for resonance in ("反转", "转换", "曲解"):
            for name in self.registry.resonance_targets(resonance, sheet.ability.name):
                if name not in self.registry.abilities_by_name:
                    continue
                if responder.has_ability(self.registry.spec_for_name(name).key):
                    continue
                options.append((resonance, name))
        return options

    def _core_relic(self, char: Character):
        for relic in char.relics:
            spec = self.registry.relic(relic.key)
            if "resonance_core" in spec.traits and relic.durability and relic.durability > 0:
                return relic
        return None

    def _resonance_window(self, sheet: Sheet) -> None:
        if self.resonance_policy is None:
            return
        for responder in self.order:
            if responder is sheet.actor or responder.is_dead:
                continue
            core = self._core_relic(responder)
            if core is None or responder.actions < 1:
                continue
            options = self.resonance_options(responder, sheet)
            if not options:
                continue
            choice = self.resonance_policy(responder, sheet, options)
            if not choice:
                continue
            resonance, new_name = choice
            if (resonance, new_name) not in options:
                raise ValueError(f"{responder.name} 选的残韵边不存在：{resonance}→{new_name}")
            new_spec = self.registry.spec_for_name(new_name)
            durability_before = core.durability
            self.basic.set_relic_field(
                responder, core, "durability", core.durability - 1,
                who=responder.name, what="核心耐久 -1", restorable=False,
            )
            actions_before = responder.actions
            self.basic.spend_action(responder, who=responder.name, what="残韵插手")
            sheet.original_ability = sheet.ability
            sheet.ability = new_spec
            sheet.resonance = (resonance, responder.name)
            self.emit(
                f"  插手（残韵·{resonance}）：{responder.name} 把【"
                f"{sheet.original_ability.name}】换成【{new_spec.name}】"
                f"，X={sheet.x} 与目标不变，不另付代价；"
                f"扣出手 {actions_before}→{responder.actions}、"
                f"核心耐久 {durability_before}→{core.durability}"
            )
            self.emit("  残韵本身不再开新的插入窗口。")
            return

    # ---- 执行 ----------------------------------------------------------
    def _spread_members(self, char: Character) -> list[Character]:
        gids = {ref.gid for ref in char.in_group("spread")}
        if not gids:
            return [char]
        members = [
            c for c in self.characters
            if not c.is_dead and any(ref.gid in gids for ref in c.in_group("spread"))
        ]
        return members or [char]

    def _split(self, amount: int, members: list[Character]) -> list[tuple[Character, int]]:
        """平分；除不尽的余数按排队顺序一位一位发。"""
        if not members:
            return []
        n = len(members)
        base, rem = divmod(amount, n)
        ordered = [c for c in self.order if c in members]
        ordered += [c for c in members if c not in ordered]
        return [(c, base + (1 if i < rem else 0)) for i, c in enumerate(ordered)]

    def _effect_groups(self, primary: Character) -> list[list[tuple[Character, int]]]:
        return []

    def _apply_effect(
        self,
        sheet: Sheet,
        primary: Character,
        amount: int,
        *,
        label: str,
        apply: Callable[[Character, int], None],
    ) -> None:
        members = self._spread_members(primary)
        if len(members) > 1:
            shares = self._split(amount, members)
            self.emit(
                f"  {self.registry.group_label('spread')}均摊：{label}{amount} 由 "
                + "、".join(m.name for m in members)
                + " 平分 → " + "、".join(f"{m.name} {v}" for m, v in shares)
            )
            for member, share in shares:
                apply(member, share)
        else:
            apply(primary, amount)

    def _execute(self, sheet: Sheet) -> None:
        for op in sheet.ability.ops:
            self._execute_op(sheet, op)
        if sheet.ability.duration is not None and not any(
            op.get("op") in {"make_group", "morph_race"} for op in sheet.ability.ops
        ):
            for target in sheet.targets:
                remains = None if sheet.ability.duration == "inf" else eval_expr(
                    sheet.ability.duration, sheet.x
                )
                payload = {"x": sheet.x}
                payload.update(sheet.params.get("_status_payload", {}))
                self.basic.add_status(
                    target,
                    kind=f"{sheet.ability.name}效果",
                    source_key=sheet.ability.key,
                    remains=remains,
                    payload=payload,
                    who=sheet.actor.name,
                    what=f"{sheet.ability.name} 落地为持续状态",
                )
                self.emit(
                    f"  落地：{target.name} 获得持续"
                    f"{'∞' if remains is None else remains}状态（源【{sheet.ability.name}】）"
                )

    def _execute_op(self, sheet: Sheet, op: dict[str, Any]) -> None:
        kind = op["op"]
        if kind == "lose_hp":
            amount = eval_expr(op["amount"], sheet.x)
            for target in sheet.targets:
                self._apply_effect(
                    sheet, target, amount,
                    label="失去生命",
                    apply=lambda who, value: self.basic.change_hp(
                        who, -value, who=sheet.actor.name,
                        what=f"{sheet.ability.name} 使失去生命{value}",
                    ),
                )
                self.emit(f"  执行：{target.name} 命 {target.hp}")
        elif kind == "gain_hp":
            amount = eval_expr(op["amount"], sheet.x)
            for target in sheet.targets:
                def apply(who: Character, value: int, _target=target) -> None:
                    before = who.hp
                    self.basic.change_hp(
                        who, value, who=sheet.actor.name,
                        what=f"{sheet.ability.name} 生命+{value}",
                    )
                    applied = who.hp - before
                    if op.get("clawback"):
                        self.basic.add_status(
                            who, kind="生命加成", source_key=sheet.ability.key,
                            remains=None, payload={"clawback": applied, "x": sheet.x},
                            who=sheet.actor.name, what="记录到期要扣回的实际加值",
                        )
                    self.emit(
                        f"  执行：{who.name} 生命 {before}→{who.hp}（实际+{applied}，"
                        f"到期扣回）"
                    )
                self._apply_effect(sheet, target, amount, label="生命+", apply=apply)
        elif kind == "random_hits":
            hits = eval_expr(op["hits"], sheet.x)
            cap = eval_expr(op["cap"], sheet.x)
            target = sheet.targets[0]
            total = self.basic.draw(
                who=sheet.actor.name, what=f"{sheet.ability.name} 总伤（0～{cap}）",
                value=self.rng.randint(0, cap),
            )
            cuts = sorted(
                self.basic.draw(
                    who=sheet.actor.name, what=f"{sheet.ability.name} 第{i}段",
                    value=self.rng.randint(0, total),
                )
                for i in range(max(0, hits - 1))
            )
            parts: list[int] = []
            last = 0
            for cut in cuts:
                parts.append(cut - last)
                last = cut
            parts.append(total - last)
            self.emit(
                f"  执行（随机重掷）：{sheet.ability.name} 掷出总伤 {total}，"
                f"{hits} 段 {parts}"
            )
            for part in parts:
                if part <= 0:
                    continue
                self._apply_effect(
                    sheet, target, part,
                    label="每段伤害",
                    apply=lambda who, value: self.basic.change_hp(
                        who, -value, who=sheet.actor.name,
                        what=f"{sheet.ability.name} 段伤{value}",
                    ),
                )
            self.emit(f"  执行：{target.name} 命 {target.hp}")
        elif kind == "make_group":
            gid = self.next_group_id()
            members = list(sheet.targets)
            if op.get("include_self") and sheet.actor not in members:
                members.insert(0, sheet.actor)
            for member in members:
                self.basic.add_group(
                    member, op["group"], gid, who=sheet.actor.name,
                    what=f"{sheet.ability.name} 组#{gid}",
                )
            self.emit(
                f"  执行：{self.registry.group_label(op['group'])}#{gid} 成立，成员 "
                + "、".join(m.name for m in members)
                + "（持续∞）"
            )
        elif kind == "disable_abilities":
            target = sheet.targets[0]
            chosen = list(sheet.params.get("abilities") or [])
            pool = [a for a in target.abilities if not a.disabled]
            if not chosen:
                chosen = [a.key for a in pool[: eval_expr(op.get("count", "X"), sheet.x)]]
            sheet.params.setdefault("_status_payload", {})["disabled"] = list(chosen)
            for key in chosen:
                instance = target.ability(key)
                if instance is None:
                    continue
                self.basic.set_ability_disabled(
                    target, instance, True, who=sheet.actor.name,
                    what=f"{sheet.ability.name} 停用",
                )
                for status in target.statuses:
                    if status.source_key == key and not status.suspended:
                        self.basic.set_status_field(
                            target, status, "suspended", True, who=sheet.actor.name,
                            what="来源道纹被停用，效果一起暂停",
                        )
                self.emit(
                    f"  执行：{target.name} 的【{self.registry.abilities[key].name}】被停用，"
                    f"它带来的效果一并暂停（持续∞）"
                )
        elif kind == "move_status":
            src = sheet.targets[0]
            receiver = sheet.params.get("receiver")
            wanted = sheet.params.get("statuses") or []
            chosen = [s for s in src.statuses if s.sid in wanted]
            if not chosen:
                chosen = list(src.statuses[: eval_expr(op.get("count", "X"), sheet.x)])
            for status in chosen:
                self.basic.move_status(
                    src, receiver, status, who=sheet.actor.name,
                    what=f"{sheet.ability.name} 搬状态",
                )
                self.emit(
                    f"  执行：{status.label()} 由 {src.name} 搬到 {receiver.name}"
                    f"（保留剩余回合与效果数据，不按状态名区分）"
                )
        elif kind == "morph_race":
            races = sheet.params["races"]
            remains = eval_expr(sheet.ability.duration or "X", sheet.x)
            for target in sheet.targets:
                race = self.registry.race_by_name(races[target.name])
                prev_race = target.race_key
                prev_innate = self._innate_relic(target)
                self.basic.set_cell(
                    target, "race_key", race.key, who=sheet.actor.name,
                    what=f"{sheet.ability.name} 改种族",
                )
                if prev_innate is not None:
                    self.basic.set_relic_field(
                        target, prev_innate, "displaced", True,
                        who=sheet.actor.name, what="种族置换顶掉先天遗物（不算丢弃，保留）",
                    )
                new_key = race.innate
                if new_key is not None:
                    self.basic.grant_relic(
                        target, new_key, self.registry.relic(new_key).durability,
                        who=sheet.actor.name, what=f"{sheet.ability.name} 换上新生族先天遗物",
                    )
                self.basic.add_status(
                    target, kind="种族置换", source_key=sheet.ability.key, remains=remains,
                    payload={"prev_race": prev_race,
                             "prev_relic": None if prev_innate is None else prev_innate.key},
                    who=sheet.actor.name, what="种族置换到期要换回",
                )
                self.emit(
                    f"  执行：{target.name} 种族 {prev_race}→{race.key}，"
                    f"先天遗物换新，持续{remains}（到期换回）"
                )
        else:  # pragma: no cover - 注册表已挡住
            raise ValueError(f"没实现的动作：{kind}")

    def _innate_relic(self, char: Character):
        for relic in char.relics:
            if relic.displaced:
                continue
            if "innate_race_relic" in self.registry.relic(relic.key).traits:
                return relic
        return None

    # ---- 触发 ----------------------------------------------------------
    def _trigger(self, sheet: Sheet) -> None:
        self.emit(f"  记账：结算单#{sheet.sid} 完成（账本共 {len(self.ledger.changes)} 笔改动）")
        for char in self.characters:
            if char.is_dead and char.alive:
                self.basic.set_cell(char, "alive", False, who="世界", what="命零")
                self.emit(f"  触发：{char.name} 命零，退出在场")

    # ---- 结束一段持续（测试用动作） -------------------------------------
    def end_status(self, status: Status, *, reason: str = "到期") -> None:
        owner = next((c for c in self.characters if c.uid == status.owner_uid), None)
        if owner is None or status not in owner.statuses:
            return
        if status.kind == "种族置换":
            self._revert_morph(owner, status)
        disabled = list(status.payload.get("disabled") or [])
        if disabled:
            for char in self.characters:
                for key in disabled:
                    instance = char.ability(key)
                    if instance is not None and instance.disabled:
                        self.basic.set_ability_disabled(
                            char, instance, False, who="世界",
                            what=f"解除停用（源{status.label()}）",
                        )
                for other in char.statuses:
                    if other.source_key in disabled and other.suspended:
                        self.basic.set_status_field(
                            char, other, "suspended", False, who="世界",
                            what="来源道纹恢复，效果恢复",
                        )
                        self.emit(f"  恢复：{other.label()} 的效果恢复")
            self.emit(f"  解除：{owner.name} 被停用的 "
                      + "、".join(self.registry.abilities[k].name for k in disabled if k in self.registry.abilities)
                      + " 恢复可用")
        if status.kind == "生命加成" and status.payload.get("clawback"):
            amount = status.payload["clawback"]
            self.basic.change_hp(
                owner, -amount, who="世界",
                what=f"加成到期扣回实际加上的 {amount}",
            )
            self.emit(f"  到期：{owner.name} 扣回 {amount} → 命 {owner.hp}")
        self.basic.remove_status(owner, status, who="世界", what=f"持续结束（{reason}）")
        self.emit(f"  解除：{owner.name} 的 {status.label()}（{reason}）")

    def _revert_morph(self, owner: Character, status: Status) -> None:
        prev_race = status.payload.get("prev_race")
        prev_relic_key = status.payload.get("prev_relic")
        if prev_race:
            self.basic.set_cell(
                owner, "race_key", prev_race, who="世界", what="种族置换到期换回原种族",
            )
        for relic in list(owner.relics):
            if relic.displaced and prev_relic_key and relic.key == prev_relic_key:
                self.basic.set_relic_field(
                    owner, relic, "displaced", False, who="世界",
                    what="种族置换到期换回原先天遗物",
                )
        current = self._innate_relic(owner)
        if current is not None and current.key != prev_relic_key:
            self.basic.set_relic_field(
                owner, current, "displaced", True, who="世界",
                what="种族置换到期收起新种族先天遗物",
            )
        self.emit(
            f"  换回：{owner.name} 种族回到 {prev_race}，先天遗物换回"
            f"（种族置换不算丢弃）"
        )

    # ---- 倒回（测试用动作） ---------------------------------------------
    def rewind_to_round_start(self) -> dict[str, Any]:
        result = self.ledger.rewind(self._round_checkpoint)
        self.emit(
            f"【倒回】照账本还原到第{self.round_no}回合开始：撤销 "
            f"{len(result['undone'])} 笔改动，保留已付代价 {len(result['kept'])} 笔"
            f"（法力、生命、出手、耐久不退），作废随机记录 {result['voided_draws']} 条"
            "——同样的动作再走一次会重掷。"
        )
        return result

    # ---- 辅助 ----------------------------------------------------------
    def find(self, name: str) -> Character:
        for char in self.characters:
            if char.name == name:
                return char
        raise KeyError(name)

    def roster(self) -> str:
        return " ｜ ".join(c.sheet_line() for c in self.characters)
