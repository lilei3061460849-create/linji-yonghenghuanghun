"""CombatEngine 分片：法术流程表、提交校验、自动反应、统一单步道纹结算。

架构：

    道纹是积木，法术是由道纹写成的程序。

    DSL 文本
      ↓ spell_dsl 解析（触发词/条件 AST/步骤 AST，含真循环）
    校验过的程序（SpellDefinition.body）
      ↓ 调用方提交"每一步的决策"（x / target_ref / 可选 max_iterations）
    SpellExecution（执行器）
      ↓ 一次一条指令，每步前后读当前 GameState
      ├ IfStep    → 执行到该步时按当前状态求值（可嵌套）
      └ LoopStep  → 执行器逐轮迭代，逐轮重读状态；调用方不再提交 cycles
      ↓
    _execute_single_daowen_step（唯一单步结算核心）
      ↓ 通过 _daowen_step_preflight 走与 use_daowen 同一批"发动道纹"前置环节
    结果（StepResult / 日志）

本文件里的三层职责必须分清：

1. **流程表**（SPELL_FLOWS / BUILTIN_SPELL_DAOWEN / _eligible_spell_flows）：
   定义"谁在什么时机可以发动什么法术"。
2. **提交契约**（prepare/validate 系列）：只校验结构（use/steps/x/target/
   max_iterations）。法力、道纹可用性等一切"当前局面"问题都属于运行期，
   由执行器返回 interrupted 结果——契约错误与游戏中断不再混为一谈。
3. **结算**（resolve 系列 + _execute_single_daowen_step）：全部走同一个单步核心。

决策列表（steps）与程序里 ActionStep 的对应关系由 spell_dsl.iter_action_slots
唯一定义：按深度优先顺序覆盖**所有**槽位（含 if 的两个分支与循环体，各列一次）。
因此"校验时看到的步数"与"结算时的步数"永远一致——旧模型里条件分支在
prepare/validate/resolve 之间漂移的问题从结构上消失。
"""
from __future__ import annotations

from typing import Optional, Any

from ..models import Entity, Spell, DaoWenInstance, LONG_MING_XIN
from .daowen_effect_registry import selection_is_per_hit
from ..daowen import DaoWenEngine
from ..gamedata import FIRST_EMBRACE_DAOWEN
from ..enums import ActionPhase, TriggerTiming, CostType
from ..effect_context import EffectContext, make_context, normalize_context
from ..selection import SelectionSequence
from ..spell_dsl import (
    ActionStep, IfStep, LoopStep, count_action_steps, evaluate_condition,
    iter_action_slots, collect_step_daowen, spell_tier,
)
from ..spell_execution import (
    ExecutionStatus, InterruptReason, Lifecycle, MAX_SPELL_LOOP_ITERATIONS,
    SpellCastRequest, SpellDefinition, SpellExecution, SpellStepPolicy, StepRequest,
    StepResult, StepStatus, TriggerType,
)


