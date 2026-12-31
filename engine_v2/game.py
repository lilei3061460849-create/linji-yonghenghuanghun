"""引擎小样：结算单 + 账本 + 排队 + 持续层 + 通用触发机制。

结构：
- 角色只是格子（`model.py`），没有主角。
- 能力只是数据（`registry.py` + `data/*.json`），引擎代码不写任何名字。
- 每件事先开单：谁、对谁、用什么、多少 → 付代价 → 插手 → 执行 → 记账 → 触发。
- 插手不写死在引擎里：数据在事件点上挂监听器（`events.py`）。事件点分两类：
  结算单上的事件（`sheet.open` / `cost.before` / `cost.after` / `sheet.before` / `effect.before` /
  `effect.after` / `sheet.after`），以及不是道纹引起的那些时机（回始、回终、行动开始／完毕、
  敌回终、命零、进场、离场、状态获得／到期）——后者同样开一张“事件结算单”并走账本。
- 账本记改前的值；所有改动走基本动作（`basic.py`）。
"""
from __future__ import annotations

import random
from collections import Counter
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Callable, Iterable

from engine_v2 import effects as op_runner
from engine_v2.ability_calls import AbilityCalls
from engine_v2.ability_transfers import AbilityTransfers
from engine_v2.arithmetic import ceil_div, ceil_sqrt
from engine_v2.basic import BLOOD_PER_POINT, POINTS_PER_MANA, BasicActions, LifeDebit
from engine_v2.corpses import CorpseBook, PanelSnapshot
from engine_v2.cost_layers import PANEL_COSTS, REVERSIBLE_COSTS, chosen_resource, owned_layers, plan_reshape
from engine_v2.creations import AbilityOrder, CreationRules
from engine_v2.cycles import CharacterCycles
from engine_v2.declarations import Declaration, DeclarationFlow, ruling_boundary
from engine_v2.discoveries import DiscoveryRules
from engine_v2.special_events import SpecialEvents
from engine_v2.events import EventBus, ceil_share
from engine_v2.expressions import expression_names, validate_expr
from engine_v2.ledger import Ledger
from engine_v2.map_actions import MapActions
from engine_v2.mobility import FieldMobility
from engine_v2.model import AbilityInstance, Cell, Character, RelicInstance, Status
from engine_v2.numeric import ValueLink, own_relic_op
from engine_v2.registry import EVENTS, AbilitySpec, DeclarationSpec, Registry, RelicMode, eval_expr
from engine_v2.relics import CONTROL_OPS, RelicRules
from engine_v2.selection_control import SelectionControl
from engine_v2.targeting import (TargetCondition, conditions_match, role_slots, target_conditions,
                                 target_selector, warn_undeclared_statuses)
from engine_v2.sheet import CostItem, Effect, Sheet

if TYPE_CHECKING:
    from engine.world import WorldState


PHASES = ("开单", "付代价", "插手", "执行", "记账", "触发")
# 事件套事件的上限：数据里的 listen 互相触发时得早点炸，而不是跑到天亮。
EVENT_MAX_DEPTH = 16
# 法术循环的安全阀：只防程序卡死。按“本轮触发共可发动的步数总额”计——
# 触发时保留已结算结果并停下，不报错、不回滚（合法循环照常结算到停为止）。
SPELL_MAX_RUNS = 20


