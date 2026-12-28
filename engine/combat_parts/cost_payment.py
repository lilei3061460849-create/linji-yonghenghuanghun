"""CombatEngine 分片：属性点/必中/共罪、数值代价校验与分摊（均摊/波次/塌缩）、pay_numeric_cost、
生命支付、龙心抵消、连心银行；含类级常量 SHAREABLE_NUMERIC_COSTS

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
                     EffectPolarity, CostType, RESOURCE_TYPES,
                     SPECIAL_COST_TYPES, LEGACY_COST_ALIASES, normalize_payment_type)
from ..dm_rulings import Interrupt
from ..combat_events import CombatEvent, CombatEventType, register_combat_event_observer
from ..combat_hooks import CombatHookManager
from ..effect_context import EffectContext, context_only, make_context, normalize_context
from ..mechanisms import MECHANISMS, Phase, TriggerBus, TriggerContext
from ..personality import remove_personality
from ..resolution import KIND_COST, note_delta, resolution_frame
from ..models import (MONSTER_MANA_RELIC, consume_holder_passive_durability,
                      swap_innate_relics)
from .daowen_effect_registry import selection_is_per_hit


class CostPaymentMixin:
    # ============ 【操纵】：接下来X次选中的目标由施法者决定 ============

    def caozuo_status_of(self, entity: Entity):
        """返回该实体身上仍生效的【操纵】状态（方法名沿用旧名 caozuo_*）。

        可以同时存在多条（不同施法者先后施加）：按施加顺序排在前面的一条生效，
        剩余条数作为后续投入保留在状态列表里，不覆盖、不合并——与【篡改】多条并存
        时的取值口径一致。
        """
        return next((s for s in entity.get_status_effects("操纵") if not s.is_expired), None)

    def caozuo_controller_ref(self, entity: Entity) -> str:
        """该实体下次选中的目标选择权由谁持有；空串＝由它本人选择。"""
        status = self.caozuo_status_of(entity)
        if status is None:
            return ""
        return str(getattr(status, "controller_runtime_id", "")
                   or (status.effect_data or {}).get("caster_ref") or "")

    def _controller_identity(self, submitted: str) -> str:
        """把提交者写法统一成稳定身份 runtime_id（认引用名，也认 runtime_id）。"""
        if not submitted:
            return ""
        entity = self._combat_entity_refs().get(submitted)
        if entity is not None:
            return str(entity.runtime_id)
        return submitted

    def caozuo_controller_of(self, entity: Entity) -> Optional[Entity]:
        """【操纵】控制者实体；控制者已离场（死亡/暂离）时返回 None。"""
        ref = self.caozuo_controller_ref(entity)
        if not ref:
            return None
        for entity_candidate in self._combat_entity_refs().values():
            if str(entity_candidate.runtime_id) == ref:
                return entity_candidate
        return None

    def caozuo_consumes_use(self, entity: Entity, status) -> None:
        """消耗 1 次【操纵】名额；名额归零时移除状态。"""
        remaining = int(status.effect_data.get("remaining_uses", 1) or 0) - 1
        if remaining <= 0:
            if status in entity.status_effects:
                entity.status_effects.remove(status)
            return
        status.effect_data["remaining_uses"] = remaining
        status.value = remaining

    @staticmethod
    def selection_count(name: str, x: int, has_target: bool, *, target_count: int | None = None) -> int:
        """按实际选中单位计数：显式目标数优先；阴阳按击数；其余单体一次。"""
        if not has_target or x <= 0:
            return 0
        if isinstance(target_count, int) and target_count > 0:
            return target_count
        return x if selection_is_per_hit(name) else 1

    def plan_selections(self, entity: Entity, count: int, payload: dict):
        """仅校验目标的选择者。先快照，成功选中后再扣，避免吃掉本次新加的状态。"""
        plan = []
        if count <= 0:
            return plan
        selectors = payload.get("controller_refs")
        if selectors is not None and not isinstance(selectors, list):
            raise ValueError("controller_refs 必须按选中顺序提交列表")
        live = {str(e.runtime_id): e for e in self._combat_entity_refs().values()}
        for status in entity.get_status_effects("操纵"):
            if status.is_expired:
                continue
            owner = str(status.controller_runtime_id or status.effect_data.get("caster_ref", ""))
            if owner not in live:
                entity.status_effects.remove(status)
                continue
            uses = min(count - len(plan), int(status.effect_data.get("remaining_uses", status.value)))
            for _ in range(uses):
                selector = payload.get("controller_ref") or entity.runtime_id
                if selectors is not None:
                    selector = selectors[len(plan)] if len(plan) < len(selectors) else ""
                if self._controller_identity(str(selector)) != owner:
                    raise ValueError(f"【操纵】第{len(plan)+1}次选中的目标须由{live[owner].name}"
                                     f"指定（controller_ref={owner}）；行动仍由{entity.name}选择")
                plan.append(status)
            if len(plan) == count:
                break
        return plan

    def commit_selections(self, entity: Entity, plan) -> None:
        for status in plan:
            self.caozuo_consumes_use(entity, status)

    def commit_actual_selections(self, entity: Entity, plan, actual: int) -> None:
        """按实际选中数提交；被【操纵】且**欠计划**时拒绝整次行动（fail-closed）。

        计划数少于实际选中数、且操纵名额仍有剩余，意味着第 2..N 次选中本应由
        控制者指定却没有经过校验——绝不能静默放行。名额已在计划中耗尽属正常
        （该次行动只占用可用名额，之后的选中状态已到期、由本人选择）。
        未被操纵的行动保持原行为（按实际数裁剪提交）。
        """
        actual = int(actual or 0)
        if actual > len(plan) and self.caozuo_status_of(entity) is not None:
            total_remaining = sum(
                int(status.effect_data.get("remaining_uses", status.value) or 0)
                for status in entity.get_status_effects("操纵")
                if not status.is_expired)
            if total_remaining - len(plan) > 0:
                raise ValueError(
                    f"【操纵】{entity.name}本次实际选中{actual}次，超过提交时计划的{len(plan)}次"
                    f"（仍有未校验的控制名额）；目标选择须全部由控制者指定后重新提交"
                    f"（本次不结算）")
        if actual:
            self.commit_selections(entity, plan[:actual])

    def pay_daowen_numeric_cost(self,name,calc,caster,*,dragon_heart_use=0,cost_share_target_ref=""):
        """同一份数值代价结算：正常效果与被【庇护】拦截的发动共用，不双付。

        幂等按 calc 记账：同一份 calc（同一次发动）无论被哪条路径调用几次，
        数值代价只真正结算一次，后续调用原样返回第一次的结算结果。
        这样「代价先付、再判迷失/救赎、最后结算效果」与「效果层顺带支付」
        两条路径不会重复扣费（Issue #150 D）。
        """
        if "_numeric_cost_paid" in calc:
            return calc["_numeric_cost_paid"]
        cost_spec = None
        if "cost_hp" in calc:
            cost_spec = ("生命", calc["cost_hp"], "bleed_cost")
        elif "cost_blood_limit" in calc:
            cost_spec = ("血限", calc["cost_blood_limit"], "aging_cost")
        elif "cost_mana_limit" in calc:
            # 枯竭统一登记为下一次[战始]的当前法力损失；【共罪】平分与龙心抵扣
            # 仍在登记时结算，【净化】可在结算前减少待扣层数。
            cost_spec = ("枯竭", calc["cost_mana_limit"], "exhaust_cost")
        elif "cost_mana_cap" in calc:
            cost_spec = ("法限", calc["cost_mana_cap"], "mana_cap_cost")
        elif "cost_mutation" in calc:
            # 异变代价对所有角色同口径：数值取自道纹自己条文里的 cost_mutation
            # （全力异变5X、必中异变X、封印异变X……）。怪物在发动阶段同样经这里
            # 支付，与轮回者/朋友/员工没有区别；不再按身份跳过。
            cost_spec = ("异变", calc["cost_mutation"], "mutation_cost")
        if cost_spec is not None:
            cost_type, amount, effect_type = cost_spec
            timing = "monster_action" if caster.entity_type == "怪物" else "player_action"
            payment = self.pay_numeric_cost(
                caster, cost_type, amount,
                cost_share_target_ref=cost_share_target_ref,
                dragon_heart_use=dragon_heart_use,
                cost_context={"timing": timing, "source": name, "source_type": "daowen", "tags": {"active_payment"}},
            )
            cost_effect = {"type": effect_type, **payment}
            if cost_type == "生命":
                # 保留既有公开字段，同时以owner/shared_with暴露共罪拆分详情。
                cost_effect["actual_damage"] = payment["actual_paid"]
                cost_effect["hp_after"] = caster.current_hp
            calc["_numeric_cost_paid"] = cost_effect
            return cost_effect
        elif cost_share_target_ref:
            raise ValueError("该道纹没有可由【共罪】共同承担的数值代价")
        calc["_numeric_cost_paid"] = None
        return None


    def pay_daowen_cooldown(self, name, calc, caster):
        """冷却是发动代价；重复记账幂等，不清空原冷却。"""
        if calc.get("cost_type") != "冷却":
            return {}
        self._refuse_blocked_payment(caster, "冷却")
        inst=caster.dao_wen.get(name)
        if inst is None:
            return {}
        cooldown=max(0,int(calc.get("cost",0)))
        if "时间的偏爱" in getattr(caster,"preferences",[]):
            inst.cooldown_rounds_remaining=max(inst.cooldown_rounds_remaining,cooldown)
            return {"cooldown_rounds_set":inst.cooldown_rounds_remaining}
        inst.cooldown_remaining=max(inst.cooldown_remaining,cooldown)
        return {"cooldown_set":inst.cooldown_remaining}


    def grant_bizhong(self, target: Entity, x: int, *, source: str = "") -> int:
        """施加持续X的【必中】：只封锁目标回合外主动发动道纹，不按选中扣次。

        以发动道纹步骤构成的回合外反应法术同受封锁；非道纹响应、自动触发和预存状态
        不因此一概受限。
        """
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            return 0
        if target is None:
            return 0
        target.status_effects = [s for s in target.status_effects if s.name != "必中"]
        target.add_status(StatusEffect(
            name="必中", value=x, remaining_rounds=x,
            source=source or getattr(target, "name", "")))
        return x

    def _on_cost_paid(self, payer: Entity, cost_ctx: Optional[EffectContext] = None) -> Optional[dict]:
        """烙痕钉等“每付出一次代价”效果的统一触发点。"""
        if payer is not self.state.player:
            return None
        # 玩家持有过烙痕钉但已耗尽/封印/失效时不再触发（保留仅注入 target_ref 的旧桩测试口径）。
        owned_nail = [r for r in self.state.relics if getattr(r, "name", "") == "烙痕钉"]
        if owned_nail and not self._relic_active(payer, "烙痕钉"):
            return None
        ref = self.state.event_modifiers.get("brand_nail_target_ref")
        target = self._combat_entity_refs().get(ref or "")
        if target is None or not target.is_alive:
            return None
        detail = self._apply_hostile_damage(
            target, 10, "必中", payer,
            ctx={"timing": (cost_ctx.timing if cost_ctx else self._current_context_timing()),
                 "source": "烙痕钉", "source_type": "relic", "actor": payer,
                 "target": target, "owner": payer, "mechanic": "damage", "subtype": "relic",
                 "amount": 10, "tags": {"relic", "must_hit"},
                 "parent_event_id": cost_ctx.event_id if cost_ctx else None})
        consume_holder_passive_durability(payer, "烙痕钉", state=self.state)
        return {"target": target.name, **detail}

    def blocked_payment_types(self, entity: Entity) -> set[str]:
        """【怜悯】封锁的支付途径（一种；随状态到期清除）。"""
        if entity is None:
            return set()
        return {normalize_payment_type(status.effect_data.get("blocked_type", ""))
                for status in getattr(entity, "status_effects", ())
                if status.name == "怜悯" and not status.is_expired
                and status.effect_data.get("blocked_type")}

    def payment_blocked(self, entity: Entity, cost_type: str) -> bool:
        """该实体当前是否被禁止用这种途径支付。"""
        return normalize_payment_type(cost_type) in self.blocked_payment_types(entity)

    def _refuse_blocked_payment(self, entity: Entity, cost_type: str) -> None:
        if self.payment_blocked(entity, cost_type):
            raise ValueError(f"{entity.name}无法使用{normalize_payment_type(cost_type)}支付（【怜悯】生效中）")

    SHAREABLE_RESOURCE_TYPES = frozenset(RESOURCE_TYPES)
    # 兼容旧代码引用；现在只有资源支付可由共罪平分，特殊机制代价不在其中。
    SHAREABLE_NUMERIC_COSTS = SHAREABLE_RESOURCE_TYPES
    SPECIAL_MECHANISM_COSTS = frozenset(SPECIAL_COST_TYPES)

    def _blood_pact_group(self, payer: Optional[Entity]) -> list[Entity]:
        """返回存活的共罪支付名额。

        **每个角色严格只占 1 份名额**。目标组由【共罪X】的
        X 个非自身目标 + 发动者本身组成（X+1 人 = X+1 份），同一实体不得因为
        "发动者追加名额"再占第二份，否则它会替全组多摊一份代价。
        """
        if payer is None or getattr(self.state, "phase", "") != "in_combat":
            return []
        pacts = [status for status in payer.status_effects
                 if status.name == "共罪" and not status.is_expired]
        if not pacts:
            return []
        pact = sorted(pacts, key=lambda status: getattr(status, "effect_sequence", 0) or 0)[-1]
        import json
        raw_ids = pact.effect_data.get("group_ids")
        if raw_ids is None:
            try:
                raw_ids = json.loads(pact.source or "[]")
            except (TypeError, ValueError):
                raw_ids = [pact.source]
        if not isinstance(raw_ids, list):
            raw_ids = [raw_ids]
        # 去重：同一 runtime_id 只保留第一次出现的那一份名额。
        ids: list[str] = []
        for value in raw_ids:
            if not value:
                continue
            text = str(value)
            if text not in ids:
                ids.append(text)
        payer_id = str(payer.runtime_id)
        # 旧存档若只记录目标，至少补入实际支付者（已在内则不重复占位）。
        if payer_id not in ids:
            ids.append(payer_id)
        refs = {str(entity.runtime_id): entity
                for entity in self._combat_entity_refs().values()}
        return [refs[value] for value in ids
                if value in refs and refs[value].is_alive]

    def blood_pact_targets(self, payer: Optional[Entity] = None) -> dict[str, Entity]:
        """当前【共罪】道纹绑定的存活目标组；旧遗物不授权支付分担。"""
        payer = payer or self.state.player
        if payer is None or getattr(self.state, "phase", "") != "in_combat":
            return {}
        group = self._blood_pact_group(payer)
        if not group:
            return {}
        refs = self._combat_entity_refs()
        return {ref: entity for ref, entity in refs.items() if entity in group}

    def _has_active_blood_pact(self, payer: Entity) -> bool:
        return bool(self.blood_pact_targets(payer))

    def _cost_capacity(self, entity: Entity, cost_type: str) -> Optional[int]:
        cost_type = normalize_payment_type(cost_type)
        capacities = {
            "生命": entity.current_hp,
            "血限": entity.effective_blood_limit(),
            "法力": entity.current_mana,
            # 【涌潮】期间法限视为∞：能支付的"法限"代价随之无上限。
            "法限": entity.effective_mana_limit(),
            # 支付[属性点]的可用额度＝真属性点＋假属性点。
            # 实际扣除仍先假后真（与"失去属性点"同一优先序），但"能不能付得起"
            # 必须按两池合计判定，否则假属性点在支付通道里等于不存在。
            "属性点": (
                max(0, int(getattr(self.state if entity is self.state.player else entity,
                                   "attribute_points", 0) or 0))
                + max(0, int(getattr(self.state if entity is self.state.player else entity,
                                     "fake_attribute_points", 0) or 0))
            ),
            "假属性点": (self.state.fake_attribute_points if entity is self.state.player
                       else getattr(entity, "fake_attribute_points", 0)),
            "枯竭": max(0, entity.mana_limit
                         - int(getattr(entity, "pending_exhaust_mana", 0) or 0)),
            "异变": None,
        }
        return capacities.get(cost_type)

    def validate_numeric_cost(
        self,
        payer: Entity,
        cost_type: str,
        amount: int,
        cost_share_target_ref: str = "",
        forced: bool = False,
        *,
        allow_attribute_overdraft: bool = False,
    ) -> tuple[Entity, int, Optional[Entity], int]:
        """纯校验并计算共罪拆分；无法整除时**每份向上取整**（见 `_divide_flat`）。

        forced=True 跳过足额校验（共罪资格与存活校验保留）：用于裁定为
        “付不起照扣、正常死亡”的自动代价（2026-10-13 血族血脉）。
        allow_attribute_overdraft=True（仅 cost_type=属性点）：跳过额度不足校验——
        全员透支口径下，调用方须已对缺口逐点选扣面板/记负债并另行结算缺口，
        本校验只负责拆分与资格（B1 三处统一，2026-12-27）。"""
        cost_type = normalize_payment_type(cost_type)
        if cost_type not in set(RESOURCE_TYPES) | {"枯竭", "异变"}:
            raise ValueError(f"{cost_type}不是可支付的数值资源或特殊机制代价")
        self._refuse_blocked_payment(payer, cost_type)
        if not isinstance(amount, int) or isinstance(amount, bool) or amount < 0:
            raise ValueError("数值代价必须是非负整数")
        ally = None
        owner_amount = amount
        ally_amount = 0
        pact_group = self._blood_pact_group(payer) if cost_type in RESOURCE_TYPES else []
        if pact_group:
            if cost_share_target_ref:
                raise ValueError("共罪持续期间由绑定目标组自动平分，不接受单目标分担引用")
            # 共罪：N 份各扣 ceil(M/N)，绝不随机分配余数。
            parts = self._divide_flat(amount, len(pact_group)) if pact_group else []
            required = {}
            for entity, part in zip(pact_group, parts):
                if part > 0:
                    required.setdefault(id(entity), [entity, 0])
                    required[id(entity)][1] += part
            for entity, part in required.values():
                if forced:
                    continue
                if allow_attribute_overdraft and cost_type == "属性点":
                    continue
                capacity = self._cost_capacity(entity, cost_type)
                if capacity is not None and part > capacity:
                    raise ValueError(f"{entity.name}无法完整承担{cost_type}{part}（可支付{capacity}）")
            return payer, 0, None, 0
        pact_targets = self.blood_pact_targets(payer) if cost_type in RESOURCE_TYPES else {}
        if cost_share_target_ref:
            if not self._has_active_blood_pact(payer):
                raise ValueError("只有持有且未被封印【共罪】的轮回者才能提交cost_share_target_ref")
            ally = self.blood_pact_targets(payer).get(cost_share_target_ref)
            if ally is None:
                raise ValueError("cost_share_target_ref必须指向共罪指定的存活目标")
            # 共罪：数值型代价可与一名存活的朋友或员工平分；无法整除时每份向上取整。
            owner_amount, ally_amount = self._divide_flat(amount, 2)
        for entity, part in ((payer, owner_amount), (ally, ally_amount)):
            if entity is None or part <= 0:
                continue
            if forced:
                continue  # 强制代价：足额不足照扣，后续结算自然命零，不在此报错。
            if allow_attribute_overdraft and cost_type == "属性点":
                continue  # 全员透支：缺口由调用方逐点选扣面板/记负债，本校验不拒绝。
            capacity = self._cost_capacity(entity, cost_type)
            if capacity is not None and part > capacity:
                raise ValueError(
                    f"{entity.name}无法完整承担{cost_type}{part}（可支付{capacity}）")
        return payer, owner_amount, ally, ally_amount

    def _apply_numeric_cost_part(
        self, payer: Entity, cost_type: str, amount: int,
        cost_context: Optional[EffectContext] = None,
    ) -> dict:
        """支付一方的已拆分份额；不再进行共罪递归。资源不足时由调用方决定拒绝或强制扣零。"""
        cost_type = normalize_payment_type(cost_type)
        if amount <= 0:
            return {"payer": payer.name, "cost_type": cost_type, "paid": 0}
        if cost_type == "生命":
            detail = self._pay_bleed_cost(payer, amount, cost_context=cost_context)
            return {"payer": payer.name, "cost_type": cost_type,
                    "paid": detail.get("actual_damage", 0), "detail": detail}

        if cost_type in {"血限", "法限", "枯竭"}:
            ledger = getattr(payer, "reversible_cost_layers", None)
            if ledger is None:
                payer.reversible_cost_layers = ledger = {}
            if cost_type == "枯竭":
                ledger[cost_type] = ledger.get(cost_type, 0) + amount
            else:
                capacity = {"血限": payer.blood_limit, "法限": payer.mana_limit}[cost_type]
                ledger[cost_type] = ledger.get(cost_type, 0) + min(amount, max(0, capacity))

        detail = {}
        if cost_type == "血限":
            # 第三批§2：血限支付按上限同步等额降低当前生命（本处显式同步，
            # 抑制 __setattr__ 中央同步避免双算；先发失去生命前再下压）。
            _limit_before = int(payer.blood_limit)
            _hp_before = int(payer.current_hp)
            _prev_suppressed = bool(payer.__dict__.get("_limit_sync_suppressed", False))
            object.__setattr__(payer, "_limit_sync_suppressed", True)
            try:
                payer.blood_limit = max(0, payer.blood_limit - amount)
            finally:
                object.__setattr__(payer, "_limit_sync_suppressed", _prev_suppressed)
            _actual_delta = int(payer.blood_limit) - _limit_before
            self._record_blood_limit_event(
                payer, -amount, cost_context,
                source=(cost_context.source if cost_context else "血限"),
                source_type=(cost_context.source_type if cost_context else "cost"),
                subtype="blood_limit_payment",
                tags=(set(cost_context.tags) if cost_context else set()) | {"cost", "blood_limit_loss"})
            # 生效血限为∞（增殖）时只动基础账本，当前生命不随有限差额同步。
            _sync_down = _actual_delta < 0 and not payer.has_status("无限血限")
            if _hp_before > 0 and _sync_down:
                self._fire_before_life_lost(payer, cost_context)
            self._hp_loss_ctx = cost_context
            if _sync_down:
                payer.current_hp = max(0, _hp_before + _actual_delta)
            if not self.state.hp_overflow_exempt(payer):
                payer.current_hp = min(payer.current_hp, payer.effective_blood_limit())
            self._check_hp_zero_death(payer, ctx=cost_context)
        elif cost_type == "法限":
            # 第三批§2：法限支付等额降低当前法力（显式同步，抑制中央同步）。
            before = payer.mana_limit
            _mana_before = int(payer.current_mana)
            _prev_suppressed = bool(payer.__dict__.get("_limit_sync_suppressed", False))
            object.__setattr__(payer, "_limit_sync_suppressed", True)
            try:
                payer.mana_limit = max(0, before - amount)
            finally:
                object.__setattr__(payer, "_limit_sync_suppressed", _prev_suppressed)
            _actual_delta = int(payer.mana_limit) - int(before)
            payer.current_mana = (max(0, _mana_before + _actual_delta)
                                  if _actual_delta < 0 and not payer.has_status("无限法限")
                                  else min(payer.current_mana, payer.mana_limit))
            detail = {"mana_limit_before": before, "mana_limit_after": payer.mana_limit}
        elif cost_type == "法力":
            before = payer.current_mana
            payer.current_mana = max(0, before - amount)
            # 2026-12-12 批次一：【回锋刀】听当前法力实际变化（支付侧统一上报）。
            payer.notify_mana_changed(before, payer.current_mana)
            detail = {"mana_before": before, "mana_after": payer.current_mana}
            # 【避风铃】（2026-12-12 批次一裁定）：当前法力归零时获得15点格挡。
            if before > 0 and payer.current_mana == 0:
                self._trigger_bifengling_mana_zero(payer)
        elif cost_type in {"属性点", "假属性点"}:
            pool = self.state if payer is self.state.player else payer
            if cost_type == "属性点":
                # 支付[属性点]时先扣[假属性点]，不足部分再扣真[属性点]。
                fake_before = max(0, int(getattr(pool, "fake_attribute_points", 0) or 0))
                real_before = max(0, int(getattr(pool, "attribute_points", 0) or 0))
                use_fake = min(fake_before, amount)
                use_real = min(real_before, amount - use_fake)
                pool.fake_attribute_points = fake_before - use_fake
                pool.attribute_points = real_before - use_real
                detail = {
                    "resource_before": fake_before + real_before,
                    "resource_after": pool.fake_attribute_points + max(0, int(pool.attribute_points)),
                    "fake_attribute_points_before": fake_before, "fake_attribute_points_after": pool.fake_attribute_points,
                    "real_attribute_points_before": real_before, "real_attribute_points_after": pool.attribute_points,
                    "fake_attribute_points_used": use_fake, "real_attribute_points_used": use_real,
                }
            else:
                field = "fake_attribute_points"
                before = max(0, int(getattr(pool, field, 0) or 0))
                setattr(pool, field, max(0, before - amount))
                detail = {"resource_before": before, "resource_after": getattr(pool, field)}
        elif cost_type == "枯竭":
            payer.pending_exhaust_mana = (
                int(getattr(payer, "pending_exhaust_mana", 0) or 0) + amount)
        elif cost_type == "异变":
            mutation = payer.add_mutation(amount)
            if mutation.get("mutation_immunity_due"):
                mutation["mutation_immunity"] = self._roll_mutation_immunity(payer)
            if mutation.get("lost"):
                self._resolve_mutation_lost(payer, cost_context)
            self._bank_lianxin(payer, cost_type, amount)
            nail = self._on_cost_paid(payer, cost_context)
            result = {"payer": payer.name, "cost_type": cost_type, "paid": amount,
                      "mutation": mutation, "brand_nail": nail}
            # 变化、迷失、炼心及代价回调全部结算后才检查；自由结晶的
            # 延迟窗口由 check_redemption 统一识别，不额外支付或重发回调。
            redemption = self.check_redemption(payer)
            if redemption:
                result["redemption"] = redemption
            return result
        else:
            raise ValueError(f"未知支付类型：{cost_type}")

        self._bank_lianxin(payer, cost_type, amount)
        nail = self._on_cost_paid(payer, cost_context)
        paid = amount
        if cost_type in {"法力", "属性点", "假属性点"}:
            paid = min(amount, int(detail.get("mana_before", detail.get("resource_before", amount))))
        result = {"payer": payer.name, "cost_type": cost_type, "paid": paid,
                  "brand_nail": nail, **detail}
        if cost_type == "血限" and payer.is_alive:
            redemption = self.check_redemption(payer)
            if redemption:
                result["redemption"] = redemption
        # 第三批§6：通用负债检查挂支付路径——面板削减（血限/法限）使上限收缩、
        # 或属性点支付加深负债时，余额跌破上限当场还债，不等回终结算点。
        if cost_type in {"血限", "法限", "属性点", "假属性点"}:
            debt_result = self.check_debt_limit(payer)
            if debt_result:
                result["debt_result"] = debt_result
        return result

    def settle_battle_start_exhaust(self) -> list[dict]:
        """下一次[战始]结算【枯竭】：当前法力-X，法限不变，待扣额度清零。"""
        effects = []
        seen = set()
        entities = self.state.get_all_player_side() + self.state.get_all_enemy_side()
        for entity in entities:
            if id(entity) in seen:
                continue
            seen.add(id(entity))
            pending = max(0, int(getattr(entity, "pending_exhaust_mana", 0) or 0))
            if pending <= 0:
                continue
            before = max(0, int(entity.current_mana))
            entity.current_mana = max(0, before - pending)
            entity.notify_mana_changed(before, entity.current_mana)
            entity.pending_exhaust_mana = 0
            ledger = getattr(entity, "reversible_cost_layers", None)
            if isinstance(ledger, dict):
                ledger["枯竭"] = max(0, int(ledger.get("枯竭", 0) or 0) - pending)
            effects.append({
                "type": "exhaust_battle_start", "entity": entity.name,
                "requested": pending, "paid": before - entity.current_mana,
                "mana_before": before, "current_mana": entity.current_mana,
                "mana_limit": entity.mana_limit,
            })
        return effects

    def _lost_context(
        self, entity: Entity, parent: Optional[EffectContext | dict] = None,
        subtype: str = "lost", source: str = "迷失",
    ) -> EffectContext:
        """【迷失】（异变达阈值）的统一上下文。

        Entity.add_mutation 出于模型层职责只翻 is_alive / lost，不知道战斗上下文；
        所有调用点都必须用本上下文把事件交给 _on_entity_death / _resolve_mutation_lost，
        否则迷失不会触发对应的[命零]效果（焦黑发丝/招魂尸体/呼唤）。

        subtype 取值：
          * "collapse" —— 直接死亡结算标识：非怪物迷失直接死亡，或怪物异变【崩溃】直接死亡（J2）；
          * "lost_death" —— 非怪物迷失但无队友，直接死亡；
          * "lost_transform" —— 非怪物迷失且有队友，异变为怪物（不进死亡管线，
            仅作事件记录）。
        """
        norm = normalize_context(parent)
        return make_context(
            timing=norm.timing if norm else self._current_context_timing(),
            source=source, source_type="system",
            actor=norm.actor if norm else None, target=entity,
            owner=norm.owner if norm else None,
            mechanic="death" if subtype != "lost_transform" else "transform",
            subtype=subtype, amount=0,
            tags=((set(norm.tags) if norm else set())
                  | {"mutation", "lost", "collapse"}
                  | ({subtype} if subtype else set())),
            parent_event_id=norm.event_id if norm else None,
        )

    # 几个【迷失】的事件描述例子（写入 battle log，"注重变异成怪物的过程"——）：
    _LOST_TRANSFORM_FLAVORS = [
        "皮肤一寸寸龟裂，黑液从缝隙里涌出，{name}的脊椎发出不属人类的弯折声——"
        "眼珠在眼眶里融化、重生为复眼，他/她抬起头时已不再认得队友。",
        "异变纹路像活物一样爬上{name}的颈侧，牙齿在咯咯作响中尽数脱落、替换成细密的尖齿；"
        "喉咙里挤出的最后一个音节是旧日同伴的名字，之后便只剩怪物的嘶吼。",
        "{name}的影子先于身体扭曲——影子伸出不属于他/她的手掐住自己的喉咙，"
        "当影子松开时，站在那里的东西对曾经的队友露出了饥饿的笑。",
        "骨头在皮肉下重新拼接的声音持续了整整三息，{name}低下头看着自己多出的关节，"
        "像是第一次学会使用这具身体——然后朝离他/她最近的朋友张开了嘴。",
    ]

    def _living_allies_of(self, entity: Entity) -> list[Entity]:
        """返回与 entity 同阵营、存活、且不是 entity 自身的实体列表。
        用于判定【迷失】时是否有队友——有队友则变身，无队友则命零。
        """
        if not self.state or not self.state.player:
            return []
        pool: list[Entity] = []
        if self.state.player and self.state.player.is_alive and self.state.player is not entity:
            pool.append(self.state.player)
        for lst in (getattr(self.state, "friends", []) or [],
                    getattr(self.state, "employees", []) or [],
                    getattr(self.state, "temp_friends", []) or []):
            for e in lst:
                if e is entity or not e.is_alive:
                    continue
                if getattr(e, "is_deployed", True) is False:
                    continue
                pool.append(e)
        # 敌对阵营里如果存在与 entity 同阵营的轮回者（罕见：如被封印/策反的轮回者），也算队友
        if self.state.on_enemy_side(entity):
            for e in getattr(self.state, "enemies", []) or []:
                if e is entity or not e.is_alive:
                    continue
                if self.state.on_enemy_side(e):
                    pool.append(e)
        return pool

    def _resolve_mutation_lost(
        self, entity: Entity, parent: Optional[EffectContext | dict] = None,
    ) -> dict:
        """非怪物角色异变达到阈值后的【迷失】处理。

        判定：
          * 己方还有其他存活角色（轮回者/朋友/员工/造物）→ 该角色异变为怪物：
              - 从原所属列表（friends/employees/temp_friends/enemies...）中移除；
              - 加入 state.enemies，阵营翻转；entity_type 改为 "怪物"；
              - 重置出手/激活状态，立即按怪物激活流程开战。
          * 否则 → 直接[命零]死亡，走统一死亡管线。
        返回说明 dict（包含 flavor 文本，便于日志/面板展示）。
        """
        # 已免疫【迷失】者直接跳过（怪物异变叠层可获得此免疫）。
        if entity.has_mutation_immunity("迷失"):
            return {"lost": False, "entity": entity.name, "immune": True,
                    "note": f"{entity.name}已免疫【迷失】"}
        if not entity.can_trigger_mutation_lost():
            return {"lost": False, "entity": entity.name, "note": "怪物不会触发【迷失】"}
        # 【烬翼·熄事】：本回合不触发特殊事件（异变层数保留，只是不结算迷失）。
        if self.state.suppresses_special_events(entity):
            return {"lost": False, "entity": entity.name, "suppressed": True,
                    "note": f"{entity.name}受到【熄事】保护，本次不触发【迷失】"}
        allies = self._living_allies_of(entity)
        if not allies:
            # 无队友：命零。subtype 仍记为 "collapse" 以兼容死者之书既有死因分类
            # （死亡书 CAUSE_DRAFTS["collapse"] 的文案已改为"迷失"）。
            # 必须先把 hp 置 0、is_alive 翻 False，_on_entity_death 才能触发。
            # 第2批Q18：先过冥婚统一结算（直接死亡不触发嫁衣/三香，Q15/Q16）。
            _ctx = self._lost_context(entity, parent, subtype="collapse")
            outcome = self._settle_forced_lethal(entity, _ctx)
            if outcome == "minghun":
                return {"lost": "minghun", "entity": entity.name,
                        "note": f"{entity.name}触发【迷失】，【冥婚契约】令配对另一方承受该次死亡"}
            return {"lost": "death", "entity": entity.name,
                    "note": f"{entity.name}异变达到{entity.MUTATION_COLLAPSE_THRESHOLD}层，"
                            f"身旁已无可依的同伴，触发【迷失】：直接死亡"}
        # 有队友：异变为怪物
        flavor_idx = self.dice.randrange(len(self._LOST_TRANSFORM_FLAVORS))
        flavor = self._LOST_TRANSFORM_FLAVORS[flavor_idx].format(name=entity.name)
        # 从原所属列表移除
        removed_from = None
        for attr in ("friends", "employees", "temp_friends"):
            lst = getattr(self.state, attr, None)
            if lst is not None and entity in lst:
                lst.remove(entity)
                removed_from = attr
                break
        if removed_from is None and self.state.enemies and entity in self.state.enemies:
            # 罕见：entity 本身就在敌方阵营（例如敌方阵营中的轮回者角色），原地变身为怪物
            self.state.enemies.remove(entity)
            removed_from = "enemies"
        # 翻转阵营
        entity.entity_type = "怪物"
        # 换种族＝交换先天遗物：失去原种族的先天件（例：残韵核心），得到怪物的偏爱。
        swap_innate_relics(entity, "怪物", preferences=getattr(entity, "preferences", None))
        entity.is_monster_transform = True
        # 重置一些会干扰"作为怪物重新激活"的临时状态
        # (原撤退重置已随撤退机制删除)
        entity.is_deployed = True
        # 加入敌方；如果 entity 原是玩家本人，不应让 state.player 指向一个敌方怪物，
        # 这里保留引用但在 on_player_side 判定中会按 entity_type==怪物返回 False。
        self.state.enemies.append(entity)
        # 重新走怪物激活准备（幂等），确保变身角色本轮能发动攻击
        if hasattr(self, "reset_monster_activation"):
            self.reset_monster_activation()
        # 记录事件上下文（不走死亡管线）
        ctx = self._lost_context(entity, parent, subtype="lost_transform")
        if hasattr(self, "_log_event"):
            self._log_event({"event": "mutation_lost_transform",
                             "entity": entity.name, "from": removed_from,
                             "mutation_total": entity.mutation_count,
                             "flavor": flavor, "ctx": ctx.event_id})
        return {"lost": "transform", "entity": entity.name, "from": removed_from,
                "flavor": flavor,
                "note": f"{entity.name}异变达到{entity.MUTATION_COLLAPSE_THRESHOLD}层，触发【迷失】——"
                        f"{flavor} {entity.name}已异变为怪物，与原队伍开战"}

    def _roll_mutation_immunity(self, entity: Entity) -> dict:
        """怪物异变每满 50 层：随机免疫一种「特殊事件致死/离场」（2026-12-28 定版）。

        取代旧的【崩溃】直接死亡（J2 撤销）。池子＝癌变／凡庸／雕塑（动态：已免疫的
        移出池子，抽空了就不再给；迷失只作用于微光者，不进怪物池）。叠层可累加。
        """
        from ..models import mutation_immunity_pool_for
        if entity is None or not entity.is_alive:
            return {"granted": [], "entity": getattr(entity, "name", "")}
        immunities = list(getattr(entity, "mutation_immunities", []) or [])
        slots = int(entity.mutation_count) // int(entity.MUTATION_COLLAPSE_THRESHOLD)
        pool = [name for name in mutation_immunity_pool_for(entity) if name not in immunities]
        granted: list[str] = []
        while len(immunities) < slots and pool:
            picked = str(self.dice.auto_roll(
                f"mutation_immunity_{entity.runtime_id}_{len(immunities) + 1}",
                pool, context=f"{entity.name}异变叠满{entity.MUTATION_COLLAPSE_THRESHOLD}层：随机免疫一种特殊事件"
            )["selected"])
            granted.append(picked)
            immunities.append(picked)
            pool.remove(picked)
        entity.mutation_immunities = immunities
        return {"granted": granted, "entity": entity.name,
                "immunities": list(immunities),
                "exhausted": not pool,
                "note": (f"{entity.name}异变叠满{entity.MUTATION_COLLAPSE_THRESHOLD}层，"
                         f"随机免疫【{granted[0]}】" if granted else "")}

    def _settle_forced_lethal(self, entity: Entity, ctx) -> str:
        """迷失/崩溃等旁路强制致死的统一结算（第2批Q18）。

        顺序：冥婚契约转接 → 真正命零。三香通冥（Q15）与染血嫁衣（Q16）
        均不阻止直接死亡，旁路致死不触发化身。
        返回 outcome 字符串供调用方调整回执文案。
        """
        # Q18 冥婚契约：改由配对另一方承受该次死亡，本体生命保留 1 点。
        partner = self._minghun_partner(entity)
        if partner is not None:
            self._minghun_transfer_kill(partner, ctx)
            self._force_lethal_zero(entity)
            entity.is_alive = True
            entity.heal(1, cancer_excluded=True)
            return "minghun"
        self._force_lethal_zero(entity)
        self._on_entity_death(entity, ctx=ctx)
        return "death"

    def _force_lethal_zero(self, entity: Entity) -> None:
        """把目标生命强制置 0 并翻 is_alive=False，供迷失/崩溃直接死亡结算前调用。

        _hp_loss_recording 期间不额外触发「失去生命后」反应（与旧内联口径一致）；
        两个 object.__setattr__ 是本文件仅有的两处待迁移直写（审计预算内）。
        """
        if not getattr(self, "_hp_loss_recording", 0):
            self._hp_loss_recording = getattr(self, "_hp_loss_recording", 0) + 1
            try:
                object.__setattr__(entity, "current_hp", 0)
                entity.is_alive = False
            finally:
                self._hp_loss_recording -= 1
        else:
            object.__setattr__(entity, "current_hp", 0)
            entity.is_alive = False

    def _divide_flat(self, total: int, count: int) -> list[int]:
        """平分规则的唯一实现：**每一份一律向上取整（ceil）**。

        `ceil(M / N) = (M + N - 1) // N`，负数按绝对值取整后还原符号。
        余数不再随机落到某一个人头上——随机分配会让"1 点生命由 2 人共罪分担"
        变成一人扣 1、一人扣 0，规则上不成立。向上取整后**每份都可能被抬高**，
        因此多份之和允许大于原数值（2 人共罪各扣 1 点 = 合计 2 点）。

        全仓库的分摊/平分（共罪代价、波及效果、庇护次数、妖怪休眠恢复池……）
        都走这一个口；不要在别处另写 divmod 或随机分配余数。
        """
        if count <= 0:
            return []
        neg = total < 0
        magnitude = abs(int(total))
        share = (magnitude + count - 1) // count
        pieces = [share] * count
        return [-p for p in pieces] if neg else pieces

    def _divide_quota(self, total: int, count: int) -> list[int]:
        """把**执行配额**（如【催化】要执行的步骤数）按 ceil 分给 count 个持有者，
        并截断使总和严格等于 total。

        与 `_divide_flat` 的分工：`_divide_flat` 分的是"每份数值"，向上取整后
        允许总量膨胀；配额不是数值而是**动作次数**，多出来的份额会凭空多发动
        一次道纹，因此这里把超出部分从末位削掉，保持 sum(parts) == total。
        """
        if count <= 0:
            return []
        total = max(0, int(total))
        share = (total + count - 1) // count
        pieces = [share] * count
        excess = share * count - total
        index = count - 1
        while excess > 0 and index >= 0:
            cut = min(excess, pieces[index])
            pieces[index] -= cut
            excess -= cut
            index -= 1
        return pieces

    def _wave_targets(self, caster: Entity) -> list[Entity]:
        """拥有施法者建立的波及效果的存活角色（不含施法者自身）。"""
        out: list[Entity] = []
        for entity in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if entity is caster or not entity.is_alive:
                continue
            if any(s.name == "波及" and s.source in (caster.name, str(caster.runtime_id))
                   and not s.is_expired for s in entity.status_effects):
                out.append(entity)
        return out

    def _toggle_wave_mark(self, entity: Entity, caster: Entity, *, activation_x: int = 0) -> bool:
        """建立/解除无限期波及标记；返回是否建立。"""
        for st in list(entity.status_effects):
            if st.name == "波及" and st.source in (caster.name, str(caster.runtime_id)):
                entity.status_effects.remove(st)
                return False
        entity.add_status(StatusEffect(name="波及", value=1, remaining_rounds=-1,
                                       source=caster.name, activation_x=activation_x))
        return True

    def pay_numeric_cost(
        self,
        payer: Entity,
        cost_type: str,
        amount: int,
        *,
        cost_share_target_ref: str = "",
        dragon_heart_use: int = 0,
        ctx: Optional[EffectContext | dict] = None,
        cost_context: Optional[EffectContext | dict] = None,
        forced: bool = False,
        nominal_amount: Optional[int] = None,
        trigger_blood_pact: bool = True,
        allow_attribute_overdraft: bool = False,
    ) -> dict:
        """统一资源／特殊机制支付：名义量记账，抵扣与共罪只改实际承担。

        forced=True 时跳过足额校验直接结算（付不起则正常死亡），其余管线
        （拆分/反应/记账/烙痕钉）不变。

        ctx 为统一 EffectContext 兼容层；cost_context 是阶段性旧名，保留兼容。
        未迁移调用点仍可不传 ctx，但若存在需要上下文的监听，会在返回明细中给出
        context_warning，避免开发/测试时静默漏掉来源。
        """

        cost_type = normalize_payment_type(cost_type)
        self._refuse_blocked_payment(payer, cost_type)
        nominal = amount if nominal_amount is None else nominal_amount
        if (not isinstance(nominal, int) or isinstance(nominal, bool) or nominal < 0
                or not isinstance(amount, int) or isinstance(amount, bool) or amount < 0):
            raise ValueError("支付量与名义支付量必须是非负整数")
        normalized = normalize_context(ctx if ctx is not None else cost_context)
        # 结算生命周期记账（engine/resolution.py）：代价也是「效果」，同样受限。
        _cost_field = {"生命": "hp", "法力": "mana"}.get(cost_type, cost_type)
        _before = {f: getattr(payer, f, None) for f in ("current_hp", "mana")}
        # 嵌套支付（包括血契回声）加入最外层支付窗口；只释放本窗口持有的屏障。
        affected = (self._blood_pact_group(payer) if cost_type in RESOURCE_TYPES else []) or [payer]
        if payer not in affected:
            affected.append(payer)
        scope = getattr(self, "_numeric_cost_redemption_scope", None)
        outermost = scope is None
        if outermost:
            scope = {"entries": [], "by_id": {}, "owned": set()}
            self._numeric_cost_redemption_scope = scope
        for entity in affected:
            key = str(entity.runtime_id)
            if key not in scope["by_id"]:
                entry = {"entity": entity, "before": (entity.current_hp, entity.blood_limit,
                                                        entity.mutation_count), "paid": False}
                scope["entries"].append(entry)
                scope["by_id"][key] = entry
                if key not in self._redemption_deferred:
                    scope["owned"].add(key)
                    self._redemption_deferred.add(key)
        try:
            with resolution_frame(self, KIND_COST, getattr(payer, "name", "?"),
                                  cost_type, amount):
                try:
                    payment = self._pay_numeric_cost_inner(
                        payer, cost_type, amount,
                        cost_share_target_ref=cost_share_target_ref,
                        dragon_heart_use=dragon_heart_use, ctx=ctx,
                        cost_context=cost_context, forced=forced,
                        trigger_blood_pact=trigger_blood_pact,
                        allow_attribute_overdraft=allow_attribute_overdraft)
                    payment["nominal_amount"] = nominal
                    if trigger_blood_pact and nominal > 0 and cost_type in RESOURCE_TYPES:
                        payment["blood_pact_effects"] = self._trigger_xueqi_payment(
                            payer, cost_type, nominal, normalized)
                finally:
                    for attr, field in (("current_hp", "hp"), ("mana", "mana")):
                        note_delta(self, field if attr != "current_hp" else _cost_field,
                                   _before[attr], getattr(payer, attr, None))
                shared_details = payment.get("shared_with") or []
                if isinstance(shared_details, dict):
                    shared_details = [shared_details]
                shared_iter = iter(shared_details)
                for entity in affected:
                    part = payment["owner"] if entity is payer else next(shared_iter, {})
                    if cost_type in {"生命", "血限", "异变"} and int(part.get("paid", 0) or 0) > 0:
                        scope["by_id"][str(entity.runtime_id)]["paid"] = True
                if not outermost:
                    return payment
                self._redemption_deferred.difference_update(scope["owned"])
                redemptions = []
                for entry in scope["entries"]:
                    entity = entry["entity"]
                    if (str(entity.runtime_id) not in scope["owned"] or not entity.is_alive
                            or (not entry["paid"] and entry["before"] ==
                                (entity.current_hp, entity.blood_limit, entity.mutation_count))):
                        continue
                    redemption = self.check_redemption(entity)
                    if redemption:
                        redemptions.append(redemption)
                        if entity is payer:
                            if cost_type == "生命" and "detail" in payment["owner"]:
                                payment["owner"]["detail"]["redemption"] = redemption
                            else:
                                payment["owner"]["redemption"] = redemption
                if redemptions:
                    payment["redemptions"] = redemptions
                return payment
        finally:
            if outermost:
                self._redemption_deferred.difference_update(scope["owned"])
                del self._numeric_cost_redemption_scope

    def pay_resource(
        self, payer: Entity, resource_type: str, amount: int, *,
        nominal_amount: Optional[int] = None,
        cost_share_target_ref: str = "", dragon_heart_use: int = 0,
        ctx: Optional[EffectContext | dict] = None,
        cost_context: Optional[EffectContext | dict] = None,
        forced: bool = False, trigger_blood_pact: bool = True,
    ) -> dict:
        """支付一种资源。血契读取名义量，共罪只分摊实际资源支付。"""
        resource_type = normalize_payment_type(resource_type)
        if resource_type not in RESOURCE_TYPES:
            raise ValueError(f"{resource_type}不是可支付资源")
        return self.pay_numeric_cost(
            payer, resource_type, amount,
            cost_share_target_ref=cost_share_target_ref,
            dragon_heart_use=dragon_heart_use, ctx=ctx, cost_context=cost_context,
            forced=forced, nominal_amount=nominal_amount,
            trigger_blood_pact=trigger_blood_pact)

    def _trigger_xueqi_payment(
        self, payer: Entity, resource_type: str, nominal_amount: int,
        parent_ctx: Optional[EffectContext],
    ) -> list[dict]:
        """血契：自身支付完成后，目标额外支付名义量的X倍；额外支付本身也是支付。"""
        effects: list[dict] = []
        if getattr(self.state, "phase", "") != "in_combat":
            return effects
        active = [status for status in list(getattr(payer, "status_effects", []))
                  if status.name == "血契" and not status.is_expired and status.value > 0]
        active.sort(key=lambda status: getattr(status, "effect_sequence", 0) or 0)
        refs = self._combat_entity_refs()
        for status in active:
            target_id = str(status.effect_data.get("target_id") or status.source or "")
            target = next((entity for entity in refs.values()
                           if str(entity.runtime_id) == target_id), None)
            if target is None or not target.is_alive:
                continue
            amount = nominal_amount * int(status.value)
            ctx = make_context(
                timing=parent_ctx.timing if parent_ctx else self._current_context_timing(),
                source="血契", source_type="daowen", actor=payer, target=target,
                owner=payer, mechanic="cost", subtype="blood_pact_echo", amount=amount,
                tags=(set(parent_ctx.tags) if parent_ctx else set()) | {"blood_pact_echo"},
                parent_event_id=parent_ctx.event_id if parent_ctx else None)
            # 2026-11-02 修复2：血契回声是"被迫支付"，绝不能再触发目标身上的
            # 血契回声——否则 A→B→A 互为血契时会无界递归（RecursionError），
            # 单向链也会按 X 的幂级数层层放大。递归锁落在 trigger_blood_pact。
            payment = self.pay_numeric_cost(
                target, resource_type, amount, forced=True, ctx=ctx,
                trigger_blood_pact=False)
            effects.append({"type": "blood_pact_echo", "source": payer.name,
                            "target": target.name, "resource": resource_type,
                            "nominal_amount": nominal_amount, "multiplier": status.value,
                            "payment": payment})
        return effects

    # 第2批§5：【血限龙心】【法限龙心】合并为【属性点龙心】——可抵扣类型改为属性点；
    # 旧存档的血限/法限（及旧名衰老）龙心在读取时按 _heart_cost_type 归一到属性点。
    DRAGON_HEART_COSTS = frozenset({"生命", "枯竭", "异变", "属性点"})

    @classmethod
    def _heart_cost_type(cls, raw) -> str:
        """龙心类型归一：旧【血限龙心】【法限龙心】并入【属性点】（含旧名「衰老」）。"""
        t = normalize_payment_type(str(raw or ""))
        return "属性点" if t in ("血限", "法限") else t

    @classmethod
    def _dragon_heart_matches(cls, item: Consumable, cost_type: str) -> bool:
        """该条目是否携带匹配类型的【××龙心】（含【改造】并入的情形）。

        龙心是被动效果：持有期间按耐久抵扣对应代价。改造把它并进别的条目后，
        名字不再等于「××龙心」，所以按 effect_sources() 逐个来源判定；
        抵扣消耗的是合成后共用的耐久池（item.current_uses）。
        """
        if cls._heart_cost_type(cost_type) not in cls.DRAGON_HEART_COSTS or item.is_depleted or not item.enabled:
            return False
        cost_type = cls._heart_cost_type(cost_type)
        legacy = next((old for old, new in LEGACY_COST_ALIASES.items() if new == cost_type), None)
        expected = {f"{cost_type}龙心", f"{legacy}龙心" if legacy else ""}
        if cost_type == "属性点":
            expected |= {"血限龙心", "法限龙心", "衰老龙心"}
        for source in item.effect_sources():
            if source.get("kind") != "dragon_heart":
                continue
            if cls._heart_cost_type(source.get("dragon_heart_type") or "") != cost_type:
                continue
            if source.get("name") in expected:
                return True
        return False

    def available_dragon_heart(self, payer: Entity, cost_type: str):
        """抵扣和共心环均只使用真正可用的龙心；合成条目按宿主启用、封印及偏执判定。"""
        state = self.state
        if payer is not state.player and not (
            state._relic_active(state.player, "共心环")
            and any(payer is ally for ally in (*state.friends, *state.employees))
            and self._heart_cost_type(state.shared_dragon_heart_type) == self._heart_cost_type(cost_type)
        ):
            return None
        return next((item for item in state.held_relics(state.player, operator=payer, durable=True)
                     if state.sealed_relics.get(item.name, 0) <= 0
                     and self._dragon_heart_matches(item, cost_type)), None)

    def owned_dragon_hearts(self):
        """可被炉心坠、吞骸龙胃补充耐久的独立龙心，包括耐久为零的条目。"""
        return (item for item in self.state.held_relics(self.state.player, durable=True)
                if item.kind == "dragon_heart"
                and self._heart_cost_type(item.dragon_heart_type) in self.DRAGON_HEART_COSTS)

    def _pay_numeric_cost_inner(
        self,
        payer: Entity,
        cost_type: str,
        amount: int,
        *,
        cost_share_target_ref: str = "",
        dragon_heart_use: int = 0,
        ctx: Optional[EffectContext | dict] = None,
        cost_context: Optional[EffectContext | dict] = None,
        forced: bool = False,
        trigger_blood_pact: bool = True,
        allow_attribute_overdraft: bool = False,
    ) -> dict:
        """代价支付的实现体（对外契约见 pay_numeric_cost）。

        trigger_blood_pact=False 表示这次支付本身是**派生支付**（血契回声），
        其共罪份额也不得再各自触发血契——否则回声→份额→回声会无界续链。
        """
        cost_type = normalize_payment_type(cost_type)
        if not isinstance(dragon_heart_use, int) or isinstance(dragon_heart_use, bool) or dragon_heart_use < 0:
            raise ValueError("dragon_heart_use必须是非负整数")
        heart = None
        offset = 0
        if dragon_heart_use > 0 and amount > 0:
            heart = self.available_dragon_heart(payer, cost_type)
            if heart is not None:
                offset = min(dragon_heart_use, heart.current_uses, amount)
        remaining = amount - offset
        if heart is not None and offset > 0:
            heart.current_uses -= offset
        normalized_ctx = normalize_context(ctx if ctx is not None else cost_context)
        if normalized_ctx is not None and normalized_ctx.mechanic != "cost":
            normalized_ctx = make_context(
                timing=normalized_ctx.timing, source=normalized_ctx.source,
                source_type=normalized_ctx.source_type, actor=normalized_ctx.actor or payer,
                target=normalized_ctx.target or payer, owner=normalized_ctx.owner,
                mechanic="cost", subtype=self._cost_context_subtype(cost_type), amount=remaining,
                tags=normalized_ctx.tags, event_id=normalized_ctx.event_id,
                parent_event_id=normalized_ctx.parent_event_id)
        pact_group = self._blood_pact_group(payer) if cost_type in RESOURCE_TYPES else []
        if pact_group:
            if cost_share_target_ref:
                raise ValueError("共罪持续期间由全部支付名额自动平分，不接受单目标分担引用")
            # 共罪：每位成员各扣 ceil(剩余/N)，向上取整，不随机分配余数。
            parts = self._divide_flat(remaining, len(pact_group))
            # 名额已按 runtime_id 去重，这里仍按实体归并一次作为防御。
            shares = []
            share_indices = {}
            for entity, part in zip(pact_group, parts):
                if part <= 0:
                    continue
                key = id(entity)
                if key not in share_indices:
                    share_indices[key] = len(shares)
                    shares.append([entity, 0])
                shares[share_indices[key]][1] += part
            if not forced:
                for entity, part in shares:
                    capacity = self._cost_capacity(entity, cost_type)
                    if capacity is not None and part > capacity:
                        raise ValueError(f"{entity.name}无法完整承担{cost_type}{part}（可支付{capacity}）")
            owner_detail = {"payer": payer.name, "cost_type": cost_type, "paid": 0}
            shared_details = []
            total_paid = 0
            for entity, part in shares:
                detail = self._apply_numeric_cost_part(entity, cost_type, part, normalized_ctx)
                total_paid += int(detail.get("paid", 0) or 0)
                if entity is payer:
                    owner_detail = detail
                else:
                    # 共罪份额仍然是"该成员在支付"，故照常触发他自己的血契；
                    # 但 `trigger_blood_pact=False` 时（血契回声/派生支付）绝不能再
                    # 逐份续链——向上取整后每份必≥1，续链就成了无界级联。
                    if trigger_blood_pact:
                        detail["blood_pact_effects"] = self._trigger_xueqi_payment(
                            entity, cost_type, part, normalized_ctx)
                    shared_details.append(detail)
            return {
                "cost_type": cost_type, "requested": amount,
                "dragon_heart_offset": offset, "remaining": remaining,
                "owner": owner_detail,
                "shared_with": shared_details,
                "cost_share_target_ref": None,
                "actual_paid": total_paid,
                "ctx": normalized_ctx.to_dict() if normalized_ctx is not None else None,
            }
        _, owner_amount, ally, ally_amount = self.validate_numeric_cost(
            payer, cost_type, remaining, cost_share_target_ref, forced=forced,
            allow_attribute_overdraft=allow_attribute_overdraft)
        owner_detail = self._apply_numeric_cost_part(payer, cost_type, owner_amount, normalized_ctx)
        ally_detail = (self._apply_numeric_cost_part(ally, cost_type, ally_amount, normalized_ctx)
                       if ally is not None else None)
        if (ally is not None and ally_amount > 0 and cost_type in RESOURCE_TYPES
                and trigger_blood_pact):
            ally_detail["blood_pact_effects"] = self._trigger_xueqi_payment(
                ally, cost_type, ally_amount, normalized_ctx)
        # 真龙之心改为「实际支付的数值型代价自动记门槛」，
        # 不再有龙性货币。只记玩家本人承担的份额（朋友/员工代付不计）。
        _paid_here = int(owner_detail.get("paid", 0) or 0)
        if (_paid_here > 0 and payer is self.state.player
                and "真龙之心" in self.state.artifacts_owned
                and cost_type in {"生命", "血限", "法限", "枯竭"}):
            self.state.dragon_cost_points += _paid_here
        return {
            "cost_type": cost_type,
            "requested": amount,
            "dragon_heart_offset": offset,
            "remaining": remaining,
            "owner": owner_detail,
            "shared_with": ally_detail,
            "cost_share_target_ref": cost_share_target_ref or None,
            "actual_paid": owner_detail.get("paid", 0) + (ally_detail or {}).get("paid", 0),
            "ctx": normalized_ctx.to_dict() if normalized_ctx is not None else None,
        }

    @staticmethod
    def _cost_context_subtype(cost_type: str) -> str:
        return {
            "生命": "bleed", "血限": "aging", "枯竭": "exhaust",
            "法限": "mana_cap",
            "法力": "mana", "属性点": "attribute_points", "假属性点": "fake_attribute_points",
            "异变": "mutation", "冷却": "cooldown", "失忆": "amnesia",
        }.get(cost_type, cost_type)

    @staticmethod
    def _blood_oath_context_allows(ctx: Optional[EffectContext]) -> bool:
        """血誓戒只认明确主动生命支付来源；战始/局外/回终自动生命损失均不触发。"""
        if ctx is None:
            return False
        if ctx.mechanic != "cost" or ctx.subtype != "bleed":
            return False
        if "active_payment" not in ctx.tags:
            return False
        return ctx.timing in {"round_start", "player_action", "reaction"}

    def _pay_bleed_cost(
        self, payer: Entity, amount: int, dragon_heart_use: int = 0,
        *, cost_context: Optional[EffectContext] = None,
    ) -> dict:
        """
        支付单个承担者的"生命X"资源；共罪拆分由 pay_numeric_cost 在外层完成。
        血誓戒：玩家在明确主动时点（回始/玩家行动/反应）首次主动支付生命时，
        获得等同于本次实际支付生命的格挡；若支付后生命≤30%[血限]，改为获得等量生命。
        共罪分担时只按玩家本人实际承担的部分触发。
        dragon_heart_use：本次希望消耗"生命龙心"抵消的点数(龙心谷"炼心"产出)，抵消后剩余部分才真正支付。
        cost_context：代价来源上下文，未显式传入则不触发“主动/时点”监听。
        """
        cost_context = normalize_context(cost_context)
        actual, offset = self._offset_with_dragon_heart(payer, "生命", amount, dragon_heart_use)
        # 「失去生命前」自动反应窗口：生命支付，生命尚未扣减。
        life_before_logs: list = []
        if actual > 0 and payer.is_alive:
            life_before_logs = self._fire_before_life_lost(payer, cost_context) or []
        self._hp_loss_recording += 1  # 代价失血由 _record_hp_loss_event 接管，抑制兜底钩子
        previous_hp_loss_ctx = self._hp_loss_ctx
        self._hp_loss_ctx = cost_context
        try:
            # 【第一杯】：名义支付与实际生命损失分开；庇护只拦截后者。
            from ..mechanisms.verbs import apply_verb
            detail = apply_verb(self, "direct_damage", {
                "target": payer, "amount": actual, "damage_type": "代价"})
        finally:
            self._hp_loss_recording -= 1
            self._hp_loss_ctx = previous_hp_loss_ctx
        detail["dragon_heart_offset"] = offset
        if life_before_logs:
            detail["reaction_logs"] = life_before_logs
        # 失血总账记**真实失去的生命**（【第一杯】持有者=2×代价；其余=1×，与旧口径逐位相同）。
        life_lost = detail.get("actual_damage", actual)
        hp_loss_ctx = self._record_hp_loss_event(payer, life_lost, cost_context, subtype="cost")
        if hp_loss_ctx:
            detail["hp_loss_ctx"] = hp_loss_ctx
        if (cost_context is None and actual > 0 and payer is self.state.player
                and self._relic_active(payer, "血誓戒")):
            detail["context_warning"] = "生命支付缺少EffectContext；需要来源上下文的监听不会触发"
        if detail.get("died"):
            self._check_hp_zero_death(payer, ctx=context_only(hp_loss_ctx or cost_context))
        if (payer is self.state.player and actual > 0 and not payer.blood_oath_used_this_round
                and self._relic_active(payer, "血誓戒")
                and self._blood_oath_context_allows(cost_context)):
            payer.blood_oath_used_this_round = True
            if payer.blood_limit > 0 and payer.current_hp / payer.blood_limit <= 0.3:
                heal_detail = self.state.apply_heal(payer, actual, ctx={
                    "timing": cost_context.timing, "source": "血誓戒", "source_type": "relic",
                    "actor": payer, "target": payer, "owner": payer,
                    "mechanic": "heal", "subtype": "blood_oath", "amount": actual,
                    "tags": {"relic"}, "parent_event_id": cost_context.event_id,
                })
                detail["blood_oath"] = {"type": "life", "amount": heal_detail["actual_heal"], "heal_ctx": heal_detail.get("heal_ctx")}
            else:
                payer.gain_shield(actual)
                detail["blood_oath"] = {"type": "shield", "amount": actual}
            consume_holder_passive_durability(payer, "血誓戒", state=self.state)
        self._bank_lianxin(payer, "生命", actual)
        if actual > 0:
            nail = self._on_cost_paid(payer, cost_context)
            if nail:
                detail["brand_nail"] = nail
        # 先完整执行失血账本、血誓、炼心与代价回调；外层共罪支付可继续延迟。
        if life_lost > 0 and payer.is_alive:
            redemption = self.check_redemption(payer)
            if redemption:
                detail["redemption"] = redemption
        return detail

    def _offset_with_dragon_heart(self, payer: Entity, cost_type: str, amount: int, dragon_heart_use: int) -> tuple:
        """
        用一枚匹配类型的【××龙心】抵消本次代价：最多抵消 min(请求量, 龙心当前耐久, 原始代价)。
        返回 (抵消后实际需支付的数值, 实际消耗的龙心点数)。
        """
        if dragon_heart_use <= 0 or amount <= 0:
            return amount, 0
        heart = self.available_dragon_heart(payer, cost_type)
        if heart is None:
            return amount, 0
        offset = min(dragon_heart_use, heart.current_uses, amount)
        if offset <= 0:
            return amount, 0
        heart.current_uses -= offset
        return amount - offset, offset

    def _bank_lianxin(self, payer: Entity, cost_type: str, actual_paid: int):
        """
        炼心待生效时，玩家下一次实际支付(抵消后仍>0)的数值型代价，转化为等值的【××龙心】消耗品。
        同名消耗品自动合并耐久与耐久上限（沿用既有消耗品合并规则）。
        """
        if not (payer is self.state.player and self.state.pending_lianxin and actual_paid > 0):
            return
        heart_type = self._heart_cost_type(cost_type)
        if heart_type not in self.DRAGON_HEART_COSTS:
            return
        self.state.pending_lianxin = False
        heart_name = f"{heart_type}龙心"
        existing = next((c for c in self.state.held_relics(payer, durable=True)
                         if c.name == heart_name and c.kind == "dragon_heart"), None)
        if existing:
            existing.current_uses += actual_paid
            existing.max_uses += actual_paid
        else:
            self.state.consumables.append(Consumable(
                name=heart_name, effect=f"消耗Y点耐久可抵消Y点{heart_type}代价",
                current_uses=actual_paid, max_uses=actual_paid,
                kind="dragon_heart", dragon_heart_type=heart_type))