class SpellReactionMixin:
    SPELL_FLOWS = {
        "先发制人": {"trigger": ActionPhase.BEFORE_DAMAGE_TAKEN.value, "steps": [("杀伐", "attacker")]},
        "后发制人": {"trigger": ActionPhase.BEFORE_DAMAGE_TAKEN.value, "steps": [("庇护", "self")]},
        "生生不息": {"trigger": ActionPhase.AFTER_LIFE_LOST.value, "steps": [("再生", "self")]},
        "以牙还牙": {"trigger": ActionPhase.AFTER_LIFE_LOST.value, "steps": [("再生", "self"), ("杀伐", "attacker")]},
        "借力打力": {"trigger": ActionPhase.BEFORE_DAMAGE_TAKEN.value, "steps": [("庇护", "self"), ("杀伐", "attacker")]},
        "不死不休": {"trigger": ActionPhase.AFTER_LIFE_LOST.value, "steps": [("连击", "attacker")]},
        "千刀万剐": {"trigger": ActionPhase.AFTER_LIFE_LOST.value, "steps": [("再生", "self"), ("连击", "attacker")]},
        "咎由自取": {"trigger": "目标发动道纹前", "steps": [("杀伐", "target"), ("连击", "target")]},
        "镇魔印": {"trigger": TriggerTiming.SELF_TURN_END.value,
                   "steps": [("穿梭", "any")],
                   "effect_flow": "自身回合结束后→发动穿梭X于任意目标",
                   "automatic": True},
        # 血炼周天（2026-11-09 单途径收束）：
        # 失去生命后→发动再生→发动【燃命】（循环）。
        # 原【透支·生命通道】已拆为衍生道纹【燃命】（生命4X→X法力）；
        # 母本【透支】只留枯竭X，不再造成生命流失，无法驱动本循环。
        # 【燃命】的生命支付每轮都会推进【癌变】阈值，循环由规则自然终止
        # （施法者命零 / 法力耗尽 / 调用方提交的 max_iterations 到顶）。
        "血炼周天": {"trigger": ActionPhase.AFTER_LIFE_LOST.value,
                     "steps": [("再生", "self"), ("燃命", "self")],
                     "effect_flow": "失去生命后→发动再生→发动燃命→循环",
                     "loop": True},
        # 三阶动态循环：目标与中断条件由通用条件/目标选择器提供，
        # 不在法术名分支里写专用结算逻辑。
        "徒劳无功": {"trigger": ActionPhase.AFTER_LIFE_LOST.value,
                     "steps": [("再生", "self"), ("燃命", "self"), ("弱化", "any")],
                     "effect_flow": "失去生命后→发动再生X于自身→发动燃命X于自身→发动弱化X于任意目标→循环"},
    }

    # 内置法术的所需道纹（唯一事实源；api.GameEngine.SPELL_REGISTRY 是本表的别名）。
    BUILTIN_SPELL_DAOWEN = {
        "先发制人": ["杀伐"],
        "后发制人": ["庇护"],
        "生生不息": ["再生"],
        "以牙还牙": ["杀伐", "再生"],
        "借力打力": ["杀伐", "庇护"],
        "不死不休": ["连击"],
        "千刀万剐": ["连击", "再生"],
        "咎由自取": ["杀伐", "连击"],
        "镇魔印": ["穿梭"],
        "血炼周天": ["再生", "燃命"],
        "徒劳无功": ["再生", "燃命", "弱化"],
    }

    # 一步 = 一次"发动道纹"。第三批§2：反应屏蔽已删除——两类策略都开启
    # 「目标发动道纹前」窗口，唯一差异是该步的 trigger_spell_choices 是否必交：
    #   主动施法（cast）与 use_daowen 走 CAST_STEP_POLICY：必交（缺交中断该步）；
    #   事件型法术（反应/道纹前/全局）走 EVENT_STEP_POLICY：窗口照开，
    #   未提交嵌套选择的持有者默认放弃，不中断该步（连锁 A→B→A 合法）。
    CAST_STEP_POLICY = SpellStepPolicy(declares_daowen=True,
                                       trigger_choices_required=True)
    EVENT_STEP_POLICY = SpellStepPolicy(declares_daowen=True,
                                        trigger_choices_required=False)

    # 已接线清单（11 项）。DSL 词汇表里的“敌回始”见下方注释：
    # 全引擎没有结算点，学习仍成功但如实标注 wired=False，不列入本清单。
    _WIRED_TRIGGERS = (
        ActionPhase.BEFORE_DAMAGE_TAKEN.value,
        ActionPhase.AFTER_LIFE_LOST.value,
        "目标发动道纹前",
        TriggerTiming.BATTLE_START.value,
        TriggerTiming.BATTLE_END.value,
        TriggerTiming.ROUND_START.value,
        TriggerTiming.ROUND_END.value,
        TriggerTiming.SELF_TURN_END.value,
        # 2026-10-02 审计：ENEMY_ROUND_START（"敌回始"）当前全引擎**没有结算点**
        # ——prepare_monster_phase 结算的是 SELF_TURN_END（"自身回合结束"，同一时刻
        # 的玩家侧视角），resolve_monster_phase 结算 ENEMY_ROUND_END。把它留在
        # 已接线清单里会让「敌回始」法术被静默标注为"会真实触发"却永不结算。
        # 故从清单移除：学习仍成功，但如实标注"该时机暂未接入战斗结算管线"。
        TriggerTiming.ENEMY_ROUND_END.value,
        ActionPhase.AFTER_DAMAGE_TAKEN.value,
        ActionPhase.BEFORE_LIFE_LOST.value,
    )

    # 具名死因：这些 mechanic 的 ctx 虽不是 mechanic="death"，但同样是调用方
    # **显式**给出的死因，必须原样留在 _death_ctx 里。
    NAMED_DEATH_MECHANICS = {
        "cancer": "cancer",
        "proliferation": "cancer",
    }

    # ==================================================================
    # 一、流程表：内置法术按道纹实时推导，自创法术读实体 spells
    # ==================================================================

    def _builtin_spell_flows(self, holder: Entity) -> dict[str, dict]:
        """当前已定义且可触发的法术大全条目。

        法术不再有“装配”状态；预定义法术与自定义法术统一存入
        ``holder.spells``，自定义施法定义后立即生效。
        """
        flows: dict[str, dict] = {}
        if holder is None or not holder.is_alive:
            return flows
        for spell in getattr(holder, "spells", []) or []:
            flow = self.SPELL_FLOWS.get(spell.name)
            if flow is None:
                continue
            if all(holder.can_use_daowen(d) for d in spell.required_daowen):
                flows[spell.name] = flow
        return flows

    def buildable_spells(self, holder: Entity) -> list[str]:
        """当前凭持有道纹可以通过自定义施法定义的法术大全条目。"""
        if holder is None or not holder.is_alive:
            return []
        defined = {sp.name for sp in getattr(holder, "spells", []) or []}
        out = []
        for name, required in self.BUILTIN_SPELL_DAOWEN.items():
            if name in defined or name not in self.SPELL_FLOWS:
                continue
            if all(holder.can_use_daowen(d) for d in required):
                out.append(name)
        return sorted(out)

    def complete_spell(self, holder: Entity, spell: Spell) -> Spell:
        """登记一份已完成法术，并按完成先后追加到持有者定义列表。

        完成序号属于这一次定义，不因持有者阵营或当次提交顺序改变。
        """
        # 先迁移旧定义，再给新定义序号，避免旧存档里早已完成的法术反而排到新法术后。
        self._ensure_spell_completion_orders(self._combat_entity_refs())
        order = int(getattr(spell, "completion_order", 0) or 0)
        if order <= 0:
            serial = int(getattr(self.state, "spell_completion_serial", 0) or 0) + 1
            self.state.spell_completion_serial = serial
            spell.completion_order = serial
        else:
            self.state.spell_completion_serial = max(
                int(getattr(self.state, "spell_completion_serial", 0) or 0), order)
        holder.spells.append(spell)
        return spell

    def _bind_page_spells(self, holder: Entity) -> list[str]:
        """[战始]把页书上提前编程的法术绑定为本场法术（自动发动）。

        缺道纹的条目本场不绑定；阶数超出耐久时整本不绑定，由本人局外划掉。
        """
        entries = getattr(holder, "page_spells", None) if holder is not None else None
        if not entries or not holder.is_alive:
            return []
        if sum(int(entry["rank"]) for entry in entries) > holder.load_capacity:
            return [f"{holder.name}：页上法术阶数超出耐久，本场不绑定（请划掉部分法术）"]
        bound = []
        for entry in entries:
            if any(spell.name == entry["name"] for spell in holder.spells):
                continue
            if not all(d in holder.dao_wen for d in entry["required_daowen"]):
                continue
            self.complete_spell(holder, Spell(
                name=entry["name"], required_daowen=list(entry["required_daowen"]),
                trigger_condition=entry.get("trigger_condition", ""),
                effect_flow=entry.get("effect_flow", ""), rank=int(entry["rank"]),
                custom_conditions=list(entry.get("custom_conditions") or []),
                automatic=True, trigger=entry.get("trigger", "")))
            bound.append(entry["name"])
        return [f"{holder.name}：页书法术绑定 {'、'.join(bound)}"] if bound else []

    def _ensure_spell_completion_orders(self, refs: dict[str, Entity]) -> None:
        """为旧存档/旧夹具一次性补完成序号；新定义应走 complete_spell()。"""
        holders = list(refs.values())
        serial = int(getattr(self.state, "spell_completion_serial", 0) or 0)
        for holder in holders:
            for spell in getattr(holder, "spells", []) or []:
                serial = max(serial, int(getattr(spell, "completion_order", 0) or 0))
        # 旧对象没有历史序号，只能按稳定的战场顺序及原有定义列表顺序迁移一次。
        for holder in holders:
            for spell in getattr(holder, "spells", []) or []:
                if int(getattr(spell, "completion_order", 0) or 0) <= 0:
                    serial += 1
                    spell.completion_order = serial
        self.state.spell_completion_serial = serial

    def _ordered_spell_names(self, holder: Entity) -> list[str]:
        """自定义法术按完成先来后到；同序号仅作旧数据稳定兜底。"""
        spells = list(getattr(holder, "spells", []) or [])
        return [pair[1].name for pair in sorted(
            enumerate(spells),
            key=lambda pair: (int(getattr(pair[1], "completion_order", 0) or 0), pair[0]),
        )]

    def _ordered_trigger_entries(
        self, refs: dict[str, Entity], trigger: str, include_holder=None, *,
        selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None,
        out_of_turn: bool | None = None, active: bool = True,
    ) -> list[tuple[str, Entity, str, dict]]:
        """同一条件的待触发法术按完成序号排列，而非按阵营或提交顺序。"""
        self._ensure_spell_completion_orders(refs)
        entries = []
        for discovery_index, (holder_ref, holder) in enumerate(refs.items()):
            if include_holder is not None and not include_holder(holder):
                continue
            for name, flow in self._eligible_spell_flows(
                    holder, trigger, out_of_turn=out_of_turn, active=active,
                    selection_sequence=selection_sequence,
                    selection_result=selection_result).items():
                completed = next((spell for spell in holder.spells if spell.name == name), None)
                # 无独立定义对象的内置自动流程保持原有的前置顺序；显式完成的
                # 法术都有正序号，彼此严格按完成先来后到。
                order = int(getattr(completed, "completion_order", 0) or 0)
                entries.append((order, discovery_index, holder_ref, holder, name, flow))
        entries.sort(key=lambda entry: (entry[0], entry[1]))
        return [(holder_ref, holder, name, flow)
                for _order, _index, holder_ref, holder, name, flow in entries]

    def spell_definition(self, holder: Entity, name: str):
        """取一个法术的定义：自创法术读实体 spells，内置法术按道纹即时合成。"""
        if holder is None or not name:
            return None
        spell = next((sp for sp in holder.spells if sp.name == name), None)
        if spell is not None:
            return spell
        required = self.BUILTIN_SPELL_DAOWEN.get(name)
        flow = self.SPELL_FLOWS.get(name)
        if required is None or flow is None:
            return None
        role_text = {"self": "自身", "attacker": "攻击者", "target": "目标", "any": "任意目标"}
        effect_flow = "→".join(
            f"发动{daowen}X于{role_text.get(role, role)}"
            for daowen, role in flow.get("steps", [])
        )
        return Spell(
            name=name,
            required_daowen=list(required),
            trigger_condition=flow.get("trigger", ""),
            effect_flow=effect_flow,
            rank=spell_tier(flow.get("trigger", ""), self._flow_program(flow)),
            automatic=bool(flow.get("automatic")),
        )

    def _parse_custom_spell(self, spell) -> Optional[dict]:
        """把自创法术的文本解析为流程 dict（含 LoopStep 的真程序）；失败返回 None。"""
        from ..spell_dsl import parse_spell_definition, SpellDslError
        try:
            parsed = parse_spell_definition(
                spell.trigger_condition or "", spell.effect_flow or "",
                set(DaoWenEngine.list_all()))
        except SpellDslError:
            return None
        return {"trigger": parsed.trigger, "steps": parsed.steps, "loop": parsed.loop,
                "dsl": True}

    def _spell_flow_is_automatic(self, holder: Entity, name: str, flow: dict) -> bool:
        """Whether this flow resolves automatically rather than as an active response."""
        spell = self.spell_definition(holder, name)
        return bool(flow.get("automatic")
                    or (spell is not None and getattr(spell, "automatic", False))
                    or flow.get("trigger") == TriggerTiming.SELF_TURN_END.value)

    @staticmethod
    def _selection_snapshot_for_holder(
        holder: Entity, selection_sequence: SelectionSequence | None,
        selection_result: dict | None,
    ) -> dict | None:
        """Use a selection-time status snapshot only for that exact selected entity."""
        if selection_result is None:
            return None
        if selection_sequence is None:
            raise ValueError("选择结果必须与其 SelectionSequence 一同传递")
        if (selection_sequence.last_result is not selection_result
                or not selection_result.get("selection_occurred")):
            raise ValueError("响应窗口收到的选择结果不是该序列中最近一次合法选择")
        if selection_sequence.last_attempted_target is holder:
            return selection_result
        return None

    def _eligible_spell_flows(
        self, holder: Entity, trigger: str, *, out_of_turn: bool | None = None,
        active: bool = True, selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None, action_kind: str = "reaction_spell",
    ) -> dict[str, dict]:
        """某角色在某触发时机可发动的法术（内置按道纹、自创读 spells）。

        【必中】只过滤目标回合外主动发动道纹的响应法术；自动流程与全局时点
        不因此受限。对本次实际被选中的响应者，使用该选中事件记录的状态快照，
        而非流程中的名义目标或后续改变的状态。
        """
        flows = {}
        if holder is None or not holder.is_alive:
            return flows
        self._ensure_spell_completion_orders(self._combat_entity_refs())
        if out_of_turn is None:
            out_of_turn = trigger in {
                ActionPhase.BEFORE_DAMAGE_TAKEN.value,
                ActionPhase.AFTER_DAMAGE_TAKEN.value,
                ActionPhase.BEFORE_LIFE_LOST.value,
                ActionPhase.AFTER_LIFE_LOST.value,
                "目标发动道纹前",
            }
        if (selection_sequence is not None
                and selection_sequence.combat is not self):
            raise ValueError("法术候选的选择序列必须属于同一战斗引擎")
        selected_snapshot = self._selection_snapshot_for_holder(
            holder, selection_sequence, selection_result)

        def _allowed(name: str, flow: dict) -> bool:
            automatic = self._spell_flow_is_automatic(holder, name, flow)
            if automatic:
                return True
            if not out_of_turn or not active:
                return True
            if selected_snapshot is not None:
                return not bool(selected_snapshot.get("target_has_bizhong", False))
            return not self.out_of_turn_active_action_blocked(
                holder, out_of_turn=bool(out_of_turn), active=active,
                automatic=False, action_kind=action_kind)

        for name, flow in self._builtin_spell_flows(holder).items():
            if flow.get("trigger") != trigger or not _allowed(name, flow):
                continue
            if not all(holder.can_use_daowen(name) for name in flow.get("required_daowen", ())):
                # 【唯一】锁死的道纹同样不能作为反应/时点法术的起手
                continue
            flows[name] = flow
        spells_by_name = {spell.name: spell for spell in holder.spells}
        for spell_name in self._ordered_spell_names(holder):
            spell = spells_by_name[spell_name]
            flow = self.SPELL_FLOWS.get(spell.name)
            if flow is None:
                flow = getattr(spell, "_parsed_flow", None)
                if flow is None:
                    flow = self._parse_custom_spell(spell)
                    if flow is None:
                        continue  # 解析失败=违规或格式错，不触发
                    spell._parsed_flow = flow
            if (flow["trigger"] == trigger and _allowed(spell.name, flow)
                    and all(holder.can_use_daowen(name)
                            for name in spell.required_daowen)):
                flows[spell.name] = flow
        return flows

    # ==================================================================
    # 二、程序与步骤：程序表示的唯一规范化点
    # ==================================================================

    @staticmethod
    def _step_role(step) -> str:
        """统一取出一个步骤声明的目标身份：self/attacker/target/caster/any。"""
        if isinstance(step, ActionStep):
            return step.target
        return step[1]

    @staticmethod
    def _step_daowen(step) -> str:
        if isinstance(step, ActionStep):
            return step.daowen
        return step[0]

    @staticmethod
    def _flow_program(flow: dict) -> list:
        """流程 dict → 可执行程序（唯一规范化点）。

        - 内置流程表用 (道纹, 身份) 元组写步骤，这里统一转成 ActionStep；
        - 第三批§2：无限循环合法。DSL「→循环」无次数即无限 LoopStep；
          「循环N次」/flow 的 declared_iterations 为定次上限；flow 的
          "loop": True 包成无界 LoopStep（血炼周天）。

        规范化之后，执行器/校验/schema 只面对一种程序表示（ActionStep /
        IfStep / LoopStep），不存在第二套步骤语义。
        """
        steps = []
        for raw in flow.get("steps", []):
            if isinstance(raw, (tuple, list)) and len(raw) == 2:
                steps.append(ActionStep(daowen=raw[0], target=raw[1]))
            else:
                steps.append(raw)
        declared = flow.get("declared_iterations")
        if (declared or flow.get("loop")) and not any(isinstance(s, LoopStep) for s in steps):
            return [LoopStep(body=tuple(steps),
                             max_iterations=int(declared) if declared else None)]
        return steps

    def _spell_definition_from_flow(self, name: str, flow: dict,
                                    trigger_str: str) -> SpellDefinition:
        program = self._flow_program(flow)
        trigger = next((t for t in TriggerType if t.value == trigger_str), None)
        if trigger is None:
            trigger = TriggerType.AFTER_LIFE_LOST
        required = list(flow.get("required_daowen") or []) or sorted(
            collect_step_daowen(program))
        return SpellDefinition(
            name=name, required_daowen=required, trigger=trigger,
            lifecycle=Lifecycle.BATTLE, body=program,
            rank=spell_tier(trigger_str, program),
            automatic=bool(flow.get("automatic")),
            effect_flow_text=flow.get("effect_flow", ""),
        )

    def _resolve_step_subject(self, role: str, holder: Entity, attacker: Entity,
                              caster: Optional[Entity] = None) -> Optional[Entity]:
        """把 self/attacker/target/caster 映射为具体实体（"any" 由提交方显式挑选）。"""
        if role in ("self", "target"):
            return holder
        if role == "attacker":
            return attacker
        if role == "caster":
            return caster if caster is not None else holder
        return None

    def _trigger_spell_subject(self, role: str, holder: Entity, actor: Entity) -> Optional[str]:
        """「目标发动道纹前」触发语境下的身份映射。

        人话语义是"当[actor]即将发动道纹时，[holder]的反应法术触发"：actor 相当于
        其它触发点里的 attacker（对 holder 而言的外部行动方），因此 attacker/target
        两种写法都指向 actor，self/caster 指向 holder 自己。
        """
        if role in ("attacker", "target"):
            return "actor"
        if role in ("self", "caster"):
            return "holder"
        if role == "any":
            return "any"
        return None

    def _condition_resolver(self, holder: Entity, attacker: Entity):
        """构造 spell_dsl.evaluate_condition 需要的 resolver 闭包。"""
        subjects = {"self": holder, "attacker": attacker, "target": holder, "caster": holder}

        def _resolve(subject: str, field):
            entity = subjects.get(subject)
            if entity is None:
                raise ValueError(f"条件里的主语{subject}在当前场景下不存在")
            if isinstance(field, tuple) and field[0] == "status":
                return entity.has_status(field[1])
            if isinstance(field, tuple) and field[0] == "daowen_stacks":
                inst = entity.dao_wen.get(field[1])
                return inst.x_value if inst else 0
            if isinstance(field, tuple) and field[0] == "battle_metric":
                monsters = [m for m in self.state.active_enemies()
                             if getattr(m, "entity_type", "") == "怪物"]
                if field[1] == "cancer_safety_margin":
                    margins = [max(0, m.blood_limit * Entity.CANCER_HEAL_MULTIPLIER
                                   - m.total_healed) for m in monsters]
                    return min(margins, default=0)
                if field[1] == "enemy_mana_margin":
                    # 「敌方法限≤弱化层数」：每个存活怪物的 (法限 − 自身弱化层数) 取最大；
                    # 全部满足时 ≤0。无存活怪物取 0（与旧「无怪即停」一致）。
                    def _weak_stacks(entity: Entity) -> int:
                        return sum(s.value for s in entity.get_status_effects("弱化")
                                   if not s.is_expired)
                    margins = [m.mana_limit - _weak_stacks(m) for m in monsters]
                    return max(margins, default=0)
                raise ValueError(f"未知战斗级条件指标: {field[1]}")
            mapping = {
                "hp": entity.current_hp, "blood_limit": entity.blood_limit,
                "mana": entity.current_mana, "mana_limit": entity.mana_limit,
                "shield": entity.shield,
            }
            return mapping[field]
        return _resolve

    def _evaluate_spell_condition(self, node, caster: Entity, attacker: Entity) -> bool:
        """SpellExecution 在**执行到条件步骤的那一刻**求值条件（Part 3）。

        条件表达式里的 self/caster/target 都指向施法者，attacker 指向本次触发
        的对手身份；求值失败会由执行器记为 FAILED（程序错误），不伪装成中断。
        """
        return bool(evaluate_condition(node, self._condition_resolver(caster, attacker)))

    def _predict_flat_steps(self, steps, holder: Entity, attacker: Entity) -> list:
        """按**当前**状态预测条件分支会走到哪些步骤。

        仅用于引擎自动选择（_auto_after_life_lost_decision）时的 X 预算与"是否
        放弃触发"判断；执行期的分支选择永远由 SpellExecution 在执行到该步时
        自行求值，本方法不产出也没有能力产出"执行用的步骤列表"。
        """
        resolver = self._condition_resolver(holder, attacker)
        flat = []
        for step in steps:
            if isinstance(step, IfStep):
                branch = step.then_steps if evaluate_condition(step.condition, resolver) else step.else_steps
                flat.extend(self._predict_flat_steps(branch, holder, attacker))
            elif isinstance(step, LoopStep):
                flat.extend(self._predict_flat_steps(step.body, holder, attacker))
            else:
                flat.append(step)
        return flat

    @property
    def _branch_owner_token(self) -> str:
        """条件分支冻结的归属标记（字符串，随存档可序列化）。

        冻结只发生在"同一份提交在多次命中中重复结算"时：第一次结算做出的分支
        选择写进调用方那份 decision dict（branch_snapshot），后续命中复用，
        不会因为前一次命中改变了法力/生命而在两次命中之间漂移。
        标记必须是字符串——此前的引擎活引用会随 params 进 action_history
        并让 save_game 的 pickle 直接失败。
        """
        token = getattr(self, "_branch_owner_token_value", None)
        if token is None:
            token = f"combat-{id(self):x}"
            self._branch_owner_token_value = token
        return token

    # ==================================================================
    # 三、schema：把程序的每个决策槽位列给决策方
    # ==================================================================

    def _slot_schema(self, flow: dict, holder: Entity, subject_of) -> list[dict]:
        """列出程序里全部决策槽位（含 if 两分支与循环体，各列一次）。

        subject_of(step) -> ("self"|"attacker"|"target"|"caster"|"any"|..., entity|None)
        由各触发路径给出：反应/全局按角色，道纹前按 _trigger_spell_subject。
        """
        refs = self._combat_entity_refs()
        reverse = {id(entity): ref for ref, entity in refs.items()}
        out = []
        for idx, step, optional in iter_action_slots(self._flow_program(flow)):
            daowen = self._step_daowen(step)
            subject, entity = subject_of(step)
            entry: dict[str, Any] = {
                "slot": idx, "daowen": daowen,
                "x": "positive integer",
                # optional=True 表示该步在条件分支里，本次执行不一定会走到；
                # 但决策列表仍必须为它留一条（校验与结算看到同一组槽位）。
                "optional": optional,
            }
            if subject == "any":
                entry["target_ref"] = None
                entry["target_options"] = [
                    ref for ref, e in refs.items() if self.is_targetable(holder, e)
                ]
            elif entity is None:
                entry["target_ref"] = None
            else:
                entry["target_ref"] = reverse.get(id(entity))
            entry["extra_choice_schema"]=self.daowen_extra_choice_schema(holder,self._step_daowen(step),refs)
            out.append(entry)
        return out

    def _reaction_subject_of(self, holder: Entity, attacker: Entity):
        def subject_of(step):
            role = self._step_role(step)
            if role == "any":
                return "any", None
            return role, self._resolve_step_subject(role, holder, attacker)
        return subject_of

    def _daowen_trigger_subject_of(self, holder: Entity, actor: Entity):
        def subject_of(step):
            subject = self._trigger_spell_subject(self._step_role(step), holder, actor)
            if subject == "any":
                return "any", None
            if subject == "actor":
                return "attacker", actor
            return "self", holder
        return subject_of

    def _global_subject_of(self, holder: Entity):
        def subject_of(step):
            role = self._step_role(step)
            if role == "any":
                return "any", None
            # 全局时点只有 self/caster/any（DSL 层已保证）。
            return "self", holder
        return subject_of

    def _spell_schema_entry(self, name: str, flow: dict, holder: Entity, subject_of) -> dict:
        return {
            "spell_name": name,
            "steps": self._slot_schema(flow, holder, subject_of),
            "loop": any(isinstance(s, LoopStep) for s in flow.get("steps", [])),
            "max_iterations": "optional positive integer; 省略=按规则循环到不能继续",
            "round": "optional positive integer; 指定第几轮循环时才响应（省略=每轮窗口都可响应）",
            "attribute_point_choices": "list, one token per shortfall point (血限/法限/负债); only when 属性点额度不足",
        }

    # ==================================================================
    # 四、提交契约：只校验结构，不替执行器决定资源
    # ==================================================================

    def _validate_decision(self, *, spell_name: str, flow: dict, holder: Entity,
                           attacker: Entity, refs: dict[str, Entity], decision: Any,
                           subject_of) -> None:
        """结构校验。任何"当前局面"问题（法力/道纹可用性）都不在这里判。"""
        if not isinstance(decision, dict) or not isinstance(decision.get("use"), bool):
            raise ValueError(f"法术{spell_name}必须显式提交use布尔值")
        if not decision["use"]:
            return
        if "cycles" in decision:
            raise ValueError(
                f"法术{spell_name}的提交契约已更新：循环由执行器逐轮结算，"
                f"请提交steps（程序里每个决策槽位一条），不要再提交cycles")
        program = self._flow_program(flow)
        expected_slots = count_action_steps(program)
        steps = decision.get("steps")
        if not isinstance(steps, list) or len(steps) != expected_slots:
            raise ValueError(
                f"法术{spell_name}必须完整提交{expected_slots}步的steps"
                f"（程序含条件分支时，两个分支的步骤都要提交，顺序见spell_options）")
        rnd = decision.get("round")
        if rnd is not None and (not isinstance(rnd, int) or isinstance(rnd, bool) or rnd < 1):
            raise ValueError(f"法术{spell_name}的round必须是≥1整数（指定第几轮循环时响应）")
        max_it = decision.get("max_iterations")
        if max_it is not None and (not isinstance(max_it, int) or isinstance(max_it, bool)
                                   or max_it < 1 or max_it > MAX_SPELL_LOOP_ITERATIONS):
            raise ValueError(
                f"法术{spell_name}的max_iterations必须是1..{MAX_SPELL_LOOP_ITERATIONS}"
                f"之间的整数（省略=按规则循环）")
        snapshot = decision.get("branch_snapshot")
        if snapshot is not None:
            if not isinstance(snapshot, dict) or \
                    decision.get("_engine_branch_owner") != self._branch_owner_token:
                raise ValueError(f"法术{spell_name}包含未经引擎冻结的条件分支选择，拒绝执行")
        reverse = {id(entity): ref for ref, entity in refs.items()}
        for (idx, step, _optional), entry in zip(iter_action_slots(program), steps):
            if not isinstance(entry, dict):
                raise ValueError(f"法术{spell_name}第{idx + 1}步决策必须是对象")
            x = entry.get("x")
            if not isinstance(x, int) or isinstance(x, bool) or x < 1:
                raise ValueError(f"法术{spell_name}第{idx + 1}步x必须是≥1整数")
            subject, entity = subject_of(step)
            daowen = self._step_daowen(step)
            if subject == "any":
                target = refs.get(entry.get("target_ref"))
                if target is None or not self.is_targetable(holder, target):
                    raise ValueError(
                        f"法术{spell_name}第{idx + 1}步（{daowen}）的任意目标"
                        f"target_ref不是当前合法/可选中实体")
            else:
                target = entity
                expected_ref = reverse.get(id(entity)) if entity is not None else None
                given = entry.get("target_ref")
                if given is not None and given != expected_ref:
                    raise ValueError(
                        f"法术{spell_name}第{idx + 1}步（{daowen}）的target_ref={given}"
                        f"与流程声明的目标身份不符（期望{expected_ref}）")
            if "dodge" in entry:
                raise ValueError(f"【闪避】已废止；法术{spell_name}第{idx + 1}步不得包含dodge字段")

    def _decision_to_requests(self, decision: dict) -> list[StepRequest]:
        out = []
        for entry in decision.get("steps") or []:
            if not isinstance(entry, dict):
                continue
            out.append(StepRequest(
                x=entry.get("x", 0),
                target_ref=entry.get("target_ref"),
                extra={**dict(entry.get("extra") or {}),
                       **{key: entry[key] for key in ("status_index", "status_indices", "flow_target_ref", "tamper", "catalysis_steps", "freeze_daowen", "relic_names", "item_name", "identity", "creation_mana_limit", "cost_channel", "cost_choices", "cost_share_target_ref", "dragon_heart_use", "y", "trigger_spell_choices", "attribute_point_choices")
                          if key in entry}},
            ))
        return out

    def _run_flow_spell(self, *, spell_name: str, flow: dict, trigger_str: str,
                        holder: Entity, attacker: Entity, refs: dict[str, Entity],
                        decision: dict, policy: SpellStepPolicy,
                        trigger_label: str = "",
                        selection_sequence: SelectionSequence | None = None) -> SpellExecution:
        """把一份已通过结构校验的提交交给执行器（控制流完全由执行器拥有）。"""
        definition = self._spell_definition_from_flow(spell_name, flow, trigger_str)
        snapshot = decision.get("branch_snapshot")
        live_snapshot = dict(snapshot) if isinstance(snapshot, dict) else {}
        request = SpellCastRequest(
            use=True, steps=self._decision_to_requests(decision),
            branch_snapshot=live_snapshot,
            max_iterations=decision.get("max_iterations"),
            source="engine" if decision.get("_engine_automatic") else "external",
        )
        execution = SpellExecution(
            engine=self, definition=definition, caster=holder, attacker=attacker,
            refs=refs, request=request, trigger_label=trigger_label or trigger_str,
            policy=policy, trigger_selection_sequence=selection_sequence,
        )
        execution.run_all()
        if snapshot is None and (live_snapshot or execution.status != ExecutionStatus.RUNNING):
            decision["branch_snapshot"] = live_snapshot
            decision["_engine_branch_owner"] = self._branch_owner_token
        return execution

    # ==================================================================
    # 五、统一单步结算核心（所有法术类型的唯一执行路径）
    # ==================================================================

    def silenced_by_mask(self, actor: Entity, calc: dict) -> bool:
        """缄默面具：持有方无法发动附带代价（非"消耗"法力）的道纹。"""
        return bool(self.state._relic_active(actor, "缄默面具")
                    and calc.get("cost_type") not in (None, "", "消耗"))

    def _pay_auto_declared_action_cost(self, caster: Entity, declared: int,
                                       daowen: str) -> Optional[str]:
        """第三节：自动触发的法术步按道纹声明的 action_cost 支付出手。

        只付声明值（【聚能】2X、【召唤】1……），不付「基础1手」——基础1手
        是主动施法才付的（api._spell_step_payment），自动步无此项；两者以
        charge_declared_action_cost 开关互斥，不会重复扣费。含【迟滞】的
        通用额外成本（action_cost_penalty 每行动+1）。不结算龙息（与怪物
        阶段口径一致，apply_longxi=False），避免在自动结算中途连锁反应。
        返回 None=已支付；返回 str=出手不足（调用方跳步，零支付）。
        """
        cost = int(declared) + max(0, int(getattr(caster, "action_cost_penalty", 0) or 0))
        if cost <= 0:
            return None
        if self.chenni_round_blocked(caster):
            return f"{caster.name}的本次回合已被【沉溺】中断，无法支付【{daowen}】的出手代价"
        budget = self.single_round_action_count(caster)
        if int(getattr(caster, "actions_used_this_round", 0) or 0) + cost > budget:
            return (f"{caster.name}出手不足：【{daowen}】声明需{cost}次出手，"
                    f"本回合仅剩{max(0, budget - int(getattr(caster, 'actions_used_this_round', 0) or 0))}次")
        caster.actions_used_this_round = int(getattr(caster, "actions_used_this_round", 0) or 0) + cost
        return None

    def pay_daowen_attribute_point_cost(self, actor: Entity, name: str, calc: dict,
                              x: int, attribute_point_choices=None) -> Optional[str]:
        """现役道纹的属性点支付（第三批§6 逐点选择）。

        - 支付[属性点]的额度 = 真属性点 + 假属性点；实际扣除**先假后真**，
          与"失去属性点"优先序一致。假属性点因此不再是"支付通道里不存在的钱"。
        - [假属性点]代价仍然只能由假属性点池承担（那是它自己的资源类型），
          不足不可转面板/负债。
        - 两种代价同时存在时先付[假属性点]，再付[属性点]（属性点池会吃掉剩余假属性点），
          并在任何扣款之前做完合计校验，避免"付了一半再报错"。
        - 第三批§6：额度不足部分可经 ``attribute_point_choices`` 逐点指定去向——
          长度须恰等于缺口，每点一令牌：``"血限"`` 扣血限面板1点、``"法限"``
          扣法限面板1点、``"负债"`` 记负债（真属性点余额-1）。额度足够时
          不得提交该参数；缺口、令牌或面板余量不合法时整笔拒绝、零扣费。
          结算后跑通用负债检查（check_debt_limit），触发时结果写入
          ``calc["_debt_result"]``，由调用方据此中断本步/本次发动。
        """
        real_need = int(calc.get("cost_real_attribute_points", 0) or 0)
        fake_need = int(calc.get("cost_fake_attribute_points", 0) or 0)
        # 【买命】等走通用【属性点】口径（cost_attribute_points）：额度＝真＋假、先扣假。
        universal_need = int(calc.get("cost_attribute_points", 0) or 0)
        if real_need <= 0 and fake_need <= 0 and universal_need <= 0:
            if attribute_point_choices:
                return "本次发动没有属性点代价，不得提交attribute_point_choices"
            return None
        pool = self.state if actor is self.state.player else actor
        fake_avail = max(0, int(getattr(pool, "fake_attribute_points", 0) or 0))
        real_avail = max(0, int(getattr(pool, "attribute_points", 0) or 0))
        if fake_need > fake_avail:
            return (f"{actor.name}无法完整承担假属性点{fake_need}"
                    f"（可支付{fake_avail}）")
        shard_capacity = max(0, fake_avail - fake_need) + real_avail
        need_total = real_need + universal_need
        shortfall = need_total - shard_capacity
        allocation = {"血限": 0, "法限": 0, "负债": 0}
        if shortfall > 0:
            if (not isinstance(attribute_point_choices, (list, tuple))
                    or len(attribute_point_choices) != shortfall
                    or any(choice not in allocation
                           for choice in attribute_point_choices)):
                return (f"{actor.name}无法完整承担属性点{need_total}"
                        f"（可支付{shard_capacity}：真属性点{real_avail}＋假属性点"
                        f"{max(0, fake_avail - fake_need)}）；不足{shortfall}点须经"
                        f"attribute_point_choices逐点指定去向（血限/法限/负债）")
            for choice in attribute_point_choices:
                allocation[choice] += 1
            if allocation["血限"] > int(getattr(actor, "blood_limit", 0) or 0):
                return (f"{actor.name}血限面板不足以承担逐点选择的"
                        f"{allocation['血限']}点血限扣减")
            if allocation["法限"] > int(getattr(actor, "mana_limit", 0) or 0):
                return (f"{actor.name}法限面板不足以承担逐点选择的"
                        f"{allocation['法限']}点法限扣减")
        elif attribute_point_choices:
            return "属性点额度足够时不得提交attribute_point_choices逐点选择"
        pool_pay = min(need_total, shard_capacity)
        for resource, need in (("假属性点", fake_need), ("属性点", pool_pay)):
            if need <= 0:
                continue
            try:
                self.pay_resource(
                    actor, resource, need,
                    ctx={"timing": "monster_action" if actor.entity_type == "怪物" else "player_action",
                         "source": name, "source_type": "daowen", "actor": actor,
                         "target": actor, "tags": {"active_payment"}})
            except ValueError as exc:
                return str(exc)
        if shortfall > 0:
            # 两池已扣至可用量见底；逐点去向依次结算（面板扣减走数值支付原语，
            # 负债直接记入真属性点余额），最后跑通用负债检查。
            shortfall_ctx = make_context(
                timing="monster_action" if actor.entity_type == "怪物" else "player_action",
                source=name, source_type="daowen", actor=actor, target=actor,
                owner=actor, mechanic="cost", subtype="attribute_point_shortfall",
                amount=shortfall, tags={"active_payment"})
            _part_debt = None
            if allocation["血限"]:
                _part = self._apply_numeric_cost_part(actor, "血限", allocation["血限"], shortfall_ctx)
                _part_debt = _part_debt or _part.get("debt_result")
            if allocation["法限"]:
                _part = self._apply_numeric_cost_part(actor, "法限", allocation["法限"], shortfall_ctx)
                _part_debt = _part_debt or _part.get("debt_result")
            if allocation["负债"]:
                pool.attribute_points = int(getattr(pool, "attribute_points", 0) or 0) - allocation["负债"]
            # 面板扣减步可能已先触发（此时主体已离场，复查返回 None）——两者取一。
            debt_result = _part_debt or self.check_debt_limit(actor)
            if debt_result:
                calc["_debt_result"] = debt_result
        if real_need > 0 or fake_need > 0 or universal_need > 0:
            # 属性点类代价已在本函数付清（通用口径/真假分开口径皆然），
            # 效果层不得再扣一次（通用分支读此标记，怪物分支同理）。
            calc["_attribute_points_prepaid"] = True
        return None

    def pay_daowen_mana(self, caster: Entity, calc: dict, target: Entity) -> tuple[int, Optional[str]]:
        """【消耗】类道纹的法力支付（use_daowen 与法术单步共用同一口径）。

        返回 (已付法力, 错误文本)。错误时不扣任何法力。
        """
        if calc.get("cost_type") != "消耗":
            return 0, None
        cost = calc.get("cost", 0)
        if cost <= 0:
            return 0, None
        # §6【长明芯】：持有者的【阴阳】免扣法力，X 仍受当前
        # 法力封顶（一分钱都不扣，所以共罪分摊/龙心抵扣等支付侧机制一律不参与）。
        if calc.get("dao_wen") == "阴阳" and self._relic_active(caster, LONG_MING_XIN):
            try:
                self.validate_numeric_cost(caster, "法力", cost)
            except ValueError as exc:
                return 0, str(exc)
            return 0, None
        actual_cost = caster.mana_cost(cost)
        try:
            self.pay_resource(
                caster, "法力", actual_cost, nominal_amount=cost,
                ctx={"timing": "monster_action" if caster.entity_type == "怪物" else "player_action",
                     "source": calc.get("dao_wen", "道纹"), "source_type": "daowen",
                     "actor": caster, "target": target or caster, "tags": {"active_payment"}})
        except ValueError as exc:
            return 0, str(exc)
        self.note_mana_inflicted(caster, target, actual_cost)
        return actual_cost, None

    def _daowen_step_preflight(self, *, daowen: str, x: int, calc: dict, caster: Entity,
                               target: Optional[Entity], refs: dict[str, Entity],
                               entry_extra: dict, policy: SpellStepPolicy):
        """一步"发动道纹"的共用前置环节（法术步骤与 use_daowen 同一顺序）。

        顺序与 use_daowen 完全一致：
          目标可选中（飞行） → 缄默面具 → 「目标发动道纹前」反应 → 施法者死亡。
        资源（法力/属性点）由调用方紧跟其后支付，判定口径同样唯一
        （pay_daowen_mana / pay_daowen_attribute_point_cost）。

        返回 (early: StepResult|None, trigger_logs: list[dict])。
        """
        if self.state.is_sealed_away(caster) or caster.is_departed:
            return StepResult(status=StepStatus.INTERRUPTED,daowen=daowen,x=x,
                reason=InterruptReason.CASTER_UNAVAILABLE,detail="施法者已暂离或离场"),[]
        if blocked := caster.daowen_interference_block():
            return StepResult(status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                              reason=InterruptReason.DAOWEN_UNUSABLE, detail=blocked), []
        if caster.innate_daowen_blocked_by_shufu(daowen):
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_name=getattr(target, "name", ""),
                reason=InterruptReason.DAOWEN_UNUSABLE,
                detail=f"{caster.name}受【束缚】影响，无法发动先天道纹【{daowen}】"), []
        if target is not None and target is not caster and not self.is_targetable(caster, target):
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_name=getattr(target, "name", ""),
                reason=InterruptReason.TARGET_UNTARGETABLE,
                detail=f"{target.name}处于飞行，无法被选中为法术目标"), []
        if policy.declares_daowen and self.silenced_by_mask(caster, calc):
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_name=getattr(target, "name", ""),
                reason=InterruptReason.DAOWEN_UNUSABLE,
                detail="缄默面具：无法发动附带代价的道纹"), []
        if daowen == "催化":
            try:
                self.prepare_catalysis(calc,caster,target,entry_extra,refs)
                # 第三批§2：催化步骤同样开窗；必交与否随来源策略（CAST必交/EVENT缺交默认放弃）
                calc["catalysis_choices_required"]=policy.trigger_choices_required
            except ValueError as exc:
                return StepResult(status=StepStatus.FAILED,daowen=daowen,x=x,
                                  reason=InterruptReason.INVALID_INPUT,detail=str(exc)),[]
        if daowen == "回响":
            try:
                self.prepare_huixiang(calc, caster, target, entry_extra, refs)
            except ValueError as exc:
                return StepResult(status=StepStatus.FAILED, daowen=daowen, x=x,
                                  reason=InterruptReason.INVALID_INPUT, detail=str(exc)), []
        if daowen in {"流动", "遗忘"}:
            try:
                self.prepare_liudong_yiwang(daowen, calc, caster, target, entry_extra, refs)
            except ValueError as exc:
                return StepResult(status=StepStatus.FAILED, daowen=daowen, x=x,
                                  reason=InterruptReason.INVALID_INPUT, detail=str(exc)), []
        # 反应候选与提交校验延后到实际合法选中之后；名义目标不能开启响应窗口。
        return None, []

    def _resolve_daowen_trigger_window(
        self, *, daowen: str, x: int, caster: Entity, target: Entity,
        refs: dict[str, Entity], entry_extra: dict,
        policy: SpellStepPolicy, selection_sequence: SelectionSequence,
        selection_result: dict, iteration: int = 0,
    ) -> tuple[Optional[StepResult], list[dict]]:
        """实际选择完成后再开放「目标发动道纹前」窗口。

        第三批§2：事件型步骤同样开窗。trigger_choices_required=True 时
        必交（缺交/不合法中断该步）；False 时未提交=默认放弃，已提交
        但不合法仍中断该步。
        """
        choices = (entry_extra or {}).get("trigger_spell_choices", {}) or {}
        try:
            if policy.trigger_choices_required or choices:
                self.validate_daowen_trigger_spells(
                    caster, choices, refs, selection_sequence=selection_sequence,
                    selection_result=selection_result)
        except ValueError as exc:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_name=getattr(target, "name", ""),
                reason=InterruptReason.TRIGGER_CHOICES_INVALID,
                detail=f"目标发动道纹前反应提交已不合法：{exc}"), []
        logs = self.resolve_daowen_trigger_spells(
            caster, choices, refs, selection_sequence=selection_sequence,
            selection_result=selection_result, iteration=iteration)
        if not caster.is_alive:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_name=getattr(target, "name", ""),
                reason=InterruptReason.CASTER_DEAD,
                detail=f"{caster.name}发动道纹前被反应法术命零",
                trigger_spell_logs=logs), logs
        if self.state.is_sealed_away(caster) or caster.is_departed:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_name=getattr(target, "name", ""),
                reason=InterruptReason.CASTER_UNAVAILABLE,
                detail="发动前反应使施法者暂离或离场",
                trigger_spell_logs=logs), logs
        return None, logs

    def _execute_single_daowen_step(self, *, definition, step, entry, caster: Entity,
                                    attacker: Optional[Entity], refs: dict[str, Entity],
                                    trigger_label: str = "",
                                    target_resolver=None,
                                    skip_predicate=None,
                                    policy: Optional[SpellStepPolicy] = None,
                                    step_key: str = "", iteration: int = 0,
                                    selection_sequence: SelectionSequence | None = None,
                                    _cooldown_permission=None,
                                    charge_declared_action_cost: bool = False) -> StepResult:
        """执行法术中的单步道纹（=一次"发动道纹"），返回 StepResult。

        这是唯一的单步结算核心：反应法术 / 道纹前法术 / 全局时点法术 / 瞬发法术
        全部经此执行；use_daowen 复用同一批前置与代价函数（见 _daowen_step_preflight）。

        正常游戏中断（资源不足/目标失效/道纹不可用/施法者命零）用 StepResult 表达；
        真正的程序错误（道纹计算异常、目标解析契约错）返回 FAILED 或抛异常，
        不伪装成游戏中断。
        """
        policy = policy or self.EVENT_STEP_POLICY
        reverse = {id(entity): ref for ref, entity in refs.items()}
        selection_sequence = selection_sequence or self.begin_selection_sequence(
            caster, source=f"spell-step:{getattr(step, 'daowen', '')}")
        if (selection_sequence.combat is not self
                or selection_sequence.actor is not caster):
            raise ValueError("法术步骤选择序列必须属于同一战斗引擎和施法者")

        # --- 解析 entry（dict / StepRequest 两种） ---
        if hasattr(entry, "x"):
            x = entry.x
            target_ref_in = entry.target_ref
            entry_dict = {"x": x, "target_ref": target_ref_in}
            entry_dict.update(entry.extra or {})
        else:
            entry_dict = entry if isinstance(entry, dict) else {}
            x = entry_dict.get("x")
            target_ref_in = entry_dict.get("target_ref")
        if "dodge" in entry_dict:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=self._step_daowen(step), x=x or 0,
                reason=InterruptReason.INVALID_INPUT,
                detail="【闪避】已废止；法术步骤不得包含dodge字段",
                iteration=iteration, step_key=step_key)

        daowen = self._step_daowen(step)
        role = self._step_role(step)

        # --- 目标解析 ---
        try:
            if target_resolver is not None:
                target, expected_ref = target_resolver(step, entry_dict, caster, attacker, refs)
            elif role == "any":
                target = refs.get(target_ref_in)
                expected_ref = target_ref_in
                if target is None:
                    return StepResult(
                        status=StepStatus.INTERRUPTED, daowen=daowen, x=x or 0,
                        reason=InterruptReason.TARGET_INVALID,
                        detail=f"任意目标target_ref={target_ref_in}不是当前合法实体")
            else:
                target = self._resolve_step_subject(role, caster, attacker)
                expected_ref = reverse.get(id(target))
        except Exception as exc:  # 引擎契约错误：不吞
            return StepResult(
                status=StepStatus.FAILED, daowen=daowen, x=x or 0,
                reason=InterruptReason.INVALID_INPUT,
                detail=f"法术单步目标解析失败: {exc}")

        if role != "any" and target_ref_in is not None and target_ref_in != expected_ref:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x or 0,
                target_ref=target_ref_in, reason=InterruptReason.INVALID_INPUT,
                detail=f"步骤target_ref={target_ref_in}与期望{expected_ref}不一致")
        target_ref = expected_ref if role != "any" else target_ref_in

        try:
            target, tamper_rule = self.resolve_tampered_target(caster, target, daowen, entry_dict, refs)
            if tamper_rule is not None:
                target_ref = reverse.get(id(target))
        except ValueError as exc:
            return StepResult(status=StepStatus.FAILED, daowen=daowen, x=x or 0,
                              reason=InterruptReason.INVALID_INPUT, detail=str(exc))

        # --- 目标失效：跳过本步，不中断整个法术 ---
        if (target is None or not getattr(target, "is_alive", False)
                or self.is_redemption_pending(target)):
            return StepResult(
                status=StepStatus.SKIPPED, daowen=daowen, x=x or 0,
                target_ref=target_ref, target_name=target.name if target else "(none)",
                reason=InterruptReason.TARGET_INVALID,
                detail="目标已失效", iteration=iteration)
        if role == "attacker" and target is caster:
            # 角色声明"攻击者"但本题里没有对位实体时，不把法术打回施法者自己。
            return StepResult(
                status=StepStatus.SKIPPED, daowen=daowen, x=x or 0,
                target_ref=target_ref, target_name=target.name,
                reason=InterruptReason.TARGET_INVALID,
                detail="无对位的失血/行动来源", iteration=iteration)

        # --- X 合法性 ---
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen,
                target_ref=target_ref, target_name=target.name,
                reason=InterruptReason.INVALID_X,
                detail=f"X={x!r}非法，必须≥1整数")

        freeze_choices = None
        if daowen == "冰冻":
            try:
                effective_x, freeze_choices = self.prepare_bingdong(
                    target, x, entry_dict.get("freeze_daowen"))
            except ValueError as exc:
                return StepResult(
                    status=StepStatus.FAILED, daowen=daowen, x=x,
                    target_ref=target_ref, target_name=target.name,
                    reason=InterruptReason.INVALID_INPUT, detail=str(exc), iteration=iteration)
            if effective_x == 0:
                return StepResult(
                    status=StepStatus.SKIPPED, daowen=daowen, x=0,
                    target_ref=target_ref, target_name=target.name,
                    reason=InterruptReason.INVALID_X,
                    detail="目标没有道纹，冰冻X自动降为0", iteration=iteration)
            x = effective_x
            entry_dict = dict(entry_dict, x=x)

        # --- 【唯一】（2026-11-02 修复1）---
        # 施法者身上有【唯一】且该道纹已成功使用过 → 正常规则阻断。
        # 必须与【冰冻】同一条通道：INTERRUPTED / DAOWEN_UNUSABLE，整个法术
        # 中断但已结算步骤保留，API 仍返回 success=True；绝不进 FAILED 通道。
        if caster.daowen_locked_by_unique(daowen):
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name,
                reason=InterruptReason.DAOWEN_UNUSABLE,
                detail=f"【唯一】生效中：{caster.name}已经用过【{daowen}】，本步无法发动",
                iteration=iteration)

        # --- 道纹可用性 ---
        dw_inst = caster.dao_wen.get(daowen)
        allowed_by_catalysis=(dw_inst is not None and dw_inst is _cooldown_permission
                              and not dw_inst.is_frozen and not getattr(dw_inst, "ice_frozen", False)
                              )
        if dw_inst is None or not (dw_inst.can_use() or allowed_by_catalysis):
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name,
                reason=InterruptReason.DAOWEN_UNUSABLE,
                detail=f"道纹{daowen}不可用（未持有/封印/冷却）")

        # --- 跳过谓词（如连击需要前序伤害） ---
        if skip_predicate is not None:
            skip_reason = skip_predicate(daowen, target, entry_dict, step)
            if skip_reason:
                return StepResult(
                    status=StepStatus.SKIPPED, daowen=daowen, x=x,
                    target_ref=target_ref, target_name=target.name,
                    detail=skip_reason, iteration=iteration)

        # --- 第三节：目标不足X时降X（统一口径，先于计算与任何支付） ---
        # 合法目标数 cap<x → 按实际数以X发动并按降后代价支付；cap==0 → 降0
        # 不发动、零支付跳步。【冰冻】已在上方 prepare 降过（cap口径同为目标
        # 道纹种数），这里对它 cap 必≥x，不重复处理。
        _x_cap = self._daowen_x_cap(daowen, caster, target, entry_dict)
        if _x_cap is not None and _x_cap < x:
            if _x_cap == 0:
                return StepResult(
                    status=StepStatus.SKIPPED, daowen=daowen, x=0,
                    target_ref=target_ref, target_name=target.name,
                    reason=InterruptReason.INVALID_X,
                    detail=f"目标不足，{daowen}X自动降为0，不发动、不支付",
                    iteration=iteration, step_key=step_key)
            x = _x_cap
            entry_dict = self._truncate_daowen_selections(
                dict(entry_dict, x=x), daowen, x, caster, target, refs)

        # --- 道纹计算 ---
        try:
            if daowen in ("重铸", "回炉"):
                self.prepare_durability_item(caster, target, daowen, entry_dict.get("item_name"))
            if daowen == "明灭":
                x, _ = self.prepare_mingmie(caster, target, x, entry_dict.get("relic_names"))
            calc = DaoWenEngine.resolve(daowen, x, target=target, caster=caster,
                relic_names=entry_dict.get("relic_names"), item_name=entry_dict.get("item_name", ""),
                identity=entry_dict.get("identity") or "",
                **{key: entry_dict[key] for key in ("cost_channel", "cost_choices", "y", "creation_mana_limit")
                   if key in entry_dict})
            if daowen == "冰冻":
                calc["freeze_daowen"] = freeze_choices
        except Exception as exc:
            return StepResult(
                status=StepStatus.FAILED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name,
                reason=InterruptReason.INVALID_INPUT,
                detail=f"道纹{daowen}计算失败: {exc}")

        # --- 共用前置环节：先做资格、计算与提交结构校验；反应延后到实际选择后。 ---
        early, _ = self._daowen_step_preflight(
            daowen=daowen, x=x, calc=calc, caster=caster, target=target,
            refs=refs, entry_extra=entry_dict, policy=policy)
        if early is not None:
            early.target_ref = target_ref
            early.iteration = iteration
            return early

        # --- 第三节：自动步按声明 action_cost 支付出手（不足跳步，零支付） ---
        if charge_declared_action_cost:
            _declared = int(calc.get("action_cost", 0) or 0)
            if _declared > 0:
                _paid_error = self._pay_auto_declared_action_cost(caster, _declared, daowen)
                if _paid_error:
                    return StepResult(
                        status=StepStatus.SKIPPED, daowen=daowen, x=x,
                        target_ref=target_ref, target_name=target.name,
                        reason=InterruptReason.ACTION_INSUFFICIENT,
                        detail=_paid_error, iteration=iteration, step_key=step_key)
                calc["_auto_action_cost_paid"] = _declared

        per_hit_selection = selection_is_per_hit(daowen)
        selection_result = None
        selection_results: list[dict] = []
        trigger_logs: list[dict] = []
        trigger_window_state = {"resolved": False, "early": None, "logs": [],
                                "selection_result": None}
        # 第三批§2：两类策略都开窗；self 步无外部目标，不开窗（口径不变）。
        opens_trigger_window = role != "self"

        def _after_actual_selection(selected_target, event):
            """保留逐次选择结果，并在首次合法目标选择后只开一次响应窗口。"""
            selection_results.append(event)
            if not event.get("selection_occurred"):
                return True
            if not opens_trigger_window or trigger_window_state["resolved"]:
                return True
            trigger_window_state["resolved"] = True
            trigger_window_state["selection_result"] = event
            early_result, logs = self._resolve_daowen_trigger_window(
                daowen=daowen, x=x, caster=caster, target=selected_target,
                refs=refs, entry_extra=entry_dict, policy=policy,
                selection_sequence=selection_sequence, selection_result=event,
                iteration=iteration)
            trigger_window_state["logs"] = logs
            trigger_window_state["early"] = early_result
            return early_result is None

        # 普通目标步骤先记录实际选择，再打开道纹前响应窗口，延续原有的资源支付时序。
        # 阴阳等逐击步骤在每击效果处理器中选择，无法在支付前虚构目标事件。
        if not per_hit_selection and role != "self":
            selection_result = self.resolve_selection(
                caster, target, selection_sequence=selection_sequence,
                source=f"spell-step:{step_key or daowen}")
            _after_actual_selection(target, selection_result)
            trigger_logs = list(trigger_window_state["logs"])
            if trigger_window_state["early"] is not None:
                early = trigger_window_state["early"]
                early.target_ref = target_ref
                early.iteration = iteration
                early.selection_result = selection_result
                early.selection_results = list(selection_results)
                if not early.trigger_spell_logs:
                    early.trigger_spell_logs = trigger_logs
                return early
            if (not selection_result["selected"]
                    and selection_result.get("reason") != "shelter"):
                return StepResult(
                    status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                    target_ref=target_ref, target_name=target.name,
                    reason=InterruptReason.TARGET_UNTARGETABLE,
                    detail=f"{target.name}当前不可被选中",
                    selection_result=selection_result,
                    selection_results=list(selection_results), iteration=iteration)

        # --- 法力支付（口径与 use_daowen 唯一） ---
        cost_paid, err = self.pay_daowen_mana(caster, calc, target)
        if err:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name,
                reason=InterruptReason.MANA_INSUFFICIENT, detail=err,
                trigger_spell_logs=trigger_logs, selection_result=selection_result,
                selection_results=list(selection_results), iteration=iteration)

        # --- 属性点代价（衍生【买命】真属性点／【买命】假属性点独立通道） ---
        shard_error = self.pay_daowen_attribute_point_cost(
            caster, daowen, calc, x,
            attribute_point_choices=entry_dict.get("attribute_point_choices"))
        if shard_error:
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name, cost_paid=cost_paid,
                reason=InterruptReason.SHARDS_INSUFFICIENT, detail=shard_error,
                trigger_spell_logs=trigger_logs, selection_result=selection_result,
                selection_results=list(selection_results), iteration=iteration)
        # 第三批§6：逐点负债/面板扣减后跌破负债上限被还债吞噬——支付已结算，
        # 本步效果不再执行（施法者已离场/被绑定）。
        if calc.get("_debt_result") and (caster.is_departed or not caster.is_alive):
            return StepResult(
                status=StepStatus.INTERRUPTED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name, cost_paid=cost_paid,
                reason=InterruptReason.CASTER_UNAVAILABLE,
                detail=f"{caster.name}支付属性点时跌破负债上限被还债吞噬，本步中断",
                trigger_spell_logs=trigger_logs, selection_result=selection_result,
                selection_results=list(selection_results), iteration=iteration)

        # 【庇护】已发生实际选择，但本步效果被拦；代价与冷却仍按原口径结算。
        if (selection_result is not None and not selection_result["selected"]
                and selection_result.get("reason") == "shelter"):
            shelter_log = selection_result["shelter"]
            missed_cost = self.pay_daowen_numeric_cost(
                daowen, calc, caster,
                dragon_heart_use=entry_dict.get("dragon_heart_use", 0),
                cost_share_target_ref=entry_dict.get("cost_share_target_ref", ""))
            self.pay_daowen_cooldown(daowen, calc, caster)
            self.consume_tamper(caster, tamper_rule)
            caster.mark_daowen_used(daowen)
            return StepResult(
                status=StepStatus.SHELTERED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name,
                cost_paid=cost_paid,
                execution={"effects": [missed_cost] if missed_cost else []},
                detail=f"【庇护】：{target.name}免疫本次选中（剩余 {shelter_log['charges_left']} 次）",
                trigger_spell_logs=trigger_logs, selection_result=selection_result,
                selection_results=list(selection_results), iteration=iteration)

        # --- 真正执行道纹效果 ---
        self.pay_daowen_cooldown(daowen,calc,caster)
        # 【回锋刀】的缺省目标需要知道“当前法术步骤的主目标”（2026-11-02）。
        previous_spell_target = getattr(self, "_huifeng_spell_target", None)
        self._huifeng_spell_target = target
        try:
            execution = self.apply_daowen_effect(
                daowen, calc, caster, target,
                dragon_heart_use=entry_dict.get("dragon_heart_use", 0),
                cost_share_target_ref=entry_dict.get("cost_share_target_ref", ""),
                selection_sequence=selection_sequence,
                on_selection=_after_actual_selection if per_hit_selection else None)
        except Exception as exc:
            return StepResult(
                status=StepStatus.FAILED, daowen=daowen, x=x,
                target_ref=target_ref, target_name=target.name,
                cost_paid=cost_paid,
                reason=InterruptReason.INVALID_INPUT,
                detail=f"道纹{daowen}执行失败: {exc}",
                trigger_spell_logs=trigger_logs, selection_result=selection_result,
                selection_results=list(selection_results), iteration=iteration)
        finally:
            self._huifeng_spell_target = previous_spell_target

        if trigger_window_state["early"] is not None:
            early = trigger_window_state["early"]
            early.target_ref = target_ref
            early.iteration = iteration
            early.selection_result = trigger_window_state["selection_result"]
            early.selection_results = list(selection_results)
            if not early.trigger_spell_logs:
                early.trigger_spell_logs = list(trigger_window_state["logs"])
            return early

        trigger_logs = list(trigger_window_state["logs"])
        selection_result = (selection_result or trigger_window_state["selection_result"]
                            or (selection_results[0] if selection_results else None))
        self.consume_tamper(caster, tamper_rule)
        return StepResult(
            status=StepStatus.COMPLETED, daowen=daowen, x=x,
            target_ref=target_ref, target_name=target.name,
            cost_paid=cost_paid, mana_gained=calc.get("mana_gain", 0) or 0,
            execution=execution, trigger_spell_logs=trigger_logs,
            selection_result=selection_result,
            selection_results=list(selection_results), iteration=iteration)

    # ==================================================================
    # 五点五、生命周期（Part 6）
    #
    # 持续法术的唯一事实源是 entity.spells；瞬发法术执行完即弃。
    # battle 作用域在战终由 clear_battle_scoped_spells 统一清除，
    # 因此绝不会以跨战斗绑定的形式活过存档/读档边界。
    # ==================================================================

    def spell_bindings(self, holder: Entity) -> list[dict]:
        """列出一个实体当前的绑定（供 schema/存档审计；不改动状态）。"""
        out = []
        for spell in getattr(holder, "spells", []) or []:
            out.append({"kind": "spell", "name": spell.name,
                        "lifecycle": getattr(spell, "lifecycle", Lifecycle.BATTLE.value)})
        return out

    def clear_battle_scoped_spells(self) -> list[dict]:
        """战终清理：移除本场战斗建立/改写的 battle 作用域法术绑定。

        返回被移除的绑定清单（供战终结果与测试核对；行为本身不依赖返回值）。
        """
        removed = []
        for _ref, holder in self._combat_entity_refs().items():
            spells = list(getattr(holder, "spells", None) or [])
            kept = []
            gone: set[str] = set()
            for spell in spells:
                if getattr(spell, "lifecycle", Lifecycle.BATTLE.value) == Lifecycle.BATTLE.value:
                    removed.append({"holder": holder.name, "spell": spell.name,
                                    "lifecycle": Lifecycle.BATTLE.value})
                    gone.add(spell.name)
                else:
                    kept.append(spell)
            if not gone:
                continue
            holder.spells = kept
        # 2026-10-14 审计F4：【黄符】授权只在本场有效，随 battle 法术一并清除。
        self.state.huangfu_grants().clear()
        return removed

    def undefine_spell(self, holder: Entity, spell_name: str) -> dict:
        """移除一个已经定义的自定义法术，不涉及出手与法力。"""
        removed = {"custom": False}
        spells = list(getattr(holder, "spells", None) or [])
        for spell in spells:
            if spell.name == spell_name:
                holder.spells = [sp for sp in spells if sp is not spell]
                removed["custom"] = True
                break
        return removed

    # ==================================================================
    # 六、反应型法术（受到伤害前/后、失去生命前/后）
    # ==================================================================

    # 四个挂接点共用同一套 prepare/validate/resolve 流水线。
    _REACTION_SPELL_SLOTS = (
        ("before", ActionPhase.BEFORE_DAMAGE_TAKEN.value),
        ("after", ActionPhase.AFTER_LIFE_LOST.value),
        ("damage_after", ActionPhase.AFTER_DAMAGE_TAKEN.value),
        ("life_before", ActionPhase.BEFORE_LIFE_LOST.value),
    )

    def prepare_spell_reactions(
        self, holder: Entity, attacker: Entity, *,
        selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None,
    ) -> dict:
        """列出一次受击各时点可能触发的法术及其全部决策槽位（供 prepare 嵌入）。"""
        result = {}
        subject_of = self._reaction_subject_of(holder, attacker)
        # Prepare occurs before the actual selection in some flows (notably a whole
        # monster-phase submission). Keep every structurally possible response in the
        # submitted schema; the selection-time snapshot gates execution, not this preview.
        has_selection = selection_result is not None
        for key, trigger in self._REACTION_SPELL_SLOTS:
            entries = []
            for name, flow in self._eligible_spell_flows(
                    holder, trigger, out_of_turn=has_selection, active=has_selection,
                    selection_sequence=selection_sequence,
                    selection_result=selection_result).items():
                entries.append(self._spell_schema_entry(name, flow, holder, subject_of))
            result[key] = entries
        return result

    def validate_spell_reaction_submission(
        self, holder: Entity, attacker: Entity, submitted: Any,
        refs: dict[str, Entity], *, selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None,
    ) -> None:
        """校验受击方反应法术提交（结构校验；资源问题留给执行期中断）。"""
        if not isinstance(submitted, dict):
            raise ValueError("每次攻击必须显式提交spell_choices对象")
        subject_of = self._reaction_subject_of(holder, attacker)
        has_selection = selection_result is not None
        for key, trigger in self._REACTION_SPELL_SLOTS:
            candidates = self._eligible_spell_flows(
                holder, trigger, out_of_turn=False, active=False)
            eligible = (self._eligible_spell_flows(
                holder, trigger, out_of_turn=True, active=True,
                selection_sequence=selection_sequence,
                selection_result=selection_result) if has_selection else candidates)
            choices = submitted.get(key)
            # 受到伤害后/失去生命前是本轮新增挂接点：为兼容既有调用点，
            # 缺少 key 仍只在该时点没有任何结构候选时接受。
            if choices is None and not candidates and key in ("damage_after", "life_before"):
                continue
            required = set(eligible)
            allowed = set(candidates)
            valid_keys = (set(choices) if isinstance(choices, dict) else set())
            complete = (required <= valid_keys
                        and valid_keys <= allowed
                        and (has_selection or valid_keys == allowed))
            if not isinstance(choices, dict) or not complete:
                raise ValueError(
                    f"spell_choices.{key}必须覆盖实际响应选项{sorted(required)}"
                    f"（结构候选：{sorted(allowed)}）")
            # Entries blocked by the selection-time【必中】snapshot may be present
            # because the response schema was prepared earlier; validate them, then
            # ignore them during resolution. Missing blocked entries are also harmless.
            for spell_name in valid_keys:
                self._validate_decision(
                    spell_name=spell_name, flow=candidates[spell_name], holder=holder,
                    attacker=attacker, refs=refs, decision=choices[spell_name],
                    subject_of=subject_of)

    def _resolve_spell_reactions(
        self, trigger: str, holder: Entity, attacker: Entity,
        submitted: dict, refs: dict[str, Entity], *,
        selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None,
        out_of_turn: bool = True, active: bool = True,
    ) -> list[dict]:
        """反应法术结算（唯一执行路径：SpellExecution + 单步核心）。

        第2批§2：连锁守卫已删除——结算中的失血/伤害可再触发新一轮反应，
        循环的收束交给声明次数（max_iterations）与资源/深度保险丝。
        """
        try:
            flows = self._eligible_spell_flows(
                holder, trigger, out_of_turn=out_of_turn, active=active,
                selection_sequence=selection_sequence,
                selection_result=selection_result)
            subject_of = self._reaction_subject_of(holder, attacker)
            logs = []
            # 2026-11-02 修复5：四个伤害/失血时点的候选顺序，与全局时点统一走
            # `_ordered_trigger_entries`（completion_order → 发现序），不再按
            # `_eligible_spell_flows` 的 dict 声明顺序遍历。
            ordered = [
                (spell_name, flow) for _ref, _holder, spell_name, flow in
                self._ordered_trigger_entries(
                    refs, trigger, include_holder=lambda candidate: candidate is holder,
                    selection_sequence=selection_sequence,
                    selection_result=selection_result,
                    out_of_turn=out_of_turn, active=active)
            ]
            if not ordered and flows:
                # 兜底：refs 里没有该持有者时（外部/测试构造的局部 refs），
                # 仍按原有声明顺序结算，绝不因为排序口径而漏触发。
                ordered = list(flows.items())
            for spell_name, flow in ordered:
                decision = submitted.get(spell_name)
                if not decision or not decision.get("use"):
                    logs.append({"spell": spell_name, "used": False})
                    continue
                decision["_engine_automatic"] = bool(decision.get("_engine_automatic"))
                # 第2批§2：连锁触及 ResolutionContext 深度保险丝时是合法收束
                # （无限循环以深度为界），记为中断日志而非程序错误上抛。
                try:
                    execution = self._run_flow_spell(
                        spell_name=spell_name, flow=flow, trigger_str=trigger,
                        holder=holder, attacker=attacker, refs=refs, decision=decision,
                        policy=self.EVENT_STEP_POLICY,
                        selection_sequence=selection_sequence)
                except ValueError as exc:
                    if "疑似循环结算" in str(exc):
                        logs.append({"spell": spell_name, "interrupted": "chain_depth",
                                     "detail": str(exc)})
                        break
                    raise
                logs.extend(execution.logs())
                if execution.status == ExecutionStatus.FAILED:
                    _detail = execution.interrupt_detail or ""
                    if "疑似循环结算" in _detail:
                        logs.append({"spell": spell_name, "interrupted": "chain_depth",
                                     "detail": _detail})
                        break
                    raise ValueError(
                        f"法术{spell_name}执行失败: {execution.interrupt_reason.value} "
                        f"{execution.interrupt_detail}")
            return logs
        finally:
            pass

    # ==================================================================
    # 七、「目标发动道纹前」反应法术（咎由自取等）
    # ==================================================================

    def prepare_daowen_trigger_spells(
        self, actor: Entity, *, selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None, nested: bool = False,
    ) -> dict:
        """列出[actor]即将发动道纹时，各个对手的可用反应法术及其槽位。"""
        refs = self._combat_entity_refs()
        result = {}
        has_selection = selection_result is not None
        for ref, holder in refs.items():
            if self.state.on_player_side(holder) == self.state.on_player_side(actor):
                continue
            flows = self._eligible_spell_flows(
                holder, "目标发动道纹前", out_of_turn=has_selection,
                active=has_selection or nested, selection_sequence=selection_sequence,
                selection_result=selection_result)
            if not flows:
                continue
            subject_of = self._daowen_trigger_subject_of(holder, actor)
            result[ref] = [self._spell_schema_entry(name, flow, holder, subject_of)
                           for name, flow in flows.items()]
        return result

    def _daowen_trigger_resolver(self, actor: Entity):
        def _resolver(step, entry_dict, caster, _attacker, refs):
            subject = self._trigger_spell_subject(self._step_role(step), caster, actor)
            if subject == "any":
                ref = entry_dict.get("target_ref")
                return refs.get(ref), ref
            if subject == "actor":
                return actor, next((r for r, e in refs.items() if e is actor), None)
            return caster, next((r for r, e in refs.items() if e is caster), None)
        return _resolver

    def validate_daowen_trigger_spells(
        self, actor: Entity, submitted: Any, refs: dict[str, Entity], *,
        selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None,
    ) -> None:
        """校验「目标发动道纹前」反应法术提交（结构校验）。"""
        candidates = self.prepare_daowen_trigger_spells(actor)
        has_selection = selection_result is not None
        eligible = (self.prepare_daowen_trigger_spells(
            actor, selection_sequence=selection_sequence,
            selection_result=selection_result) if has_selection else candidates)
        if not isinstance(submitted, dict):
            raise ValueError("trigger_spell_choices必须是对象")
        candidate_holders = set(candidates)
        required_holders = set(eligible)
        submitted_holders = set(submitted)
        if (not required_holders <= submitted_holders
                or not submitted_holders <= candidate_holders
                or (not has_selection and submitted_holders != candidate_holders)):
            raise ValueError(
                f"trigger_spell_choices必须覆盖实际响应者{sorted(required_holders)}"
                f"（结构候选：{sorted(candidate_holders)}）")
        for holder_ref, choices in submitted.items():
            holder = refs[holder_ref]
            candidate_flows = self._eligible_spell_flows(
                holder, "目标发动道纹前", out_of_turn=False, active=False)
            eligible_flows = self._eligible_spell_flows(
                holder, "目标发动道纹前", out_of_turn=True, active=True,
                selection_sequence=selection_sequence,
                selection_result=selection_result) if has_selection else candidate_flows
            if not isinstance(choices, dict):
                raise ValueError("目标发动道纹前的法术提交必须是对象")
            choice_names = set(choices)
            if (not set(eligible_flows) <= choice_names
                    or not choice_names <= set(candidate_flows)
                    or (not has_selection and choice_names != set(candidate_flows))):
                raise ValueError("目标发动道纹前的法术提交不完整")
            subject_of = self._daowen_trigger_subject_of(holder, actor)
            for spell_name in choice_names:
                self._validate_decision(
                    spell_name=spell_name, flow=candidate_flows[spell_name], holder=holder,
                    attacker=actor, refs=refs, decision=choices[spell_name],
                    subject_of=subject_of)

    def resolve_daowen_trigger_spells(
        self, actor: Entity, submitted: dict, refs: dict[str, Entity], *,
        selection_sequence: SelectionSequence | None = None,
        selection_result: dict | None = None, iteration: int = 0,
    ) -> list[dict]:
        """「目标发动道纹前」反应法术结算。

        流程特例（连击需要前序伤害）以 skip_predicate 表达，保持与旧实现逐字一致。
        2026-10-03：【坠落】道纹删除，【咎由自取】的坠落步骤一并移除（现为杀伐+连击）。
        """
        logs = []
        previous_damage = {"value": 0}

        def _daowen_skip(daowen, target, entry_dict, step):
            # 2026-10-02 注：以下判定沿用了旧实现的字面行为（有前序伤害时跳过连击），
            # 与其 detail 文案相反，属未经裁定的历史行为，见 报告.md「刻意未改动」。
            if daowen == "连击" and previous_damage["value"] > 0:
                return "连击需要前序伤害"
            return None

        def _on_step(result):
            if result.status == StepStatus.COMPLETED and result.execution is not None:
                previous_damage["value"] = sum(
                    e.get("actual_damage", 0) for e in result.execution.get("effects", []))
            elif result.status == StepStatus.SHELTERED:
                previous_damage["value"] = 0

        entries = self._ordered_trigger_entries(
            refs, "目标发动道纹前",
            include_holder=lambda holder: self.state.on_player_side(holder) != self.state.on_player_side(actor),
            selection_sequence=selection_sequence, selection_result=selection_result,
            out_of_turn=True, active=True)
        for holder_ref, holder, spell_name, flow in entries:
            if not holder.is_alive:
                continue
            choices = (submitted or {}).get(holder_ref, {})
            resolver = self._daowen_trigger_resolver(actor)
            # 第三批§2：事件型窗口未提交该法术=默认放弃（必交路径已由窗口校验保证齐全）
            decision = choices.get(spell_name) or {}
            if not decision.get("use"):
                continue
            # 第三批§2：对手可指定第几轮响应——decision["round"]=N 时只在
            # 循环第 N 轮的窗口发动；其余轮次跳过（选择保留到指定轮次）。
            _round = decision.get("round")
            if _round is not None and int(_round) != int(iteration or 0):
                continue
            definition = self._spell_definition_from_flow(spell_name, flow, "目标发动道纹前")
            request = SpellCastRequest(
                use=True, steps=self._decision_to_requests(decision),
                branch_snapshot=dict(decision.get("branch_snapshot") or {}),
                max_iterations=decision.get("max_iterations"))
            execution = SpellExecution(
                engine=self, definition=definition, caster=holder, attacker=actor,
                refs=refs, request=request, trigger_label="目标发动道纹前",
                policy=self.EVENT_STEP_POLICY, target_resolver=resolver,
                skip_predicate=_daowen_skip, on_step=_on_step,
                trigger_selection_sequence=selection_sequence)
            execution.run_all()
            if decision.get("branch_snapshot") is None:
                decision["branch_snapshot"] = dict(request.branch_snapshot or {})
                decision["_engine_branch_owner"] = self._branch_owner_token
            logs.extend(execution.logs())
            if execution.status == ExecutionStatus.FAILED:
                raise ValueError(
                    f"法术{spell_name}执行失败: {execution.interrupt_reason.value} "
                    f"{execution.interrupt_detail}")
        return logs

    # ==================================================================
    # 八、全局时点法术（战始/战终/回始/回终/敌回始/敌回终/自身回合结束）
    # ==================================================================

    def _global_trigger_holders(self, refs: dict[str, Entity]) -> dict[str, Entity]:
        """当前场上可能持有全局时点法术的实体（内置按道纹推导，不能只看 spells）。"""
        return {ref: entity for ref, entity in refs.items()
                if entity.is_alive
                and (entity.spells or self._builtin_spell_flows(entity))}

    def _chenni_blocks_global_trigger(self, holder: Entity, trigger: str) -> bool:
        return bool(trigger in {"回始", "回终", "敌回始", "敌回终", "自身回合结束"}
                    and self.chenni_round_blocked(holder))

    def prepare_global_trigger_spells(self, trigger: str) -> dict:
        """列出当前时点全部持有者的可发动全局法术及其决策槽位。"""
        refs = self._combat_entity_refs()
        result: dict[str, list[dict]] = {}
        for holder_ref, holder in self._global_trigger_holders(refs).items():
            if self._chenni_blocks_global_trigger(holder, trigger):
                continue
            flows = self._eligible_spell_flows(holder, trigger)
            if not flows:
                continue
            subject_of = self._global_subject_of(holder)
            entries = []
            for name, flow in flows.items():
                entry = self._spell_schema_entry(name, flow, holder, subject_of)
                spell = self.spell_definition(holder, name)
                entry["automatic"] = bool(getattr(spell, "automatic", False)
                                          or flow.get("trigger") == "自身回合结束")
                entries.append(entry)
            result[holder_ref] = entries
        return result

    def is_automatic_spell(self, holder_ref: str, spell_name: str) -> bool:
        """查询一个全局法术是否由引擎自动提交。"""
        refs = self._combat_entity_refs()
        holder = refs.get(holder_ref)
        if holder is None:
            return False
        spell = self.spell_definition(holder, spell_name)
        if spell is None:
            return False
        if getattr(spell, "automatic", False):
            return True
        flow = self.SPELL_FLOWS.get(spell.name)
        if flow is None:
            flow = self._parse_custom_spell(spell)
        return bool(flow and flow.get("trigger") == "自身回合结束")

    def has_manual_global_trigger_spells(self, trigger: str) -> bool:
        """当前时点是否还存在需要外部显式提交的全局法术。"""
        expected = self.prepare_global_trigger_spells(trigger)
        return any(not entry.get("automatic", False)
                   for entries in expected.values() for entry in entries)

    def automatic_global_trigger_choices(self, trigger: str) -> dict:
        """为 automatic=True 的全局法术构造真实引擎提交。

        自动法术仍走 validate/resolve_global_trigger_spells 的同一条执行路径，
        不做旁路；X=1、目标取第一只合法敌对怪物，没有可选目标时 use=false。
        """
        refs = self._combat_entity_refs()
        expected = self.prepare_global_trigger_spells(trigger)
        submitted: dict[str, dict] = {}
        for holder_ref, entries in expected.items():
            holder = refs[holder_ref]
            submitted[holder_ref] = {}
            for entry in entries:
                name = entry["spell_name"]
                if not entry.get("automatic", False):
                    submitted[holder_ref][name] = {"use": False}
                    continue
                flow = self._eligible_spell_flows(holder, trigger)[name]
                subject_of = self._global_subject_of(holder)
                reverse = {id(e): r for r, e in refs.items()}
                steps = []
                valid = True
                for _idx, step, _optional in iter_action_slots(self._flow_program(flow)):
                    subject, entity = subject_of(step)
                    if subject == "any":
                        # 【封印】的 DSL 目标是 any（2026-11-10 裁定：封印任意目标）：
                        # 自动提交选当前**任意敌对角色**——怪物、敌对轮回者、
                        # 敌方的[朋友]/[员工]/造物都算；不再限定怪物类型，
                        # 否则打非怪物敌队时镇魔印永远哑火。己方单位不进自动
                        # 候选（自动封自己人只会误伤；手动提交仍可任意选）。
                        candidates = [
                            ref for ref, e in refs.items()
                            if e.is_alive
                            and self.state.on_player_side(e) != self.state.on_player_side(holder)
                            and self.is_targetable(holder, e)
                        ]
                        if not candidates:
                            valid = False
                            break
                        steps.append({"x": 1, "target_ref": candidates[0]})
                    else:
                        steps.append({"x": 1, "target_ref": reverse.get(id(entity))})
                submitted[holder_ref][name] = (
                    {"use": True, "steps": steps, "_engine_automatic": True}
                    if valid and steps else {"use": False})
        return submitted

    def validate_global_trigger_spells(self, trigger: str, submitted: Any,
                                       refs: dict[str, Entity]) -> None:
        """校验全局时点法术提交（结构校验）。"""
        expected = self.prepare_global_trigger_spells(trigger)
        if not isinstance(submitted, dict) or set(submitted) != set(expected):
            raise ValueError(f"【{trigger}】的spell_choices必须逐一覆盖{sorted(expected)}")
        for holder_ref in expected:
            holder = refs[holder_ref]
            flows = self._eligible_spell_flows(holder, trigger)
            choices = submitted[holder_ref]
            if not isinstance(choices, dict) or set(choices) != set(flows):
                raise ValueError(f"【{trigger}】{holder.name}的法术提交必须逐一覆盖{sorted(flows)}")
            subject_of = self._global_subject_of(holder)
            for spell_name, flow in flows.items():
                self._validate_decision(
                    spell_name=spell_name, flow=flow, holder=holder, attacker=holder,
                    refs=refs, decision=choices[spell_name], subject_of=subject_of)

    def resolve_global_trigger_spells(self, trigger: str, submitted: dict,
                                      refs: dict[str, Entity]) -> list[dict]:
        """结算全局时点法术（唯一执行路径）。"""
        logs = []
        entries = self._ordered_trigger_entries(
            refs, trigger,
            include_holder=lambda holder: not self._chenni_blocks_global_trigger(holder, trigger))
        for holder_ref, holder, spell_name, flow in entries:
            if not holder.is_alive:
                continue
            choices = (submitted or {}).get(holder_ref, {})
            subject_of = self._global_subject_of(holder)
            decision = choices.get(spell_name)
            if not decision or not decision.get("use"):
                logs.append({"spell": spell_name, "holder": holder.name, "used": False})
                continue
            execution = self._run_flow_spell(
                spell_name=spell_name, flow=flow, trigger_str=trigger,
                holder=holder, attacker=holder, refs=refs, decision=decision,
                policy=self.EVENT_STEP_POLICY)
            for log_entry in execution.logs():
                log_entry["holder"] = holder.name
            logs.extend(execution.logs())
            if execution.status == ExecutionStatus.FAILED:
                raise ValueError(
                    f"法术{spell_name}执行失败: {execution.interrupt_reason.value} "
                    f"{execution.interrupt_detail}")
        return logs

    # ==================================================================
    # 九、瞬发法术：cast(flow=...) → SpellExecution（1 次出手一次施法）
    # ==================================================================

    def _instant_target_resolver(self, cast_target: Optional[Entity]):
        """瞬发的身份映射：self/caster→施法者，target→本次施法目标，any→提交的 ref。

        """
        def _resolver(step, entry_dict, caster, attacker, refs):
            reverse_ref = lambda e: next((r for r, x in refs.items() if x is e), None)
            subject = self._trigger_spell_subject(self._step_role(step), caster, attacker)
            if subject == "any":
                ref = entry_dict.get("target_ref")
                return refs.get(ref), ref
            if subject == "actor":
                return attacker, reverse_ref(attacker)
            return caster, reverse_ref(caster)
        return _resolver

    def build_instant_execution(self, caster: Entity, flow_text: Any,
                                cast_target: Optional[Entity], step_requests: Any,
                                refs: dict[str, Entity], spell_name: str = "瞬发法术",
                                max_iterations: Optional[int] = None) -> SpellExecution:
        """把一次 cast(flow=...) 提交组装成 spell + 决策的 SpellExecution。

        契约错误（句式/步数/X/目标/未持道纹/飞行目标）在此抛 ValueError，
        由调用方在扣出手之前返回失败；一切运行期问题交给执行器中断。
        """
        from ..spell_dsl import parse_instant_flow, SpellDslError
        if not isinstance(flow_text, str) or not flow_text.strip():
            raise ValueError("cast(flow=...)必须提交非空的效果流程文本")
        try:
            parsed = parse_instant_flow(flow_text, set(DaoWenEngine.list_all()))
        except SpellDslError as exc:
            raise ValueError(f"瞬发法术句式错误：{exc}") from exc
        program = list(parsed.steps)
        interrupt_only = sorted(collect_step_daowen(program) & FIRST_EMBRACE_DAOWEN)
        if interrupt_only:
            raise ValueError(
                f"道纹【{'、'.join(interrupt_only)}】必须独立发动并等待DM裁定，不能嵌入瞬发法术")
        slot_count = count_action_steps(program)
        if slot_count == 0:
            raise ValueError("瞬发法术没有任何可执行的步骤")
        for _idx, step, _optional in iter_action_slots(program):
            daowen = self._step_daowen(step)
            inst = caster.dao_wen.get(daowen)
            if inst is None:
                raise ValueError(f"{caster.name}未持有瞬发法术所需道纹【{daowen}】")
            if not inst.can_use():
                raise ValueError(f"道纹{daowen}不可用（冷却/封印），无法施放瞬发法术")
        if any(self._step_role(step) == "target" for _i, step, _o in iter_action_slots(program)):
            if cast_target is None or not cast_target.is_alive:
                raise ValueError("瞬发法术含“于目标”步骤，必须提交存活的target_ref")
        if not isinstance(step_requests, list) or len(step_requests) != slot_count:
            raise ValueError(f"瞬发法术必须一次性完整提交{slot_count}步的steps决策")
        if max_iterations is not None and (
                not isinstance(max_iterations, int) or isinstance(max_iterations, bool)
                or max_iterations < 1 or max_iterations > MAX_SPELL_LOOP_ITERATIONS):
            raise ValueError(f"max_iterations必须是1..{MAX_SPELL_LOOP_ITERATIONS}之间的整数")

        resolver = self._instant_target_resolver(cast_target)
        requests = []
        for idx, (entry, (slot_index, step, _optional)) in enumerate(
                zip(step_requests, iter_action_slots(program)), 1):
            if not isinstance(entry, dict):
                raise ValueError(f"瞬发法术第{idx}步决策必须是对象")
            x = entry.get("x")
            if not isinstance(x, int) or isinstance(x, bool) or x < 1:
                raise ValueError(f"瞬发法术第{idx}步x必须是≥1整数")
            if "dodge" in entry:
                raise ValueError(f"【闪避】已废止；瞬发法术第{idx}步不得包含dodge字段")
            is_any = self._step_role(step) == "any"
            target, _ = resolver(step, {"target_ref": entry.get("target_ref")}, caster,
                                 cast_target, refs)
            if target is None:
                raise ValueError(f"瞬发法术第{idx}步的任意目标target_ref不是当前合法实体")
            if not is_any and "target_ref" in entry \
                    and refs.get(entry["target_ref"]) is not target:
                raise ValueError(f"瞬发法术第{idx}步target_ref与流程声明的目标身份不符")
            if target is not caster and not self.is_targetable(caster, target):
                raise ValueError(f"{target.name}处于飞行，无法被选中为法术目标")
            requests.append(StepRequest(
                x=x,
                # 固定身份的步骤由解析器定目标，不透传 target_ref（避免与无神改向冲突）
                target_ref=entry.get("target_ref") if is_any else None,
                # 每一步都是一次"发动道纹"：敌方「目标发动道纹前」反应的逐步提交
                extra={"trigger_spell_choices": entry.get("trigger_spell_choices", {}),
                       **{key: entry[key] for key in ("status_index", "status_indices", "flow_target_ref", "tamper", "catalysis_steps", "freeze_daowen", "relic_names", "item_name", "identity", "creation_mana_limit", "cost_channel", "cost_choices", "cost_share_target_ref", "dragon_heart_use", "y", "attribute_point_choices")
                          if key in entry}},
            ))

        required = sorted(collect_step_daowen(program))
        definition = SpellDefinition(
            name=spell_name, required_daowen=required,
            trigger=TriggerType.IMMEDIATE, lifecycle=Lifecycle.INSTANT,
            body=program, rank=spell_tier(TriggerType.IMMEDIATE, program),
            effect_flow_text=flow_text.strip(),
        )
        return SpellExecution(
            engine=self, definition=definition, caster=caster,
            attacker=cast_target, refs=refs,
            request=SpellCastRequest(use=True, steps=requests,
                                     max_iterations=max_iterations),
            trigger_label=TriggerType.IMMEDIATE.value,
            policy=self.CAST_STEP_POLICY, target_resolver=resolver,
            selection_sequence=self.current_selection_sequence(caster),
        )

    # ==================================================================
    # 十、非攻击路径的自动反应（道纹伤害/生命支付/直接失血等）
    # ==================================================================

    def _max_auto_life_lost_x(self, daowen: str, target: Entity, caster: Entity,
                              budget: int) -> Optional[int]:
        """自动选择反应法术时，为单步挑一个可支付的 X（至少 1）。"""
        upper = min(max(1, budget), 10_000)
        for x in range(upper, 0, -1):
            calc = DaoWenEngine.resolve(daowen, x, target=target, caster=caster)
            if calc.get("cost_type") != "消耗":
                return 1
            if calc.get("cost", 0) <= budget:
                return x
        return None

    def _auto_after_life_lost_decision(self, name: str, flow: dict, holder: Entity,
                                       attacker: Optional[Entity], refs: dict[str, Entity],
                                       reverse: dict[int, str],
                                       budget: Optional[int] = None) -> dict:
        """为一次非攻击失血自动生成单法术提交（steps 契约）。

        没有 AI 决策窗口，因此按"可支付且效果方向合理"自动选择：
          - 目标为 any（任意目标）时无法静态定目标 → 本法术放弃自动触发。
          - 预测会走到的步骤里任一法力步骤付不起（X=1 都超出预算）→ 放弃触发。
          - 不一定会走到的分支槽位填 x=1（结构必须完整；真走到时按运行期判定）。
          - 循环次数由法术循环与中断规则决定，不附加自动反应单轮上限。
          - budget 为"本次共用法力预算"（同一次失血的多个反应法术共享）。
        """
        program = self._flow_program(flow)
        budget = holder.current_mana if budget is None else budget
        predicted = {id(s) for s in self._predict_flat_steps(flow.get("steps", []), holder, attacker)}
        # 预算公平（2026-12-09）：预测会走到、且从同一法力预算付款（消耗型）的后续
        # 步骤各留 1 点法力——否则第一步按共享预算贪心取满 X 会把后续步骤全部饿死，
        # 多步链永远 use=false，与本方法「X=1 都超出预算才放弃触发」的口径相悖
        # （攻击窗口显式提交删除后，多步链只剩这条自动路径）。非消耗型步骤（生命/
        # 资源代价不占法力预算，不预留——否则零种子法力的自持循环会被误杀。
        slots = list(iter_action_slots(program))

        def _is_mana_step(step) -> bool:
            try:
                calc = DaoWenEngine.resolve(self._step_daowen(step), 1,
                                            target=None, caster=holder)
                return calc.get("cost_type") == "消耗"
            except Exception:
                return True   # 读不出代价时保守预留

        later_mana_steps = [
            sum(1 for _i2, s2, _o2 in slots
                if _i2 > idx and id(s2) in predicted and _is_mana_step(s2))
            for idx, _s, _o in slots
        ]
        steps = []
        consumed = 0
        for pos, (_idx, step, _optional) in enumerate(slots):
            daowen = self._step_daowen(step)
            role = self._step_role(step)
            if role == "any":
                # 通用“任意目标”自动选择器：按稳定战场顺序取第一个存活怪物
                # （原「优先有效攻击力最高」随攻击面板退役删除，2026-12-20）；
                # 没有合法目标才放弃本次自动触发。
                candidates = [m for m in self.state.active_enemies()
                              if getattr(m, "entity_type", "") == "怪物" and m.is_alive]
                target = candidates[0] if candidates else None
            else:
                target = self._resolve_step_subject(role, holder, attacker)
            if target is not None and not target.is_alive:
                target = None
            if role == "attacker" and target is holder:
                # 没有对位来源时不自动把法术打回自己（执行期同样按 SKIPPED 处理）。
                target = None
            if target is None:
                steps.append({"x": 1, "target_ref": None})
                continue
            predicted_here = id(step) in predicted
            x = self._max_auto_life_lost_x(
                daowen, target, holder, max(0, budget - later_mana_steps[pos]))
            if x is None:
                if predicted_here:
                    return {"use": False}
                x = 1
            calc = DaoWenEngine.resolve(daowen, x, target=target, caster=holder)
            if calc.get("cost_type") == "消耗":
                cost = calc.get("cost", 0)
                if cost > budget and predicted_here:
                    return {"use": False}
                if cost <= budget:
                    budget -= cost
                    consumed += cost
            steps.append({"x": x, "target_ref": reverse.get(id(target))})
        if not steps:
            return {"use": False}
        return {"use": True, "steps": steps,
                # 自动反应与主动施法遵守同一循环规则；不按法术名称设置单轮例外。
                "max_iterations": None,
                "_cost": consumed, "_engine_automatic": True}

    def _fire_auto_reaction(self, holder: Entity, trigger: str,
                            loss_ctx: Optional[EffectContext | dict]) -> list[dict]:
        """自动触发反应型时点（受到伤害前/后、失去生命前/后）。

        第2批§3 起全部伤害/失血通道统一走这里（攻击已并入伤害管线，不再有
        显式攻击反应窗口）：对持有者而言"触发时机一到就触发"——只检测事件，
        不逐个开窗。触发可选：持有者可在提交决策时放弃本次触发
        （`use=False`），自动路径按预算与既有决策口径提交。
        第2批§2：反应自身结算期间的失血照样触发新反应（连锁合法）。
        """
        if holder is None or not holder.is_alive:
            return []
        eligible = self._eligible_spell_flows(
            holder, trigger, out_of_turn=False, active=False)
        if not eligible:
            return []
        refs = self._combat_entity_refs()
        reverse = {id(entity): ref for ref, entity in refs.items()}
        parent = normalize_context(loss_ctx) if loss_ctx is not None else None
        attacker: Optional[Entity] = None
        if parent is not None and parent.actor is not None and parent.actor is not holder:
            if any(parent.actor is e for e in refs.values()):
                attacker = parent.actor
        after: dict[str, dict] = {}
        # 共享法力预算：同一次失血可能同时有多个反应法术可触发，各自吃满预算
        # 会逐个结算时法力不足；这里按声明顺序扣减剩余预算。
        shared_budget = holder.current_mana
        for name, flow in eligible.items():
            dec = self._auto_after_life_lost_decision(
                name, flow, holder, attacker, refs, reverse, shared_budget)
            after[name] = dec
            if dec.get("use"):
                shared_budget = max(0, shared_budget - dec.get("_cost", 0))
        return self._resolve_spell_reactions(
            trigger, holder, attacker, after, refs, out_of_turn=False, active=False)

    def _fire_after_life_lost(self, holder: Entity,
                              loss_ctx: Optional[EffectContext | dict]) -> list[dict]:
        """非攻击失血 → 触发「失去生命后」(AFTER_LIFE_LOST) 反应法术。"""
        return self._fire_auto_reaction(holder, ActionPhase.AFTER_LIFE_LOST.value, loss_ctx)

    def _fire_before_life_lost(self, holder: Entity,
                               loss_ctx: Optional[EffectContext | dict]) -> list[dict]:
        """生命即将下降 → 触发「失去生命前」反应法术。"""
        return self._fire_auto_reaction(holder, ActionPhase.BEFORE_LIFE_LOST.value, loss_ctx)
