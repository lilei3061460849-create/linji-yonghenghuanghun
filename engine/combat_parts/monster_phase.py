"""CombatEngine 分片：怪物回合两阶段：激活记账/准备枚举/静态校验/选择解析/快照与回滚/执行

方法体自 engine/combat.py 原样搬来（逐字节），行为与对外契约不变；
CombatEngine 仍是唯一入口（门面类继承本 Mixin）。
"""
from __future__ import annotations
import math
import weakref
from typing import Optional, Any
from ..models import Entity, StatusEffect, GameState, DaoWenInstance, DaoWen, Spell, Consumable
from ..daowen import DaoWenEngine, ResonanceEngine
from ..dice import DiceEngine
from ..enums import (ActionPhase, TriggerTiming, InterruptType, DamageType,
                     EffectPolarity, CostType, resolve_race)
from ..dm_rulings import Interrupt
from ..combat_events import CombatEvent, CombatEventType, register_combat_event_observer
from ..combat_hooks import CombatHookManager
from ..effect_context import EffectContext, make_context, normalize_context
from ..gamedata import INNATE_DAOWEN
from ..mechanisms import MECHANISMS, Phase, TriggerBus, TriggerContext
from ..resolution import KIND_EFFECT, resolution_frame
from ..personality import remove_personality
from ..models import MONSTER_MANA_RELIC
from .daowen_effect_registry import selection_is_per_hit