class Game:
    """一场对局。"""

    page_limit = 10

    def __init__(
        self,
        characters: Iterable[Character],
        registry: Registry | None = None,
        *,
        seed: int | None = None,
        echo: Callable[[str], None] | None = None,
        book_owner: Character | None = None,
        region: str = "",
    ) -> None:
        self.characters = list(characters)
        if book_owner is not None and book_owner not in self.characters:
            raise ValueError("死者之书持有者须属于当前角色表")
        self.book_owner = book_owner
        self.region = region
        self.registry = registry or Registry()
        self.seed = seed if seed is not None else random.SystemRandom().getrandbits(64)
        self.rng = random.Random(self.seed)
        self.world_rng = random.Random(f"{self.seed}:world")
        # 本轮回共享，不按掷骰人拆分。带死者之书的角色换场时带走未用次数。
        self.reroll_credits = book_owner.cells["reroll_credits"] if book_owner is not None else Cell("reroll_credits", 0)
        self._committed_to_world = False
        self.map_actions = MapActions(self)
        self.ledger = Ledger(check_writable=self.require_changes_allowed)
        self.basic = BasicActions(self)
        self.declarations = DeclarationFlow(self)
        self.relics = RelicRules(self)
        self.creations = CreationRules(self)
        self.transfers = AbilityTransfers(self)
        self.calls = AbilityCalls(self)
        self.discoveries = DiscoveryRules(self)
        self.mobility = FieldMobility(self)
        self.cycles = CharacterCycles(self)
        self.controls = SelectionControl(self)
        self.corpses = CorpseBook(self)
        self.special = SpecialEvents(self)
        self._special_snapshot = self.special.checkpoint()
        self.bus = EventBus(self)
        self.round_no = 0
        self.order: list[Character] = []
        self.sheets: list[Sheet] = []
        self.log: list[str] = []
        self.echo = echo
        self.policy: Callable[..., Any] | None = None
        self.turn_owner: Character | None = None
        self._status_seq = 0
        self._group_seq = 0
        self._sheet_seq = 0
        self._effect_seq = 0
        self._cost_seq = 0
        self._tie_orders: dict[tuple[int, int, int], list[tuple[str, int]]] = {}
        self._tie_snapshot: dict[tuple[int, int, int], list[tuple[str, int]]] = {}
        self._turn_visits: dict[str, int] = {}
        self._round_checkpoint: tuple[int, int] = self.ledger.checkpoint()
        self._event_depth = 0
        self._spell_seq = 0
        self._spell_depth = 0
        self._spell_fuel = 0
        self._spell_chain: dict[str, int] = {}
        self._entered: list[str] = []
        self._zeroed: set[str] = set()
        # 本回合中途进场的角色（uid，按进场顺序＝队尾顺序）
        self._midround: list[str] = []
        # 归零那一刻记下的击杀来源（uid）：命零/直接死亡时决定产出归谁（None＝消散）
        self._killer_of: dict[str, str | None] = {}
        # 战终标记（check_battle_end 设置；rewind_to_round_start 撤销）
        self.battle_over: bool = False
        self._battle_started = False
        self.battle_result: str | None = None
        # 回始那一刻的快照：倒回要按它把队列与几处内存标记一起退回去
        self._round_open = False
        self._zeroed_snapshot: set[str] = set()
        self._entered_snapshot: list[str] = []
        self._midround_snapshot: list[str] = []
        self._killer_of_snapshot: dict[str, str | None] = {}
        self._mutation_snapshot = {char.uid: char.mutation for char in self.characters}

    # ---- 日志与编号 ----------------------------------------------------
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

    def next_effect_id(self) -> int:
        self._effect_seq += 1
        return self._effect_seq

    def next_cost_id(self) -> int:
        self._cost_seq += 1
        return self._cost_seq

    def by_uid(self, uid: str | None) -> Character | None:
        if uid is None:
            return None
        for char in self.characters:
            if char.uid == uid:
                return char
        return None

    @staticmethod
    def is_enemy(left: Character, right: Character) -> bool:
        """敌对＝不同阵营（阵营写在角色的格子里，引擎不认具体阵营名）。"""
        return left.faction_key != right.faction_key

    def is_reincarnator(self, char: Character) -> bool:
        return char is self.book_owner or bool(char.get("reincarnator"))

    @ruling_boundary(block_discovery=True)
    def generate_monster(self, uid: str, name: str, *, faction_key: str, points: int) -> Character:
        """首次生成；以预算 P 初始化面板和出生异变。已生成的角色直接走进场。"""
        if type(points) is not int or points < POINTS_PER_MANA + 1:
            raise ValueError("公式生成要求至少3点，才能同时分配正血限和正法限")
        # 合法域上界：给血限至少留一档预算。
        mana = self.basic.random_int(1, (points - 1) // POINTS_PER_MANA, who=name, what="生成法限")
        blood = (points - POINTS_PER_MANA * mana) * BLOOD_PER_POINT
        char = Character(uid, name, race_key=self.special.monster_race, faction_key=faction_key,
                         blood_limit=blood, mana_limit=mana, hp=blood, mana=mana, monster=True, points=0)
        self.basic.change_mutation(char, self.special.birth_layers(points),
                                   who="世界", what=f"生成点数 {points}：出生异变")
        innate = self.registry.race(char.race_key).innate
        if innate:
            relic = self.registry.relic(innate)
            self.basic.grant_relic(char, relic.key, relic.durability, who="世界", what="先天遗物")
        return char

    @ruling_boundary()
    def resolve_redemption(self, option: str, *, recipient: Character,
                           name: str | None = None) -> Character | None:
        return self.special.resolve_redemption(option, recipient=recipient, name=name)

    # ---- 排队 ----------------------------------------------------------
    @staticmethod
    def sort_key(char: Character) -> tuple[int, int, int]:
        return (-char.mana_limit, -char.blood_limit, -char.hp)

    def compute_order(self, *, first_round: bool = False) -> list[Character]:
        buckets: dict[tuple[int, int, int], list[Character]] = {}
        for char in self.characters:
            if char.alive and char.present and not self.cycles.blocked(char):
                buckets.setdefault(self.sort_key(char), []).append(char)
        order: list[Character] = []
        for key in sorted(buckets):
            bodies = sorted(buckets[key], key=lambda char: char.uid)
            seats = {(char.uid, i): char for char in bodies for i in range(char.role_count)}
            if len(seats) == 1:
                order.extend(seats.values())
                continue
            seen = self._tie_orders.get(key)
            if first_round or seen is None:
                tokens = list(seats)
                for index in range(len(tokens) - 1, 0, -1):
                    swap = self.basic.random_int(0, index, who="世界", what="并列定序")
                    tokens[index], tokens[swap] = tokens[swap], tokens[index]
                self.emit(
                    "[并列定序] 三项全同的 " + "、".join(c.name for c in seats.values())
                    + " → 首回合随机定序："
                    + "、".join(uid if i == 0 else f"{uid}#{i + 1}" for uid, i in tokens)
                )
            else:
                tokens = [slot for slot in seen if slot in seats]
                tokens.extend(slot for slot in seats if slot not in seen)
            # 保留短暂换档的旧并列席，回来时继续按最初定过的相对顺序。
            self._tie_orders[key] = tokens if first_round or seen is None else seen + [s for s in tokens if s not in seen]
            shift = (max(1, self.round_no) - 1) % len(tokens)
            order.extend(seats[slot] for slot in tokens[shift:] + tokens[:shift])
        return order

    def queue_position(self, char: Character) -> int:
        slots = [index for index, owner in enumerate(self.order) if owner is char]
        used = self._turn_visits.get(char.uid, 0) if self.turn_owner is char else 0
        return slots[min(max(0, used - 1), len(slots) - 1)] if slots else len(self.order)

    # ---- 回合 ----------------------------------------------------------
    @ruling_boundary(block_discovery=True)
    def begin_round(self) -> None:
        if self.special.pending_redemption is not None:
            raise ValueError("须先结算救赎")
        if self.battle_over:
            raise RuntimeError("战斗已结束（战终）；要继续请 rewind_to_round_start 倒回或另开新局")
        self.round_no += 1
        if self.round_no == 1 and not self.battle_in_progress:
            self.start_battle()  # 战始在本回合快照之前：枯竭已扣清，回合倒回不重挂。
        self._turn_visits.clear()
        self._round_checkpoint = self.ledger.checkpoint()
        self._tie_snapshot = self._tie_orders.copy()
        self._round_open = True
        self._zeroed_snapshot = set(self._zeroed)
        self._entered_snapshot = list(self._entered)
        self._midround_snapshot = list(self._midround)
        self._killer_of_snapshot = dict(self._killer_of)
        self._mutation_snapshot = {char.uid: char.mutation for char in self.characters}
        self._special_snapshot = self.special.checkpoint()
        self.cycles.begin_world()
        # ① 回增：回合数 +1（数据里可挂 round.increase 监听；对照表 #35）
        self.open_event("round.increase", label=f"第{self.round_no}回合 回增（回合数+1）")
        self.mobility.return_due()
        self.judge_deaths()                     # 回始：先判在场者的命零，再结算回始效果
        self.order = self.compute_order(first_round=self.round_no == 1)
        self.emit(
            f"【第{self.round_no}回合·回始】排队顺序："
            + " → ".join(
                f"{c.name}(法限{c.mana_limit}/血限{c.blood_limit}/命{c.hp})" for c in self.order
            )
        )
        for char in self.order:
            self.basic.gain_action(char, 1, what="回始获得出手1")
        self.emit("【回始】各份获得 1 次出手：" + "，".join(
            f"{c.name} 出手{c.actions}" for c in dict.fromkeys(self.order)
        ))
        for char in self.order:
            if char.uid not in self._entered:
                self._entered.append(char.uid)
                self.open_event("enter", subject=char, label=f"{char.name} 进场")
        self.open_event("round.begin", label=f"第{self.round_no}回合 回始")

    @ruling_boundary(block_discovery=True)
    def end_round(self, *, relic_recipient: Character | None = None,
                  commander: Character | None = None, trigger_targets: dict[str, str] | None = None) -> None:
        """先跑回终监听，再结算特殊事件；调用方可明确提供本场事件产物的持有者。"""
        if self.battle_over or not self.round_no or self.special.sculpture_round == self.round_no:
            return
        if self.special.pending_redemption is not None:
            raise ValueError("须先结算救赎")
        if relic_recipient is not None and (relic_recipient not in self.characters
                                            or not relic_recipient.alive or not relic_recipient.present):
            raise ValueError("事件产物接收者不在场")
        picks = dict(trigger_targets or {})
        for uid, target_uid in picks.items():
            holder, target = self.by_uid(uid), self.by_uid(target_uid)
            if (commander not in self.characters or not commander.alive or not commander.present
                    or holder is None or not holder.alive or not holder.present
                    or (holder is not commander and holder.creation_controller != commander.uid)
                    or target is None or target is holder or not self.special.effect_target_available(target)):
                raise ValueError("回终指定须由在场指挥者为自己或所属造物选择另一名在场角色")
        self.emit(f"【第{self.round_no}回合·回终】")
        self.open_event("round.end", label=f"第{self.round_no}回合 回终",
                        params={"choices": {"trigger_targets": picks}})
        self.cycles.settle_progress(self.characters)
        self.special.settle_round_end(relic_recipient)

    # ---- 法术 ------------------------------------------------------------

    @staticmethod
    def _normalize_spell_trigger(trigger: Any, name: str, known_statuses: set[str]) -> dict[str, Any] | None:
        if trigger is None:
            return None
        if not isinstance(trigger, dict):
            raise ValueError(f"{name} 的法术触发须声明为对象")
        unknown = trigger.keys() - {"event", "conditions", "subject_is_owner"}
        if unknown:
            raise ValueError(f"{name} 的法术触发字段未登记：{sorted(map(str, unknown))}")
        event = trigger.get("event")
        if not isinstance(event, str) or event not in EVENTS:
            raise ValueError(f"法术触发时机没有登记：{event}")
        where = f"{name}·触发主体"
        rules = deepcopy(trigger.get("conditions", []))
        conditions = target_conditions(rules, where)
        if "subject_is_owner" in trigger:
            if type(trigger["subject_is_owner"]) is not bool:
                raise ValueError(f"{name} 的 subject_is_owner 须是布尔值")
            rules.append({"kind": "relation", "value": "self" if trigger["subject_is_owner"] else "other"})
        warn_undeclared_statuses(conditions, known_statuses, where)
        return {"event": event, "conditions": rules} if rules else {"event": event}

    @ruling_boundary(block_discovery=True)
    def define_spell(self, char: Character, name: str, steps: list[dict[str, Any]], *,
                     trigger: dict[str, Any] | None = None, x: int = 0,
                     lifecycle: str = "battle", who: str | None = None,
                     what: str | None = None) -> dict[str, Any] | None:
        """定义法术：触发时机＋一串道纹发动；定义流程固定支付 1 次主动出手。

        持有所需道纹即可定义；默认本场有效（战终清除），显式 permanent 跨战保留。
        触发时机必须是已登记事件，可给事件主体附加目标条件语法的 AND 列表；
        法术本身不是监听器——合规时机出现时由引擎逐单发动。
        """
        who = who or char.name
        known_statuses = self.registry.status_kinds | {s.kind for c in self.characters for s in c.statuses}
        trigger = self._normalize_spell_trigger(trigger, name, known_statuses)
        if self.cycles.blocked(char):
            self.emit(f"  无效：{char.name} 的本次回合已被阻断")
            return None
        if lifecycle not in {"battle", "permanent"}:
            raise ValueError(f"生命周期只有本场/跨战两种：{lifecycle}")
        norm_steps = []
        for step in steps:
            key = step.get("ability")
            if key not in self.registry.abilities:
                raise ValueError(f"法术步骤的道纹没登记：{key}")
            if not char.has_ability(key):
                raise ValueError(f"{char.name} 未持有 {self._name(key)}，不能定义该法术")
            if self.registry.abilities[key].channel != "action":
                raise ValueError("独立裁定或地图发动不能编入法术")
            step_x = step.get("x", "X")
            validate_expr(step_x, {"count"})
            target_raw = step.get("target", "caster")
            mode, conditions = target_selector(target_raw, name)
            if mode not in {"caster", "caster_enemy"} and not (mode.startswith("uid:") and mode[4:]):
                raise ValueError(f"法术目标模式未登记：{mode!r}")
            spec = self.registry.abilities[key]
            if conditions and (spec.target.domain == "corpse" or (
                    not expression_names(spec.target.count) and spec.target.count_for(1) < 1)):
                raise ValueError("法术目标条件须修饰实际选择的角色或造物")
            warn_undeclared_statuses(conditions, known_statuses, f"{name}·步骤{len(norm_steps) + 1}")
            norm_steps.append({"ability": key, "x": step_x, "target": deepcopy(target_raw)})
        actions = 1 + self._action_surcharge(char)
        if char.actions < actions:
            self.emit(f"  无效：{char.name} 没有出手支付法术定义流程")
            return None
        for _ in range(actions):
            self.basic.spend_action(char, who=who, what="法术定义流程")
        binding = {"name": name, "trigger": trigger, "steps": norm_steps, "x": x,
                   "lifecycle": lifecycle, "seq": self._spell_seq}
        self._spell_seq += 1
        self.basic.set_cell(char, "spells", list(char.spells) + [binding], who=who,
                            what=f"定义法术【{name}】"
                                 + ("（登记触发时机）" if trigger else "（主动施放）"))
        return binding

    @ruling_boundary(block_discovery=True)
    def cast_spell(self, char: Character, name: str, *, x: int = 0,
                   gap: Callable[[Character], Any] | None = None,
                   step_choices: list[dict[str, Any]] | None = None) -> None:
        """主动施放：每个实际效果步骤开始前各支付 1 次主动出手，步骤间留敌方空档。"""
        binding = next((b for b in char.spells if b["name"] == name), None)
        if binding is None:
            raise ValueError(f"{char.name} 没有定义法术【{name}】")
        if step_choices is not None and (not isinstance(step_choices, list)
                or any(not isinstance(entry, dict) for entry in step_choices)):
            raise ValueError("法术的选择须按步骤提交")
        self._run_spell(char, binding, spell_x=x, auto=False, gap=gap, count=0, step_choices=step_choices)

    def _run_spell(self, char: Character, binding: dict[str, Any], *, spell_x: int,
                   auto: bool, gap: Callable[[Character], Any] | None, count: int,
                   step_choices: list[dict[str, Any]] | None = None) -> None:
        """逐步推进：一步做完再做下一步；发动不了就停在这里，已发生的保留。"""
        tag = "触发" if auto else "主动施放"
        self.emit(f"  法术【{binding['name']}】{tag}开始"
                  + (f"（循环第 {count + 1} 轮）" if count else ""))
        for index, step in enumerate(binding["steps"]):
            if self.special.pending_redemption is not None or not char.alive or not char.present:
                self.emit("  法术中断：待救赎或施放者已离场")
                return
            step_spec = self.registry.abilities[step["ability"]]
            if step_spec.channel != "action":
                self.emit(f"  法术中断：第 {index + 1} 步不是普通法术步骤")
                return
            blocked = self._ability_block(char, step_spec, automatic=auto)
            if blocked:
                self.emit(f"  法术中断：第 {index + 1} 步：{blocked}")
                return
            actions = 0 if auto else 1 + self._action_surcharge(char)
            x_step = eval_expr(str(step.get("x", "X")), spell_x, {"count": count})
            mode, conditions = target_selector(step.get("target", "caster"), binding["name"])
            target = self._spell_target(char, mode, step_spec, x_step, conditions)
            sheet = self._use_ability(
                char, step["ability"], x_step,
                [target] if target is not None else [],
                params=(step_choices[index] if step_choices and index < len(step_choices) else None),
                automatic=auto, spell_actions=actions, target_conditions=conditions,
            )
            if not sheet.valid:
                self.emit(f"  法术中断：第 {index + 1} 步【{self._name(step['ability'])}】"
                          f"未能发动（{sheet.forbid_reason}）——已结算步骤保留，出手不退")
                return
            if not auto:
                self._enemy_gap(char, gap)
        self.emit(f"  法术【{binding['name']}】结束")

    def _spell_target(self, char: Character, mode: str, spec: AbilitySpec, x: int,
                      conditions: tuple[TargetCondition, ...]) -> Character | None:
        if mode == "caster":
            return char
        if mode == "caster_enemy":
            pool = (self.legal_targets(char, spec, x, conditions=conditions)
                    if conditions or spec.target.conditions else self.characters)
            return next((c for c in pool if c.alive and c.present and self.is_enemy(char, c)), None)
        return self.by_uid(mode[4:]) if mode.startswith("uid:") else None

    def _enemy_gap(self, caster: Character,
                   handler: Callable[[Character], Any] | None) -> None:
        """敌方空档：队列里施法者之后的下一个敌对角色可做一个行动或【跳过】，
        只给这一个角色一次机会；施法者之后没有敌对角色时，空档直接让过。"""
        enemy = None
        if caster in self.order:
            after = self.order[self.queue_position(caster) + 1:]
            enemy = next((c for c in after
                          if self.is_enemy(caster, c) and c.alive and c.present), None)
        if enemy is None:
            self.emit("  敌方空档：队列里施法者之后没有敌对角色，空档直接让过")
            return
        self.emit(f"  敌方空档：{enemy.name} 可做一个行动或【跳过】")
        if handler is None:
            self.emit(f"  敌方空档：{enemy.name} 跳过")
            return
        handler(enemy)

    def _fire_spells(self, event: str, ctx: dict[str, Any]) -> None:
        """登记在触发时机的法术：时机出现一次即可发动一次（也可不发——没有绑定的时机自然不跑）。

        所有在场角色都适用；同条件触发顺序＝法术定义完成的先后顺序。
        循环：某一步又造成自己的触发时机＝无限循环合法；任意一步 X=0 即停、
        发动不了即停——已结算的全部保留；深度安全阀只防程序卡死。
        """
        bindings: list[tuple[int, Character, dict[str, Any]]] = []
        subject = ctx.get("subject")
        for char in self.characters:
            if not char.alive or not char.present or not self.cycles.receives(char, event, ctx):
                continue
            for binding in char.spells:
                trigger = binding.get("trigger")
                if not trigger or trigger["event"] != event:
                    continue
                if (rules := trigger.get("conditions")) and (not isinstance(subject, Character)
                        or not conditions_match(self, char, subject, target_conditions(rules, binding["name"]))):
                    continue
                bindings.append((binding["seq"], char, binding))
        if not bindings:
            return
        if self._spell_depth == 0:
            # 顶层触发：本轮法术结算的总额预算从这里重置
            self._spell_chain = {}
            self._spell_fuel = SPELL_MAX_RUNS
        for seq, char, binding in sorted(bindings):
            if self._spell_fuel <= 0:
                self.emit("  深度安全阀：法术循环到此停（已结算步骤全部保留，不报错、不回滚）")
                return
            if self._spell_fuel <= 0:
                self.emit("  深度安全阀：法术循环到此停（已结算步骤全部保留，不报错、不回滚）")
                return
            self._spell_fuel -= 1
            key = f"{char.uid}:{binding['name']}"
            count = self._spell_chain.get(key, 0)
            self._spell_chain[key] = count + 1
            self._spell_depth += 1
            try:
                self._run_spell(char, binding, spell_x=int(binding.get("x", 0)),
                                auto=True, gap=None, count=count)
            finally:
                self._spell_depth -= 1

    @property
    def battle_in_progress(self) -> bool:
        return self._battle_started and not self.battle_over

    def require_changes_allowed(self) -> None:
        if self._committed_to_world:
            raise ValueError("战果已提交地图，不能再改动该场战斗")
        if self.map_actions.encounter_active:
            raise ValueError("请先结清当前地图遭遇")

    @ruling_boundary(block_discovery=True)
    def start_battle(self) -> None:
        """战始（跨战概念）：法力一场一池——按法限给满，再结算枯竭登记。

        枯竭X（正文「代价」）：进入下一场战斗的战始、法力按法限补满后，
        当前法力 -X（最低 0），随后清除登记（同一笔只结算一次）。
        冷却不重置：冷却X 要「再打完 X 场」（战终统一 -1）。
        """
        self._battle_started = True
        self.bus.hp_loss_totals = {}  # 新场的阈值累计独立；旧账本的撤销闭包仍指向原场字典。
        self.emit("【战始】法力按法限给满（一场一池），结算枯竭登记")
        for char in self.characters:
            if not char.alive or not char.present:
                continue
            self.basic.set_cell(char, "battle_start_blood_limit", char.blood_limit,
                                who="世界", what="战始血限快照")
            self.basic.set_cell(char, "mana", char.mana_limit, who="世界",
                                what="战始法力给满")
            dep = char.get("depletion")
            if dep:
                paid = min(dep, char.mana_limit)
                self.basic.set_cell(char, "mana", char.mana_limit - paid, who="世界",
                                    what=f"枯竭{dep}：战始当前法力 -{paid}（最低 0）")
                self.basic.set_cell(char, "depletion", 0, who="世界",
                                    what="枯竭登记只结算一次，清除")
                self.emit(f"  枯竭：{char.name} 法力 {char.mana_limit}→{char.mana_limit - paid}"
                          f"（登记 {dep} 清零）")

    def _register_cooldown(self, sheet: Sheet) -> None:
        """登记已支付的跨场冷却，不退回已付代价。"""
        spec = sheet.ability
        if spec is None or not spec.cooldown:
            return
        value = eval_expr(spec.cooldown, sheet.x)
        if value <= 0:
            return
        actor = sheet.actor
        cds = dict(actor.cooldowns)
        if sheet.cooldown_permission is not None and sheet.cooldown_permission.key == spec.key:
            if spec.channel == "action":
                return  # permission invokes one original cooling instance, not a new cooldown
            value = max(value, cds.get(spec.key, 0))
            if value == cds.get(spec.key):
                return
        cds[spec.key] = value
        self.basic.set_cell(actor, "cooldowns", cds, who=actor.name,
                            what=f"冷却{value}：发动后再打完 {value} 场才能再用", restorable=False)
        self.emit(f"  冷却：【{spec.name}】进入冷却 {value} 场")

    @ruling_boundary(block_discovery=True)
    def admit(self, char: Character) -> None:
        """中途进场：排本回合队尾（对照表 #37），进场事件照开，补发本回合出手。

        回合还没开（回始前）时不排：等下一回始由 compute_order 自然入列。
        每份补发本回合的 1 次出手。
        """
        if char.is_dead:
            raise ValueError("已死亡的角色不能再进场")
        if char.get("return_round"):
            raise ValueError("暂离角色须等指定回始再入场")
        if char not in self.characters:
            self.basic.add_character(char, who="世界", what="进场登记")
        if not char.present:
            self.basic.set_cell(char, "present", True, who="世界", what="进入战斗")
        if not self._round_open:
            self.emit(f"【进场】{char.name} 在回始前进场，待本回合回始排队")
            return
        if char in self.order:
            return
        seats = role_slots([char])
        self.order.extend(seats)
        if char.uid not in self._entered:
            self._entered.append(char.uid)
            self.open_event("enter", subject=char, label=f"{char.name} 进场")
        if char.uid not in self._midround:
            self._midround.append(char.uid)
        self.basic.gain_action(char, len(seats), what="中途进场补发本回合出手")
        self.emit(
            f"【中途进场】{char.name} 排本回合队尾（第 {len(self.order)} 位）"
        )

    @ruling_boundary(block_discovery=True)
    def skip_turn(self, actor: Character) -> None:
        """【跳过】：不消耗出手，直接行动完毕（对照表 #38；剩余出手保留累积）。"""
        self.emit(
            f"【{actor.name}·跳过】不消耗出手，直接行动完毕"
            f"（剩余出手 {actor.actions} 保留累积）"
        )
        self.close_turn(actor)

    @ruling_boundary(block_discovery=True)
    def force_skip_if_stuck(self, actor: Character) -> bool:
        """有效操作一个都没有 → 强制跳过（对照表 #72：回合·有效操作）。"""
        if self.has_valid_action(actor):
            return False
        self.emit(
            f"【强制跳过】{actor.name} 没有任何占出手且现在做得了的行动"
        )
        self.skip_turn(actor)
        return True

    @ruling_boundary(block_discovery=True)
    def open_turn(self, actor: Character) -> None:
        if not actor.alive or not actor.present or self.cycles.blocked(actor):
            return
        self.turn_owner = actor
        self._turn_visits[actor.uid] = self._turn_visits.get(actor.uid, 0) + 1
        self.emit(f"【{actor.name}·行动】{actor.sheet_line()}")
        self.open_event("turn.begin", subject=actor, actor=actor, label=f"{actor.name} 行动开始")

    @ruling_boundary(block_discovery=True)
    def close_turn(self, actor: Character) -> None:
        if not actor.alive or not actor.present or self.cycles.blocked(actor):
            if self.turn_owner is actor:
                self.turn_owner = None
            return
        self.emit(f"【{actor.name}·行动完毕】触发行动完毕；随后该角色的“持续X”减 1（本回合一次）")
        self.open_event("turn.end", subject=actor, actor=actor, label=f"{actor.name} 行动完毕")
        self.open_event("enemy.turn.end", subject=actor, actor=actor,
                        label=f"敌回终（{actor.name} 行动完毕）")
        self.turn_owner = None
        self._tick_durations(actor)

    def _tick_durations(self, actor: Character, *, extra_cycle: bool = False) -> None:
        frozen = {s.sid for char in self.characters for marker in char.active_statuses()
                  for s in marker.payload.get("disabled_statuses", ())}
        for status in list(actor.statuses):
            if status not in actor.statuses or status.remains is None or status.sid in frozen:
                continue
            if not extra_cycle and status.last_tick_round == self.round_no:
                continue
            left = status.remains - 1
            self.basic.set_status_field(
                actor, status, "remains", left, who="世界",
                what=f"行动完毕递减（{status.label()}）",
            )
            if not extra_cycle:
                self.basic.set_status_field(
                    actor, status, "last_tick_round", self.round_no, who="世界",
                    what="记下本回合已减过（进账本，倒回一起还原）",
                )
            self.emit(f"  持续递减：{status.label()}")
            if left <= 0:
                self.end_status(status, reason="到期")

    # ---- 有效操作 ------------------------------------------------------
    def _selection_allowed(self, actor: Character, target: Character, *, allow_airborne: bool = False) -> bool:
        if actor is target:
            return True
        if not allow_airborne and target.status_flag("airborne") and not actor.status_flag("airborne"):
            return False
        return actor.status_flag("others_select_self") or not any(
            c.alive and c.present and c.status_flag("others_select_self") for c in self.characters)

    def _ability_block(self, actor: Character, spec: AbilitySpec, *, automatic: bool = False) -> str | None:
        if not automatic and self.cycles.blocked(actor):
            return "角色的本次回合已被阻断"
        if (self.round_no > 0 and actor.get("returned_round") == self.round_no
                and self.special.is_monster(actor)):
            return "该种族回场当回合不能发动道纹"
        if any(op["op"] == "advance_withdrawal" for op in spec.ops) and (blocked := self.mobility.withdrawal_block()):
            return blocked
        if actor.status_flag("block_used_abilities") and spec.key in actor.get("used_abilities"):
            return "当前不能再次发动已用的道纹"
        if any(status.payload.get("blocked_ability_tag") in spec.tags for status in actor.active_statuses()):
            return "该类道纹被限制发动"
        if not automatic and actor is not self.turn_owner and actor.status_flag("block_off_turn_ability"):
            return "当前不可在回合外主动发动道纹"
        return None

    @staticmethod
    def _action_surcharge(actor: Character) -> int:
        return sum(max(0, status.values.get("action_surcharge", 0)) for status in actor.active_statuses())

    def _ability_action_cost(self, actor: Character, spec: AbilitySpec, x: int) -> int:
        return self._action_surcharge(actor) + sum(cost.amount(x) for cost in spec.costs if cost.resource == "action")

    @staticmethod
    def _cooldown_fits(actor: Character, spec: AbilitySpec, x: int) -> bool:
        return spec.cooldown is None or eval_expr(spec.cooldown, x) <= actor.mana_limit

    @staticmethod
    def _cost_block(actor: Character, spec: AbilitySpec, x: int) -> bool:
        blocked = {status.payload.get("blocked_payment") for status in actor.active_statuses()}
        return (any(cost.resource in blocked and cost.amount(x) > 0 for cost in spec.costs)
                or ("cooldown" in blocked and spec.cooldown is not None and eval_expr(spec.cooldown, x) > 0))

    def legal_targets(self, actor: Character, spec: AbilitySpec, x: int, *,
                      conditions: tuple[TargetCondition, ...] = ()) -> list[Character]:
        combined = spec.target.conditions + conditions
        if spec.target.domain == "corpse" or (combined and spec.target.count_for(x) < 1):
            return []
        alive = [c for c in self.characters if not c.is_dead and c.present and self._selection_allowed(actor, c)]
        if spec.target.exclude_self:
            alive = [c for c in alive if c is not actor]
        if spec.target.allied:
            alive = [c for c in alive if not self.is_enemy(actor, c)]
        if spec.target.domain == "creation":
            alive = [c for c in alive if c.creation_controller is not None]
        if combined:
            alive = [c for c in alive if self.special.effect_target_available(c)
                     and conditions_match(self, actor, c, combined)]
        for op in spec.ops:
            if op["op"] in CONTROL_OPS and op.get("target", "selected") == "selected":
                alive = [c for c in alive if self.relics.available(op["op"], actor, c)]
        return role_slots(alive) if spec.target.unit == "role" else alive

    def _relic_action_cost(self, actor: Character, choice: RelicMode | None) -> int:
        if choice is not None and choice.free_outside_battle and not self.battle_in_progress:
            return 0
        return 1 + self._action_surcharge(actor)

    def _can_pay_relic_action(self, actor: Character, cost: int) -> bool:
        return cost == 0 or (not self.battle_over and not self.cycles.blocked(actor) and actor.actions >= cost)

    @staticmethod
    def _can_pay_relic_wear(relic: RelicInstance, choice: RelicMode) -> bool:
        uses = relic.durability_for(passive=False)
        return uses is None or uses >= choice.durability_cost

    def has_valid_action(self, actor: Character) -> bool:
        if (self._committed_to_world or self.map_actions.encounter_active
                or self.special.pending_redemption is not None or self.declarations.pending
                or (not self.declarations.depth and self.discoveries.blocking_offer() is not None)
                or actor not in self.characters or not actor.alive or not actor.present):
            return False
        for relic in actor.relics:
            if self.relic_active(actor, relic) and any(
                    self._can_pay_relic_action(actor, self._relic_action_cost(actor, choice))
                    and self._can_pay_relic_wear(relic, choice)
                    and (not choice.combat_only or self.battle_in_progress)
                    and ((choice.target == "enemies" and not choice.conditions)
                         or self._relic_targets(actor, choice))
                    for choice in self.registry.relic(relic.key).active.values()):
                return True
        if not self._can_pay_relic_action(actor, 1):
            return False
        for instance in actor.abilities:
            if instance.disabled or actor.cooldowns.get(instance.key, 0) > 0:
                continue
            spec = self.registry.abilities[instance.key]
            if spec.channel != "action":
                continue  # 独立裁定不是占用出手的行动。
            # 属性点代价可透支（X 理论上无上界）：可用性启发用池子兜底
            upper = max(1, actor.mana) + 3
            if any(c.resource == "points" for c in spec.costs):
                upper = max(upper, 28 + actor.get("points") + actor.get("fake_points"))
            for x in range(1, upper + 1):
                candidates = (self.corpses.available(spec.target.corpse_source) if spec.target.domain == "corpse"
                              else self.legal_targets(actor, spec, x))
                if not candidates and spec.target.conditions:
                    continue
                if self._affordable(actor, spec, x) and len(candidates) >= spec.target.count_for(x):
                    return True
        return False

    def _affordable(self, actor: Character, spec: AbilitySpec, x: int) -> bool:
        if (self._ability_block(actor, spec) or not self._cooldown_fits(actor, spec, x)
                or self._ability_action_cost(actor, spec, x) > actor.actions or self._cost_block(actor, spec, x)):
            return False
        for cost in spec.costs:
            if cost.resource in actor.value_links and cost.amount(x) > 0:
                return False
            if self._waiving_relic(actor, cost) is not None:
                if not self._meets_waiver_gate(actor, cost, x):
                    return False
                continue
            if cost.resource in {"action", "relic", "points", "depletion",
                                 "mana_limit", "blood_limit", "mutation", "forget"}:
                # 耐久在结算时再看；属性点可透支（先假后真，不足扣面板或记负债）；
                # 枯竭=登记额度、面板代价与异变层数=结算时看、失忆=按自身拥有的道纹种数看
                continue
            if self._personal_cost_amount(actor, cost.resource, cost.amount(x)) > actor.get(cost.resource):
                return False
        return True

    # ---- 辅助 ----------------------------------------------------------
    def find(self, name: str) -> Character:
        for char in self.characters:
            if char.name == name:
                return char
        raise KeyError(name)

    def roster(self) -> str:
        return " ｜ ".join(c.sheet_line() for c in self.characters)

    def group_members(self, gid: int | None) -> list[Character]:
        if gid is None:
            return []
        return role_slots(c for c in self.characters
                          if self.special.effect_target_available(c) and any(ref.gid == gid for ref in c.groups))

    def innate_relic(self, char: Character) -> RelicInstance | None:
        for relic in char.relics:
            if relic.displaced:
                continue
            if "innate_race_relic" in self.registry.relic(relic.key).traits:
                return relic
        return None

    def relic_active(self, char: Character, relic: RelicInstance) -> bool:
        return (relic.active_usable and self.relics.can_control(char, char, relic)
                and not self.relics.affected_by_status(char, relic, "block_relic_active"))

    def relic_passive(self, char: Character, relic: RelicInstance) -> bool:
        return relic.passive_usable and self.relics.can_control(char, char, relic)

    def relic_with_trait(self, char: Character, trait: str | None, *, passive: bool) -> RelicInstance | None:
        usable = self.relic_passive if passive else self.relic_active
        return next((relic for relic in char.relics
                     if usable(char, relic) and trait in self.registry.relic(relic.key).traits), None)

    def visible_values_for(self, viewer: Character) -> dict[str, dict]:
        """受数值全视权限保护的纯数值投影；不给出裁定、脚本或状态的私有数据。"""
        if viewer not in self.characters or not viewer.alive or not viewer.present or not viewer.status_flag("reveal_number_panel"):
            return {}
        return {
            char.uid: {
                "hp": char.hp, "blood_limit": char.blood_limit, "mana": char.mana, "mana_limit": char.mana_limit,
                "hp_cap_exempt": self.basic.cap_exempt(char, "hp"), "mana_cap_exempt": self.basic.cap_exempt(char, "mana"),
                "points": char.points, "fake_points": char.fake_points, "actions": char.actions,
                "mutation": char.mutation, "depletion": char.depletion, "role_count": char.role_count,
                "cooldowns": dict(char.cooldowns), "used_abilities": dict(char.get("used_abilities")),
                "statuses": {status.sid: {"remains": status.remains, "values": dict(status.values)}
                             for status in char.active_statuses()},
                "relics": {relic.pickup_seq: {"durability": relic.durability, "cap": relic.max_durability}
                           for relic in char.relics},
            }
            for char in self.characters if char.present and char.alive
        }

    def acquired_count(self, char: Character) -> int:
        return sum(card.uses_page for card in char.abilities)

    def has_free_page(self, char: Character, *, count: int = 1, removing: RelicInstance | None = None) -> bool:
        if count == 0 or self.special.is_monster(char):
            return True
        extra_relics = sum(r is not removing and not self.registry.relic(r.key).innate for r in char.relics)
        return self.acquired_count(char) + extra_relics + count <= self.page_limit

    def can_gain_relic(self, char: Character) -> bool:
        return self.relics.can_acquire(char)

    @staticmethod
    def ability_origin(spec: AbilitySpec) -> str:
        return "innate" if "innate" in spec.tags else "acquired"

    def resonance_target_allows(self, sheet: Sheet, responder: Character, spec: AbilitySpec) -> bool:
        holder = sheet.actor
        if holder is None or holder.has_ability(spec.key) or spec.key in holder.forgotten:
            return False
        if self.ability_origin(spec) == "innate" or self.has_free_page(holder):
            return True
        replacing = holder.ability(sheet.ability.key)
        return (holder is not responder and replacing is not None and replacing.uses_page
                and self.transfers.retention(holder) is None)

    # ---- 插手选择 ------------------------------------------------------
    def set_policy(self, policy: Callable[..., Any] | None) -> None:
        self.policy = policy

    def set_resonance_policy(self, policy: Callable[..., Any] | None) -> None:
        """兼容旧调用名：插手策略统一走 `policy`。"""
        self.policy = policy

    def choice_options(self, listener: Any, sheet: Sheet) -> list[tuple[str, str]]:
        """插手者能选什么，由数据里的 `choose` 决定（引擎只认几种选法）。"""
        choose = listener.choose or {}
        kind = choose.get("type")
        if kind != "edges" or sheet.ability is None:
            return []
        types = choose.get("types") or list(self.registry.resonance_types)
        exclude_held = bool(choose.get("exclude_held", True))
        options: list[tuple[str, str]] = []
        edges = self.registry.edges_of(sheet.ability.name)
        for edge_kind in types:
            for name in sorted(edges.get(edge_kind, set())):
                if name not in self.registry.abilities_by_name:
                    continue
                spec = self.registry.spec_for_name(name)
                if spec.channel != "action" or (sheet.selection_controls and
                        self.controls.selection_count(sheet, spec.ops) > sheet.selection_count):
                    continue
                if exclude_held and listener.owner.has_ability(spec.key):
                    continue
                if not self.resonance_target_allows(sheet, listener.owner, spec):
                    continue
                options.append((edge_kind, name))
        return options

    # ---- 事件结算单（不是道纹引起的那些时机） --------------------------
    def fire_status_threshold(self, char: Character, status: Status) -> None:
        """层数跨过阈值倍数（如异变每累积 50 层）：跑数据里写的 on_threshold 动作。"""
        if self._event_depth >= EVENT_MAX_DEPTH:
            return
        self.open_event(
            "status.threshold", subject=char, status=status,
            label=f"{status.label()} 跨过 {status.payload.get('threshold')} 层阈值",
            ops=tuple(status.on_threshold),
        )

    def immune_causes(self, char: Character) -> set[str]:
        """当前免疫的特殊事件成因：累积异变所得，以及数据声明的有效状态。"""
        causes: set[str] = set(char.get("mutation_immunities"))
        for status in char.statuses:
            if not status.suspended:
                causes.update(status.payload.get("immune_causes") or ())
        return causes

    def fire_status_gained(self, char: Character, status: Status) -> None:
        """状态获得：数据里可以挂触发（这里只负责把事件送出去）。"""
        if self._event_depth >= EVENT_MAX_DEPTH:
            return
        self.open_event(
            "status.gain", subject=char, status=status,
            label=f"{char.name} 获得 {status.label()}",
        )

    def live_listeners(self, event: str, ctx: dict[str, Any]) -> list[Any]:
        """这个事件点上真会动的监听器（敌回终先把不相干的人筛掉）。"""
        out = []
        for listener in self.bus.collect(event):
            if not self.cycles.receives(listener.owner, event, ctx):
                continue
            if event == "enemy.turn.end" and not self.bus._is_enemy_turn(listener, ctx):
                continue
            out.append(listener)
        return out

    @ruling_boundary()
    def open_event(
        self,
        event: str,
        *,
        subject: Character | None = None,
        actor: Character | None = None,
        label: str = "",
        status: Status | None = None,
        ops: Any = (),
        extra: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        declarations: tuple[DeclarationSpec, ...] = (),
    ) -> Sheet | None:
        """开一张事件单（对外入口）：单子开完后，登记在该时机的法术可发动一次。"""
        sheet = self._open_event_once(
            event, subject=subject, actor=actor, label=label,
            status=status, ops=ops, extra=extra, params=params, declarations=declarations,
        )
        self._fire_spells(event, {"subject": subject, "actor": actor or subject,
                                  "status": status, **(extra or {})})
        return sheet

    def _open_event_once(
        self,
        event: str,
        *,
        subject: Character | None = None,
        actor: Character | None = None,
        label: str = "",
        status: Status | None = None,
        ops: Any = (),
        extra: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        declarations: tuple[DeclarationSpec, ...] = (),
    ) -> Sheet | None:
        """开一张事件单：谁都没“用道纹”，但一样付代价、执行、记账。

        没有监听、要跑的动作或声明窗口，就不开空单。
        """
        if self._event_depth >= EVENT_MAX_DEPTH:
            raise RuntimeError(
                f"事件套事件太深（{event}）：检查数据里的 listen 是否互相触发"
            )
        ctx: dict[str, Any] = {"subject": subject, "actor": actor or subject, "status": status,
                               **(extra or {})}
        if (not ops and not declarations
                and not self.declarations.needs_event(event, ctx.get("subject") or ctx.get("actor"))
                and not self.live_listeners(event, ctx)):
            return None
        sheet = Sheet(
            sid=self.next_sheet_id(),
            actor=actor or subject,
            ability=None,
            x=0,
            targets=[subject] if subject is not None else [],
            kind="event",
            event=event,
            label=label or event,
            subject=subject,
            params=dict(params or {}),
            declaration_source=f"event:{event}",
        )
        if any(spec.on != event for spec in declarations):
            raise ValueError("事件单的声明提交不在登记窗口")
        self.declarations.prepare(sheet, declarations)
        self.sheets.append(sheet)
        self.emit(f"  事件单#{sheet.sid} 开单：{sheet.describe()}")
        self._event_depth += 1
        try:
            self.bus.fire(event, sheet, ctx)
            if not sheet.valid:
                return self._void(sheet)
            sheet.phase = "执行"
            if ops:
                self._run_ops_on_sheet(
                    sheet, ops,
                    {
                        **ctx,
                        "owner": subject,
                        "targets": sheet.targets,
                        "who": "世界",
                        "source_uid": None,
                    },
                )
            if sheet.effects:
                self._run_effects(sheet)
            sheet.phase = "触发"
            self.bus.fire("sheet.after", sheet)
            if sheet.valid and any(not effect.done for effect in sheet.effects):
                self._run_effects(sheet)
        finally:
            self._event_depth -= 1
        self.emit(
            f"  记账：事件单#{sheet.sid} 完成（账本共 {len(self.ledger.changes)} 笔改动）"
        )
        return sheet

    @ruling_boundary(resume=True)
    def submit_declaration_rulings(self, verdicts: dict[str, bool]) -> tuple[Declaration, ...]:
        """裁定端补交已到点的未知项；行动参数不能给声明定正误。"""
        result = self.declarations._submit(verdicts)
        if not self.declarations.pending:
            self.check_battle_end()
        return result

    @ruling_boundary(block_discovery=True)
    def choose_from_pool(self, sheet: Sheet, key: str, choice: str) -> str:
        """显式提交一项，消费这份候选；后续授予由调用方执行。"""
        if (not sheet.valid or not any(item is sheet for item in self.sheets)
                or choice not in sheet.random_pools.get(key, ())):
            raise ValueError(f"请从当前候选池 {key} 提交一项")
        who = sheet.actor.name if sheet.actor is not None else "世界"
        self.basic.record_pool_offer(sheet, key, (), who=who)
        return choice

    @ruling_boundary()
    def claim_discovery(self, holder: Character, offer_key: str, choice: str, *,
                        replace_pickup_seq: int | None = None) -> str | None:
        return self.discoveries.claim(holder, offer_key, choice, replace_pickup_seq=replace_pickup_seq)

    @ruling_boundary()
    def discard_discovery(self, holder: Character, offer_key: str) -> None:
        self.discoveries.discard(holder, offer_key)

    # ---- 结算单 --------------------------------------------------------
    @ruling_boundary(block_discovery=True)
    def use_ability(
        self,
        actor: Character,
        key_or_name: str,
        x: int,
        targets: list[Character] | None = None,
        *,
        params: dict[str, Any] | None = None,
    ) -> Sheet:
        return self._use_ability(actor, key_or_name, x, targets, params=params)

    @ruling_boundary(block_discovery=True)
    def use_map_ability(self, world: WorldState, actor: Character, key_or_name: str, x: int, *,
                        params: dict[str, Any] | None = None) -> Sheet:
        return self.map_actions._use(world, actor, key_or_name, x, params=params)

    @ruling_boundary(block_discovery=True)
    def command_creation(self, controller: Character, char: Character, order: AbilityOrder) -> Sheet:
        self.creations.require_control(controller, char)
        return self.use_ability(char, order.key, order.x, list(order.targets), params=order.params)

    @ruling_boundary(block_discovery=True)
    def act_for_creation(self, char: Character, *,
                         decide: Callable[[Character, tuple[AbilityOrder, ...]], AbilityOrder | None] | None = None) -> Sheet | None:
        return self.creations.act(char, decide)

    def _use_ability(self, actor: Character, key_or_name: str, x: int,
                     targets: list[Character] | None = None, *, params: dict[str, Any] | None = None,
                     automatic: bool = False, spell_actions: int = 0,
                     cooldown_permission: AbilityInstance | None = None, call_depth: int = 0,
                     target_conditions: tuple[TargetCondition, ...] = ()) -> Sheet:
        spec = (
            self.registry.abilities[key_or_name]
            if key_or_name in self.registry.abilities
            else self.registry.spec_for_name(key_or_name)
        )
        sheet = Sheet(
            sid=self.next_sheet_id(),
            actor=actor,
            ability=spec,
            x=x,
            targets=list(targets or []),
            params=dict(params or {}),
            kind="ability",
            automatic=automatic,
            spell_actions=spell_actions,
            target_conditions=target_conditions,
            cooldown_permission=cooldown_permission,
            call_depth=call_depth,
        )
        self.sheets.append(sheet)
        self.emit(
            f"  结算单#{sheet.sid} 开单：{actor.name} 用【{spec.name}】X={x}"
            f" → {sheet.target_names()}"
        )
        if not self._preflight_ability(sheet):
            return self._void(sheet)
        if spec.channel == "ruling":
            self._register_cooldown(sheet)
            self.controls.commit_activation(sheet)
            self.declarations.on_event("sheet.open", sheet, {})
            sheet.phase = "记账"
            return sheet
        for _ in range(spell_actions):
            self.basic.spend_action(actor, who=actor.name, what=f"施放法术步骤【{spec.name}】")
        return self._resolve_sheet(sheet)

    def _preflight_ability(self, sheet: Sheet) -> bool:
        spec = sheet.ability
        if spec.channel == "map":
            sheet.forbid("该道纹只接受开放地图发动")
            return False
        if not (self._validate_ruling(sheet) if spec.channel == "ruling" else self._static_validate(sheet)):
            return False
        return self._prepare_declarations(sheet, spec.declarations, f"ability:{spec.key}")

    def _validate_ruling(self, sheet: Sheet) -> bool:
        """声明先验、固定冷却；不发普通出手/付费、插手或选中反应。"""
        actor, spec = sheet.actor, sheet.ability
        instance = actor.ability(spec.key)
        permitted = sheet.cooldown_permission is not None and instance is sheet.cooldown_permission
        if (actor not in self.characters or not actor.alive or not actor.present
                or (actor is not self.book_owner and not (actor.get("reincarnator") and self.book_owner is not None
                                                         and self.is_enemy(actor, self.book_owner)))
                or instance is None or instance.disabled
                or (bool(actor.cooldowns.get(spec.key, 0)) != permitted)
                or (sheet.cooldown_permission is not None and not permitted)
                or (sheet.automatic and not permitted) or sheet.spell_actions):
            sheet.forbid("角色不能打开独立裁定")
            return False
        if type(sheet.x) is not int or sheet.x < 1:
            sheet.forbid("声明数量须为正整数")
            return False
        try:
            self.controls.prepare_activation(sheet)
        except ValueError as exc:
            sheet.forbid(str(exc))
            return False
        in_battle = self.round_no > 0 and not self.battle_over
        missing = not sheet.targets
        if missing and not in_battle:
            name = sheet.submitted_choice("scene", "target")
            if isinstance(name, str) and name.strip():
                sheet.scene_target = name.strip()
        if ((missing and sheet.scene_target is None) or (not missing and (
                len(sheet.targets) != 1 or sheet.targets[0] not in self.characters
                or not self.special.effect_target_available(sheet.targets[0])
                or (in_battle and not self._selection_allowed(actor, sheet.targets[0]))))):
            sheet.forbid("须指定单个有效对象；仅局外可提交场景中对象名称")
            return False
        return True

    def _invoke_triggered_ability(self, parent: Sheet, actor: Character,
                                  key: str, up_to: list[str]) -> bool:
        # 以持有者和能力为单位：同一事件里，即使有多件同类来源也只发动一次。
        marker = f"invoke:{actor.uid}:{key}"
        if marker in parent.triggered or not self.special.effect_target_available(actor) or self.battle_over:
            return False
        x = min(actor.get(field) for field in up_to)
        inst = actor.ability(key)
        if x < 1 or inst is None or inst.disabled or actor.cooldowns.get(key, 0) > 0:
            return False
        allowed = [c for c in self.legal_targets(actor, self.registry.abilities[key], x)
                   if c is not actor and self.special.effect_target_available(c)]
        target = self.by_uid(parent.submitted_choice("trigger_targets", actor.uid))
        if target not in allowed:
            candidates = sorted((c for c in allowed if self.is_enemy(actor, c)), key=lambda c: c.uid)
            if not candidates:
                return False
            chosen = self.basic.random_slot([c.uid for c in candidates], who=actor.name, what="触发随机敌方")
            target = self.by_uid(chosen)
        parent.triggered.add(marker)
        return self._use_ability(actor, key, x, [target], automatic=True).valid

    def legal_relic_targets(self, actor: Character, relic: RelicInstance, *, mode: str = "use") -> list[Character]:
        choice = self.registry.relic(relic.key).active.get(mode)
        return self._relic_targets(actor, choice) if choice is not None else []

    def _relic_targets(self, actor: Character, choice: RelicMode) -> list[Character]:
        mode = choice.target
        return [c for c in self.characters if self.special.effect_target_available(c)
                and self._selection_allowed(actor, c, allow_airborne=choice.allow_airborne_target)
                and (mode != "self" or c is actor)
                and (mode not in {"enemy", "enemies"} or self.is_enemy(actor, c))
                and (mode != "reincarnator" or self.is_reincarnator(c))
                and conditions_match(self, actor, c, choice.conditions)]

    @ruling_boundary(block_discovery=True)
    def use_relic(self, actor: Character, relic: RelicInstance, *, mode: str = "use",
                  target: Character | None = None, hit_damages: list[int] | None = None,
                  params: dict[str, Any] | None = None) -> Sheet:
        """主动遗物也开单；参数和合法性在扣出手、耐久以前确认。"""
        spec = self.registry.relic(relic.key)
        choice = spec.active.get(mode)
        action_cost = self._relic_action_cost(actor, choice)
        grouped = choice is not None and choice.target == "enemies"
        if choice is not None and choice.target == "self" and target is None:
            target = actor
        allow_airborne = choice is not None and choice.allow_airborne_target
        legal = self._relic_targets(actor, choice) if choice is not None else []
        targets = legal if grouped and target is None else [target] if target is not None else []
        sheet = Sheet(self.next_sheet_id(), actor, None, 1, list(targets),
                      kind="relic", label=relic.label or spec.name, relic=relic, params=dict(params or {}),
                      allow_airborne_target=allow_airborne, target_conditions=choice.conditions if choice else ())
        if hit_damages is not None:
            sheet.params["hit_damages"] = hit_damages
        self.sheets.append(sheet)
        if (self.special.pending_redemption is not None
                or actor not in self.characters or not actor.alive or not actor.present
                or not self._can_pay_relic_action(actor, action_cost) or not self.relic_active(actor, relic)):
            sheet.forbid("当前不能使用该遗物")
        elif (choice is None or (choice.combat_only and not self.battle_in_progress)
              or (grouped and (target is not None or (choice.conditions and not legal)))
              or (not grouped and target not in legal)):
            sheet.forbid("遗物用法或目标不合法")
        elif not self._can_pay_relic_wear(relic, choice):
            sheet.forbid("该用法所需的遗物耐久不足")
        if not sheet.valid or not self._validate_op_inputs(sheet, choice.ops):
            return self._void(sheet)
        if not self._prepare_declarations(sheet, choice.declarations, f"relic:{spec.key}:{mode}"):
            return self._void(sheet)
        for op in choice.ops:
            if "fixed_total" in op:
                total = self.resolve_amount(op["fixed_total"], sheet, {})
                try:
                    sheet.params["fixed_hits"] = self._fixed_hits(total, hit_damages)
                except ValueError as exc:
                    sheet.forbid(str(exc))
                    return self._void(sheet)
        try:
            if choice.target != "self":
                self.controls.plan(sheet, self.controls.selection_count(sheet, choice.ops))
        except ValueError as exc:
            sheet.forbid(str(exc))
            return self._void(sheet)
        sheet.relic_hp_factor = self.relics.active_hp_factor(actor, relic)
        self.emit(f"  结算单#{sheet.sid} 开单：{actor.name} 用【{sheet.title()}】 → {sheet.target_names()}")
        if action_cost:
            self.spawn_cost(sheet, payer=actor, resource="action", amount=action_cost)
        self.spawn_cost(sheet, payer=actor, resource="relic", amount=choice.durability_cost, relic=relic)
        return self._resolve_sheet(sheet, ops=choice.ops)

    def _prepare_declarations(self, sheet: Sheet, specs: tuple[DeclarationSpec, ...], source: str) -> bool:
        try:
            self.declarations.prepare(sheet, specs)
        except ValueError as exc:
            sheet.forbid(str(exc))
            return False
        sheet.declaration_source = source
        return True

    def _resolve_sheet(self, sheet: Sheet, *, ops=None) -> Sheet:
        actor = sheet.actor
        before = self.cycles.fingerprint() if self.round_no and not sheet.automatic and not actor.get("changed_this_round") else None
        self.bus.fire("sheet.open", sheet)
        if not sheet.valid:
            return self._void(sheet)
        if sheet.ability is not None:
            self.phase_cost(sheet)
        elif not self.pay_cost_items(sheet, 0):
            sheet.forbid("付不起代价")
        if not actor.alive or not actor.present:
            sheet.forbid("代价结算后发动者已死亡或离场")
        if not sheet.valid:
            return self._void(sheet)
        sheet.phase = "插手"
        self.bus.fire("sheet.before", sheet)
        if not sheet.valid:
            return self._void(sheet)
        if (sheet.original_ability is not None and sheet.ability.target.domain != sheet.original_ability.target.domain
                and not (sheet.ability.target.domain == "creation"
                         and all(t.creation_controller is not None for t in sheet.targets))):
            sheet.forbid("变化后的能力须沿用同域合法目标")
            return self._void(sheet)
        sheet.phase = "执行"
        self._execute(sheet, ops=ops)
        if not sheet.valid:
            return self._void(sheet)
        sheet.phase = "触发"
        self.bus.fire("sheet.after", sheet)
        if sheet.valid and any(not effect.done for effect in sheet.effects):
            self._run_effects(sheet)
        if not sheet.valid:
            return self._void(sheet)
        self.controls.commit_activation(sheet)
        self._register_cooldown(sheet)
        self._record_ability_use(sheet)
        if before is not None:
            self.cycles.record_progress(actor, before)
        self.emit(f"  记账：结算单#{sheet.sid} 完成（账本共 {len(self.ledger.changes)} 笔改动）")
        return sheet

    def _record_ability_use(self, sheet: Sheet) -> None:
        actor, used = sheet.actor, sheet.original_ability or sheet.ability
        if used is not None:
            self.basic.set_cell(actor, "used_abilities", {**actor.get("used_abilities"), used.key: sheet.x},
                                who=actor.name, what="记录成功发动及其 X")

    def _void(self, sheet: Sheet) -> Sheet:
        self.emit(
            f"  记账：{'事件单' if sheet.kind == 'event' else '结算单'}#{sheet.sid}"
            f" 作废（{sheet.forbid_reason or '无效'}）"
        )
        return sheet

    def _static_validate(self, sheet: Sheet) -> bool:
        actor, spec, targets, x = sheet.actor, sheet.ability, sheet.targets, sheet.x
        if type(x) is not int or x < 1:
            sheet.forbid("X 须为正整数")
            self.emit("  X=0：拒绝发动，不支付代价、不消耗出手、不产生结算。")
            return False
        if self.special.pending_redemption is not None:
            sheet.forbid("须先结算救赎")
            return False
        if self.battle_over or actor not in self.characters or actor.is_dead or not actor.present:
            sheet.forbid("发动者不在场")
            return False
        instance = actor.ability(spec.key)
        if instance is None:
            sheet.forbid("没有这张道纹")
            self.emit(f"  无效：{actor.name} 没有这张道纹。")
            return False
        if instance.disabled:
            sheet.forbid("道纹被停用")
            self.emit(f"  无效：【{spec.name}】已被停用，不能生效。")
            return False
        blocked = self._ability_block(actor, spec, automatic=sheet.automatic)
        if blocked:
            sheet.forbid(blocked)
            return False
        cooling = actor.cooldowns.get(spec.key, 0) > 0
        permitted = sheet.cooldown_permission is not None and sheet.cooldown_permission is instance
        if sheet.cooldown_permission is not None and (not permitted or not cooling):
            sheet.forbid("被调用的原冷却实例已变化")
            return False
        if cooling and not permitted:
            sheet.forbid("冷却中")
            self.emit(f"  无效：【{spec.name}】冷却中（还需打完 "
                      f"{actor.cooldowns.get(spec.key)} 场才能再用）。")
            return False
        if not sheet.automatic and actor.actions < max(1, sheet.spell_actions):
            # 法术步骤的出手由法术层逐步支付，这里不重复要求
            sheet.forbid("没有可用出手")
            return False
        try:
            self.controls.prepare_activation(sheet)
        except ValueError as exc:
            sheet.forbid(str(exc))
            return False
        targets = sheet.targets
        need = spec.target.count_for(x)
        if spec.target.domain == "corpse":
            if not self._select_corpses(sheet, need):
                return False
            count = len(sheet.corpse_targets)
        else:
            if any(not isinstance(t, Character) or t not in self.characters for t in targets):
                sheet.forbid("目标须为本场角色")
                return False
            if any(count > (char.role_count if spec.target.unit == "role" else 1)
                   for char, count in Counter(targets).items()):
                sheet.forbid("所选目标超出可用份数")
                self.emit("  无效：所选目标超出可用份数。")
                return False
            if any(t.is_dead or not t.present for t in targets):
                sheet.forbid("目标不合法")
                self.emit("  无效：目标不合法（不在场）。")
                return False
            if not targets and (spec.target.conditions or sheet.target_conditions):
                sheet.forbid("没有满足目标条件的对象")
                return False
            allowed = set(self.legal_targets(actor, spec, x, conditions=sheet.target_conditions))
            if any(t not in allowed for t in targets):
                sheet.forbid("目标须属于可选造物" if spec.target.domain == "creation" else "目标不在合法候选中")
                return False
            count = len(targets)
        if not self._adjust_target_count(sheet, need, count):
            return False
        if not self._validate_op_inputs(sheet, spec.ops):
            return False
        if not self._cooldown_fits(actor, spec, sheet.x):
            sheet.forbid("冷却数额超过法限")
            return False
        if any(cost.resource in actor.value_links and cost.amount(sheet.x) > 0 for cost in spec.costs):
            sheet.forbid("正跟随另一数值的面板不能直接用作代价")
            return False
        try:
            for op in spec.ops:
                if op["op"] == "admit_creations":
                    self.creations.plan(sheet, op)
                if op["op"] == "merge_creations":
                    self.creations.check_merge(targets)
                if op["op"] == "transfer_abilities":
                    actual = op_runner.op_targets(self, sheet, op, {})
                    _, _, keys = self.transfers.select(sheet, actual, recipient_domain=op["recipient_domain"])
                    if not self._adjust_target_count(sheet, sheet.x, len(keys)):
                        return False
        except ValueError as exc:
            sheet.forbid(str(exc))
            return False
        if self._cost_block(actor, spec, sheet.x):
            sheet.forbid("一种支付方式当前不可用")
            return False
        if (not sheet.automatic and not sheet.spell_actions
                and self._ability_action_cost(actor, spec, sheet.x) > actor.actions):
            sheet.forbid("本次所需出手不足")
            return False
        if not self._validate_cost_waivers(sheet):
            return False
        if spec.target.mode == "mapped":
            races = sheet.params.get("races") or {}
            if not isinstance(races, dict) or any(t.name not in races for t in targets):
                sheet.forbid("目标没写明种族")
                return False
        try:
            self.controls.plan(sheet, self.controls.selection_count(sheet, spec.ops))
        except ValueError as exc:
            sheet.forbid(str(exc))
            return False
        for required in spec.requires:
            value = sheet.params.get(required)
            if not isinstance(value, Character) or value not in self.characters or value.is_dead:
                sheet.forbid(f"缺 {required}")
                self.emit(f"  无效：缺 {required}（目标不合法）。")
                return False
        return True

    def _validate_op_inputs(self, sheet: Sheet, ops: Any) -> bool:
        projected: dict[Character, dict[str, ValueLink]] = {}
        try:
            for op in ops or ():
                kind = op["op"]
                if "part_total" in op:
                    if (flag := op.get("opening_target_flag")) is not None:
                        sheet.opening_target_flags.update((target.uid, flag) for target in sheet.targets
                                                          if target.status_flag(flag))
                    if op.get("default_parts"):
                        self._choose_hit_parts(sheet, op, None)
                    else:
                        sheet.hit_parts = self._choose_hit_parts(sheet, op, sheet.params.get("hit_damages"))
                if kind == "add_status" and op.get("payment_options"):
                    op_runner.choose_payment_resource(sheet, op)
                if kind == "reshape_cost_layers":
                    for target in dict.fromkeys(op_runner.op_targets(self, sheet, op, {})):
                        if op["mode"] == "reduce":
                            total = sum(owned_layers(target, kind) for kind in REVERSIBLE_COSTS)
                            if not self._adjust_target_count(sheet, sheet.x, min(sheet.x, total)):
                                return False
                        plan, destination = plan_reshape(sheet, target, mode=op["mode"], preflight=True)
                        if destination is not None and not self._adjust_target_count(sheet, sheet.x, sum(plan.values())):
                            return False
                if kind == "offer_discovery" and op["domain"] == "relic":
                    for target in dict.fromkeys(op_runner.op_targets(self, sheet, op, {})):
                        self.discoveries.prepare_relics(sheet, target, op)
                if kind == "invoke_ability":
                    self.calls.prepare(sheet, op, op_runner.op_targets(self, sheet, op, {}))
                if kind == "disable_abilities" and op.get("exact_count"):
                    target, = op_runner.op_targets(self, sheet, op, {})
                    candidates = {card.key: card for card in target.abilities}
                    if not self._adjust_target_count(sheet, sheet.x, min(sheet.x, len(candidates))):
                        return False
                    keys = sheet.submitted_choice("abilities", target.uid)
                    if keys is None:
                        keys = sheet.params.get("abilities")
                    if (not isinstance(keys, list) or len(keys) != sheet.x
                            or any(not isinstance(key, str) or key not in candidates for key in keys)
                            or len(set(keys)) != len(keys)):
                        raise ValueError("须显式选择相应数量的不同道纹实例")
                    sheet.frozen_choices[target.uid] = tuple(candidates[key] for key in keys)
                if kind == "edit_held_abilities":
                    target, = op_runner.op_targets(self, sheet, op, {})
                    candidates = self.transfers.edit_candidates(sheet, target, op["mode"])
                    if not self._adjust_target_count(sheet, sheet.x, min(sheet.x, len(candidates))):
                        return False
                    if op["mode"] == "archive_replace":
                        self.transfers.choose_edits(sheet, target, candidates)
                if kind == "advance_withdrawal" and (blocked := self.mobility.withdrawal_block()):
                    raise ValueError(blocked)
                if kind == "transfer_payment":
                    resource = chosen_resource(sheet, op["default_payment"])
                    parties = [sheet.actor, *op_runner.op_targets(self, sheet, op, {})]
                    if any(resource in char.value_links for char in parties):
                        raise ValueError("不能转移正在跟随的上限")
                if kind in CONTROL_OPS:
                    actual = op_runner.op_targets(self, sheet, op, {})
                    if len(actual) != 1:
                        raise ValueError("遗物操作须有一名合法持有者")
                    self.relics.selected(sheet, kind, actual[0], preflight=True)
                elif kind in {"follow_value", "unfollow_value"}:
                    for target in dict.fromkeys(op_runner.op_targets(self, sheet, op, {})):
                        links = projected.get(target, target.value_links)
                        projected[target] = self.basic.plan_value_link(
                            target, links, op["field"], ValueLink.from_op(op, sheet.x, relic=sheet.relic if own_relic_op(op) else None),
                        )
                elif kind == "set_race":
                    races = sheet.params.get("races") or {}
                    targets = op_runner.op_targets(self, sheet, op, {})
                    if not isinstance(races, dict) or any(
                            not isinstance(races.get(t.name), str) or races[t.name] not in self.registry.races_by_name
                            for t in targets):
                        raise ValueError("须为改种族动作的每名对象提交合法种族")
                elif kind == "remove_statuses" or (kind == "extend_status" and op.get("choose_status")):
                    for target in dict.fromkeys(op_runner.op_targets(self, sheet, op, {})):
                        picked = op_runner.select_statuses(sheet, target, finite_only=kind == "extend_status")
                        if kind == "remove_statuses" and not self._adjust_target_count(sheet, sheet.x, min(sheet.x, len(picked))):
                            return False
                        sheet.status_choices[(kind, target.uid)] = tuple(s.sid for s in picked)
                elif kind == "move_status":
                    receiver = sheet.params.get("receiver")
                    if not isinstance(receiver, Character) or receiver not in self.characters or not receiver.alive:
                        raise ValueError("须指定一名合法的状态接收者")
        except ValueError as exc:
            sheet.forbid(str(exc))
            return False
        return True

    def _select_corpses(self, sheet: Sheet, need: int) -> bool:
        raw = sheet.submitted_choice("targets", "corpses")
        available = {c.cid: c for c in self.corpses.available(sheet.ability.target.corpse_source)}
        selected = [] if raw is None else raw
        if (sheet.targets or not isinstance(selected, list)
                or any(not isinstance(cid, str) or cid not in available for cid in selected)
                or len(set(selected)) != len(selected) or len(selected) != min(need, len(available))):
            sheet.forbid("须显式提交对应数量的本场可选尸体编号")
            return False
        sheet.corpse_targets = tuple(available[cid] for cid in selected)
        if selected:
            self.emit("  尸体目标：" + sheet.target_names())
        return True

    def _adjust_target_count(self, sheet: Sheet, need: int, count: int) -> bool:
        if count > need or (count < need and sheet.ability.target.mode == "mapped"):
            sheet.forbid("目标不合规")
            self.emit(f"  无效：目标不合规（需要 {need} 份合法目标，实给 {count} 份）。")
            return False
        if count == need:
            return True
        original = sheet.x
        sheet.x = count
        if not count:
            sheet.forbid("没有目标")
            self.emit("  无效：没有目标（X 降到 0，不发动、不支付、不占出手）。")
            return False
        self.emit(f"  降 X：目标只有 {count} 个，X 由 {original} 降到 {count}，按降后的 X 付代价。")
        return True

    # ---- 付代价 --------------------------------------------------------
    def spawn_cost(self, sheet: Sheet, *, payer: Character, resource: str, amount: int,
                   trait: str | None = None, note: str = "",
                   relic: RelicInstance | None = None, passive: bool = False) -> CostItem:
        item = CostItem(
            cid=self.next_cost_id(), payer=payer, resource=resource,
            amount=amount, nominal=amount, nominal_payer=payer, trait=trait, note=note, relic=relic, passive=passive,
        )
        sheet.costs.append(item)
        return item

    def _waiving_relic(self, actor: Character, cost) -> RelicInstance | None:
        return self.relic_with_trait(actor, cost.waived_by, passive=True) if cost.waived_by else None

    @staticmethod
    def _meets_waiver_gate(actor: Character, cost, x: int) -> bool:
        positive = cost.waiver_requires_positive
        return actor.get(cost.resource) >= cost.amount(x) and (positive is None or actor.get(positive) > 0)

    def _validate_cost_waivers(self, sheet: Sheet) -> bool:
        for cost in sheet.ability.costs:
            if (self._waiving_relic(sheet.actor, cost) is not None
                    and not self._meets_waiver_gate(sheet.actor, cost, sheet.x)):
                sheet.forbid("代价豁免仍须满足当前值与上限门槛")
                return False
        return True

    @staticmethod
    def _personal_cost_amount(actor: Character, resource: str, amount: int) -> int:
        if resource == "mana" and actor.status_flag("halve_mana_cost"):
            return ceil_div(amount, 2)
        return amount

    def phase_cost(self, sheet: Sheet) -> None:
        # 法术步骤与自动触发只免重复占手，其余代价走同一张单。
        if not self._validate_cost_waivers(sheet):
            return
        skip_action = sheet.automatic or bool(sheet.spell_actions)
        for cost in sheet.ability.costs:
            item = self.spawn_cost(
                sheet, payer=sheet.actor, resource=cost.resource,
                amount=cost.amount(sheet.x), trait=cost.trait,
            )
            waiver = self._waiving_relic(sheet.actor, cost)
            if waiver is not None:
                item.skipped = True
                self.emit(f"  代价豁免：{self.registry.relic(waiver.key).name} 免付 {cost.resource}{item.nominal}")
            elif skip_action and cost.resource == "action":
                item.skipped = True
            else:
                item.amount = self._personal_cost_amount(sheet.actor, item.resource, item.amount)
        surcharge = self._action_surcharge(sheet.actor)
        if not skip_action and surcharge:
            self.spawn_cost(sheet, payer=sheet.actor, resource="action", amount=surcharge, note="额外出手")
        if not self.pay_cost_items(sheet, 0):
            sheet.forbid("付不起代价")
            return
        sheet.phase = "付代价"

    def pay_cost_items(self, sheet: Sheet, start: int) -> bool:
        """从第 start 笔开始付：监听器可以拆出新代价，拆出来的接在后面一起付。"""
        index = start
        guard = 0
        while index < len(sheet.costs):
            guard += 1
            if guard > 128:
                raise RuntimeError("代价拆得太多：检查数据里的 split_cost")
            item = sheet.costs[index]
            index += 1
            if item.paid or item.skipped or item.amount <= 0:
                continue
            # 拆出的份额与派生支付没有声明抵扣；只有主动提交的原支付使用抵扣项。
            if not item.echoed and not item.done_listeners:
                self._apply_offsets(sheet, item)
            if item.amount <= 0:
                item.paid = True
                self.emit(f"  抵扣：{item.payer.name} 的 {item.resource}{item.nominal} 已全部抵扣")
                self.bus.fire("cost.after", sheet, {"item": item})
                if not sheet.valid:
                    return False
                continue
            self.bus.fire("cost.before", sheet, {"item": item})
            if not sheet.valid:
                return False
            if item.paid or item.skipped:
                continue
            if not self._pay_item(sheet, item):
                self.emit(
                    f"  付不起：{item.payer.name} 的 {item.resource}{item.amount}"
                )
                return False
            self.bus.fire("cost.after", sheet, {"item": item})
            if not sheet.valid:
                return False
        return sheet.valid

    def _apply_offsets(self, sheet: Sheet, item: CostItem) -> None:
        """抵扣（正文·代价：分摊类先结算抵扣，再平分剩余实际支付）。

        params["offsets"]＝[{"key": 遗物键, "amount": Y}]：消耗该遗物 Y 点耐久，
        抵扣 Y 点同类型（offset_type）代价；未被抵消的剩余代价照常支付。
        """
        raw = sheet.params.get("offsets") or []
        if not isinstance(raw, list):
            return
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            key, want = entry.get("key"), int(entry.get("amount", 0))
            if not key or want <= 0:
                continue
            relic = next((r for r in item.payer.relics
                          if r.key == key and self.relic_passive(item.payer, r)), None)
            if relic is None:
                continue
            spec = self.registry.relic(key)
            if spec.offset_type != item.resource:
                continue
            durability = relic.durability_for(passive=True)
            used = min(want, item.amount, durability if durability is not None else item.amount)
            if used <= 0:
                continue
            self.basic.pay_relic(
                item.payer, relic, used, who=item.payer.name,
                what=f"{spec.name} 抵扣同类型代价 {used} 点", passive=True,
            )
            self.emit(
                f"  抵扣：{item.payer.name} 用 {spec.name} 抵扣 {used}"
                f"（本笔 {item.resource} {item.amount}→{item.amount - used}）"
            )
            item.amount -= used

    def _pay_item(self, sheet: Sheet, item: CostItem, *, restorable: bool = False) -> bool:
        payer = item.payer
        if item.resource == "points":
            if item.clamp:
                item.amount = min(item.amount, max(0, payer.fake_points) + max(0, payer.points))
            return self._pay_points_item(sheet, item)
        if item.resource in {*PANEL_COSTS, "depletion", "mutation"}:
            if item.resource in PANEL_COSTS:
                if item.resource in payer.value_links:
                    self.emit(f"  付不起：{payer.name} 的 {item.resource} 正在跟随另一数值")
                    return False
                if payer.get(item.resource) < item.amount and not item.clamp:
                    return False
            item.actual = self.basic.adjust_cost_layers(
                payer, item.resource, item.amount, who=payer.name,
                what=f"{sheet.title()} 代价：{item.resource} {item.amount}", restorable=restorable,
            )
            self.emit(f"  付代价：{payer.name} 实付 {item.resource} {item.actual}")
            item.paid = True
            return True
        if item.resource == "forget":
            # 失忆X（正文「代价」）：本次轮回永久失去自身拥有的 X 种道纹。
            owned = list(dict.fromkeys(inst.key for inst in payer.abilities))
            count = item.amount
            if item.clamp:
                count = min(count, len(owned))
                keys = self.basic.random_pool(owned, who=payer.name, what=f"{sheet.title()} 随机失忆",
                                              count=count, legacy_sample=True)
            else:
                keys = sheet.params.get("forget")
            if (not isinstance(keys, list) or len(keys) != count
                    or any(not isinstance(k, str) or k not in owned for k in keys)
                    or len(set(keys)) != len(keys)):
                self.emit(
                    f"  失忆失败：{payer.name} 未提交 {item.amount} 种自己拥有的道纹"
                    "（或选择不合法）→ 拒绝结算失忆"
                )
                return False
            for key in keys:
                self.basic.remove_ability(payer, key, who=payer.name,
                                          what="失忆：本次轮回永久失去", restorable=restorable)
                forgotten = list(payer.forgotten) + [key]
                self.basic.set_cell(payer, "forgotten", forgotten, who=payer.name,
                                    what="失忆：无法再次获得", restorable=False)
                self.emit(f"  失忆：{payer.name} 永久失去【{self._name(key)}】")
            item.actual = count
            item.paid = True
            return True
        if item.resource == "cooldown" and item.clamp:
            cds = dict(payer.cooldowns)
            for instance in payer.abilities:
                cds[instance.key] = max(cds.get(instance.key, 0), item.amount)
            self.basic.set_cell(payer, "cooldowns", cds, who=payer.name,
                                what=f"{sheet.title()} 全部道纹冷却{item.amount}", restorable=False)
            item.actual = item.amount
            item.paid = True
            return True
        if item.resource == "action":
            if payer.actions < item.amount:
                return False
            for _ in range(item.amount):
                self.basic.spend_action(payer, who=sheet.actor.name, what="出手")
            self.emit(f"  付代价：出手 {payer.actions + item.amount}→{payer.actions}")
            item.actual = item.amount
            item.paid = True
            return True
        if item.resource == "relic":
            relic = item.relic if item.relic is not None else self.relic_with_trait(payer, item.trait,
                                                                                    passive=item.passive)
            usable = self.relic_passive if item.passive else self.relic_active
            if relic is None or not usable(payer, relic):
                return False
            before = relic.durability_for(passive=item.passive)
            if before is not None and before < item.amount:
                return False
            self.basic.pay_relic(
                payer, relic, item.amount, who=payer.name,
                what=f"{self.registry.relic(relic.key).name}耐久 -{item.amount}", passive=item.passive,
            )
            if before is not None:
                self.emit(f"  付代价：{self.registry.relic(relic.key).name}耐久 {before}→{relic.durability}")
            item.actual = item.amount
            item.paid = True
            return True
        if item.clamp:
            # 强加的代价（如同担倍付）：资源不足扣至 0，生命不足正常命零（pay→change_hp 语义）。
            paid = min(max(payer.get(item.resource), 0), item.amount)
            if paid < item.amount:
                self.emit(f"  不足扣至0：{payer.name} 的 {item.resource} 只有 "
                          f"{paid}（欠 {item.amount}）")
            item.actual = self.basic.pay(
                payer, item.resource, paid, who=payer.name,
                what=f"{sheet.title()} 强加代价（不足扣至0）",
            )
            self.emit(f"  付代价：{item.resource} 实付 {item.actual}，余 {payer.get(item.resource)}")
            item.paid = True
            return True
        if payer.get(item.resource) < item.amount:
            return False
        item.actual = self.basic.pay(
            payer, item.resource, item.amount, who=payer.name,
            what=f"{sheet.title()} 代价",
        )
        self.emit(f"  付代价：{item.resource} {payer.get(item.resource) + item.amount}→{payer.get(item.resource)}")
        item.paid = True
        return True

    def _pay_points_item(self, sheet: Sheet, item: CostItem) -> bool:
        """属性点代价：先花空闲池（先假后真），不足部分逐点透支。

        正文「发动」：付不起时只有属性点代价可以透支，不足部分逐点选扣面板
        抵属性点或记负债；未提交逐点选择（或选择不合法）时拒绝发动、零扣费。
        计价（正文「属性」）：1 属性点＝6 血限；2 属性点＝1 法限（成档）。
        「假属性点与真属性点同为属性点代价池，先花假的」（正文「代价」）。
        """
        payer = item.payer
        need = item.amount
        use_fake = min(payer.get("fake_points"), need)
        need -= use_fake
        use_real = min(max(payer.get("points"), 0), need)
        shortfall = need - use_real
        plan: list[str] | None = []
        if shortfall:
            plan = self._expand_overdraft(sheet.params.get("point_overdraft"), shortfall)
            if plan is None:
                self.emit(
                    f"  透支失败：{payer.name} 差 {shortfall} 点属性点，"
                    "未提交逐点选择（或选择不合法）→ 拒绝结算失忆"
                )
                return False
        if any(f"{choice}_limit" in payer.value_links for choice in plan or []):
            self.emit(f"  透支失败：{payer.name} 选择了正在跟随另一数值的面板")
            return False
        what = f"{sheet.title()} 代价"
        if use_fake:
            before = payer.get("fake_points")
            self.basic.pay(payer, "fake_points", use_fake, who=payer.name,
                           what=f"{what}（先花假属性点）")
            self.emit(f"  付代价：假属性点 {before}→{payer.get('fake_points')}（先花假点）")
        if use_real:
            before = payer.get("points")
            self.basic.pay(payer, "points", use_real, who=payer.name, what=what)
            self.emit(f"  付代价：属性点 {before}→{payer.get('points')}")
        for choice in plan or []:
            if choice == "blood":
                before = payer.blood_limit
                self.basic.set_panel(payer, "blood_limit", before - 6, who=payer.name,
                                     what="透支：扣面板抵属性点（1 点＝6 血限）")
                self.emit(f"  透支：扣 6 血限抵 1 属性点（血限 {before}→{payer.blood_limit}）")
            elif choice == "mana":
                before = payer.mana_limit
                self.basic.set_panel(payer, "mana_limit", before - 1, who=payer.name,
                                     what="透支：扣面板抵属性点（2 点＝1 法限）")
                self.emit(f"  透支：扣 1 法限抵 2 属性点（法限 {before}→{payer.mana_limit}）")
            else:
                before = payer.get("points")
                self.basic.set_cell(payer, "points", before - 1, who=payer.name,
                                    what="透支：记 1 点负债", restorable=False)
                self.emit(f"  透支：记 1 点负债（属性点 {before}→{payer.get('points')}）")
        item.actual = item.amount
        item.paid = True
        return True

    @staticmethod
    def _expand_overdraft(raw: Any, shortfall: int) -> list[str] | None:
        """逐点透支选择：blood=1 点（扣 6 血限）、mana=2 点（扣 1 法限）、debt=1 点。

        覆盖量必须恰好等于缺口，否则不合法 → 拒绝发动、零扣费。
        """
        if not isinstance(raw, list) or not raw:
            return None
        coverage = 0
        for choice in raw:
            if choice in {"blood", "debt"}:
                coverage += 1
            elif choice == "mana":
                coverage += 2
            else:
                return None
        if coverage != shortfall:
            return None
        return list(raw)

    # ---- 执行 ----------------------------------------------------------
    def spawn_effect(self, sheet: Sheet, *, kind: str, target: Character, amount: int,
                     source: str, source_uid: str | None = None,
                     payload: dict[str, Any] | None = None, uses_selected_target: bool = False) -> Effect:
        effect = Effect(
            eid=self.next_effect_id(), kind=kind, target=target, amount=amount,
            source=source, source_uid=source_uid, payload=dict(payload or {}),
            uses_selected_target=uses_selected_target,
        )
        sheet.effects.append(effect)
        return effect

    def resolve_amount(self, spec: Any, sheet: Sheet | None, ctx: dict[str, Any], *, target: Character | None = None) -> int:
        return op_runner.resolve_amount(spec, self, sheet, ctx, target=target)

    def _blocks_selection(self, actor: Character, target: Character) -> bool:
        """落地一次实际选中；非显选的群效、平分子项和反应不消费次数。"""
        if not self.is_enemy(actor, target):
            return False
        for status in target.active_statuses():
            left = status.values.get("selected_effect_charges", 0)
            if left <= 0:
                continue
            if left == 1:
                self.end_status(status, reason="选中保护用尽")
            else:
                self.basic.set_status_value(target, status, "selected_effect_charges", left - 1,
                                            who=target.name, what="挡下一次敌方选中")
            self.emit(f"  选中：{target.name} 免疫 {actor.name} 的本次效果（余 {left - 1} 次）")
            return True
        return False

    def _commit_selection(self, sheet: Sheet, actor: Character, target: Character) -> bool:
        self.controls.commit_selection(sheet)
        return not self._blocks_selection(actor, target)

    def _target_conditions_hold(self, sheet: Sheet, target: Character) -> bool:
        if target.uid in sheet.failed_target_conditions:
            return False
        conditions = sheet.target_conditions
        if sheet.ability is not None:
            conditions += sheet.ability.target.conditions
        if conditions and not conditions_match(self, sheet.actor, target, conditions):
            sheet.failed_target_conditions.add(target.uid)
            self.emit(f"  结算单#{sheet.sid}：{target.name} 不再满足目标条件，该目标无效（不退代价）")
            return False
        return True

    def _execute(self, sheet: Sheet, *, ops=None) -> None:
        if ops is None:
            ops = sheet.ability.ops if sheet.ability is not None else ()
        targets = sheet.targets
        if sheet.actor is not None and targets:
            if sheet.kind in {"ability", "relic"} and not any("part_total" in op for op in ops):
                targets = [t for t in targets if self.special.effect_target_available(t)
                           and self._target_conditions_hold(sheet, t)
                           and self._commit_selection(sheet, sheet.actor, t)]
            else:
                targets = [t for t in targets if self._target_conditions_hold(sheet, t)]
            if not targets:
                return
        ctx: dict[str, Any] = {
            "who": sheet.actor.name if sheet.actor is not None else "世界",
            "targets": targets,
            "x": sheet.x,
            "source_uid": sheet.actor.uid if sheet.actor is not None else None,
        }
        self._run_ops_on_sheet(sheet, ops, ctx)
        if sheet.valid and sheet.effects:
            self._run_effects(sheet)

    def _run_ops_on_sheet(self, sheet: Sheet, ops: Any, ctx: dict[str, Any]) -> None:
        """数据里的 ops：伤害／回复先变成单上的效果项（能被插手改），其余当场跑。"""
        for op in ops or ():
            if not sheet.valid:
                break
            reads_live = "when" in op or op["op"] == "shift_hp_to" or any(
                op_runner.reads_live_value(op.get(key)) for key in ("amount", "random_total", "times")
            )
            if (reads_live or op["op"] not in op_runner.HP_EFFECTS) and any(not e.done for e in sheet.effects):
                # 按声明顺序完成生命结算；中间状态已救赎的目标不能继续吃后续动作。
                self._run_effects(sheet)
                if not sheet.valid:
                    break
            targets = op_runner.op_targets(self, sheet, op, ctx)
            if "when" in op:
                current, limit = op["when"]["at_most"]
                targets = [t for t in targets if self.resolve_amount(current, sheet, ctx, target=t)
                           <= self.resolve_amount(limit, sheet, ctx, target=t)]
            if op["op"] in op_runner.HP_EFFECTS:
                self._plan_effects(sheet, op, ctx, targets)
            else:
                op_runner.run_op(self, sheet, op, ctx, targets=targets)

    def run_listener_ops(self, parent: Sheet, listener: Any, ops: list[dict[str, Any]], ctx: dict[str, Any]) -> bool:
        """监听动作另开执行单；沿用原单的 X、选择与一次原始结算的防重标记。"""
        if not ops:
            return False
        owner = listener.owner
        child = Sheet(self.next_sheet_id(), owner, None, parent.x, list(parent.targets),
                      kind="event", event=ctx.get("event"), label=listener.source, subject=owner,
                      params={key: value for key, value in parent.params.items() if key != "fixed_hits"},
                      triggered=parent.triggered, failed_target_conditions=set(parent.failed_target_conditions))
        self.sheets.append(child)
        before = self.ledger.checkpoint()
        self._run_ops_on_sheet(child, ops, {**ctx, "listener": listener, "owner": owner, "who": owner.name,
                                           "source": listener.source, "source_uid": owner.uid,
                                           "status": listener.status or ctx.get("status")})
        if child.valid:
            self._run_effects(child)
        return child.valid and (bool(child.effects) or self.ledger.checkpoint() != before)

    def _plan_effects(self, sheet: Sheet, op: dict[str, Any], ctx: dict[str, Any],
                      targets: list[Character]) -> None:
        kind = op_runner.HP_EFFECTS[op["op"]]
        factor = sheet.relic_hp_factor if kind in {"damage", "heal"} else 1
        source_uid = ctx.get("source_uid")
        if source_uid is None and sheet.actor is not None:
            source_uid = sheet.actor.uid
        source = ctx.get("source") or (sheet.ability.key if sheet.ability is not None else (sheet.label or sheet.event))
        uses_selected_target = op.get("target", "selected") == "selected"
        for target in targets:
            if op["op"] == "shift_hp_to":
                goal = max(op.get("minimum", 0), self.resolve_amount(op["to"], sheet, ctx, target=target))
                difference = goal - target.hp
                if difference:
                    self.spawn_effect(sheet, kind="heal" if difference > 0 else "loss", target=target,
                                      amount=abs(difference), source=source, source_uid=source_uid,
                                      uses_selected_target=uses_selected_target)
                continue
            if "fixed_total" in op or "part_total" in op:
                if "part_total" in op:
                    if not sheet.allows_hit_batch(target, op):
                        continue
                    hits = sheet.hit_parts if sheet.original_ability is None and not op.get("default_parts") else None
                    if hits is None:
                        hits = self._choose_hit_parts(sheet, op, None)
                else:
                    hits = sheet.params.get("fixed_hits")
                    if hits is None:
                        hits = self._fixed_hits(self.resolve_amount(op["fixed_total"], sheet, ctx), None)
                for part in hits:
                    self.spawn_effect(sheet, kind=kind, target=target, amount=part * factor, source=source,
                                      source_uid=source_uid, payload={**op.get("effect_payload", {}),
                                            "select_hit": "part_total" in op and sheet.kind != "replay"},
                                      uses_selected_target=uses_selected_target)
                continue
            if "random_total" in op:
                cap = max(0, self.resolve_amount(op["random_total"], sheet, ctx, target=target))
                times = max(1, self.resolve_amount(op.get("times", 1), sheet, ctx, target=target))
                parts = self._random_parts(cap, times, sheet)
                self.emit(
                    f"  结算（随机）：{sheet.title()} 掷出 {parts}（总伤不得超过 {cap}）"
                )
                for part in parts:
                    self.spawn_effect(
                        sheet, kind=kind, target=target, amount=part * factor,
                        source=source, source_uid=source_uid,
                        payload=dict(op.get("effect_payload", {})), uses_selected_target=uses_selected_target,
                    )
                continue
            amount = self.resolve_amount(op.get("amount"), sheet, ctx, target=target) * factor
            payload = dict(op.get("effect_payload", {}))
            if op.get("clawback"):
                payload["clawback"] = dict(op["clawback"])
            times = self.resolve_amount(op.get("times", 1), sheet, ctx, target=target)
            for _ in range(times):
                self.spawn_effect(
                    sheet, kind=kind, target=target, amount=amount,
                    source=source, source_uid=source_uid, payload=payload, uses_selected_target=uses_selected_target,
                )

    def _choose_hit_parts(self, sheet: Sheet, op: dict[str, Any], raw: Any) -> tuple[int, ...]:
        count = self.resolve_amount(op["times"], sheet, {})
        cap = self.resolve_amount(op["part_total"], sheet, {})
        if count < 1 or cap < 0:
            raise ValueError("伤害分段数或上限不合法")
        if raw is None:
            each, extra = divmod(cap, count)
            return tuple(each + (i < extra) for i in range(count))
        if (not isinstance(raw, (list, tuple)) or len(raw) != count
                or any(type(part) is not int or part < 0 for part in raw) or sum(raw) > cap):
            raise ValueError(f"须提交恰好 {count} 段非负整数伤害，总值不超过 {cap}")
        return tuple(raw)

    @staticmethod
    def _fixed_hits(total: int, hits: list[int] | None) -> list[int]:
        """固定伤害按最近平方数的段数分配；每段非负，总和不超过该平方。"""
        upper = ceil_sqrt(total)
        lower = max(0, upper - 1)
        times = min((lower, upper), key=lambda root: abs(root * root - total))
        if hits is None:
            return [times] * times
        if (not isinstance(hits, (list, tuple)) or len(hits) != times
                or any(type(hit) is not int or hit < 0 for hit in hits) or sum(hits) > times * times):
            raise ValueError(f"伤害分配须为{times}次非负整数，合计不超过{times * times}")
        return list(hits)

    def _random_parts(self, cap: int, times: int, sheet: Sheet) -> list[int]:
        """整数切点之间作差；各段之和恰为掷出的整数总量。"""
        who = sheet.actor.name if sheet.actor is not None else "世界"
        total = self.basic.random_int(0, cap, who=who, what=f"{sheet.title()} 总量（0～{cap}）")
        cuts = sorted(self.basic.random_int(0, total, who=who, what=f"{sheet.title()} 第{i}刀")
                      for i in range(times - 1))
        parts: list[int] = []
        last = 0
        for cut in cuts:
            parts.append(cut - last)
            last = cut
        parts.append(total - last)
        return parts

    def _prepare_damage(self, effect: Effect) -> bool:
        """按施加顺序折叠来源修正，再处理受方的类别转换。平分的子项不重算来源。"""
        if effect.kind != "damage":
            return True
        original = effect.amount
        prepared = effect.payload.get("damage_prepared")
        source = self.by_uid(effect.source_uid)
        if not prepared:
            if source is not None:
                if source.status_flag("pierce_shield"):
                    effect.payload["source_pierce"] = True
                for status in source.active_statuses():
                    if status.payload.get("damage_equal_panel") == "mana_limit":
                        effect.amount = source.mana_limit
                    effect.amount = max(0, effect.amount + status.values.get("outgoing_damage_delta", 0))
            effect.payload["damage_prepared"] = True
        if original > 0 and effect.amount == 0:
            return False             # 被减到 0 即停止；原生 0 段仍参与抵消。
        if effect.amount > 0 and effect.target.status_flag("convert_damage_to_heal"):
            effect.kind = "heal"
        elif effect.amount > 0 and not prepared and source is not None:
            for status in source.active_statuses():
                uses = status.values.get("cancel_outgoing_damage_hits", 0)
                if uses <= 0:
                    continue
                if uses == 1:
                    self.end_status(status, reason="正伤害取消次数用尽")
                else:
                    self.basic.set_status_value(source, status, "cancel_outgoing_damage_hits", uses - 1,
                                                who=source.name, what="取消本次正伤害")
                effect.payload["hit_cancelled"] = True
                effect.amount = 0
                return False
        return True

    def _run_effects(self, sheet: Sheet) -> None:
        # 追加效果由每条监听一次与组标记分别限重；不能把合法的固定分段数量当成死循环。
        index = 0
        while index < len(sheet.effects):
            effect = sheet.effects[index]
            index += 1
            if (effect.done or not self.special.effect_target_available(effect.target)
                    or (effect.uses_selected_target and effect.target.uid in sheet.failed_target_conditions)):
                effect.done = True
                continue
            if effect.payload.pop("select_hit", False):
                actor = self.by_uid(effect.source_uid)
                if (actor is None or not actor.alive or not actor.present
                        or not self._selection_allowed(actor, effect.target, allow_airborne=sheet.allow_airborne_target)
                        or not self._target_conditions_hold(sheet, effect.target)):
                    effect.done = True
                    continue
                if not self._commit_selection(sheet, actor, effect.target):
                    effect.payload["selection_blocked"] = True
                    effect.done = True
                    continue
            if not self._prepare_damage(effect):
                effect.done = True
                continue
            # 0 点的效果也照常走 before/after（正文：出手时本来就是 0 的伤害照常结算；
            # 每层抵一次的 0 伤害也消耗）——要不要只认正数，数据用 effect_amount_positive 自己筛。
            self.bus.fire("effect.before", sheet, {"effect": effect})
            if not sheet.valid:
                return
            copies = 0
            raw_damage = effect.amount + effect.payload.get("absorbed", 0)
            if effect.kind == "damage" and raw_damage > 0 and not effect.payload.get("hit_cancelled"):
                copies = self._take_damage_copy_layers(effect.target)
            if effect.kind == "damage" and effect.amount > 0:
                self.bus.fire("damage.adjust", sheet, {"effect": effect})
                if not sheet.valid:
                    return
            if effect.amount > 0:
                actual = self._apply_effect(sheet, effect)
                if copies and actual > 0:
                    self._apply_damage_copies(sheet, effect, amount=raw_damage, copies=copies)
            elif effect.kind == "damage":
                self._settle_shield_absorptions(effect)
            effect.done = True
            self.bus.fire("effect.after", sheet, {"effect": effect})
            if not sheet.valid:
                return

    def _settle_shield_absorptions(self, effect: Effect) -> None:
        """一段可耗多批盾；正常结算时合并通知，先于伤后回复和失血监听。"""
        if effect.payload.get("hit_cancelled"):
            return  # 整段抵消属于截断窗口，即使此前已有一批格挡消耗，也不进入伤害落地监听。
        for holder, amount in effect.shield_absorptions.items():
            if self.special.effect_target_available(holder):
                self.open_event("shield.absorbed", subject=holder, actor=self.by_uid(effect.source_uid),
                                label=f"{holder.name} 实耗格挡{amount}", extra={"actual": amount})

    def _source_name(self, effect: Effect, sheet: Sheet) -> str:
        """这笔改动是谁做的：触发产生的效果记在触发者名下。"""
        source = self.by_uid(effect.source_uid)
        if source is not None:
            return source.name
        if sheet.actor is not None:
            return sheet.actor.name
        return "世界"

    def _take_damage_copy_layers(self, target: Character) -> int:
        copies = 0
        for status in target.active_statuses():
            count = status.values.get("copy_received_damage", 0)
            if count > 0:
                copies += count
                self.basic.detach_status(target, status, who=target.name, what="取走本次伤害复制量")
        return copies

    def _apply_damage_copies(self, sheet: Sheet, effect: Effect, *, amount: int, copies: int) -> None:
        # 原件实扣后逐笔落失血，不再开受伤窗口、平分、抵挡或计算来源修正。
        target = effect.target
        for _ in range(copies):
            if target.hp <= 0 or not self.special.effect_target_available(target):
                break
            self.basic.change_hp(target, -amount, who=self._source_name(effect, sheet),
                                 source_uid=effect.source_uid, what=f"固定复制伤害：直接失血{amount}")

    def _apply_effect(self, sheet: Sheet, effect: Effect) -> int:
        target = effect.target
        who = self._source_name(effect, sheet)
        label = self._name(effect.source)
        if effect.kind == "loss":
            delta = self.basic.change_hp(target, -effect.amount, who=who, source_uid=effect.source_uid,
                                         what=f"{label} 直接失血{effect.amount}")
            self.emit(f"  执行：{target.name} 直接失去 {-delta} 生命（来源：{who}）")
            return -delta
        if effect.kind == "damage":
            before = target.hp

            def damage_event(event: str) -> None:
                self.open_event(event, subject=target, actor=self.by_uid(effect.source_uid),
                                label=f"{target.name} 受到伤害",
                                extra={"actual_damage": effect.actual_damage, "actual_life_loss": effect.actual_life_loss,
                                       "damage_source_uid": effect.source_uid})

            def after_debit(debit: LifeDebit) -> None:
                effect.actual_damage, effect.actual_life_loss = debit.amount, debit.lost
                self.emit(f"  执行：{target.name} 受到 {debit.amount} 点伤害"
                          f"（来源：{who}），命 {before}→{before - debit.lost}")
                self._settle_shield_absorptions(effect)
                if debit.amount > 0:
                    damage_event("damage.applied")

            # 伤后回复 → 本笔实失监听 → 全场伤害见证；都结清后才检查原受击者是否低血离场。
            with self.special.defer_redemption(target):
                delta = self.basic.change_hp(
                    target, -effect.amount, who=who, what=f"{label} 伤害{effect.amount}",
                    source_uid=effect.source_uid, check_events=False, after_debit=after_debit,
                )
                if effect.actual_damage > 0:
                    damage_event("damage.after")
            if delta < 0:
                self.special.recheck(target, "hp", source_uid=effect.source_uid)
            # 吸血（正文：造成伤害后回复自身等量，按本次实际伤害，扣格挡后）
            if effect.payload.get("leech") and delta < 0 and (leecher := self.by_uid(effect.source_uid)) is not None:
                self.apply_heal(leecher, -delta, who=who, what=f"{label} 吸血（实际伤害 {-delta}）")
            return -delta
        blocked = target.status_flag("block_heal")
        applied = self.apply_heal(target, effect.amount, who=who, what=f"{label} 回复{effect.amount}",
                                  threshold_factor=effect.payload.get("threshold_factor", 1),
                                  excluded=effect.payload.get("exclude_heal_threshold", False))
        if blocked or not self.special.effect_target_available(target):
            return applied
        clawback = effect.payload.get("clawback")
        if isinstance(clawback, bool):
            clawback = {"kind": "生命加成", "on_expire": []} if clawback else None
        if clawback:
            self.basic.add_status(
                target,
                kind=clawback.get("kind", "生命加成"),
                source_key=effect.source,
                remains=None,
                values={"clawback": applied},
                on_expire=tuple(clawback.get("on_expire", ())),
                who=who,
                what="记录到期要扣回的实际加值",
            )
        return applied

    def apply_heal(self, target: Character, amount: int, *, who: str, what: str,
                   threshold_factor: int = 1, excluded: bool = False) -> int:
        """统一回复入口；面板同步仍走基本动作，不进入本窗口。"""
        if amount <= 0 or not self.special.effect_target_available(target):
            return 0
        if target.status_flag("block_heal"):
            self.emit(f"  执行：{target.name} 当前无法获得回复")
            return 0
        before = target.hp
        applied = self.basic.change_hp(target, amount, who=who, what=what, check_events=False)
        self.emit(f"  执行：{target.name} 回复 {amount} 点（来源：{who}），命 {before}→{target.hp}（实际 +{applied}）")
        counted = self.special.record_heal(target, applied, factor=threshold_factor, excluded=excluded)
        self.open_event("heal", subject=target, label=f"{target.name} 受到回复",
                        extra={"amount": amount, "actual": applied, "counted": counted,
                               "overheal_remaining": max(0, amount - applied)})
        if not self.special.resolve_heal_threshold(target, counted) and applied > 0:
            self.special.recheck(target, "hp")
        return applied

    def _name(self, key: str) -> str:
        spec = self.registry.abilities.get(key)
        return spec.name if spec else key

    def clear_zero(self, char: Character) -> None:
        """回到非归零状态（被回复、血限被抬回），下一回再归零才是新的一次。"""
        if char.is_zeroed:
            return
        self._zeroed.discard(char.uid)
        if char.get("pre_zero_panel") is not None:
            self.basic.set_cell(char, "pre_zero_panel", None, who="世界", what="解除归零的面板记录")

    def on_zeroed(self, char: Character, reason: str,
                  killer_uid: str | None = None, pre_zero: PanelSnapshot | None = None,
                  restorable: bool = True) -> None:
        """归零那一刻：生命或血限刚变成 0（“归零时／即将归零／致死”都在此刻触发）。

        killer_uid＝把 ta 打到归零的来源（效果记来源的 uid）；None＝自付代价/事件等。
        """
        if self._event_depth >= EVENT_MAX_DEPTH:
            return
        if char.uid in self._zeroed:
            return                                   # 同一时刻只算一次（生命与血限一起到 0）
        self._zeroed.add(char.uid)
        if pre_zero is not None:
            self.basic.set_cell(char, "pre_zero_panel", pre_zero, who="世界", what="归零前面板快照",
                                restorable=restorable)
        self._killer_of[char.uid] = killer_uid
        self.emit(f"  触发：{char.name} 归零（{reason}）")
        self.open_event("zero", subject=char, label=f"{char.name} 归零（{reason}）")

    @ruling_boundary()
    def judge_deaths(self) -> None:
        """命零判定：归零的角色到下回合开始仍为 0，才死亡（回始第一步）。"""
        zeroed = [c for c in self.characters if c.alive and c.present and c.is_zeroed and not self.cycles.blocked(c)]
        if zeroed:
            self.emit(f"【第{self.round_no}回合·回始】先判命零：")
        for char in zeroed:
            if char.alive:
                self._finish_death(char, reason="命零", announcement=f"{char.name} 到回始仍为 0，命零")
        if zeroed:
            self.check_battle_end()

    # ---- 生死：直接死亡 / 离场 / 产出 / 战终 ------------------------------
    @ruling_boundary()
    def die(self, char: Character, *, killer_uid: str | None = None,
            reason: str = "直接死亡", cause: str | None = None,
            corpse_race: str | None = None, check_end: bool = True) -> bool:
        """直接死亡：当即死亡，不等下回合（对照表 #62）。

        killer_uid＝致死效果的来源；None＝无击杀者（产出消散）。
        cause＝致死成因（特殊事件致死等）；已免疫的成因杀不掉（异变累积 50 层所得）。
        """
        if not char.alive:
            return True
        if cause and cause in self.immune_causes(char):
            self.emit(f"  免疫：{char.name} 免疫「{cause}」致死，未被杀掉")
            return False
        self._killer_of[char.uid] = killer_uid
        self._finish_death(char, reason=reason, corpse_race=corpse_race,
                           announcement=f"{char.name} {reason}（当即死亡，不等下回合）")
        if check_end:
            self.check_battle_end()
        return True

    def _finish_death(self, char: Character, *, reason: str, announcement: str,
                      corpse_race: str | None = None) -> None:
        self.corpses.record_death(char, reason=reason, corpse_race=corpse_race)
        self.basic.set_cell(char, "alive", False, who="世界", what=reason)
        if char.hp:
            self.basic.set_cell(char, "hp", 0, who="世界", what="死亡后的生命")
        self.emit(f"  触发：{announcement}")
        self.open_event("hp.zero", subject=char, label=f"{char.name} {reason}")
        self.open_event("leave", subject=char, label=f"{char.name} 离场")
        self.settle_death_output(char)
        if corpse_race is not None:
            self.basic.set_cell(char, "race_key", corpse_race, who="世界", what="迷失后的尸体种族")
        self.order[:] = [member for member in self.order if member is not char]

    @ruling_boundary()
    def leave_battle(self, char: Character, *, reason: str = "主动离场",
                     cause: str | None = None, check_end: bool = True) -> bool:
        """离场：脱离战斗但没死，不产属性点（对照表 #64）。"""
        if not char.alive:
            raise ValueError("死亡的角色不能再离场")
        if not char.present:
            return True
        if cause and cause in self.immune_causes(char):
            self.emit(f"  免疫：{char.name} 免疫「{cause}」离场，留在场上")
            return False
        self.basic.set_cell(char, "present", False, who=char.name, what=reason)
        self.emit(f"【离场】{char.name} 脱离战斗（没死、不产属性点）")
        self.open_event("leave", subject=char, label=f"{char.name} 离场")
        self.order[:] = [member for member in self.order if member is not char]
        if check_end:
            self.check_battle_end()
        return True

    def settle_death_output(self, char: Character) -> None:
        """死亡产出：20% 属性点（面板折算，向上取整）归击杀者；没有击杀者则消散。"""
        share = ceil_div(self.basic.panel_cost(char), 5)       # ⌈折算值×20%⌉
        killer_uid = self._killer_of.get(char.uid)
        killer = next((c for c in self.characters
                       if c.uid == killer_uid and c.alive and c.present), None)
        if killer is None:
            self.emit(
                f"  产出：{char.name} 的属性点产出 {share} 点"
                "（面板折算，向上取整）没有击杀者，消散"
            )
            return
        self.basic.add_int(killer, "points", share, who="世界",
                           what=f"击杀产出：{char.name} 的 20% 属性点")
        self.emit(
            f"  产出：{char.name} 产出 {share} 点属性点"
            f"（⌈面板折算{self.basic.panel_cost(char)}×20%⌉）归 {killer.name}"
        )

    def check_battle_end(self) -> bool:
        """战终判定：一方在场者全部死亡或离场 → 战斗结束；双方同一刻全灭＝双输。

        归零但还没死的不算（保留反扑窗口，对照表 #44）。
        """
        if self.battle_over:
            return True
        if self.special.pending_redemption is not None or self.declarations.pending or self.mobility.has_pending_returns():
            return False
        factions = {c.faction_key for c in self.characters}
        standing: dict[str, list[Character]] = {f: [] for f in factions}
        for c in self.characters:
            if c.alive and c.present and c.faction_key in standing:
                standing[c.faction_key].append(c)
        empty = [f for f in factions if not standing[f]]
        if not empty:
            return False
        self.battle_over = True
        if len(empty) == len(factions):
            self.battle_result = "双输"
            self.emit("【战终】双方在场者同一刻全灭＝双输：双方的属性点都消散，谁也不拿")
            for c in self.characters:
                if c.get("points"):
                    self.basic.set_cell(c, "points", 0, who="世界",
                                        what="双输：属性点消散")
        else:
            winners = [f for f in factions if f not in empty]
            self.battle_result = "胜方阵营 " + "、".join(sorted(winners))
            self.emit(f"【战终】一方在场者全部死亡或离场——战斗结束（胜方：{self.battle_result}）")
        self.emit("【战终】清除持续效果，法力复原")
        self.cleanup_battle_end()
        return True

    @ruling_boundary(block_discovery=True)
    def end_by_withdrawal(self) -> None:
        if self.battle_over:
            return
        self.battle_over = True
        self.battle_result = "脱战"
        self.order.clear()
        self.turn_owner = None
        self.emit("【脱战】结束当前战斗，不执行战终奖励、冷却或修复")
        self.cleanup_battle_end(completed=False)

    @ruling_boundary()
    def cleanup_battle_end(self, *, completed: bool = True) -> None:
        """战终清理：清除持续效果（含持续∞；带撤销钩子的同步撤销）、法力复原、
        玩家侧假属性点归零（正文「属性·假属性点」：战终假池归零只对玩家侧）。"""
        self._battle_started = False
        self.special.zero_mana_rounds.clear()
        self.mobility.clear_returns()
        for char in list(self.characters):
            for status in list(char.statuses):
                if (status.payload.get("prev_race") or status.payload.get("relic_op")
                        or status.payload.get("finish_at_battle_end")):
                    self.end_status(status, reason="战终")
                else:
                    self.basic.remove_status(char, status, who="世界",
                                             what="战终清除持续效果")
            cds = char.get("cooldowns")
            if completed and any(v > 0 for v in cds.values()):
                self.basic.set_cell(
                    char, "cooldowns",
                    {k: max(0, int(v) - 1) for k, v in cds.items()},
                    who="世界", what="战终：再打完一场，冷却 -1",
                )
            battle_spells = [b for b in char.spells if b.get("lifecycle") != "permanent"]
            if battle_spells:
                self.basic.set_cell(
                    char, "spells",
                    [b for b in char.spells if b.get("lifecycle") == "permanent"],
                    who="世界", what="战终清除本场法术定义（跨战定义保留）",
                )
                self.emit("  战终清除法术：" + "、".join(b["name"] for b in battle_spells))
            if completed and char.mana != char.mana_limit:
                self.basic.set_cell(char, "mana", char.mana_limit, who="世界",
                                    what="战终法力复原")
            if not char.monster and (char.fake_points or char.statuses):
                self.basic.clear_fake_points(char, who="世界",
                                             what="战终：假属性点归零（玩家侧）")
        self.discoveries.expire_battle_only()
        self.relics.expire_battle_only()
        self.creations.disperse()
        if completed:
            self.relics.battle_end()

    # ---- 结束一段持续 --------------------------------------------------
    @ruling_boundary()
    def end_status(self, status: Status, *, reason: str = "到期") -> None:
        owner = next((c for c in self.characters if c.uid == status.owner_uid), None)
        if owner is None or status not in owner.statuses:
            return
        cards = status.payload.get("disabled_cards", ())
        suspended = status.payload.get("disabled_statuses", ())
        if cards or suspended:
            remaining = [s for char in self.characters for s in char.statuses if s is not status]
            blocked_cards = {id(card) for s in remaining for card in s.payload.get("disabled_cards", ())}
            blocked_states = {s.sid for mark in remaining for s in mark.payload.get("disabled_statuses", ())}
            released_cards = {id(card) for card in cards} - blocked_cards
            released_states = {s.sid for s in suspended} - blocked_states
            for char in self.characters:
                for card in char.abilities:
                    if id(card) in released_cards:
                        self.basic.set_ability_disabled(char, card, False, who="世界", what="解除停用")
                for other in char.statuses:
                    if other.sid in released_states:
                        self.basic.set_status_field(char, other, "suspended", False, who="世界",
                                                    what="来源道纹恢复，效果恢复")
                        self.emit(f"  恢复：{other.label()} 的效果恢复")
        race_before = owner.race_key
        expire_ops = tuple(status.on_expire)
        if status.payload.get("prev_race"):
            # 若上方还有一层，种族不变；把该层的还原目的地接回本层之前。
            later = next((s for s in owner.statuses[owner.statuses.index(status) + 1:]
                          if s.payload.get("prev_race")), None)
            if later is not None:
                self.relics.remove_race_overlay(owner, later.payload.get("prev_relic"), who="世界")
                self.basic.set_status_field(
                    owner, later, "payload", {**later.payload, "prev_race": status.payload["prev_race"],
                                               "prev_relic": status.payload.get("prev_relic")},
                    who="世界", what="种族覆盖层到期，接续原还原记录",
                )
                expire_ops = tuple(op for op in expire_ops if op["op"] not in {"revert_race", "restore_innate_relic"})
        self.open_event(
            "status.expire",
            subject=owner,
            status=status,
            label=f"{status.label()} 到期",
            ops=expire_ops,
        )
        self.basic.remove_status(owner, status, who="世界", what=f"持续结束（{reason}）")
        if owner.race_key != race_before:
            self.special.recheck(owner, "race_key")
        self.emit(f"  解除：{owner.name} 的 {status.label()}（{reason}）")

    # ---- 倒回（测试用动作） --------------------------------------------
    @ruling_boundary(resume=True)
    def rewind_to_round_start(self) -> dict[str, Any]:
        """回到本回合开始：账本回滚 + 重新排队。

        账本只管格子值，管不到“谁还在队列里”“谁已经归零过”“并列怎么定的序”。
        所以倒回后要把这几处内存标记退回回始快照，再按还原后的在场角色重排一次；
        否则回始被判命零的人虽然活了，却不在 `self.order` 里，拿不到自己的回合。
        """
        result = self.ledger.rewind(self._round_checkpoint)
        self.special.restore(self._special_snapshot)
        self._tie_orders = self._tie_snapshot.copy()
        self.emit(
            f"【倒回】照账本还原到第{self.round_no}回合开始：撤销 "
            f"{len(result['undone'])} 笔改动，保留 {len(result['kept'])} 笔不可倒回记录"
            f"（法力、生命、出手、耐久不退），作废随机记录 {result['voided_draws']} 条"
            "——同样的动作再走一次会重掷。"
        )
        self._zeroed = set(self._zeroed_snapshot)
        self._entered = list(self._entered_snapshot)
        self._midround = list(self._midround_snapshot)
        self._killer_of = dict(self._killer_of_snapshot)
        self.battle_over = False
        self.battle_result = None
        self.mobility.completed_withdrawal_uid = None
        self.turn_owner = None
        self._turn_visits.clear()
        if self._round_open:
            self._battle_started = True
            self.cycles.begin_world()
            self.mobility.return_due()
        for char in list(self.characters):
            self.basic.refresh_value_links(char, who="世界", check_events=False)
            if char.present:
                if char.mutation > self._mutation_snapshot.get(char.uid, char.mutation):
                    # 随机判定已撤销；保留的异变代价若仍跨档，按还原后的种族/层数重掷。
                    self.special.grant_mutation_immunities(char)
                self.special.recheck(char, "mutation")
        if self._round_open and not self.battle_over:
            self.order = self.compute_order(first_round=self.round_no == 1)
            for char in self.order:
                self.basic.gain_action(char, 1, what="倒回重排后补发回始出手")
            self.emit(
                "【倒回·重排】本回合排队顺序："
                + " → ".join(
                    f"{c.name}(法限{c.mana_limit}/血限{c.blood_limit}/命{c.hp})"
                    for c in self.order
                )
                + "（归零但还没命零的照常入列）"
            )
        return result


__all__ = ["Game", "PHASES", "ceil_share"]