class MonsterPhaseMixin:
    # ========== 怪物回合（两阶段显式决策） ==========
    # 怪物已激活的道纹 / 已进化的怪物（均按战斗重置）
    _monster_activated: dict = {}
    _monster_evolved: set = set()  # 进化（原初X）：本场已进化的怪物 id 集合
    # 本回合已发动的道纹记录（只作观察/战报口径，**不再作发动门禁**）。
    # 2026-11-30（Issue #150 用户裁决）：取消「同一回合同一道纹只能用一次」。
    # 现在同回合重复发动与跨回合重复发动同一条规则：冷却/【唯一】/冰冻等
    # 由 can_use 统一管辖，重复发动按同一 X 计费，不再有一条只针对怪物阶段的限制。
    _monster_daowen_round_used: dict = {}

    def reset_monster_activation(self):
        """战始重置怪物激活状态与战斗遗物状态"""
        # 承露盏记账按**每场**口径归零（换场时不经 [回始]）。
        for e in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            e.hp_lost_this_battle = 0
            e.chenglu_paid = 0
            e.heavy_shackles_action_penalty = 0
            e.hostile_targeters_this_battle.clear()
        self._monster_activated = {}
        self._monster_evolved = set()  # 进化（原初X）：每场战斗限一次
        self._monster_daowen_round_used = {}
        self._resonance_rewrites = {}
        self._spell_stack = []
        # 招魂死亡名单按本场重置；字段名保留旧存档兼容。
        self.state.dead_monsters = []

    def _monster_round_used(self, monster: Entity) -> set:
        """该怪物本回合已发动的道纹集合（换回合自动清空）；仅供观察与战报。

        2026-11-30（Issue #150，用户裁决「没必要了」）：原先「每回合每道纹至多
        一次」是只挂在怪物阶段上的额外限制，与「同一套规则适用于同类对象」冲突，
        已删除。怪物重复发动道纹与任何角色同口径：冷却/【唯一】/冰冻/debuff 由
        `can_use` 管，回合一内反复发动按同一 X 计费，每次各占一次出手。
        本集合保留是为了让战报/预演仍能读到"本回合它都发了些什么"。
        """
        rec = self._monster_daowen_round_used.get(id(monster))
        if rec is None or rec[0] != self.state.current_round:
            rec = (self.state.current_round, set())
            self._monster_daowen_round_used[id(monster)] = rec
        return rec[1]
    def consume_resonance_rewrite(self, entity: Entity, source: str) -> Optional[str]:
        bucket = self._resonance_rewrites.get(id(entity)) or {}
        dest = bucket.pop(source, None)
        if dest and not bucket:
            self._resonance_rewrites.pop(id(entity), None)
        return dest

    def _combat_entity_refs(self) -> dict[str, Entity]:
        """为两阶段决策提供本场稳定的显式目标引用，避免同名实体歧义。

        被【封印】暂离的实体不在场上：既不能当目标，也不能行动或发动道纹。
        2026-10-08 起封印可作用于任意目标含自己；此过滤是"暂离"语义的唯一把关点，
        怪物阶段与道纹目标绑定都从这里取得 refs。
        """
        refs: dict[str, Entity] = {}
        if (self.state.player and self.state.player.is_alive
                and not self.state.is_sealed_away(self.state.player)):
            # 读档／重来／深拷贝快照后弱引用会丢失；幂等重绑轮回者的失血拦截钩子。
            self._bind_intercept_hook(self.state.player)
            refs["player:0"] = self.state.player
        for prefix, entities in (
            ("friend", self.state.friends),
            ("employee", self.state.employees),
            ("temp_friend", self.state.temp_friends),
            ("enemy", self.state.enemies),
        ):
            for i, entity in enumerate(entities):
                if not entity.is_alive:
                    continue
                if prefix == "employee" and not entity.is_deployed:
                    continue
                if self.state.is_sealed_away(entity):
                    continue  # 【封印】暂离中：不在场上，不可选也不可行动
                self._bind_hp_hook(entity)  # 确认战斗实体已绑定「失去生命后」兜底钩子（幂等）
                refs[f"{prefix}:{i}"] = entity
        return refs

    def _daowen_requires_target(self, name: str) -> bool:
        DaoWenEngine.register_all()
        return DaoWenEngine.requires_target(name)

    def prepare_monster_phase(self) -> dict:
        """只枚举合法选择，不替提交者决定道纹或目标，也不改变战斗数值。"""
        refs = self._combat_entity_refs()
        all_targets = [{"ref": ref, "name": e.name} for ref, e in refs.items()]
        # 怪物（含[战始]首发、波次增援、[封印]回场）进场当回合即可发动道纹。
        actors = []
        skipped = []
        for index, monster in enumerate(self.state.enemies):
            if not monster.is_alive or monster.removed_without_kill:
                continue
            actor_ref = f"enemy:{index}"
            if self.chenni_round_blocked(monster):
                skipped.append({"actor_ref": actor_ref, "monster": monster.name,
                                "reason": "沉溺：本次回合已中断"})
                continue
            if not self.can_act(monster):
                skipped.append({"actor_ref": actor_ref, "monster": monster.name, "reason": "无法行动"})
                continue
            if monster.actions_used_this_round >= self.single_round_action_count(monster):
                skipped.append({"actor_ref": actor_ref, "monster": monster.name,
                                "reason": "本回合出手已用完"})
                continue
            daowen_options = []
            # 删除白板限制——增援怪/回场怪进场当回合即可发动道纹
            # （R1 首发怪同理）。spawned_round 仍作为出生回合的记录字段保留，但不再
            # 参与任何"当回合不能发动道纹"的判定。
            is_seal_reentry_whiteboard = (
                getattr(monster, "seal_reentered_round", None) == self.state.current_round
            )
            if not monster.has_status("干扰") and not is_seal_reentry_whiteboard:
                for name, inst in monster.dao_wen.items():
                    # 【唯一】（2026-11-02 修复1）：锁死的道纹不再公布为可选行动。
                    # 2026-11-30：不再按"本回合已发动过"过滤（回合内可重复发动）。
                    if (not monster.can_use_daowen(name)
                            or name not in DaoWenEngine.list_all()):
                        continue
                    rewritten_as = (self._resonance_rewrites.get(id(monster)) or {}).get(name)
                    effective_name = rewritten_as or name
                    if monster.innate_daowen_blocked_by_shufu(effective_name):
                        continue
                    # 唤潮与蜃景是开放地图专用道纹，不能作为战斗阶段的怪物行动。
                    if effective_name in {"唤潮", "蜃景"}:
                        continue
                    requires_target = self._daowen_requires_target(effective_name)
                    # 通用目标规则：道纹只能落在「自身」或「敌对参战者」身上。
                    # 二元战斗下敌对者就是玩家侧；养蛊场里每只怪物自成一营，
                    # 其它怪物自动成为敌对者。不再有「没有敌对者就退回全表」的兜底。
                    legal_targets = (
                        [target for target in all_targets
                         if (refs[target["ref"]] is monster
                             or self.state.are_hostile(monster, refs[target["ref"]]))
                         and self.is_targetable(monster, refs[target["ref"]])]
                        if requires_target else [])
                    if effective_name in ("重铸", "回炉"):
                        legal_targets = [option for option in legal_targets
                                         if any(self.state.held_relics(refs[option["ref"]], operator=monster, durable=True))]
                    if effective_name == "明灭":
                        legal_targets = [option for option in legal_targets
                                         if any(self.state.held_relics(refs[option["ref"]], operator=monster))]
                    if effective_name == "冰冻":
                        legal_targets = [option for option in legal_targets
                                         if refs[option["ref"]].dao_wen]
                    # 2026-11-01：没有可唤回尸体的【招魂】、目标身上没有可夺遗物的
                    # 【豪夺】都属于"发不动"——prepare 阶段就不再公布，否则驱动方
                    # 反复挑中同一张、每次都被跳过，回合永远结算不完。
                    required_revives = (1 if getattr(inst, "x_free", False)
                                        else max(1, int(getattr(inst, "x_value", 0) or 1)))
                    if effective_name == "招魂" and len(self.state.dead_monsters) < required_revives:
                        continue
                    if effective_name == "豪夺":
                        legal_targets = [
                            option for option in legal_targets
                            if (refs[option["ref"]] is not monster
                                and self._item_steal_candidates(refs[option["ref"]]))
                        ]
                        if not legal_targets:
                            continue
                    if "龙威" in self.state.dragon_traits and self.state.player and self.state.player.is_alive:
                        legal_targets = [target for target in legal_targets
                                         if (not self.state.on_player_side(refs[target["ref"]])
                                             or target["ref"] == "player:0")]
                    if requires_target and not legal_targets:
                        continue
                    # 波及X：必须显式提交X个互不重复的合法目标。DM裁定2026-08-23：
                    # 面板X超过当前合法目标数时按目标数**自适应降X**（有效X=
                    # min(面板X, 合法目标数)），与玩家侧 _max_legal_daowen_x 的
                    # 目标数封顶口径一致——永不因目标不足而不可结算/死锁；仅当
                    # 合法目标数为0时本道纹才真正无法发动，prepare才过滤。
                    # （取代2026-08-22 BUG-01的"不足X即过滤"方案：过滤让面板波及
                    # 怪在solo场上1/111场才开得出火，属于非符合预期效果。）
                    wave_target_options: list[dict] = []
                    if effective_name == "波及":
                        wave_target_options = [target for target in all_targets
                                                if target["ref"] != actor_ref
                                                and self.is_targetable(monster, refs[target["ref"]])]
                        if not wave_target_options:
                            continue
                    # 过滤当前付不起数值代价的候选（改写后代价可能超出怪物资源）
                    preview_target = (refs[legal_targets[0]["ref"]] if legal_targets else monster)
                    # 面板不写死 X 时，X 由发动方自选，
                    # 「上限只受法限或者代价限制」。这里探出可负担上限，
                    # 连 X=1 都付不起 → 本道纹此刻不可发动，prepare 过滤。
                    # 用户裁定（2026-12-25）：怪物与微光者一样有法限/血限，不再有
                    # 「冷却代价类 X≤1」特例——冷却数额≤法限由 resolve 统一校验，
                    # 探针在冷却数额超法限时即停（见 _monster_max_daowen_x）。
                    if getattr(inst, "x_free", False):
                        max_x = self._monster_max_daowen_x(
                            monster, effective_name, preview_target,
                            hard_cap=len(wave_target_options) if effective_name == "波及" else None)

                        # 波及 X 下限 repealed，X=1 合法——
                        # 合法目标只有 1 个时波及降 X 到 1 照常给出（单目标全值）。
                        if max_x < 1:
                            continue
                        effective_x = max_x
                    else:
                        effective_x = inst.x_value
                    # 面板 X 不合法（0/负数）＝这道纹此刻没有可结算的 X：
                    # 不能先把 0 递进 prepare 让 resolve 抛「X必须为正整数」。
                    if not isinstance(effective_x, int) or effective_x < 1:
                        continue
                    # 【波及】实际标得到的目标数 = min(面板X, 合法目标数)（DM裁定
                    # 2026-08-23 自适应降 X）。X 下限 repealed——
                    # 降到 X=1 仍可发动（单目标全值），0 个合法目标时上面
                    # `if not wave_target_options: continue` 已拦截，故此处无需再过滤。
                    # 面板 x 仍是展示口径，wave_effective_x 才是实际标数。
                    if effective_name in {"流动", "遗忘"}:
                        wave_target_ids = {id(entity) for entity in self._wave_targets(monster)}
                        def _enough_status_options(option):
                            source = refs[option["ref"]]
                            active_count = sum(not status.is_expired
                                               for status in source.status_effects)
                            if active_count < effective_x:
                                return False
                            if effective_name == "遗忘":
                                return True
                            return any(other is not source and id(other) not in wave_target_ids
                                       and other.is_alive
                                       and (other is monster or self.is_targetable(monster, other))
                                       for other in refs.values())
                        legal_targets = [option for option in legal_targets
                                         if _enough_status_options(option)]
                        if not legal_targets:
                            continue
                    _creation_receiver_required = ("勾魂",)
                    if effective_name in _creation_receiver_required:
                        # 场上须有可接收道纹的其它[造物]且目标持有道纹（与 use_daowen 扣费前校验同口径）。
                        everyone = self.state.get_all_player_side() + self.state.get_all_enemy_side()
                        legal_targets = [
                            opt for opt in legal_targets
                            if refs[opt["ref"]].dao_wen and any(
                                e is not refs[opt["ref"]] and e.treated_as_creation()
                                for e in everyone
                            )
                        ]
                        if not legal_targets:
                            continue
                    try:
                        preview_calc = DaoWenEngine.resolve(
                            effective_name, effective_x, target=preview_target, caster=monster)
                    except ValueError:
                        # 固定面板 X 此刻不可结算（如冷却数额>法限，B5统一校验）：
                        # 与付不起代价同口径，prepare 过滤该候选，不让整个准备阶段失败。
                        continue
                    if not self._monster_can_pay_calc_cost(monster, preview_calc):
                        continue
                    wave_effective_x = 0
                    if effective_name == "波及":
                        wave_effective_x = min(effective_x, len(wave_target_options))
                    daowen_options.append({
                        "name": name,
                        "resolves_as": effective_name,
                        # x_free 时面板没有 X，改由发动方在
                        # [1, max_x] 内自选；x 字段保留为上限值以便旧调用方读取。
                        "x": effective_x,
                        "x_free": bool(getattr(inst, "x_free", False)),
                        "max_x": max_x if getattr(inst, "x_free", False) else 0,
                        # 2026-10-09：min_x 字段随 X_MIN 装置一并移除（下限恒为 1）。
                        "wave_effective_x": wave_effective_x,
                        "requires_target": requires_target,
                        "target_options": legal_targets,
                        "target_submission": ("per_target" if effective_name == "波及"
                                             else ("single" if requires_target else "none")),
                        "wave_target_options": wave_target_options,
                        "trigger_spell_options": self.prepare_daowen_trigger_spells(monster),
                        "extra_choice_schema":self.daowen_extra_choice_schema(monster,effective_name,refs),
                        # 失忆代价：提交方须显式给出要永久失去的道纹（与玩家同契约）。
                        "forget_daowen": int(preview_calc.get("forget_daowen") or 0),
                        "forget_daowen_options": list(monster.dao_wen),
                    })
            # 选项呈现顺序：后天道纹在前、先天道纹在后（稳定排序，只改顺序不隐藏任何合法选项）。
            # 先天道纹人人出生自带，是基线能力；角色真正的构筑是后天道纹，应排在前面。
            daowen_options.sort(key=lambda o: o.get("resolves_as", o["name"]) in INNATE_DAOWEN)
            if not daowen_options:
                skipped.append({"actor_ref": actor_ref, "monster": monster.name,
                                "reason": "没有可支付的道纹"})
                continue
            actors.append({
                "actor_ref": actor_ref,
                "monster": monster.name,
                "daowen_options": daowen_options,
                # 只暴露实际适用的致死进度；怪物不再显示迷失倒计时。
                "lethal_counters": {k: list(v) for k, v in monster.lethal_counters().items()},
                "lethal_progress": monster.lethal_progress(),
            })
        return {"round": self.state.current_round, "actors": actors, "skipped": skipped}

    def _monster_can_pay_calc_cost(self, caster: Entity, calc: dict) -> bool:
        """怪物阶段候选预检与实际支付共用资源校验；血契额外支付不在此预检。

        2026-12-02：预检覆盖怪物阶段里**所有**自行付款的行动者（怪物、[造物]、对垒
        轮回者等），不再只看 entity_type=="怪物"。此前非怪物一律放行，prepare 会给
        法力 3 的胚兽公布 X=30 的【召唤】（法力 60），驱动方每次挑中都被 resolve 跳过
        （daowen_skipped），出手永远用不完、回合结算不到头（整局停在"map combat did
        not reach a legal battle end"）。先天【召唤】出生自带后，造物也会再召唤，这条
        路径必然被走到。实际结算用的是同一个 validate_numeric_cost，预检口径一致。
        """
        if caster is None:
            return True
        for key, resource in (
                ("cost_hp", "生命"), ("cost_blood_limit", "血限"),
                ("cost_mana_limit", "枯竭"), ("cost_mana_cap", "法限"),
                ("cost_mutation", "异变")):
            amount = int(calc.get(key, 0) or 0)
            if not amount:
                continue
            try:
                self.validate_numeric_cost(caster, resource, amount)
            except ValueError:
                return False
        if calc.get("forget_daowen", 0) > len(getattr(caster, "dao_wen", {}) or {}):
            return False
        # 出手代价（【聚能】2X 次；【召唤】1 次）：付不起就不公布，与玩家侧
        # available_actions 的候选上限同口径。
        action_cost = int(calc.get("action_cost", 1) or 0)
        if self.validate_action_budget(
                caster, action_cost, action_type="use_daowen", allow_zero=True):
            return False
        if calc.get("cost_type") == "消耗" and calc.get("cost", 0) > 0:
            try:
                self.validate_numeric_cost(caster, "法力", caster.mana_cost(calc["cost"]))
            except ValueError:
                return False
        # 第三节：属性点代价可透支。提交方已给出逐点选择（_monster_ap_overdraft）
        # 时缺口在支付点由 pay_daowen_attribute_point_cost 结算，预检不再拦截；
        # 已预付（_attribute_points_prepaid）同样跳过。假属性点代价本身不可
        # 透支——那部分仍由支付函数在扣款前校验，失败在支付点返回。
        if not calc.get("_monster_ap_overdraft") and not calc.get("_attribute_points_prepaid"):
            for key, resource in (("cost_real_attribute_points", "属性点"), ("cost_fake_attribute_points", "假属性点"),
                                  ("cost_attribute_points", "属性点")):
                amount = int(calc.get(key, 0) or 0)
                if amount:
                    try:
                        self.validate_numeric_cost(caster, resource, amount)
                    except ValueError:
                        return False
        return True

    # 面板不再写死 X，改由怪物 AI 在发动时自选，
    # 「上限只受法限或者代价限制」。试探上限时逐个 X 递增，取第一个付不起的 X 之前的值。
    # 代价随 X 单调递增（杀伐 X² 之类的超线性亦然），故首次失败即可停止，不必二分。
    _DAOWEN_X_PROBE_CAP = 30

    def _monster_max_daowen_x(self, monster: Entity, effective_name: str, target: Entity,
                              hard_cap: int | None = None) -> int:
        """求该道纹此刻可负担的最大 X。返回 0 表示连 X=1 都付不起（prepare 应过滤掉）。"""
        cap = hard_cap if hard_cap is not None else self._DAOWEN_X_PROBE_CAP
        cap = min(cap, self._monster_x_exchange_cap(monster, effective_name))
        best = 0
        # 探测从 X=1 起步（波及 X≥2 下限 repealed，X=1 合法，
        # X_MIN 装置已整套拔除；上限若连 X=1 都够不到则直接判不可发动）。
        x_floor = 1
        if cap < x_floor:
            return 0
        for x in range(x_floor, max(0, cap) + 1):
            try:
                calc = DaoWenEngine.resolve(effective_name, x, target=target, caster=monster)
            except ValueError:
                # X_LIMITS 之类的硬性上限（如【失忆】X≤当前道纹数量）会在此抛错
                break
            if not self._monster_can_pay_calc_cost(monster, calc):
                break
            # 异变是累加计数；怪物不受迷失生存线约束，仍保留通用试探封顶值。
            # 怪物阶段中的非怪物角色仍不得主动选择会触发迷失的 X。
            if calc.get("cost_type") == "异变" and monster.can_trigger_mutation_lost():
                headroom = (Entity.MUTATION_COLLAPSE_THRESHOLD
                            - getattr(monster, "mutation_count", 0))
                if calc.get("cost_mutation", 0) >= headroom:
                    break
            best = x
        return best

    @staticmethod
    def _monster_x_exchange_cap(monster: Entity, effective_name: str) -> int:
        """自主决策只换到法力满为止，不限制规则允许的 X。"""
        if effective_name != "聚能":
            return MonsterPhaseMixin._DAOWEN_X_PROBE_CAP
        space = max(0, int(monster.mana_limit) - int(monster.current_mana))
        if space <= 0:
            return 0
        per_x = max(1, math.ceil(int(monster.attribute_points_total) * 20 / 100))
        return max(1, math.ceil(space / per_x))

    def _resolve_monster_daowen_choice(
        self, monster: Entity, choice: dict, refs: dict[str, Entity], activated: set,
        prepared_option: dict,
    ) -> dict:
        name = choice.get("name", "")
        inst = monster.dao_wen.get(name)
        if inst is None or not inst.can_use():
            raise ValueError(f"{monster.name}不能发动道纹【{name}】")
        if name not in DaoWenEngine.list_all():
            raise ValueError(f"未知道纹【{name}】")
        rewritten_as = (self._resonance_rewrites.get(id(monster)) or {}).get(name)
        effective_name = rewritten_as or name
        if monster.innate_daowen_blocked_by_shufu(effective_name):
            return {"monster": monster.name, "daowen_skipped": name,
                    "resolves_as": effective_name,
                    "reason": f"{monster.name}受【束缚】影响，无法发动先天道纹【{effective_name}】"}
        requires_target = self._daowen_requires_target(effective_name)
        target_ref = choice.get("target_ref", "")
        if requires_target:
            if not target_ref:
                # 多目标提交（变形X等）没单写 target_ref 时取首个目标，与玩家侧一致。
                target_ref = next(
                    (entry.get("target_ref") for entry in (choice.get("targets") or [])
                     if isinstance(entry, dict) and entry.get("target_ref")), "")
            target = refs.get(target_ref)
            if target is None:
                raise ValueError(f"道纹【{effective_name}】必须提交合法target_ref")
            if target is not monster and not self.is_targetable(monster, target):
                raise ValueError(f"目标{target.name}当前不可被{monster.name}选中")
        else:
            if target_ref:
                raise ValueError(f"道纹【{effective_name}】不接受target_ref")
            target = monster

        target, tamper_rule = self.resolve_tampered_target(monster, target, effective_name, choice, refs)

        # 面板未写死 X（x_free）时，X 由发动方在提交里自选，
        # 「上限只受法限或者代价限制」——这里按 prepare 同一口径重新探一次上限并校验，
        # 防止提交方给出此刻已付不起的 X（资源在 prepare 之后可能已被消耗）。
        # 用户裁定（2026-12-25）：怪物与微光者一样有法限/血限，不再有
        # 「冷却代价类 X≤1」特例——冷却型同样走 x_free 探针/固定面板 X，
        # 冷却数额≤法限由 resolve 统一校验（B5）。
        if getattr(inst, "x_free", False):
            submitted_x = choice.get("x")
            # 提交方没有给 X 时**回退到可负担上限**而非报错。
            # sim/ 下有几十处怪物阶段驱动各自拼装提交字典，面板去掉 X 后它们
            # 不会凭空多出一个 x 字段；若此处硬报错，迁面板就等于让整个
            # 模拟器与手操流程当场跑不起来。回退保证"改面板不会改坏"，
            # 想要更精细取值的 AI 自行提交 x 即可（见 sim/duel_common.py）。
            # 只把"没有这个字段"当作未提交；负数/0 是明确的非法输入，必须拒绝，
            # 不能拿任何整数值当哨兵（否则 -1 会被静默当成"回退到上限"）。
            missing = submitted_x is None
            if not missing and (not isinstance(submitted_x, int)
                                or isinstance(submitted_x, bool)):
                raise ValueError(f"道纹【{name}】的x必须是整数")
            hard_cap = (len(prepared_option.get("wave_target_options", []))
                        if effective_name == "波及" else None)
            max_x = self._monster_max_daowen_x(monster, effective_name, target,
                                               hard_cap=hard_cap)
            if missing:                    # 提交方未给 X → 回退到上限
                effective_x = max_x
            elif not 1 <= submitted_x <= max_x:
                raise ValueError(
                    f"道纹【{name}】X={submitted_x}超出可负担范围1~{max_x}")
            else:
                effective_x = submitted_x
            if effective_x < 1:
                raise ValueError(f"道纹【{name}】此刻无可负担的X（上限{max_x}）")
        else:
            effective_x = inst.x_value

        freeze_choices = None
        if effective_name == "冰冻":
            effective_x, freeze_choices = self.prepare_bingdong(
                target, effective_x, choice.get("freeze_daowen"))
            if effective_x == 0:
                return {"monster": monster.name, "daowen_skipped": name,
                        "resolves_as": effective_name, "reason": "目标没有道纹，冰冻X自动降为0"}

        # 第三节：目标不足X时降X（与主动/法术路同一口径，支付前）。
        # 【波及】自由X已在上方按合法目标数封顶；固定X在此再降一次并同步
        # 已提交的targets，cap==0 → 跳过本次发动、零支付、不占出手。
        _x_cap = self._daowen_x_cap(effective_name, monster, target, choice)
        if _x_cap is not None and _x_cap < effective_x:
            if _x_cap == 0:
                return {"monster": monster.name, "daowen_skipped": name,
                        "resolves_as": effective_name,
                        "reason": f"目标不足，{effective_name}X自动降为0，不发动、不支付"}
            effective_x = _x_cap
            choice = self._truncate_daowen_selections(
                dict(choice, x=effective_x), effective_name, effective_x,
                monster, target, refs)

        # 【唯一】（2026-11-02 修复1）：准备阶段之后才被锁上时，本次视为发不动
        # （不付代价、不占出手），而不是让计算层抛异常。
        if monster.daowen_locked_by_unique(effective_name):
            return {"monster": monster.name, "daowen_skipped": name,
                    "resolves_as": effective_name,
                    "reason": f"【唯一】生效中：已经用过【{effective_name}】，本次无法发动"}
        # 先完成目标与效果参数的静态校验，再支付任何代价或改变激活状态。
        # 2026-12-09 裁定：【阴阳】每击伤害由施法者自选——怪物提交接口同样透传
        # hit_damages（非法分配在计算层抛错，由 resolve 的快照回滚保证零副作用）。
        if effective_name == "明灭":
            effective_x, picked = self.prepare_mingmie(monster, target, effective_x, choice.get("relic_names"))
            calc = DaoWenEngine.resolve(effective_name, effective_x, target=target, caster=monster,
                                        relic_names=picked)
        elif effective_name in ("重铸", "回炉"):
            item = self.prepare_durability_item(monster, target, effective_name, choice.get("item_name"))
            calc = DaoWenEngine.resolve(effective_name, effective_x, target=target, caster=monster,
                                        item_name=item.name)
        elif effective_name == "变形":
            calc = DaoWenEngine.resolve(effective_name, effective_x, target=target, caster=monster,
                                        identity=choice.get("identity") or "")
        elif effective_name == "召唤":
            calc = DaoWenEngine.resolve(effective_name, effective_x, target=target, caster=monster,
                                        creation_mana_limit=choice.get("creation_mana_limit", 0))
        elif (choice.get("hit_damages") is not None
              and DaoWenEngine.accepts_input(effective_name, "hit_damages")):
            calc = DaoWenEngine.resolve(
                effective_name, effective_x, target=target, caster=monster,
                hit_damages=choice.get("hit_damages"))
        else:
            calc = DaoWenEngine.resolve(effective_name, effective_x, target=target, caster=monster)
        # 失忆代价：由提交方在 daowen 里显式给出 forget_daowen（道纹名数组），
        # 与玩家侧同一契约；缺失即拒绝，引擎不按持有顺序代选。
        if int(calc.get("forget_daowen") or 0) > 0:
            try:
                calc["forget_daowen_names"] = self.resolve_forget_daowen(
                    monster, effective_name, int(calc["forget_daowen"]),
                    choice.get("forget_daowen"))
            except ValueError as exc:
                return {"monster": monster.name, "daowen_skipped": name,
                        "resolves_as": effective_name, "reason": str(exc),
                        "error": str(exc)}
        if effective_name == "冰冻":
            calc["freeze_daowen"] = freeze_choices
        if effective_name == "催化":
            self.prepare_catalysis(calc,monster,target,choice,refs)
        if effective_name == "回响":
            self.prepare_huixiang(calc, monster, target, choice, refs)
        if effective_name in {"流动", "遗忘"}:
            try:
                self.prepare_liudong_yiwang(effective_name, calc, monster, target, choice, refs)
            except ValueError as exc:
                if "自动降为0" in str(exc):
                    return {"monster": monster.name, "daowen_skipped": name,
                            "resolves_as": effective_name,
                            "reason": f"{effective_name}X自动降为0：目标没有有效持续状态"}
                raise
        # 第三节：属性点透支的提交契约——给出 attribute_point_choices 时
        # 预检放行额度缺口（逐点去向在支付点结算）；不给则维持付不起跳过。
        if choice.get("attribute_point_choices"):
            calc["_monster_ap_overdraft"] = True
        # 动态代价校验：残韵改写/状态变化后怪物可能付不起代价；
        # 本次视为无法发动并跳过，不硬报错、不占出手。
        if not self._monster_can_pay_calc_cost(monster, calc):
            return {"monster": monster.name, "daowen_skipped": name,
                    "resolves_as": effective_name, "reason": "无法支付代价"}
        if effective_name == "招魂":
            # 怪物施法者按自身决策选择X个本场死亡角色；未提交名单时取最近死亡的X个。
            corpses = list(self.state.dead_monsters)
            count = int(calc.get("revive_count", calc.get("x", 1)))
            if len(corpses) < count:
                return {"monster": monster.name, "daowen_skipped": name,
                        "resolves_as": effective_name,
                        "reason": f"本场已死亡角色不足{count}个"}
            selected = choice.get("revive_character_names")
            if selected is None:
                legacy_name = str(choice.get("revive_monster") or "")
                selected = [legacy_name] if legacy_name else []
            if selected:
                if (not isinstance(selected, list) or len(selected) != count
                        or len(set(selected)) != count):
                    raise ValueError(f"【招魂】必须选择{count}个不同的已死亡角色")
                by_name = {e.name: e for e in corpses}
                missing = [n for n in selected if n not in by_name]
                if missing:
                    raise ValueError(f"【招魂】没有这些已死亡角色：{missing}")
                chosen = [by_name[n] for n in selected]
            else:
                chosen = corpses[-count:]
            calc["revive_character_ids"] = [str(e.runtime_id) for e in chosen]
        if effective_name == "豪夺":
            # 2026-11-01：目标没有可夺遗物 → 本次发不动（不付5X属性点，不占出手）。
            # 2026-11-07：候选扩为遗物/消耗品，怪物代选第一件并带种类。
            pool = self._item_steal_candidates(target)
            names = [n for _k, n in pool]
            if not pool:
                return {"monster": monster.name, "daowen_skipped": name,
                        "resolves_as": effective_name,
                        "reason": f"{getattr(target, 'name', '目标')}没有可夺取的遗物或消耗品"}
            wanted = str(choice.get("relic_name") or "")
            if wanted and wanted not in names:
                raise ValueError(f"【豪夺】目标没有可夺取的遗物或消耗品「{wanted}」，可选 {names}")
            if wanted:
                calc["haoduo_relic_name"] = wanted
                calc["haoduo_item_kind"] = next(k for k, n in pool if n == wanted)
            else:
                calc["haoduo_item_kind"], calc["haoduo_relic_name"] = pool[0]
        # 怪物支付法力（旧条文"不支付法力"已废止）。
        # 付不起的情况已由上一闸门挡掉，这里只做实际支付。
        wave_target_choices: list[Entity] = []
        bianxing_identities: dict[str, str] = {}
        if effective_name == "波及":
            # 波及X：选择X个[目标]建立/解除波及效果（持续∞）。
            submitted_targets = choice.get("targets")
            # DM裁定2026-08-23自适应降X：以prepare快照的wave_effective_x为准，
            # 但结算时刻合法目标进一步减少时再按第三节降X后的 effective_x 收口。
            mark_count = min(int(prepared_option.get("wave_effective_x")
                                 or calc.get("mark_targets", effective_x)),
                             int(calc.get("mark_targets", effective_x) or effective_x))
            if not isinstance(submitted_targets, list) or len(submitted_targets) != mark_count:
                raise ValueError(f"道纹【波及】必须为{mark_count}个目标显式提交targets")
            expected_refs = {
                option.get("ref") for option in prepared_option.get("wave_target_options", [])
            }
            received: set[str] = set()
            for entry in submitted_targets:
                if not isinstance(entry, dict) or not isinstance(entry.get("target_ref"), str):
                    raise ValueError("波及targets每项必须包含target_ref")
                if "dodge" in entry:
                    raise ValueError("【闪避】已废止；波及targets只提交target_ref")
                ref = entry["target_ref"]
                if ref in received or ref not in expected_refs:
                    raise ValueError("波及targets必须覆盖X个不重复的合法目标")
                received.add(ref)
            for entry in submitted_targets:
                entity = refs.get(entry["target_ref"])
                if entity is None or not entity.is_alive or entity is monster:
                    raise ValueError("prepare中的波及目标已失效，请重新prepare_monster_phase")
                wave_target_choices.append(entity)
            if "dodge" in choice or "dodge_targets" in choice:
                raise ValueError("【闪避】已废止；波及只提交targets")
        elif effective_name == "变形" and choice.get("targets"):
            # 变形X：怪物与玩家同一契约——提交X个目标，每个目标各写一个种族（可含自己）。
            submitted_targets = choice.get("targets")
            if not isinstance(submitted_targets, list) or len(submitted_targets) != effective_x:
                raise ValueError(f"道纹【变形】必须为{effective_x}个目标显式提交targets")
            received: set[str] = set()
            for entry in submitted_targets:
                if not isinstance(entry, dict) or not isinstance(entry.get("target_ref"), str):
                    raise ValueError("变形targets每项必须包含target_ref与identity")
                entity = refs.get(entry["target_ref"])
                if entity is None or not entity.is_alive:
                    raise ValueError("prepare中的变形目标已失效，请重新prepare_monster_phase")
                if entity is not monster and not self.is_targetable(monster, entity):
                    raise ValueError(f"{entity.name}当前不可被选中")
                if entry["target_ref"] in received:
                    raise ValueError("变形targets不得重复")
                received.add(entry["target_ref"])
                try:
                    bianxing_identities[str(entity.runtime_id)] = resolve_race(
                        entry.get("identity") or "")
                except ValueError as exc:
                    raise ValueError(f"变形目标{entity.name}：{exc}")
                wave_target_choices.append(entity)
            calc["identities"] = bianxing_identities
        else:
            if choice.get("targets") not in (None, []):
                raise ValueError(f"道纹【{effective_name}】不接受targets")
            if "dodge" in choice or "dodge_targets" in choice:
                raise ValueError("【闪避】已废止；道纹提交中不得包含dodge字段")

        trigger_choices = choice.get("trigger_spell_choices", {})
        selection_sequence = self.begin_selection_sequence(
            monster, source=f"monster-daowen:{effective_name}")
        selection_results: list[dict] = []
        trigger_state = {"resolved": False, "logs": [], "interrupted": False}

        def _after_actual_selection(selected_target, event):
            selection_results.append(event)
            if not event.get("selection_occurred") or trigger_state["resolved"]:
                return True
            trigger_state["resolved"] = True
            # The static schema was prepared before resolution. Re-check candidates
            # against this exact selection event and its selection-time 【必中】 snapshot.
            self.validate_daowen_trigger_spells(
                monster, trigger_choices, refs, selection_sequence=selection_sequence,
                selection_result=event)
            trigger_state["logs"] = self.resolve_daowen_trigger_spells(
                monster, trigger_choices, refs, selection_sequence=selection_sequence,
                selection_result=event)
            if (not monster.is_alive or self.state.is_sealed_away(monster)
                    or monster.is_departed):
                trigger_state["interrupted"] = True
                return False
            return True

        primary_selection = None
        wave_selections: list[tuple[Entity, dict]] = []
        if effective_name in ("波及", "变形") and wave_target_choices:
            for selected_target in wave_target_choices:
                event = self.resolve_selection(
                    monster, selected_target, selection_sequence=selection_sequence,
                    source=f"monster-daowen:{effective_name}")
                wave_selections.append((selected_target, event))
                if not _after_actual_selection(selected_target, event):
                    return {"monster": monster.name, "interrupted_by_spell": True,
                            "trigger_spell_logs": list(trigger_state["logs"]),
                            "selection_results": [dict(result) for result in selection_results]}
                if (not event["selected"] and event.get("shelter") is None):
                    # 行动者中途死亡/离场（如千荆甲反噬，第2批§3）→ 中断返回，不抛错回滚。
                    if event.get("blocked_by") == "actor_unavailable":
                        return {"monster": monster.name, "interrupted_by_spell": True,
                                "trigger_spell_logs": list(trigger_state["logs"]),
                                "selection_results": [dict(result) for result in selection_results]}
                    raise ValueError(f"{selected_target.name}当前不可被选中")
        elif requires_target and not selection_is_per_hit(effective_name):
            primary_selection = self.resolve_selection(
                monster, target, selection_sequence=selection_sequence,
                source=f"monster-daowen:{effective_name}")
            if not _after_actual_selection(target, primary_selection):
                return {"monster": monster.name, "interrupted_by_spell": True,
                        "trigger_spell_logs": list(trigger_state["logs"]),
                        "selection_results": [dict(result) for result in selection_results]}
            if (not primary_selection["selected"]
                    and primary_selection.get("shelter") is None):
                # 行动者中途死亡/离场（如千荆甲反噬，第2批§3）→ 中断返回，不抛错回滚。
                if primary_selection.get("blocked_by") == "actor_unavailable":
                    return {"monster": monster.name, "interrupted_by_spell": True,
                            "trigger_spell_logs": list(trigger_state["logs"]),
                            "selection_results": [dict(result) for result in selection_results]}
                raise ValueError(f"{target.name}当前不可被选中")

        trigger_logs = list(trigger_state["logs"])
        if trigger_state["interrupted"]:
            return {"monster": monster.name, "interrupted_by_spell": True,
                    "trigger_spell_logs": trigger_logs,
                    "selection_results": [dict(result) for result in selection_results]}
        if not self._monster_can_pay_calc_cost(monster,calc):
            return {"monster":monster.name,"daowen_skipped":name,"reason":"反应后无法支付代价",
                    "trigger_spell_logs":trigger_logs}
        if calc.get("cost_type")=="消耗" and calc.get("cost",0)>0:
            _mana_paid, mana_error = self.pay_daowen_mana(monster, calc, target)
            if mana_error:
                return {"monster": monster.name, "daowen_skipped": name,
                        "reason": mana_error, "trigger_spell_logs": trigger_logs}

        # 生命支付可能触发救赎并使全场出手加成失效，不能事后倒查已经成交的预算。
        # 出手记账按条文（2026-12-02 用户裁定，任何角色同口径）：calc["action_cost"]
        # 给出本次发动占用几次出手——【聚能】2X、【召唤】1；没有该键的道纹仍是 1 次。
        # prepare 探测与反应后预检（_monster_can_pay_calc_cost）已按同一口径过滤，
        # 这里再守一次预算，超付即整次提交回滚。
        action_cost = max(0, int(calc.get("action_cost", 1) or 0))
        budget_error = self.consume_action_budget(
            monster, action_cost, action_label=f"【{name}X={effective_x}】",
            action_type="use_daowen", apply_longxi=False, allow_zero=True)
        if budget_error:
            raise ValueError(budget_error["error"])
        # 残韵改写只替换本次结算：不支付源道纹代价，也不将源道纹记为已激活。
        if rewritten_as:
            consumed = self.consume_resonance_rewrite(monster, name)
            if consumed != rewritten_as:
                raise ValueError("残韵改写已变化，请重新prepare_monster_phase")
        else:
            # 属性点类代价与法术单步同一支付（先假后真、缺口逐点透支面板/负债），
            # 顺序在法力与出手之后、数值代价之前；已预付的由 calc 标记，
            # 效果层不再重复扣（见 pay_daowen_attribute_point_cost）。
            if (int(calc.get("cost_real_attribute_points", 0) or 0)
                    or int(calc.get("cost_fake_attribute_points", 0) or 0)
                    or int(calc.get("cost_attribute_points", 0) or 0)):
                shard_error = self.pay_daowen_attribute_point_cost(
                    monster, effective_name, calc, effective_x,
                    attribute_point_choices=choice.get("attribute_point_choices"))
                if shard_error:
                    return {"monster": monster.name, "daowen_skipped": name,
                            "resolves_as": effective_name, "reason": shard_error,
                            "trigger_spell_logs": trigger_logs,
                            "selection_results": [dict(r) for r in selection_results]}
                if calc.get("_debt_result") and (monster.is_departed or not monster.is_alive):
                    return {"monster": monster.name, "daowen_skipped": name,
                            "resolves_as": effective_name,
                            "reason": "支付属性点时跌破负债上限被还债吞噬",
                            "trigger_spell_logs": trigger_logs,
                            "selection_results": [dict(r) for r in selection_results],
                            "debt_result": calc["_debt_result"]}
            # 数值代价先付（异变/生命/血限/法限/属性点…），与效果是否命中无关：
            # 效果层随后经 pay_daowen_numeric_cost 再走一次时按 calc 幂等，不会重复扣费。
            payment = self.pay_daowen_numeric_cost(effective_name, calc, monster)
            # 只有异变代价会把怪物推向【救赎】：付完立刻查一次，
            # 查中即中止本次效果（代价先付、效果不落地）。其它代价不新增检查点。
            if payment and payment.get("cost_type") == "异变":
                redemption = self._monster_post_payment_redemption(
                    monster, name, effective_x, effective_name, trigger_logs)
                if redemption:
                    redemption["selection_results"] = [
                        dict(event) for event in selection_results]
                    return redemption
        if not rewritten_as:
            activated.add(name)
            self._monster_round_used(monster).add(name)
            # 道纹递增（升级）机制已废止。X 恒为面板/借用时写定的值，
            # 重复发动按同一 X 计费，不再随发动次数累加。
        monster.mark_daowen_used(effective_name)
        self.consume_tamper(monster,tamper_rule)
        self.pay_daowen_cooldown(effective_name,calc,monster)
        aoe_targets_override = None
        selection = None
        if effective_name == "波及":
            # 波及X：按显式提交逐目标建立/解除波及标记（持续∞，[战终]清除）。
            wave_marked: list[str] = []
            wave_unmarked: list[str] = []
            for entity, selection in wave_selections:
                if not selection["selected"]:
                    if selection.get("shelter") is not None:
                        continue
                    raise ValueError(f"{entity.name}当前不可被选中")
                marked = self._toggle_wave_mark(entity, monster, activation_x=effective_x)
                (wave_marked if marked else wave_unmarked).append(entity.name)
            execution = self.apply_daowen_effect(effective_name, calc, monster, target)
            execution["wave_marked"] = wave_marked
            execution["wave_unmarked"] = wave_unmarked
            return {"monster": monster.name, "daowen_activated": name, "x": effective_x,
                    "resolves_as": effective_name, "resonance_rewrite": bool(rewritten_as),
                    "target": target.name, "execution": execution,
                    "trigger_spell_logs": trigger_logs,
                    "selection_results": [dict(event) for event in selection_results]}
        elif effective_name == "变形":
            aoe_targets_override = [entity for entity, event in wave_selections
                                    if event.get("selected")]
            if not aoe_targets_override:
                return {"monster": monster.name, "daowen_activated": name, "x": effective_x,
                        "resolves_as": effective_name,
                        "execution": {"effects": [], "shelter": "全部目标被庇护"},
                        "trigger_spell_logs": trigger_logs,
                        "selection_results": [dict(event) for event in selection_results]}
        elif requires_target:
            selection = primary_selection
            if selection is not None and not selection["selected"]:
                if selection.get("shelter") is not None:
                    return {"monster": monster.name, "daowen_activated": name,
                            "resolves_as": effective_name, "target": target.name,
                            "shelter": selection["shelter"],
                            "execution": {"effects": [], "shelter": selection["shelter"]},
                            "trigger_spell_logs": trigger_logs,
                            "selection_results": [dict(event) for event in selection_results]}
                raise ValueError(f"{target.name}当前不可被选中")
        execution = self.apply_daowen_effect(
            effective_name, calc, monster, target,
            aoe_targets_override=aoe_targets_override,
            selection_sequence=selection_sequence,
            on_selection=(_after_actual_selection
                          if selection_is_per_hit(effective_name) else None),
        )
        if trigger_state["interrupted"]:
            return {"monster": monster.name, "interrupted_by_spell": True,
                    "trigger_spell_logs": list(trigger_state["logs"]),
                    "selection_results": [dict(event) for event in selection_results]}
        return {"monster": monster.name, "daowen_activated": name, "x": effective_x,
                "resolves_as": effective_name, "resonance_rewrite": bool(rewritten_as),
                "target": target.name, "execution": execution,
                "trigger_spell_logs": trigger_logs,
                "selection_results": [dict(event) for event in selection_results]}

    def _monster_post_payment_redemption(self, monster: Entity, name: str,
                                         effective_x: int, effective_name: str,
                                         trigger_logs: list) -> Optional[dict]:
        """付出**异变**代价后、效果尚未结算时做一次救赎检查。

        只有异变会把怪物推向救赎条件，因此只在异变代价付完这一刻查（与轮回者无关的
        生命损失不再被当成额外检查点）。查中即中止本次效果：
        代价先付、效果不落地——与中断法则同精神；条件本身只由 check_redemption 判定。
        """
        redemption = self.check_redemption(monster)
        if not redemption:
            return None
        return {"monster": monster.name, "daowen_activated": name,
                "x": effective_x, "resolves_as": effective_name,
                "interrupted_by_redemption": True, "redemption": redemption,
                "trigger_spell_logs": trigger_logs}

    def _validate_monster_daowen_schema(
        self, monster: Entity, choice: dict, refs: dict[str, Entity],
        prepared_option: dict, pending_shouyedeng: int = 0,
    ) -> None:
        """道纹选择的静态 schema 校验（零副作用）。

        只校验与执行状态无关的结构/引用；依赖执行后状态的数值留给执行阶段
        动态校验 + 快照回滚兜底，避免把"道纹执行会改变的状态"提前固化。
        """
        name = choice.get("name", "")
        inst = monster.dao_wen.get(name)
        if inst is None or not inst.can_use():
            raise ValueError(f"{monster.name}不能发动道纹【{name}】")
        if name not in DaoWenEngine.list_all():
            raise ValueError(f"未知道纹【{name}】")
        rewritten_as = (self._resonance_rewrites.get(id(monster)) or {}).get(name)
        effective_name = rewritten_as or name
        if monster.innate_daowen_blocked_by_shufu(effective_name):
            raise ValueError(f"{monster.name}受【束缚】影响，无法发动先天道纹【{effective_name}】")
        requires_target = self._daowen_requires_target(effective_name)
        target_ref = choice.get("target_ref", "")
        if requires_target:
            target = refs.get(target_ref)
            if target is None:
                raise ValueError(f"道纹【{effective_name}】必须提交合法target_ref")
            if target is not monster and not self.is_targetable(monster, target):
                raise ValueError(f"目标{target.name}当前不可被{monster.name}选中")
        else:
            if target_ref:
                raise ValueError(f"道纹【{effective_name}】不接受target_ref")
            target = monster

        target, _ = self.resolve_tampered_target(monster, target, effective_name, choice, refs)
        if effective_name == "冰冻":
            # 与执行阶段 _resolve_monster_daowen_choice 同一 X 口径校验选择数：
            # x_free 取提交 X（缺省回退可负担上限），固定面板取面板 X。
            # 用户裁定（2026-12-25）废止「怪物冷却型固定X=1」；目标0种时
            # prepare 不会给出该选项。
            if getattr(inst, "x_free", False):
                preview_x = choice.get("x")
                if preview_x is None:
                    preview_x = self._monster_max_daowen_x(monster, effective_name, target)
            else:
                preview_x = inst.x_value
            self.prepare_bingdong(target, preview_x, choice.get("freeze_daowen"))
        if "dodge" in choice or "dodge_targets" in choice:
            raise ValueError("【闪避】已废止；道纹提交中不得包含dodge字段")
        if effective_name == "波及":
            submitted_targets = choice.get("targets")
            # DM裁定2026-08-23自适应降X：与执行阶段同一口径（prepare快照）。
            mark_count = int(prepared_option.get("wave_effective_x") or inst.x_value)
            if not isinstance(submitted_targets, list) or len(submitted_targets) != mark_count:
                raise ValueError(f"道纹【波及】必须为{mark_count}个目标显式提交targets")
            expected_refs = {
                t_opt.get("ref") for t_opt in prepared_option.get("wave_target_options", [])
            }
            received: set[str] = set()
            for entry in submitted_targets:
                if not isinstance(entry, dict) or not isinstance(entry.get("target_ref"), str):
                    raise ValueError("波及targets每项必须包含target_ref")
                if "dodge" in entry:
                    raise ValueError("【闪避】已废止；波及targets只提交target_ref")
                ref = entry["target_ref"]
                if ref in received or ref not in expected_refs:
                    raise ValueError("波及targets必须提交X个不重复的合法目标")
                received.add(ref)
        elif choice.get("targets") not in (None, []):
            raise ValueError(f"道纹【{effective_name}】不接受targets")

        trigger_choices = choice.get("trigger_spell_choices", {})
        # 目标响应在实际合法选择后才判定；此处只校验外层形状，不能按名义目标
        # 预先要求一个已被【必中】封锁的角色提交主动响应。
        if requires_target:
            if trigger_choices is not None and not isinstance(trigger_choices, dict):
                raise ValueError("trigger_spell_choices必须是对象")
        elif trigger_choices not in ({}, None):
            raise ValueError("未发生目标选择时，trigger_spell_choices必须为空")

    def _check_monster_daowen_object(
        self, monster, dao_choice: dict, expected_actor: dict, refs: dict,
        pending_shouyedeng: int = 0, *, label: str = "daowen",
    ) -> None:
        """校验一个 daowen 提交对象（第一发与第二发道纹共用同一套静态校验）。"""
        options = {o["name"] for o in expected_actor["daowen_options"]}
        if dao_choice.get("name") not in options:
            raise ValueError(f"{monster.name}提交的道纹不在prepare合法选项中（{label}）")
        prepared_option = next(
            option for option in expected_actor["daowen_options"]
            if option["name"] == dao_choice["name"]
        )
        if (prepared_option["requires_target"]
                and dao_choice.get("target_ref") not in {
                    target["ref"] for target in prepared_option["target_options"]
                }):
            raise ValueError(f"{monster.name}提交的道纹目标不在prepare合法选项中（{label}）")
        self._validate_monster_daowen_schema(
            monster, dao_choice, refs, prepared_option,
            pending_shouyedeng=pending_shouyedeng,
        )

    def _validate_monster_phase_static(
        self, submitted: dict[str, dict], prepared: dict,
    ) -> None:
        """怪物阶段道纹提交的静态 schema 校验（零副作用）。"""
        expected = {actor["actor_ref"]: actor for actor in prepared["actors"]}
        refs = self._combat_entity_refs()
        pending_shouyedeng = 0
        for actor_ref, choice in submitted.items():
            monster = refs.get(actor_ref)
            if monster is None or not monster.is_alive:
                continue
            expected_actor = expected[actor_ref]
            if "attack_actions" in choice:
                raise ValueError("独立普攻入口已删除；提交中不得包含attack_actions")
            if choice.get("daowen_2") is not None:
                raise ValueError(f"{monster.name}每次只能提交1个道纹，不接受daowen_2")
            budget = self.single_round_action_count(monster)
            if monster.actions_used_this_round >= budget:
                raise ValueError(f"{monster.name}本回合的出手已经用完（{budget}）")
            dao_choice = choice.get("daowen")
            if not isinstance(dao_choice, dict):
                raise ValueError(f"{monster.name}必须提交一个合法道纹行动")
            self._check_monster_daowen_object(
                monster, dao_choice, expected_actor, refs,
                pending_shouyedeng=pending_shouyedeng,
            )

    def _monster_phase_snapshot(self) -> dict:
        """怪物阶段执行前快照：state（含实体/事件流/属性点/消耗品）+ 引擎侧怪物状态。"""
        import copy
        return {
            "state": copy.deepcopy(self.state),
            "activated": copy.deepcopy(self._monster_activated),
            "round_used": copy.deepcopy(self._monster_daowen_round_used),
            "rewrites": copy.deepcopy(self._resonance_rewrites),
            "dice": copy.deepcopy(self.dice),
            "split_spawned": getattr(self, "_split_clones_spawned", 0),
        }

    def _monster_phase_restore(self, snap: dict) -> None:
        """恢复执行前快照：任何非法 resolve 输入/执行中异常都不得留下战斗副作用。

        原地恢复 self.state 的内容（保持 combat.state 与 api 层 engine.state 是
        同一对象引用），并把实体/列表替换为快照副本——外部代码在失败后应重新
        从 state 读取实体，不得继续使用失败前的旧引用。
        """
        state = self.state
        restored = snap["state"]
        state.__dict__.clear()
        state.__dict__.update(restored.__dict__)
        self._monster_activated = snap["activated"]
        self._monster_daowen_round_used = snap["round_used"]
        self._resonance_rewrites = snap["rewrites"]
        self.dice = snap["dice"]
        self._split_clones_spawned = snap["split_spawned"]

    def resolve_monster_phase(self, choices: list[dict], prepared: dict,
                              *, submitter_ref: str = "") -> list[dict]:
        """怪物阶段的公开入口（开帧后转实现体 `_resolve_monster_phase_impl`）。

        submitter_ref 只标识选中目标的决定者。
        """
        with resolution_frame(self, KIND_EFFECT, "怪物阶段"):
            return self._resolve_monster_phase_impl(choices, prepared,
                                                    submitter_ref=submitter_ref)

    def _resolve_monster_phase_impl(self, choices: list[dict], prepared: dict,
                                    *, submitter_ref: str = "") -> list[dict]:
        """严格按传入的prepare快照验证并结算；任何非法输入由API事务整体回滚。"""
        if not isinstance(choices, list):
            raise ValueError("choices必须是列表")
        if not isinstance(prepared, dict) or not isinstance(prepared.get("actors"), list):
            raise ValueError("prepared必须是prepare_monster_phase返回的合法快照")
        expected = {actor["actor_ref"]: actor for actor in prepared["actors"]}
        submitted: dict[str, dict] = {}
        for choice in choices:
            if not isinstance(choice, dict):
                raise ValueError("每个怪物选择必须是对象")
            ref = choice.get("actor_ref", "")
            if ref in submitted:
                raise ValueError(f"重复提交怪物选择: {ref}")
            submitted[ref] = choice
        # 兼容逐个actor交替提交，也允许网页/批处理一次提交完整快照：
        # 多actor部分提交会使同一批次边界含糊，拒绝并由同token修正重交。
        refs = set(submitted)
        expected_refs = set(expected)
        complete_batch = refs == expected_refs
        one_actor = len(refs) == 1 and not (refs - expected_refs)
        if not complete_batch and not one_actor:
            missing = sorted(expected_refs - refs)
            extra = sorted(refs - expected_refs)
            raise ValueError(
                "choices必须提交一个actor的单一行动，或与prepare返回的actors一一对应提交完整批次；"
                f"缺少{missing}，多余{extra}")
        # 事务一致性（2026-08-19）：先完成全部静态 schema 校验（零副作用），
        # 再执行任何龙息/守夜灯/道纹。依赖执行后状态的动态校验
        # （目标资格、存活与支付能力）在执行阶段进行，失败即快照回滚，
        # 保证"任何非法 resolve 输入不得留下任何战斗副作用"。
        self._validate_monster_phase_static(submitted, prepared)
        snapshot = self._monster_phase_snapshot()
        try:
            return self._execute_monster_phase(submitted, prepared, expected,
                                               submitter_ref=submitter_ref)
        except Exception:
            self._monster_phase_restore(snapshot)
            raise

    def _execute_monster_phase(
        self, submitted: dict[str, dict], prepared: dict, expected: dict[str, dict],
        *, submitter_ref: str = "",
    ) -> list[dict]:
        """校验全部通过后的怪物阶段执行（原 resolve_monster_phase 执行体，语义不变）。"""
        refs = self._combat_entity_refs()
        from ..spell_execution import battlefield_fingerprint
        results: list[dict] = []
        # 守夜灯：改为[回始]授予且不再清空，
        # 故怪物阶段不再有「[敌回始]授予 / [敌回终]清空」这一对动作。
        # 2026-10-03：【爆裂】删除后不再有敌回终专属递减拍（_tick_baolie 已移除）。
        results.extend(prepared["skipped"])
        for actor_ref in submitted:  # 按prepare快照顺序结算本批次全部actor
            monster = refs.get(actor_ref)
            if monster is None or not monster.is_alive:
                continue
            activity_before = battlefield_fingerprint(self, exclude_mediocrity=True)
            try:
                choice = submitted[actor_ref]
                breath = self.apply_opposing_longxi(monster)
                if breath:
                    results.append({"monster": monster.name, **breath})
                    if not monster.is_alive:
                        continue
                activated = self._monster_activated.setdefault(id(monster), set())
                dao_choice = choice["daowen"]
                if choice.get("daowen_2") is not None:
                    raise ValueError(f"{monster.name}每次只能提交1个道纹，不接受daowen_2")
                prepared_option = next(
                    option for option in expected[actor_ref]["daowen_options"]
                    if option["name"] == dao_choice["name"]
                )
                name = prepared_option.get("resolves_as") or dao_choice["name"]
                selected_x = dao_choice.get("x") if prepared_option.get("x_free") else None
                if selected_x is not None and (type(selected_x) is not int):
                    raise ValueError(f"道纹【{name}】的x必须是整数")
                # 公共选择契约：波及/共罪按实际提交的目标数计划，计划数不得少于
                # 实际选中数（少计划会让第2..N次选中绕过【操纵】控制者校验）。
                submitted_wave = dao_choice.get("targets")
                wave_target_count = (len(submitted_wave)
                                     if isinstance(submitted_wave, list) and submitted_wave
                                     else None)
                selections = self.plan_selections(monster, self.selection_count(
                    name, selected_x or prepared_option["x"], prepared_option.get("requires_target")
                    or name in ("共罪", "波及"), target_count=wave_target_count),
                    {"controller_ref": submitter_ref, **dao_choice})
                dao_result = self._resolve_monster_daowen_choice(
                    monster, dao_choice, refs, activated, prepared_option,
                )
                if dao_result.get("daowen_activated") and not dao_result.get("interrupted_by_spell"):
                    self.commit_selections(monster, selections)
                dao_cast = bool(dao_result.get("daowen_activated"))
                results.append(dao_result)
                if not monster.is_alive or self.is_redemption_pending(monster):
                    continue
                # 被跳过（付不起）或被反应法术打断的道纹没有在结算内扣出手，
                # 仍按一次尝试记账，避免同一候选被反复提交导致回合无法推进。
                # 成功发动的出手由道纹规则按自身代价结算。
                # 记账须为「再消耗一次尝试」而非 max(used, 1)：预算≥2 的怪物
                # 若反复提交失败选项（如无目标可言的【招魂】），max 只会停在 1，
                # 永远达不到预算上限，怪物阶段将无法推进（2026-12-24 修复）。
                if not dao_cast:
                    monster.actions_used_this_round += 1
            finally:
                if battlefield_fingerprint(self, exclude_mediocrity=True) != activity_before:
                    monster.net_change_this_round = True
        # Only after all submitted daowen actions: automatic items cannot invalidate
        # their explicit target/budget snapshots. Still inside the transaction.
        from ..npc_consumables import AUTONOMOUS_SUBMITTER, auto_use_consumables
        for actor_ref in submitted:
            actor = refs.get(actor_ref)
            before_auto = battlefield_fingerprint(self, exclude_mediocrity=True)
            results.extend(auto_use_consumables(self, actor,
                                                submitter_ref=AUTONOMOUS_SUBMITTER))
            if (actor is not None
                    and battlefield_fingerprint(self, exclude_mediocrity=True) != before_auto):
                actor.net_change_this_round = True
        return results

