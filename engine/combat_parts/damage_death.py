"""CombatEngine 分片：伤害上下文、生命损失记录、承露、「失去生命后」统一拦截与绑定、统一死亡判定、
血限变化、敌对伤害、_on_entity_death、造物入场、属性点/封印/洗劫等公共辅助

方法体自 engine/combat.py 原样搬来（逐字节），行为与对外契约不变；
CombatEngine 仍是唯一入口（门面类继承本 Mixin）。
"""
from __future__ import annotations
import math
import weakref
from typing import Optional, Any
from ..death_pages import produce_death_page
from ..models import Entity, StatusEffect, GameState, DaoWenInstance, DaoWen, Spell, Consumable, Relic
from ..daowen import DaoWenEngine, ResonanceEngine
from ..dice import DiceEngine
from ..enums import (ActionPhase, TriggerTiming, InterruptType, DamageType,
                     EffectPolarity, CostType)
from ..dm_rulings import Interrupt
from ..combat_events import CombatEvent, CombatEventType, register_combat_event_observer
from ..consumables import note_blood_wing_hp_loss, note_ember_wing_monster_death
from ..combat_hooks import CombatHookManager
from ..effect_context import EffectContext, context_only, make_context, normalize_context
from ..mechanisms import MECHANISMS, Phase, TriggerBus, TriggerContext
from ..personality import remove_personality
from ..resolution import (KIND_DEATH, KIND_DAMAGE, KIND_SPLIT,
                           note_delta, resolution_frame)
from ..models import (MONSTER_MANA_RELIC, can_operate_relic,
                      consume_holder_passive_durability)
from ..rule_engine import DamageResolutionContext, apply_final_life_loss_cap, validate_damage_amount
from ..yaoguai import owned_yaoguai


class DamageDeathMixin:
    def _damage_context(
        self, target: Entity, amount: int, damage_type: str,
        source: Optional[Entity], ctx: Optional[EffectContext | dict],
    ) -> tuple[EffectContext, bool]:
        normalized = normalize_context(ctx)
        if normalized is None:
            # 兼容旧调用：生成可追踪上下文并显式标记 legacy，避免后续迁移时静默漏源。
            return make_context(
                timing=self._current_context_timing(),
                source=getattr(source, "name", "legacy_damage"),
                source_type="legacy",
                actor=source, target=target,
                mechanic="damage", subtype=self._damage_context_subtype(damage_type),
                amount=amount, tags={"legacy_context"},
            ), True
        if normalized.mechanic == "damage":
            return normalized, False
        return make_context(
            timing=normalized.timing, source=normalized.source,
            source_type=normalized.source_type, actor=normalized.actor or source,
            target=normalized.target or target, owner=normalized.owner,
            mechanic="damage", subtype=normalized.subtype or self._damage_context_subtype(damage_type),
            amount=normalized.amount if normalized.amount is not None else amount,
            tags=normalized.tags, event_id=normalized.event_id,
            parent_event_id=normalized.parent_event_id,
        ), False

    def _attach_damage_context(self, detail: dict, ctx: EffectContext, legacy_warning: bool) -> dict:
        detail["ctx"] = ctx.to_dict()
        if legacy_warning:
            detail["context_warning"] = "伤害缺少EffectContext；已按legacy来源兼容记录"
        return detail

    def _damage_noop_result(
        self, target: Entity, amount: int, damage_type: str,
        damage_ctx: EffectContext, legacy_ctx: bool, *, reason: str,
        original_damage: Optional[int] = None,
        applied_damage_type: Optional[str] = None,
    ) -> dict:
        """返回不扣血、不耗护盾、不触发伤害事件的显式 no-op 结果。"""
        hp = target.current_hp
        detail = {
            "raw_damage": amount,
            "shield_absorbed": 0,
            "actual_damage": 0,
            "actual_life_loss": 0,
            "hp_before": hp,
            "hp_after": hp,
            "blood_limit_before": target.blood_limit,
            "died": False,
            "damage_type": damage_type,
            "no_op": True,
            "no_op_reason": reason,
            "rule_trace": [],
            "preview_rule_trace": [],
            "damage_resolution_preview": None,
            "damage_resolution": {
                "event_id": damage_ctx.event_id,
                "original_damage": amount if original_damage is None else original_damage,
                "incoming_damage": amount,
                "damage_type": damage_type,
                "applied_damage_type": applied_damage_type or damage_type,
                "attacker": getattr(damage_ctx.actor, "name", None),
                "recipient": getattr(target, "name", None),
                "preview": None,
                "commit": None,
                "outcome": reason,
            },
        }
        return self._attach_damage_context(detail, damage_ctx, legacy_ctx)

    def _write_hp_loss_record(self, entity: Entity, amount: int,
                              parent_ctx: Optional[EffectContext | dict],
                              subtype: str, reaction_logs: Optional[list],
                              *, source_override: Optional[str] = None,
                              source_type_override: Optional[str] = None,
                              actor_override: Optional[Entity] = None,
                              owner_override: Optional[Entity] = None,
                              tags_extra: Optional[set] = None) -> dict:
        """构造一条“实际失去生命”事件并登记到 entity._hp_loss_events。

        仅负责记账，不触发任何反应。触发统一由调用方决定：
          - 既有 ctx-rich 入口（_apply_hostile_damage / _raw_hp_loss / 生命支付……
            已置 _hp_loss_recording>0 抑制兜底）：在 _record_hp_loss_event 里触发；
          - 其余一切降血（血限压顶/血限支付/道纹直接减血/直写 current_hp）经
            Entity.__setattr__ 兜底钩子 _on_entity_hp_fallen 触发，再把结果写回本账。

        parent_ctx 既可能是 EffectContext 也可能是 legacy dict（兜底钩子从
        _hp_loss_ctx 取到），统一经 normalize_context 归一，避免 .timing 直接崩溃。
        """
        # 失血账本可附 reaction_logs/wing_recharge 等详情；只投影固定 ctx 字段。
        parent_ctx = (normalize_context(context_only(parent_ctx))
                      if parent_ctx is not None else None)
        ctx = make_context(
            timing=parent_ctx.timing if parent_ctx else self._current_context_timing(),
            source=source_override or (parent_ctx.source if parent_ctx else "legacy_hp_loss"),
            source_type=source_type_override or (parent_ctx.source_type if parent_ctx else "legacy"),
            actor=actor_override or (parent_ctx.actor if parent_ctx else None),
            target=entity,
            owner=owner_override or (parent_ctx.owner if parent_ctx else None),
            mechanic="hp_loss",
            subtype=subtype,
            amount=amount,
            tags=((set(parent_ctx.tags) if parent_ctx else {"legacy_context"}) | set(tags_extra or ())),
            parent_event_id=parent_ctx.event_id if parent_ctx else None,
        )
        record = ctx.to_dict()
        events = getattr(entity, "_hp_loss_events", None)
        if events is None:
            entity._hp_loss_events = []
            events = entity._hp_loss_events
        events.append(record)
        if reaction_logs:
            record["reaction_logs"] = reaction_logs
        return record

    def _record_hp_loss_event(
        self, entity: Entity, amount: int,
        parent_ctx: Optional[EffectContext] = None,
        *, subtype: str = "damage",
        source_override: Optional[str] = None,
        source_type_override: Optional[str] = None,
        actor_override: Optional[Entity] = None,
        owner_override: Optional[Entity] = None,
        tags_extra: Optional[set] = None,
    ) -> Optional[dict]:
        """记录“实际失去生命”事件；不改变既有 hp_lost_this_round 数值来源。

        「失去生命后」反应法术：无论因何失血（伤害/道纹/代价/血限压迫/反噬……）
        一律触发（第2批§2：反应结算中的失血可再触发反应，连锁合法）。
        """
        if entity is None or amount <= 0:
            return None
        # 该入口也接收刚写入账本的详情字典；先投影，再用于反应与父事件归因。
        parent_ctx = context_only(parent_ctx)
        # 先触发（沿用既有语义），再把结果写回同一笔失血账。
        logs = self._fire_after_life_lost(entity, parent_ctx)
        record = self._write_hp_loss_record(
            entity, amount, parent_ctx, subtype, logs,
            source_override=source_override, source_type_override=source_type_override,
            actor_override=actor_override, owner_override=owner_override,
            tags_extra=tags_extra)
        toll = self._settle_chenglu(entity, amount, parent_ctx)
        if toll:
            record["chenglu"] = toll
        # 血翼（消耗品，2026-10-23）：玩家每累计失去 100%[血限] 的生命，耐久+1。
        # 同样挂在唯一失血总账上，挨打/代价/反噬一律计入。
        wing_logs = note_blood_wing_hp_loss(self.state, entity, amount)
        if wing_logs:
            record["wing_recharge"] = wing_logs
        conversion = self._convert_blood_wing_loss(entity, amount, parent_ctx)
        if conversion:
            record["blood_wing_conversion"] = conversion
        return record

    def _convert_blood_wing_loss(self, entity: Entity, amount: int,
                                 parent_ctx: Optional[EffectContext | dict] = None) -> Optional[dict]:
        """血翼噬血模式：本回合实际失去的生命按等量回复结算。"""
        if (entity is None or amount <= 0 or entity is not self.state.player
                or not entity.has_status("噬血")):
            return None
        before = entity.current_hp
        heal_ctx = make_context(
            timing=self._current_context_timing(), source="血翼", source_type="consumable",
            actor=entity, target=entity, owner=entity, mechanic="heal",
            subtype="blood_wing_life_loss_conversion", amount=amount,
            parent_event_id=(parent_ctx.event_id if hasattr(parent_ctx, "event_id") else None),
            tags={"consumable", "blood_wing", "life_loss_conversion"})
        healed = self.state.apply_heal(entity, amount, ctx=heal_ctx)
        return {"lost": amount, "healing_requested": amount,
                "healing_actual": healed.get("actual_heal", entity.current_hp - before),
                "hp_after": entity.current_hp}

    def _settle_chenglu(self, entity: Entity, amount: int,
                           parent_ctx: Optional[EffectContext | dict] = None) -> Optional[dict]:
        """承露盏（遗物）：每累计失去10点生命，获得1点法力。本场累计，战始归零。

        挂在 _record_hp_loss_event 这条**唯一失血总账**上，所以不区分来源：
        燃命的生命支付、挨打、爆裂反噬……一律计入。这正是它与卖血循环
        （血炼周天 = 再生⇄燃命）配套的地方——燃命每轮支付生命 4X 本来是纯支出，
        现在每满 10 点返还 1 法力。

        余数滚存（chenglu_paid 记已兑换过的总额），所以"失去 7 + 失去 5"
        照样在第 10 点上结一次账，不会因为分笔挨打而永远凑不满。
        上限钳制照常生效：返还的法力仍然过 clamp，不能超过[法限]。
        """
        if entity is None or amount <= 0:
            return None
        if not self._relic_active(entity, "承露盏"):
            return None
        entity.hp_lost_this_battle = getattr(entity, "hp_lost_this_battle", 0) + amount
        paid = getattr(entity, "chenglu_paid", 0)
        gain = (entity.hp_lost_this_battle // 10) - (paid // 10)
        if gain <= 0:
            return None
        entity.chenglu_paid = (entity.hp_lost_this_battle // 10) * 10
        before = entity.current_mana
        # 2026-10-08：走统一入口，【勾魂】期间不生效
        actual = entity.gain_mana(gain)
        self.clamp_immortal_body(entity)
        consume_holder_passive_durability(entity, "承露盏", state=self.state)
        return {"relic": "承露盏", "hp_lost_total": entity.hp_lost_this_battle,
                "mana_gained": actual, "capped": actual < gain}

    # ---- 「失去生命后」统一拦截：绑定与兜底触发 (2026-08-30) ----
    def _hp_record_entities(self) -> list[Entity]:
        ents: list[Entity] = []
        if self.state.player is not None:
            ents.append(self.state.player)
        ents.extend(self.state.enemies)
        ents.extend(self.state.friends)
        ents.extend(self.state.employees)
        ents.extend(self.state.temp_friends)
        return ents

    def _bind_existing_hp_hooks(self) -> None:
        for entity in self._hp_record_entities():
            self._bind_hp_hook(entity)

    def _bind_intercept_hooks(self) -> None:
        """只重绑【庇护】/【脆弱】的失血拦截钩子（不动上限与反应窗口）。

        2026-11-09：轮回者在正式流程里由 `_bind_hp_hook` 绑完整引擎会同时打开
        属性封顶与「失去生命后」反应，改变大量既有结算。这里单独给一个轻量
        弱引用，让 `Entity.__setattr__` 的庇护/脆弱拦截照常工作即可。
        """
        for entity in self._hp_record_entities():
            self._bind_intercept_hook(entity)

    def _bind_hp_hook(self, entity: Optional[Entity]) -> None:
        if entity is None:
            return
        try:
            entity._hp_engine_ref = weakref.ref(self)
        except TypeError:
            pass  # 兜底：非可弱引用对象不绑定（正常 CombatEngine 均可弱引用）

    def _bind_intercept_hook(self, entity: Optional[Entity]) -> None:
        if entity is None:
            return
        try:
            entity._hp_intercept_ref = weakref.ref(self)
        except TypeError:
            pass

    # 2026-12-02：【庇护】的失血拦截 `_shelter_hp_loss` 已删除——庇护改为"免疫敌方将其
    # 选为[目标]的下X次效果"，消耗点在选中时（CombatEngine.consume_shelter_on_selection），
    # 不再作用于生命写入。

    def _fragile_hp_loss(self, entity: Entity, old: int, new: int) -> int:
        """【脆弱】：目标「下次失去生命」重复 X 次 → 本次实际失血按 X+1 份合并落地。

        挂在 ``Entity.current_hp`` 写入钩子上，因此攻击伤害、代价失血、直接失血、
        血限压顶等任何**真实**降血通道都生效（【庇护】自 2026-12-02 起改在"被选中"
        时整笔免疫，不再经过本钩子）。

        口径（规则正文同步写明）：重复份不另开「失去生命前/后」反应窗口，也不再
        触发另一层脆弱——同一笔结算内合并落地，避免「脆弱→不死不休→连击」无界
        连锁。同名状态合并（数值相加），消费时一次性清空全部层数。
        """
        if new >= old or old <= 0:
            return new
        statuses = [status for status in list(getattr(entity, "status_effects", []))
                    if status.name == "脆弱" and not status.is_expired and status.value > 0]
        if not statuses:
            return new
        repeats = sum(max(0, int(status.value)) for status in statuses)
        for status in statuses:
            entity.status_effects.remove(status)
        if repeats <= 0:
            return new
        loss = old - new
        return max(0, old - loss * (repeats + 1))

    # ---------- 【破碎】（2026-12-07 用户裁定，取代旧【全速】）----------
    def _consume_posui(self, entity: Entity) -> list[int]:
        """取走【破碎】全部层数并移除状态，返回各层数值（空列表＝未生效）。

        「接下来受到的每次伤害」是一个固定窗口：窗口内的每次伤害都按登记时的 X
        复制，不是逐次递减的次数量。消费点固定在 _apply_hostile_damage 入口
        （每次敌对伤害结算一次），故一次攻击的多段伤害各算一次窗口。
        """
        statuses = [status for status in list(getattr(entity, "status_effects", []) or [])
                    if status.name == "破碎" and not status.is_expired and status.value > 0]
        if not statuses:
            return []
        values = [max(0, int(status.value)) for status in statuses]
        for status in statuses:
            entity.status_effects.remove(status)
        return values

    def _apply_posui_copies(self, target: Entity, amount: int,
                            copies: int, damage_ctx: EffectContext) -> list[dict]:
        """按原伤害数值逐份复制，固定值直接扣生命。

        口径（2026-12-07 用户裁定）：
          * 复制份与原伤害**数值完全相同**——不重算来源、法力、攻击段数或任何伤害修正；
          * 复制份不再过护盾/减伤/倍率（裁定「按固定值直接扣生命」）；
          * 每份仍是一笔真实的「失去生命」：登记失血账、判命零，并参与「失去生命后」
            反应；但不另开「受到伤害前/后」窗口，也不再触发另一层【破碎】。
        """
        effects: list[dict] = []
        for index in range(max(0, int(copies))):
            if target is None or not target.is_alive or amount <= 0:
                break
            hp_before = target.current_hp
            self._hp_loss_recording += 1  # 由随后的 _record_hp_loss_event 接管
            previous_ctx = self._hp_loss_ctx
            self._hp_loss_ctx = damage_ctx
            try:
                target.current_hp = max(0, target.current_hp - amount)
            finally:
                self._hp_loss_recording -= 1
                self._hp_loss_ctx = previous_ctx
            lost = max(0, hp_before - target.current_hp)
            record = self._record_hp_loss_event(
                target, lost, damage_ctx, subtype="damage_copy",
                tags_extra={"posui"})
            if target.current_hp <= 0:
                # 染血嫁衣（第2批Q16）：复制伤害的致死溢出同样登记。
                target._pending_lethal_overflow = max(0, int(amount) - int(hp_before))
            died = (self._check_hp_zero_death(target, ctx=damage_ctx)
                    if target.current_hp <= 0 else False)
            effects.append({
                "type": "damage_copy", "index": index + 1,
                "target": target.name, "amount": amount, "lost": lost,
                "hp_after": target.current_hp, "died": died,
                "hp_loss_ctx": record,
            })
        return effects

    def _engine_owns(self, entity: Entity) -> bool:
        if entity is None:
            return False
        if entity is self.state.player:
            return True
        for lst in (self.state.enemies, self.state.friends,
                    self.state.employees, self.state.temp_friends):
            for e in lst:
                if e is entity:
                    return True
        return False

    def _on_entity_departed(self, entity: Entity, reason: str = "") -> None:
        """统一离场通知：朋友/员工永久离场时同样结算【送别】。"""
        self._settle_farewell(entity)

    def _settle_farewell(self, departed: Entity) -> None:
        """【送别】：朋友/员工死亡或离场时，持有者继承其剩余法力。

        死亡与永久离场走同一个结算点（`_on_entity_death` 与离场入口都会到这里）；
        用持有者的 `farewell_settled[runtime_id]=剩余法力` 幂等，避免死亡管线
        （离场→命零、两次通知）重复继承同一份法力。
        """
        if departed is None:
            return
        if not any(getattr(departed, "entity_type", "") == kind for kind in ("朋友", "员工")):
            return
        # 条文是「你的[朋友]或[员工]」：持有人在己方轮回者一侧，不看单位自己的 relics
        # （朋友/员工自带遗物不继承该条）。
        owner = self.state.player
        if owner is None or owner is departed or not owner.is_alive:
            return
        if not self.state._relic_active(owner, "送别"):
            return
        rid = getattr(departed, "runtime_id", "")
        if not rid:
            return
        settled = owner.farewell_settled
        mana = max(0, int(getattr(departed, "current_mana", 0) or 0))
        if rid in settled and settled[rid] >= mana:
            return
        settled[rid] = mana
        if mana <= 0:
            return
        departed.current_mana = 0
        gained = owner.gain_mana(mana)
        self.clamp_immortal_body(owner)

    def _on_entity_hp_fallen(self, entity: Entity, old: int, new: int) -> None:
        """Entity.__setattr__ 兜底钩子：任何未被既有入口接管的生命下降都走这里。

        被接管（_hp_loss_recording>0）时提前返回，避免双发；
        第2批§2 起反应自身失血不再豁免，连锁照常触发。
        未来新增道纹/遗物只要让 current_hp 变小，无需再手工接线。
        """
        if entity is None or not entity.is_alive:
            return
        if self._hp_loss_recording > 0:
            return
        if not self._engine_owns(entity):
            return  # 深拷贝快照/外部实体不越界触发
        ctx = self._hp_loss_ctx
        self._hp_loss_ctx = None  # 用完即清，避免残留上下文污染后续未接线的降血
        # 只检测“生命下降就触发”，不关心具体成因。触发后把结果登记到同一笔失血账，
        # 使血限压顶/血限支付/道纹直减等“由兜底钩子接管”的降血也可见、可追踪，
        # 与 ctx-rich 路径（_record_hp_loss_event）保持一致。
        logs = self._fire_after_life_lost(entity, ctx)
        record = None
        if logs:
            record = self._write_hp_loss_record(entity, old - new, ctx, "fallback_hp_loss", logs)
        fallback_loss = old - new
        wing_logs = note_blood_wing_hp_loss(self.state, entity, fallback_loss)
        if wing_logs and record is not None:
            record["wing_recharge"] = wing_logs
        conversion = self._convert_blood_wing_loss(entity, fallback_loss, ctx)
        if conversion and record is not None:
            record["blood_wing_conversion"] = conversion

    def _execute_diaoling(self, caster: Entity, exempt_targets: Entity | list[Entity],
                          threshold: int) -> list[dict]:
        """一次性【凋零】：按施放当次快照，判死除[目标]外的低生命角色。

        **豁免的是"本次发动的全部[目标]"这一个集合**，不是
        逐个目标分别结算。波及/多目标提交时 {A, B} 同属一个豁免集合——绝不能
        写成 `for t in targets:` 分次执行，否则 A 会把 B 判死、B 再把 A 判死，
        两个本该被豁免的目标互相杀。这里先固定豁免集合，再统一挑出待判死对象，
        最后一次性进入死亡管线。

        先收齐本次所有对象再进入统一死亡管线；不挂状态，也不因后续生命变化、
        死亡连锁或新角色入场追加检查。直接判死而非伤害，故绕过生命下限。
        """
        threshold = max(0, int(threshold))
        if isinstance(exempt_targets, (list, tuple, set)):
            exempt = {id(entity) for entity in exempt_targets if entity is not None}
        else:
            exempt = {id(exempt_targets)} if exempt_targets is not None else set()
        entities = list({
            entity.runtime_id: entity
            for entity in (self.state.get_all_player_side()
                           + self.state.get_all_enemy_side())
            if entity is not None and entity.is_alive
        }.values())
        pending = [
            entity for entity in entities
            if (id(entity) not in exempt
                and not getattr(entity, "is_departed", False)
                and not self.is_redemption_pending(entity)
                and not getattr(entity, "_death_triggers_emitted", False)
                and entity.current_hp <= threshold)
        ]
        effects = []
        for target in pending:
            if not target.is_alive or self.is_redemption_pending(target):
                continue
            ctx = make_context(
                timing=self._current_context_timing(),
                source="凋零", source_type="daowen",
                actor=caster, target=target, owner=caster,
                mechanic="death", subtype="diaoling", amount=threshold,
                tags={"daowen", "execution", "diaoling"},
            )
            died = self._check_hp_zero_death(
                target, ctx=ctx, bypass_hp_floor=True)
            if died:
                effects.append({
                    "type": "diaoling_execution", "target": target.name,
                    "threshold": threshold, "sources": [caster.name],
                })
        return effects

    # ========== 统一死亡判定 / 统一血限变化 ==========

    def _enter_yaoguai_dormancy(
        self, entity: Entity, ctx: Optional[EffectContext | dict] = None,
    ) -> bool:
        """妖怪命零转为休眠，不进入普通死亡触发、性格清除或尸体结算。"""
        if not getattr(entity, "is_created_being", False):
            return False
        if getattr(entity, "is_dormant", False):
            return True
        parent = normalize_context(ctx)
        dormant_ctx = make_context(
            timing=parent.timing if parent else self._current_context_timing(),
            source="妖怪休眠", source_type="rule",
            actor=parent.actor if parent else None,
            target=entity, owner=parent.owner if parent else None,
            mechanic="death", subtype="yaoguai_dormant", amount=0,
            tags=set(parent.tags) if parent else {"legacy_context"},
            parent_event_id=parent.event_id if parent else None,
        )
        entity.current_hp = 0
        entity.is_alive = False
        entity.is_dormant = True
        entity.is_summoned = False
        self._emit(CombatEventType.YAOGUAI_DORMANT,
                   actor=dormant_ctx.actor, target=entity, ctx=dormant_ctx.to_dict(),
                   cause=dormant_ctx.subtype)
        return True

    # ---- 第2批Q15/Q16/Q18 濒死保护助手----

    def _holds_named_item(self, entity, name: str) -> bool:
        # 遗物/消耗品走统一枚举；终音法器（染血嫁衣）走法器登记名册。
        if any(it.name == name for it in self.state.held_relics(entity)):
            return True
        if entity is self.state.player:
            owned = set(getattr(self.state, "artifacts_owned", []) or [])
            owned |= set(getattr(self.state, "artifacts", []) or [])
            return name in owned
        if self.state.on_enemy_side(entity):
            return name in set(getattr(self.state, "opponent_artifacts_owned", []) or [])
        return False

    def _sanxiang_item(self, entity):
        """三香通冥（Q15）：持有且耐久>0 才生效。"""
        for it in self.state.held_relics(entity):
            if it.name == "三香通冥" and (getattr(it, "current_uses", 0) or 0) > 0:
                return it
        return None

    def _tick_sanxiang_items(self, entity):
        """三香通冥（Q15）：[回终]耐久-1；归零毁灭，毁灭时仍归零标记待下回始命零。"""
        effects = []
        if not getattr(entity, "is_alive", False):
            return effects
        for it in list(self.state.held_relics(entity)):
            if it.name == "三香通冥" and (getattr(it, "current_uses", 0) or 0) > 0:
                it.current_uses -= 1
                effects.append({"type": "sanxiang_durability",
                                "target": getattr(entity, "name", ""),
                                "relic": "三香通冥", "remaining": it.current_uses})
                if it.current_uses <= 0:
                    self.state.discard_held_relic(entity, it)
                    if (entity.current_hp or 0) <= 0:
                        entity._sanxiang_exhausted_zero = True
        return effects

    def _minghun_partner(self, entity):
        """冥婚契约（Q18）：返回本场配对另一方（须存活且未离场），无配对返回 None。
        """
        pairs = getattr(self.state, "minghun_pairs", {}) or {}
        pid = pairs.get(getattr(entity, "runtime_id", ""))
        if not pid:
            return None
        for e in self._combat_entity_refs().values():
            if (e is not None and e is not entity
                    and getattr(e, "runtime_id", "") == pid
                    and e.is_alive and not getattr(e, "is_departed", False)):
                return e
        return None

    def _minghun_transfer_kill(self, partner, ctx) -> None:
        """冥婚转接致死（Q18）：承受方直接死亡（_force_lethal_zero + _on_entity_death），
        不触发承受方自身三香/嫁衣等保护连环。"""
        tctx = make_context(
            timing=getattr(ctx, "timing", "") or self._current_context_timing(),
            source=getattr(ctx, "source", "") or "冥婚契约",
            source_type=getattr(ctx, "source_type", "") or "relic",
            actor=partner, target=partner, owner=getattr(ctx, "owner", None),
            mechanic=getattr(ctx, "mechanic", ""), subtype=getattr(ctx, "subtype", ""),
            amount=getattr(ctx, "amount", 0),
            tags=set(getattr(ctx, "tags", ()) or ()) | {"minghun_transfer"},
            parent_event_id=getattr(ctx, "event_id", ""))
        self._force_lethal_zero(partner)
        self._on_entity_death(partner, ctx=tctx)

    def _resolve_jiayi_transform(self, entity, overflow: int, ctx=None) -> bool:
        """染血嫁衣（Q16）：生命归零时化身嫁衣鬼——超出致死之伤D取最近平方数得X，
        对致死来源（缺省任一敌人）发动一次【阴阳X】，回复等同实际造成的伤害；
        回复后生命>0 变回人形存活，否则直接死亡（D=0 不触发，由调用方判死）。"""
        d_val = int(overflow or 0)
        if d_val < 1:
            return False
        # 目标：致死来源优先（ctx.actor 存活且敌对），否则任一存活敌人
        target = None
        hint = getattr(ctx, "actor", None) if ctx is not None else None
        if (hint is not None and hint is not entity and getattr(hint, "is_alive", False)
                and self.state.are_hostile(entity, hint)):
            target = hint
        else:
            for e in self._combat_entity_refs().values():
                if (e is not None and e is not entity and e.is_alive
                        and not getattr(e, "is_departed", False)
                        and self.state.are_hostile(entity, e)):
                    target = e
                    break
        if target is None:
            return False
        entity.is_alive = True  # 化身期间视同存活；失败由统一入口正式判死
        self._jiayi_resolving = True
        try:
            res = self._apply_relic_yinyang_damage(
                entity, target, d_val, source_name="染血嫁衣",
                source_type="relic", subtype="jiayi_yinyang",
                tags=("relic", "jiayi"))
        finally:
            self._jiayi_resolving = False
        actual = int(res.get("actual_damage", 0) or 0)
        if actual <= 0 or not entity.is_alive or getattr(entity, "_death_triggers_emitted", False):
            return False
        heal_ctx = make_context(
            timing=self._current_context_timing(), source="染血嫁衣",
            source_type="relic", actor=entity, target=entity, owner=entity,
            mechanic="heal", subtype="jiayi_heal", amount=actual,
            tags={"relic", "jiayi"})
        self.state.apply_heal(entity, actual, ctx=heal_ctx)
        return bool(entity.is_alive and (entity.current_hp or 0) > 0)

    def _check_hp_zero_death(
        self, entity: Optional[Entity],
        ctx: Optional[EffectContext | dict] = None,
        *, bypass_hp_floor: bool = False,
    ) -> bool:
        """统一“生命归零 → 命零”判定。

        任何使生命可能归零的状态变化（伤害 / 代价 / 血限压迫 / 迷失 / 特殊事件）
        都必须用这一个入口收口，禁止再写 `entity.is_alive = False`。
        返回本次调用是否判定了死亡（已死者返回 False，保持幂等）。

        注意：本方法只负责“判定 + 通知”，不做任何濒死保护——
        濒死/保护（负岳碑、断尾求生）在伤害管线更早的 mitigation 阶段完成，
        走到这里说明保护已经没有拦住。
        """
        with resolution_frame(self, KIND_DEATH, "命零",
                              getattr(entity, "name", "?")):
            return self._check_hp_zero_death_inner(
                entity, ctx, bypass_hp_floor=bypass_hp_floor)

    def _check_hp_zero_death_inner(
        self, entity: Optional[Entity],
        ctx: Optional[EffectContext | dict] = None,
        *, bypass_hp_floor: bool = False,
    ) -> bool:
        """命零判定的实现体（对外契约见 _check_hp_zero_death）。"""
        if entity is None or (entity.current_hp > 0 and not bypass_hp_floor):
            return False
        # 永久离场（雕塑/癌变/还债/救赎/逃跑）不是命零，绝不在此处宣布死亡；【封印】暂离不走本管线。
        if getattr(entity, "is_departed", False):
            return False
        # 已经走过统一死亡管线（含 Entity.take_damage 先翻了 is_alive 的情况）就不重复触发。
        if getattr(entity, "_death_triggers_emitted", False):
            return False
        # ---- 第2批Q15/Q16/Q18：濒死保护统一挂在本入口----
        # 致死溢出量由伤害管线在致死瞬间登记（_pending_lethal_overflow），读后即清。
        _overflow = int(getattr(entity, "_pending_lethal_overflow", 0) or 0)
        entity._pending_lethal_overflow = 0
        _norm_ctx = normalize_context(ctx)
        # Q18 冥婚契约：致死类特殊事件（癌变/凡庸）改为配对另一方承受该次死亡；
        # 迷失/崩溃的旁路在各自结算点单独转接（cost_payment）。承受方直接死亡，不连环触发保护。
        if _norm_ctx is not None and (
                getattr(_norm_ctx, "mechanic", "") == "cancer"
                or getattr(_norm_ctx, "subtype", "") == "mediocrity"):
            _partner = self._minghun_partner(entity)
            if _partner is not None:
                self._minghun_transfer_kill(_partner, _norm_ctx)
                entity.is_alive = True
                entity.heal(1, cancer_excluded=True)
                if getattr(_norm_ctx, "mechanic", "") == "cancer":
                    entity.is_cancer = False
                    entity.is_proliferated = False
                return True
        if not bypass_hp_floor:
            _jiayi_attempted = False
            # Q16 染血嫁衣优先于三香：D（超出致死之伤）≥1 时化身嫁衣鬼发动一次阴阳X；
            # 无次数上限（每次归零都可触发），直接死亡类 bypass 不进本分支。
            if (_overflow >= 1
                    and not getattr(self, "_jiayi_resolving", False)
                    and self._holds_named_item(entity, "染血嫁衣")):
                _jiayi_attempted = True
                if self._resolve_jiayi_transform(entity, _overflow, _norm_ctx):
                    return False
                if getattr(entity, "_death_triggers_emitted", False):
                    return True
                # 化身失败 → 落入下方即时死亡分支：嫁衣条文「否则直接死亡」属条目致死，
                # 按第2批§2 当即生效，不再吃三香、也不等下回始。
            if not _jiayi_attempted and self._sanxiang_item(entity) is not None:
                # Q15 三香通冥：生命归零时不会死亡（直接死亡类 bypass 不豁免）；
                # 回终扣耐久在 combat 回终结算。
                entity.is_alive = True
                if _norm_ctx is not None and getattr(_norm_ctx, "mechanic", "") == "cancer":
                    entity.is_cancer = False
                    entity.is_proliferated = False
                return False
        if (not bypass_hp_floor and not _jiayi_attempted
                and not getattr(entity, "is_created_being", False)):
            # 妖怪（造物）hp=0 即转休眠是种族条目效果，不走延迟（_on_entity_death 分流）。
            # 第2批§2乙：普通归零延迟命零——保护链（嫁衣/三香/冥婚）已在本入口
            # 走完仍归零者，生命停在0 并挂起，期间可被回复救回；到下回合开始
            # 时仍为0 才由 round_start 结算命零（条目致死/化身失败走即时分支）。
            entity.is_alive = True
            self._hp_loss_recording += 1
            try:
                object.__setattr__(entity, "current_hp", 0)
            finally:
                self._hp_loss_recording -= 1
            entity._death_pending_round_start = True
            # 登记原始致死上下文：下回始命零结算时透传，父链不退化为 legacy_death。
            entity._death_pending_ctx = (_norm_ctx.to_dict()
                                         if _norm_ctx is not None else None)
            return False
        self._hp_loss_recording += 1  # 命零置血=死亡收尾，不触发「失去生命后」
        try:
            if bypass_hp_floor:
                # 【凋零】是直接判死，不是把生命降到0的伤害；【不死】的生命下限
                # 不把阈值斩杀改写成存活。生命归零与通知仍只走本统一死亡入口。
                object.__setattr__(entity, "current_hp", 0)
            else:
                entity.current_hp = 0
            entity.is_alive = False
        finally:
            self._hp_loss_recording -= 1
        self._on_entity_death(entity, ctx=ctx)
        if getattr(entity, "is_dormant", False):
            return True
        return True

    def _record_blood_limit_event(
        self, entity: Entity, delta: int,
        parent_ctx: Optional[EffectContext] = None,
        *, source: str = "", source_type: str = "", subtype: str = "",
        actor: Optional[Entity] = None, owner: Optional[Entity] = None,
        tags: Optional[set[str]] = None,
    ) -> Optional[dict]:
        """记录一次血限变化的来源上下文，并发出 BLOOD_LIMIT_CHANGED 事件。

        血限变化是因果链的中间跳（伤害 → 血限下降 → 依赖血限的效果），
        没有它，“血限为什么掉”只能靠 Hook 自己猜。
        """
        if entity is None or delta == 0:
            return None
        if tags is None:
            base = set(parent_ctx.tags) if parent_ctx else {"legacy_context"}
            tags = base | {"blood_limit_loss" if delta < 0 else "blood_limit_gain"}
        ctx = make_context(
            timing=parent_ctx.timing if parent_ctx else self._current_context_timing(),
            source=source or (parent_ctx.source if parent_ctx else "legacy_blood_limit"),
            source_type=source_type or (parent_ctx.source_type if parent_ctx else "legacy"),
            actor=actor if actor is not None else (parent_ctx.actor if parent_ctx else None),
            target=entity,
            owner=owner if owner is not None else (parent_ctx.owner if parent_ctx else None),
            mechanic="blood_limit_change",
            subtype=subtype or ("cut" if delta < 0 else "gain"),
            amount=delta,
            tags=tags,
            parent_event_id=parent_ctx.event_id if parent_ctx else None,
        )
        record = ctx.to_dict()
        events = getattr(entity, "_blood_limit_events", None)
        if events is None:
            entity._blood_limit_events = []
            events = entity._blood_limit_events
        events.append(record)
        self._emit(
            CombatEventType.BLOOD_LIMIT_CHANGED,
            actor=ctx.actor, target=entity, ctx=record,
            delta=delta, blood_limit_after=entity.blood_limit,
        )
        return record

    def _heal_blocked(self, entity: Entity) -> bool:
        """目标是否被禁疗：只有【坏死】这一个「无法获得[回复]」的实现。

        删除【镇尸】（与【坏死】硬重复）后，禁疗的判定点收敛为单一来源。
        """
        return entity is not None and entity.has_status("坏死")

    def _apply_blood_limit_change(
        self, entity: Entity, delta: int, source: str, polarity: str,
        *, ctx: Optional[EffectContext | dict] = None,
        source_type: str = "", subtype: str = "",
        actor: Optional[Entity] = None, owner: Optional[Entity] = None,
        tags: Optional[set[str]] = None,
        clamp_hp: bool = True, lethal: bool = True,
        sync_current_hp: bool = True,
    ) -> dict:
        """血限变化的统一入口：直写面板 → 增益同步生命 → 记录来源 → 封顶/命零。

        规则性血限增长按实际增加量等额抬高当前生命；这是资源同步，不是回复，
        不计累计治疗或回复反应。关系同步、精确快照恢复等由调用方显式设置当前生命时，
        应传 ``sync_current_hp=False``，避免把绝对值对齐误算成增益。
        """
        parent = normalize_context(ctx)
        hp_before = entity.current_hp
        # 第三批§2：本入口显式同步当前生命（提高抬高、降低等额降），故抑制
        # Entity.__setattr__ 的中央同步，避免双算；sync_current_hp=False 的
        # 绝对对齐调用方同样抑制，由其自行设定当前生命。
        _prev_suppressed = bool(entity.__dict__.get("_limit_sync_suppressed", False))
        object.__setattr__(entity, "_limit_sync_suppressed", True)
        try:
            applied = self._battle_delta(entity, "blood_limit", delta, source, polarity)
        finally:
            object.__setattr__(entity, "_limit_sync_suppressed", _prev_suppressed)
        if applied > 0 and sync_current_hp:
            entity.current_hp = max(0, int(entity.current_hp) + applied)
        bl_ctx = self._record_blood_limit_event(
            entity, applied, parent, source=source, source_type=source_type,
            subtype=subtype, actor=actor, owner=owner, tags=tags)
        _before_fired = False
        if (applied < 0 and sync_current_hp and clamp_hp
                and not self.state.hp_overflow_exempt(entity)):
            # 第三批§2：上限降低等额降低当前生命（不是只封顶）；下压前先发
            # 「失去生命前」，实际下压由 Entity.__setattr__ 发「失去生命后」。
            if hp_before > 0:
                self._fire_before_life_lost(entity, bl_ctx or parent)
                _before_fired = True
            self._hp_loss_ctx = bl_ctx or parent
            entity.current_hp = max(0, int(entity.current_hp) + applied)
        if clamp_hp:
            # 血限压降导致的当前生命下降同样是失血；统一交给
            # Entity.__setattr__ 的「失去生命后」钩子触发，不再手工接线。
            # 「失去生命前」：血限压迫即将把当前生命压下来。
            if not _before_fired and entity.current_hp > entity.effective_blood_limit():
                self._fire_before_life_lost(entity, bl_ctx or parent)
            self._hp_loss_ctx = bl_ctx or parent
            # 【增殖】无限血限持有者豁免血限压顶（生命可超血限）。
            if not self.state.hp_overflow_exempt(entity):
                entity.current_hp = min(entity.current_hp, entity.effective_blood_limit())
        # 复合效果由调用方在生命与面板对齐之后再检查，不在中间快照上判定。
        events = (self.on_threshold_input_changed(entity, "血限", bl_ctx or parent)
                  if clamp_hp and lethal and applied else {})
        died = events.get("lost_resolution", {}).get("lost") == "death"
        if lethal and not died and not events.get("redemption"):
            died = self._check_hp_zero_death(entity, ctx=context_only(bl_ctx or parent))
        result = {"applied": applied, "ctx": bl_ctx, "died": died, **events}
        # 第三批§6：通用负债检查挂面板削减路径——血限下调使负债上限收缩时，
        # 既有负余额跌破新上限当场还债（不限回终结算点）。
        if applied < 0:
            debt_result = self.check_debt_limit(entity)
            if debt_result:
                result["debt_result"] = debt_result
        return result

    @staticmethod
    def _relic_yinyang_hits(total: int, hit_damages=None, *, exact: bool = False) -> list[int]:
        """遗物固定伤害阴阳化（第2批§2）：原固定伤害 D 改阴阳X，X² 取离 D 最近的
        平方数；逐击为 X 次非负整数、总和≤X²。未指定分配时每击 X（总和恰为 X²，
        即最近平方数本身）。持有者可用 ``hit_damages`` 自选分配（长度 X、总和≤X²）。

        ``exact=True`` 只用于公式伤害（如回锋刀回始缺口伤 3×缺口）：不是固定伤害，
        不做最近平方吸附，X=⌈√总和⌉、总和必须恰为原值，未指定时均分。
        """
        total = int(total)
        if exact:
            x = math.ceil(math.sqrt(total)) if total > 0 else 0
            if hit_damages is None:
                if x == 0:
                    return []
                base, rem = divmod(total, x)
                return [base + 1 if i < rem else base for i in range(x)]
            hits = list(hit_damages)
            if (len(hits) != x
                    or any(not isinstance(h, int) or isinstance(h, bool) or h < 0 for h in hits)
                    or sum(hits) != total):
                raise ValueError(f"阴阳分配必须为{x}次非负整数且总和={total}，收到{hits}")
            return hits
        if total <= 0:
            x = 0
        else:
            lo = math.isqrt(total)
            # lo² 与 (lo+1)² 距离比较（中点为 lo²+lo+0.5，整数 D 无平局）
            x = lo if total - lo * lo <= (lo + 1) * (lo + 1) - total else lo + 1
        if hit_damages is None:
            if x == 0:
                return []
            return [x] * x
        hits = list(hit_damages)
        if (len(hits) != x
                or any(not isinstance(h, int) or isinstance(h, bool) or h < 0 for h in hits)
                or sum(hits) > x * x):
            raise ValueError(f"阴阳分配必须为{x}次非负整数且总和≤{x * x}，收到{hits}")
        return hits

    def _apply_relic_yinyang_damage(self, holder: Entity, target: Entity, total: int, *,
                                    source_name: str, hit_damages=None,
                                    allow_flying_target: bool = False,
                                    use_selection: bool = True,
                                    source_type: str = "consumable",
                                    subtype: str = "relic",
                                    tags: tuple = (), exact_total: bool = False) -> dict:
        """以阴阳逐击结算遗物固定伤害（每击一次选中；0伤也是一次伤害判定）。

        ``exact_total=True`` 时按公式伤害精确结算（不做最近平方吸附）。"""
        hits = self._relic_yinyang_hits(total, hit_damages, exact=exact_total)
        details: list = []
        sheltered_hits = 0
        for hit_amt in hits:
            if target is None or not target.is_alive:
                break
            ctx = {
                "timing": self._current_context_timing(),
                "source": source_name, "source_type": source_type,
                "actor": holder, "target": target,
                "owner": holder, "mechanic": "damage", "subtype": subtype,
                "amount": hit_amt, "tags": tuple(tags),
            }
            selection = None
            if use_selection and holder is not None and self.state.are_hostile(holder, target):
                selection = self.begin_hostile_selection(
                    holder, target, allow_flying_target=allow_flying_target)
                try:
                    if selection is not None and not selection.get("selected", True):
                        sheltered_hits += 1
                        details.append({"amount": hit_amt, "sheltered": True, "blocked": True})
                        continue
                    detail = self._apply_hostile_damage(target, hit_amt, source=holder, ctx=ctx)
                finally:
                    if selection is not None:
                        self.end_hostile_selection(target, selection)
            else:
                detail = self._apply_hostile_damage(target, hit_amt, source=holder, ctx=ctx)
            details.append(detail)
        actual = sum(int(d.get("actual_damage", 0) or 0) for d in details if isinstance(d, dict))
        return {
            "x": len(hits), "hits": hits, "total": int(sum(hits)),
            "details": details, "sheltered_hits": sheltered_hits,
            "actual_damage": actual,
            "hp_after": target.current_hp if target is not None else None,
            "died": False if target is None else not target.is_alive,
        }

    def _apply_hostile_damage(self, target: Entity, amount: int,
                              damage_type: str = DamageType.NORMAL.value,
                              source: Optional[Entity] = None,
                              ctx: Optional[EffectContext | dict] = None) -> dict:
        """
        对target造成外部/敌对伤害的统一入口（通过 HookManager 全生命周期调度）。
        ctx 为兼容层来源上下文，不改变既有伤害结算顺序和返回核心字段。

        结算顺序总则（2026-12-27 B6 统一）：各段是先后依存的变换阶段
        （落点改道→来源修正→目标转换/拦截→吸收层→状态调整窗→失血），
        阶段之间按管线位置进行、不构成同时结算；同一阶段内相互竞争的
        效果一律按生效先后（effect_sequence 戳升序）——格挡/化力戳序、
        来源域折叠戳序、incoming 状态调整窗戳序均为此口径。
        """
        # 【万钧印】：别人要造成伤害时，在入口（百炼/来源修正/化力之前）询问
        # 实际持有者。选用才耗1点耐久，并把这一段改落在伤害来源身上；
        # 改道后的那一次不再被改道（tag 防递归），代价不是伤害不触发。
        if (isinstance(amount, int) and not isinstance(amount, bool) and amount > 0
                and damage_type != "代价"
                and source is not None and source is not target
                and getattr(source, "is_alive", False)
                and getattr(target, "is_alive", False)):
            _ctx_tags = (set(ctx.get("tags") or ()) if isinstance(ctx, dict)
                         else set(getattr(ctx, "tags", None) or ()))
            _ctx_subtype = (ctx.get("subtype") if isinstance(ctx, dict)
                            else getattr(ctx, "subtype", None))
            if "wanjunyin_converted" not in _ctx_tags and _ctx_subtype != "wanjunyin_redirect":
                _wj_item = self._wanjunyin_item(target)
                if _wj_item is not None and self.ask_settlement_choice(
                        target, key="damage_redirect", question="是否发动万钧印，将该次伤害改落到来源身上？",
                        options=("use", "decline"), default="decline",
                        context={"relic": _wj_item.name, "source_id": source.runtime_id, "source": source.name,
                                 "amount": amount, "remaining_uses": (_wj_item.current_uses
                                     if _wj_item.current_uses is not None else "不计耐久"),
                                 "durability_cost": int(_wj_item.current_uses is not None
                                                         and _wj_item.personality != "痴迷")}) == "use":
                    _wj_item.use()
                    _redirect_ctx = {
                        "timing": self._current_context_timing(),
                        "source": "万钧印", "source_type": "relic",
                        "actor": target, "target": source, "owner": target,
                        "mechanic": "damage", "subtype": "wanjunyin_redirect",
                        "amount": amount,
                        "tags": _ctx_tags | {"wanjunyin_converted", "relic"},
                    }
                    _detail = dict(self._apply_hostile_damage(
                        source, amount, damage_type, target, ctx=_redirect_ctx))
                    _detail["wanjunyin"] = {
                        "relic": "万钧印", "original_target": target.name,
                        "converted_to": source.name,
                        "note": "万钧印：该次伤害改为由造成伤害者自己承受",
                    }
                    return _detail
        # 【百炼】窗口标记：使用消耗品期间伤害数值翻倍（同步窗口内设置）。
        _bailian_mult = int(getattr(self.state, "_consumable_effect_multiplier", 1) or 1)
        if _bailian_mult > 1 and amount > 0:
            amount = amount * _bailian_mult
        amount = validate_damage_amount(amount, "CombatEngine._apply_hostile_damage.amount")
        damage_ctx, legacy_ctx = self._damage_context(target, amount, damage_type, source, ctx)
        if amount < 0:
            return self._damage_noop_result(
                target, amount, damage_type, damage_ctx, legacy_ctx,
                reason="negative_damage_input",
            )
        # 【伤害增减】（Issue #150 P3，2026-12-20 用户裁定 literal 口径）：
        # source 侧的 全力/强化/弱化/龙族利爪 按施加顺序折叠，改写本次伤害数值。
        # 落点：百炼/validate/负值 no-op 之后，永生/蒙蔽/化力与格挡、乘区之前；
        # 0 伤击同样改写；仅排除「代价」——直接失血不经过本入口，不受影响。
        # 语义（规则正文）：全力 = set source.法限；龙族利爪（第2批Q14）= 本次伤害翻倍；
        #   强化 += 层数值；弱化 -= 层数值（下限 0）。
        if source is not None and damage_type != "代价":
            from ..effect_overrides import resolve as resolve_status_domain
            _source_mana_limit = int(getattr(source, "mana_limit", 0) or 0)

            def _adjust_set_mana_limit(_status, current):
                return _source_mana_limit

            def _adjust_set_claw(_status, current):
                return current * 2

            def _adjust_add(status, current):
                return current + int(getattr(status, "value", 0) or 0)

            def _adjust_sub(status, current):
                return max(0, current - int(getattr(status, "value", 0) or 0))

            adjusted_amount = resolve_status_domain(source, "damage", amount, {
                "全力": _adjust_set_mana_limit,
                "龙族利爪": _adjust_set_claw,
                "强化": _adjust_add,
                "弱化": _adjust_sub,
            })
            if adjusted_amount != amount:
                amount = int(adjusted_amount)
                # 上下文按改写后的数值重建（调用方显式 ctx 原样透传，与百炼同口径）。
                damage_ctx, legacy_ctx = self._damage_context(
                    target, amount, damage_type, source, ctx)
        # 【永生】：受到的伤害改为回复等量生命。
        # 只改「伤害」通道：直接失血（_raw_hp_loss）与代价不是伤害，不在此转换；
        # 回复照常过统一回复口（【坏死】等回复封锁照旧生效）。
        if amount > 0 and damage_type != "代价" and target.has_status("永生"):
            healed = self.state.apply_heal(target, amount, ctx=damage_ctx)
            cancer = self.check_cancer(target)
            redemption = (self.check_redemption(target)
                          if healed.get("actual_heal", 0) > 0 and target.is_alive else None)
            return {"raw_damage": amount, "actual_damage": 0, "shield_absorbed": 0,
                    "hp_after": target.current_hp, "died": False,
                    "converted_to_heal": True, "heal": healed,
                    "cancer": cancer, "redemption": redemption}
        # 【强光探照灯·蒙蔽】：持有「蒙蔽」状态的施害者接下来N次「造成的伤害」
        # 无效——统一伤害入口拦截，凡能造成伤害的都算（普攻/道纹/法术步骤/消耗品）。
        # 每个伤害实例消耗1层；直接失血与代价不是伤害，不在此拦截。
        if (amount > 0 and damage_type != "代价" and source is not None
                and source.has_status("蒙蔽")):
            for s in source.status_effects:
                if s.name == "蒙蔽" and s.value > 0:
                    s.value -= 1
                    if s.value <= 0:
                        source.status_effects.remove(s)
                    break
            return {"raw_damage": amount, "actual_damage": 0, "shield_absorbed": 0,
                    "hp_after": target.current_hp, "died": False,
                    "blocked_by": "蒙蔽"}
        # 【化力 X】：支付X点法力获得X层化力，每层抵消1次0～∞伤害（全额抵消当次
        # 伤害实例），持续∞。0伤害照样消耗1层；代价不是伤害，不消耗化力；
        # 直接失去生命走 _raw_hp_loss，不经本入口，同样不消耗化力。
        if damage_type != "代价":
            huali_status = next(
                (st for st in (getattr(target, "status_effects", []) or [])
                 if st.name == "化力" and not st.is_expired
                 and int(getattr(st, "value", 0) or 0) > 0), None)
            if huali_status is not None:
                # 第三批§2：删除化力/格挡固定分段序，按生效先后结算——格挡段取
                # gain_shield 的实体时钟戳（现存盾的生效戳），化力段取状态
                # effect_sequence；格挡戳更早则先吸收，剩余再由化力抵消
                # （剩余为0时化力层数照样消耗，条文「0伤害照样消耗1层」）。
                # 无戳盾（直写 shield 的旧路径）戳为 None，按旧固定序化力在先。
                _shield_absorbed_early = 0
                _shield_stamp = getattr(target, "_shield_effect_sequence", None)
                _huali_stamp = int(getattr(huali_status, "effect_sequence", 0) or 0)
                _shield_first = (
                    int(getattr(target, "shield", 0) or 0) > 0
                    and _shield_stamp is not None
                    and int(_shield_stamp) < _huali_stamp
                    and not (source is not None and damage_type != "代价"
                             and hasattr(source, "has_status")
                             and source.has_status("贯穿")))
                _raw_before_shield = int(amount)
                if _shield_first:
                    _shield_absorbed_early = target._absorb_shield(amount)
                    amount = max(0, int(amount) - int(_shield_absorbed_early))
                huali_status.value = max(0, int(huali_status.value or 0) - 1)
                charges_left = max(0, int(huali_status.value or 0))
                if charges_left <= 0:
                    try:
                        target.status_effects.remove(huali_status)
                    except ValueError:
                        pass
                return {"raw_damage": _raw_before_shield, "actual_damage": 0,
                        "shield_absorbed": int(_shield_absorbed_early),
                        "hp_after": target.current_hp, "died": False,
                        "blocked_by": "化力", "huali_absorbed": max(0, int(amount)),
                        "huali_charges_left": charges_left}
        # 结算生命周期：深度/预算保险丝与可追踪性统一由 ResolutionContext 记账
        # （见 engine/resolution.py）。阈值 64 与既有 MAX_EFFECT_CHAIN_DEPTH 同义，
        # 实测合法峰值 5，故行为不变——只在真出现 A→B→A 循环时截断成可诊断异常。
        hp_before = target.current_hp
        shield_before = getattr(target, "shield", 0)
        # 【破碎】（2026-12-07 用户裁定，取代旧【全速】）：目标接下来受到的
        # **每次**伤害额外复制X次。层数在本次结算入口取一次快照——复制份属于
        # 同一次结算窗口，不因为多段伤害而在各段之间递减；窗口在本次结算结束后
        # 一次性消费（与【脆弱】的合并落地同一口径，避免复制份自我增殖）。
        posui_values = self._consume_posui(target) if amount > 0 and damage_type != "代价" else []
        with resolution_frame(self, KIND_DAMAGE, damage_ctx.source,
                              getattr(target, "name", "?"), amount):
            self._hp_loss_recording += 1  # 伤害失血由 _record_hp_loss_event 接管，抑制兜底钩子
            try:
                detail = self._apply_hostile_damage_inner(
                    target, amount, damage_type, source, damage_ctx, legacy_ctx)

                # 饥荒的偏爱：造成实际伤害后，削减目标等量法限；当前法力同步封顶。
                # 只在统一敌对伤害入口结算，避免道纹/攻击等不同来源重复触发。
                # 复制份在原件完整落地（含庇护整笔免疫、格挡、减伤、命零）之后
                # 才结算：原伤害没落地就没有"受到的伤害"可复制。
                if posui_values and detail.get("actual_damage", 0) > 0:
                    copies = sum(posui_values)
                    detail["posui"] = {
                        "copies": copies,
                        "layers": posui_values,
                        "damage_copied": amount,
                        "effects": self._apply_posui_copies(
                            target, amount, copies, damage_ctx),
                    }
                if (source is not None and "饥荒的偏爱" in getattr(source, "preferences", [])
                        and isinstance(detail, dict) and not detail.get("no_op")):
                    mana_loss = min(max(0, int(getattr(target, "mana_limit", 0))),
                                    max(0, int(detail.get("actual_damage", 0) or 0)))
                    if mana_loss:
                        target.set_limit_before_threshold_check("mana_limit", target.mana_limit - mana_loss)
                        target.current_mana = min(target.current_mana, target.mana_limit)
                        detail.update(self.on_threshold_input_changed(target, "法限", damage_ctx))
                        detail["famine_preference"] = {
                            "target": target.name, "mana_limit_reduced": mana_loss,
                            "mana_limit_after": target.mana_limit,
                        }
                return detail
            finally:
                self._hp_loss_recording -= 1
                note_delta(self, "hp", hp_before, target.current_hp)
                # 护盾吸收也要看得见：否则「打了却没掉血」在 trace 上是空白的
                note_delta(self, "shield", shield_before,
                           getattr(target, "shield", 0))

    def _apply_hostile_damage_inner(
        self, target: Entity, amount: int, damage_type: str,
        source: Optional[Entity], damage_ctx: EffectContext, legacy_ctx: bool,
    ) -> dict:
        original_damage = amount
        defer_active = (damage_type != "代价"
                        and self._relic_active(target, "缓厄沙漏"))
        # 逆血龙鳞：本回合实际失血累计转为本次造成伤害的固定加值。
        if source is not None and self._relic_active(source, "逆血龙鳞"):
            bonus = max(0, int(getattr(source, "hp_lost_this_round", 0) or 0))
            if bonus > 0:
                amount += bonus
                consume_holder_passive_durability(source, "逆血龙鳞", state=self.state)
        amount = validate_damage_amount(
            self.hook_manager.apply_multiplier_adjust(target, amount, damage_type, source, self.state),
            "CombatEngine.apply_multiplier_adjust.result")
        if amount < 0:
            return self._damage_noop_result(
                target, amount, damage_type, damage_ctx, legacy_ctx,
                reason="negative_damage_after_multiplier_adjust",
                original_damage=original_damage,
            )
        # 道纹持续状态则在格挡之后进入同一 X 排序窗口。
        # 癫狂之脑（第2批§3）：每回合出手+1（预算侧），受到的伤害翻倍——不再区分
        # 攻击行动与其它通道；代价不是伤害、不翻倍，直接失血不经过本入口。
        # 倍率发生在格挡/护盾之前，千荆甲反噬也按翻倍后的数值等量反射。
        if (damage_type != "代价"
                and self._relic_active(target, "癫狂之脑")):
            amount = validate_damage_amount(
                amount * 2, "CombatEngine.狂脑伤害倍率.result")
            consume_holder_passive_durability(target, "癫狂之脑", state=self.state)
        # 震岳龙躯：单次伤害超过10点的部分免疫；在伤害减免/格挡前将该次伤害封顶为10。
        if self._relic_active(target, "震岳龙躯") and amount > 10:
            amount = 10

        # 1. 伤害重定向 (背负；【嫁祸】2026-10-11 已删除)
        redirected_target = self.hook_manager.apply_redirection(target, damage_type, self.state)
        if redirected_target is not None:
            redirected_ctx = make_context(
                timing=damage_ctx.timing, source=damage_ctx.source,
                source_type=damage_ctx.source_type, actor=damage_ctx.actor,
                target=redirected_target, owner=damage_ctx.owner,
                mechanic="damage", subtype=damage_ctx.subtype, amount=amount,
                tags=set(damage_ctx.tags) | {"redirected"},
                parent_event_id=damage_ctx.event_id,
            )
            return self._apply_hostile_damage(redirected_target, amount, damage_type, source, ctx=redirected_ctx)

        # 2. 受到伤害前反噬 (千荆甲遗物：别人造成伤害前，攻击者受等量失血)
        before_res = self.hook_manager.apply_before_damage(target, amount, damage_type, source, self.state)
        # 千荆甲（第2批§3）：别人对你造成伤害**前**，其失去等量生命——不再限于
        # 攻击行动；代价不是伤害、不触发。反噬本身是"直接失血"，不经过伤害入口，
        # 因此不会连环触发千荆甲/活血衣。归因口径：这笔失血记【千荆甲】。
        reflect_amount = 0
        if (source is not None and source is not target
                and damage_type != "代价" and amount > 0
                and self._relic_active(target, "千荆甲")):
            reflect_amount = self.hook_manager.reflect_attack_damage(
                target, amount, source, self.state)
        if reflect_amount > 0:
            self._resolve_reflect_aftermath(source, reflect_amount, damage_ctx, target)
            if not source.is_alive:
                # 与旧【爆裂】同口径：反噬把攻击者打死的这一击不再落地
                # （攻击者已命零，本次攻击的伤害被压制为 0）。
                suppressed = self._damage_noop_result(
                    target, amount, damage_type, damage_ctx, legacy_ctx,
                    reason="qianjingjia_suppress",
                    original_damage=original_damage,
                )
                suppressed["qianjingjia_suppress"] = True
                return suppressed

        # 3. 基础扣血。贯穿：你造成的伤害（任意通道）无视格挡；代价仍按代价结算。
        apply_type = damage_type
        if (source is not None and damage_type != "代价"
                and hasattr(source, "has_status") and source.has_status("贯穿")):
            apply_type = "无视格挡"

        # 4. 濒死伤害拦截与保护 (负岳碑 / 断尾求生)。保护需要看到
        # 真正会落地的数值，故在不修改实体的前提下预演一次「格挡→持续状态
        # X 排序」；真实扣血时 take_damage 会按同一函数再结算一次。
        shield_before_preview = getattr(target, "shield", 0)
        if apply_type == "无视格挡" or damage_type == "代价":
            preview_after_shield = amount
            preview_shield_absorbed = 0
        else:
            preview_after_shield = max(0, amount - shield_before_preview)
            preview_shield_absorbed = max(0, min(amount, shield_before_preview))
        preview_rule_context = DamageResolutionContext(
            event_id=damage_ctx.event_id,
            attacker=source,
            recipient=target,
            damage_type=apply_type,
            original_damage=original_damage,
            incoming_damage=amount,
            current_damage=preview_after_shield,
            mode="preview",
            shield_absorbed=preview_shield_absorbed,
            hp_before=target.current_hp,
            tags=frozenset(damage_ctx.tags),
        )
        preview_adjusted = (
            self.hook_manager.apply_incoming_adjust(
                target, preview_after_shield, apply_type, source, self.state,
                resolution_context=preview_rule_context)
            if preview_after_shield > 0 and damage_type != "代价"
            else preview_after_shield
        )
        if defer_active:
            preview_adjusted //= 2
        preview_rule_context.post_rule_damage = preview_adjusted
        # LethalMitigationHook 自己按传入 type 处理格挡；normal 情况补回护盾
        # 即可让它看到同一份 post-shield/post-status 的剩余伤害。
        mitigation_input = (preview_adjusted if apply_type == "无视格挡"
                            else preview_adjusted + getattr(target, "shield", 0))
        mitigation = self.hook_manager.apply_mitigation(target, mitigation_input, apply_type, self)
        if mitigation is not None:
            preview_rule_context.post_rule_damage = preview_adjusted
            mitigation.setdefault("actual_life_loss", 0)
            mitigation.setdefault("rule_trace", [])
            mitigation["damage_resolution_preview"] = preview_rule_context.to_dict()
            mitigation["preview_rule_trace"] = list(preview_rule_context.trace)
            mitigation["damage_resolution"] = {
                "event_id": damage_ctx.event_id,
                "original_damage": original_damage,
                "incoming_damage": amount,
                "damage_type": damage_type,
                "applied_damage_type": apply_type,
                "attacker": getattr(source, "name", None),
                "recipient": getattr(target, "name", None),
                "preview": preview_rule_context.to_dict(),
                "commit": None,
                "outcome": "lethal_mitigation",
            }
            return self._attach_damage_context(mitigation, damage_ctx, legacy_ctx)

        # 2026-10-14 审计F4：【替死鬼】——玩家即将受到致死伤时，将其转移给攻击者。
        # 位置在濒死保护之后：已有保护（负岳碑/断尾求生）优先，替死鬼是最后兜底。
        # 致死按预演落地值判定（与保护钩子同一份预演）；转移量=预演落地值，
        # 攻击者侧重新走完整管线（其格挡/保护照常生效）；转移伤害 subtype 不再是
        # attack（不触发攻击者【千荆甲】反噬，避免 A→B→A 循环）。
        if (target is self.state.player and target.is_alive
                and source is not None and source is not target and source.is_alive
                and preview_adjusted > 0 and preview_adjusted >= target.current_hp):
            ghost = next((c for c in self.state.consumables
                          if c.name == "替死鬼" and not c.is_depleted), None)
            if ghost is None:
                ghost = next((c for c in self.state.relics
                              if isinstance(c, Consumable) and c.name == "替死鬼" and not c.is_depleted), None)
            if ghost is not None:
                ghost.use()
                transfer_ctx = make_context(
                    timing=damage_ctx.timing, source="替死鬼", source_type="consumable",
                    actor=target, target=source, owner=target,
                    mechanic="damage", subtype="tishigui_transfer", amount=preview_adjusted,
                    tags=set(damage_ctx.tags) | {"consumable", "lethal_transfer"},
                    parent_event_id=damage_ctx.event_id,
                )
                transfer = self._apply_hostile_damage(
                    source, preview_adjusted, DamageType.NORMAL.value, target, ctx=transfer_ctx)
                result = self._damage_noop_result(
                    target, amount, damage_type, damage_ctx, legacy_ctx,
                    reason="tishigui_transfer", original_damage=original_damage)
                result["tishigui_transfer"] = {"transferred": preview_adjusted,
                                               "attacker": source.name,
                                               "attacker_detail": transfer}
                return result

        # ---- 「受到伤害前 / 失去生命前」自动反应窗口 ----
        # 全部伤害通道统一在这里自动触发（第2批§3：攻击已并入伤害管线，
        # 不再有显式攻击反应窗口需去重）。
        reaction_logs: list = []
        if amount > 0 and target.is_alive:
            before = self._fire_auto_reaction(
                target, ActionPhase.BEFORE_DAMAGE_TAKEN.value, damage_ctx)
            if before:
                reaction_logs.extend(before)
            if source is not None and not source.is_alive:
                amount = 0
            # 失去生命前：受到伤害前反应已结算、伤害数值已确定，但生命尚未扣减。
            if amount > 0 and target.is_alive:
                life_before = self._fire_auto_reaction(
                    target, ActionPhase.BEFORE_LIFE_LOST.value, damage_ctx)
                if life_before:
                    reaction_logs.extend(life_before)
                if source is not None and not source.is_alive:
                    amount = 0
        # 【第一杯】：持有者失去的生命翻倍。倍率在这里注入；take_damage 先让
        # 格挡吸收，再把仍存在的伤害交给统一规则链，最后才应用失血倍率并扣血。
        # 预演 context 和正式 context 分开，规则 ID 可在 preview/commit 各执行一次，
        # 但同一 context 内重复执行会被拒绝。
        shield_before_commit = getattr(target, "shield", 0)
        hp_before_commit = target.current_hp
        committed_rule_contexts: list[DamageResolutionContext] = []

        def _commit_incoming_rules(remaining: int) -> int:
            committed_context = DamageResolutionContext(
                event_id=damage_ctx.event_id,
                attacker=source,
                recipient=target,
                damage_type=apply_type,
                original_damage=original_damage,
                incoming_damage=amount,
                current_damage=remaining,
                mode="commit",
                shield_absorbed=max(0, shield_before_commit - getattr(target, "shield", 0)),
                hp_before=hp_before_commit,
                tags=frozenset(damage_ctx.tags),
            )
            committed_rule_contexts.append(committed_context)
            return self.hook_manager.apply_incoming_adjust(
                target, remaining, apply_type, source, self.state,
                resolution_context=committed_context)

        defer_consumed = False

        def _defer_damage(remaining: int) -> int:
            nonlocal defer_consumed
            delayed = (remaining + 1) // 2
            if not hasattr(target, "deferred_damage"):
                target.deferred_damage = []
            target.deferred_damage.append({"amount": delayed, "source": damage_ctx.source,
                                           "created_round": self.state.current_round})
            if not defer_consumed and delayed > 0:
                defer_consumed = True
                consume_holder_passive_durability(target, "缓厄沙漏", state=self.state)
            return remaining - delayed

        previous_hp_loss_ctx = self._hp_loss_ctx
        self._hp_loss_ctx = damage_ctx
        previous_shield = getattr(target, "shield", 0)
        try:
            detail = target.take_damage(
                amount, apply_type,
                life_loss_multiplier=self.state.life_loss_multiplier(target),
                status_adjuster=_commit_incoming_rules,
                damage_deferrer=_defer_damage if defer_active else None)
        finally:
            self._hp_loss_ctx = previous_hp_loss_ctx
        self._attach_damage_context(detail, damage_ctx, legacy_ctx)
        # 【避风铃】（2026-12-12 批次一裁定）：每次成功抵消伤害后获得3点格挡。
        absorbed = max(0, previous_shield - getattr(target, "shield", 0))
        if absorbed > 0 and target.is_alive and self._relic_active(target, "避风铃"):
            target.gain_shield(3)
            consume_holder_passive_durability(target, "避风铃", state=self.state)
            detail["avoid_wind_shield"] = 3
        actual = detail.get("actual_damage", 0)
        actual_life_loss = max(0, detail.get("hp_before", target.current_hp)
                               - detail.get("hp_after", target.current_hp))
        detail["actual_life_loss"] = actual_life_loss
        # 染血嫁衣（第2批Q16）：致死瞬间登记溢出伤（实际伤害超出致死前生命的部分），
        # 供统一命零入口化身结算消费。
        if target.current_hp <= 0 and actual > 0:
            target._pending_lethal_overflow = max(
                0, int(actual) - int(detail.get("hp_before", target.current_hp) or 0))
        committed_rule_context = committed_rule_contexts[-1] if committed_rule_contexts else None
        if committed_rule_context is not None:
            committed_rule_context.post_rule_damage = committed_rule_context.current_damage
            committed_rule_context.damage_after_life_loss_multiplier = detail.get("damage_after_life_loss_multiplier", actual)
            committed_rule_context.actual_life_loss = actual_life_loss
            committed_rule_context.hp_before = detail.get("hp_before")
            committed_rule_context.hp_after = detail.get("hp_after")
        detail["damage_resolution_preview"] = preview_rule_context.to_dict()
        detail["preview_rule_trace"] = list(preview_rule_context.trace)
        detail["rule_trace"] = (list(committed_rule_context.trace)
                                if committed_rule_context is not None else [])
        detail["damage_resolution"] = {
            "original_damage": original_damage,
            "incoming_damage": amount,
            "damage_type": damage_type,
            "applied_damage_type": apply_type,
            "attacker": getattr(source, "name", None),
            "recipient": getattr(target, "name", None),
            "preview": preview_rule_context.to_dict(),
            "commit": committed_rule_context.to_dict() if committed_rule_context else None,
        }
        # 活血衣（第2批§3）：受伤后恢复等同其一半的生命（向上取整，整数口径）——
        # 不再限于攻击行动；代价不是伤害、不触发；被完全抵消（actual=0）不算受伤。
        if (damage_type != "代价" and actual > 0
                and self._relic_active(target, "活血衣")):
            heal_n = math.ceil(actual / 2)
            h = self.state.apply_heal(target, heal_n, ctx={
                "timing": self._current_context_timing(), "source": "活血衣", "source_type": "relic",
                "actor": target, "target": target, "owner": target, "mechanic": "heal",
                "subtype": "relic_heal_huoxueyi", "amount": heal_n,
                "tags": {"relic", "after_damage"},
                "parent_event_id": damage_ctx.event_id,
            })
            consume_holder_passive_durability(target, "活血衣", state=self.state)
            detail["huoxueyi_heal"] = {"relic": "活血衣", "amount": heal_n,
                                       "actual": h.get("actual_heal"), "ctx": h.get("heal_ctx")}
        # 增生药剂（通用遗物池，2026-10-03 新增）：你每次对自己造成伤害后，恢复10生命。
        # 触发口径＝这份伤害的 actor 就是被打者本人（自己对自己造成的伤害），
        # 或显式带 self_damage 标签；反噬等他人造成的直接失血不触发。
        # 第2批：代价支付不是伤害，不触发（防「付生命代价→回10」循环）。
        if (actual > 0 and damage_type != "代价" and self._relic_active(target, "增生药剂")
                and (damage_ctx.actor is target or "self_damage" in set(damage_ctx.tags or ()))):
            zs_ctx = make_context(
                timing=self._current_context_timing(), source="增生药剂", source_type="relic",
                actor=target, target=target, owner=target, mechanic="heal",
                subtype="relic_heal_zengsheng", amount=10,
                parent_event_id=damage_ctx.event_id, tags={"relic", "self_damage_followup"})
            zh = self.state.apply_heal(target, 10, ctx=zs_ctx)
            consume_holder_passive_durability(target, "增生药剂", state=self.state)
            detail["zengsheng_heal"] = {"relic": "增生药剂", "amount": 10,
                                        "actual": zh.get("actual_heal"), "ctx": zh.get("heal_ctx")}
        # 蚀命刻尺（第2批§5）：任意角色受伤（实际伤害>0）时，其血限-1——是效果，
        # 不是代价支付，不走资源总线、不触发共罪/血契分担。
        if actual > 0 and target.is_alive and self._any_active_relic("蚀命刻尺"):
            sk_ctx = make_context(
                timing=self._current_context_timing(), source="蚀命刻尺", source_type="relic",
                actor=source, target=target, owner=target,
                mechanic="blood_limit_change", subtype="shiming_chike", amount=1,
                parent_event_id=damage_ctx.event_id, tags={"relic"})
            sk = self._apply_blood_limit_change(
                target, -1, "蚀命刻尺", EffectPolarity.DEBUFF.value,
                ctx=sk_ctx, source_type="relic", subtype="shiming_chike",
                actor=source, owner=target, clamp_hp=True, lethal=True,
                sync_current_hp=False)
            detail["shiming_chike"] = {"applied": sk.get("applied"), "ctx": sk.get("ctx")}
            for _holder in self._relic_holders("蚀命刻尺"):
                consume_holder_passive_durability(_holder, "蚀命刻尺", state=self.state)
        # 「受到伤害后」自动反应窗口：第2批§3——被完全抵消的伤害（格挡吃光/
        # 减伤归零，actual=0）不算"受到伤害后"，不触发该窗口。
        if actual > 0 and target.is_alive and (target.current_hp or 0) > 0:
            damage_after = self._fire_auto_reaction(
                target, ActionPhase.AFTER_DAMAGE_TAKEN.value, damage_ctx)
            if damage_after:
                reaction_logs.extend(damage_after)
        if reaction_logs:
            detail["reaction_logs"] = reaction_logs
        hp_loss_ctx = self._record_hp_loss_event(target, actual, damage_ctx, subtype="damage")
        if hp_loss_ctx:
            detail["hp_loss_ctx"] = hp_loss_ctx
        # 三香/嫁衣在统一入口保命（HP≤0 但 is_alive）时，同步 died 口径。
        if detail.get("died") and target.is_alive:
            detail["died"] = False
        self._emit(
            CombatEventType.DAMAGE_APPLIED, actor=source, target=target, ctx=detail["ctx"],
            raw_damage=amount, actual_damage=actual,
            actual_life_loss=actual_life_loss,
            shield_absorbed=detail.get("shield_absorbed", 0),
            hp_after=detail.get("hp_after"), damage_type=damage_type,
            rule_trace=detail["rule_trace"],
            preview_rule_trace=detail["preview_rule_trace"],
        )

        # 5. 落地后效果 (逆鳞 / 伤痕 / 寄生 / 负岳索 / 龙族血脉斩杀)
        self.hook_manager.apply_after_damage_pipeline(target, actual, detail.get("shield_absorbed", 0), detail, source, self)
        if target.is_alive and any(detail.get(key, {}).get("actual", 0) > 0
                                   for key in ("huoxueyi_heal", "zengsheng_heal")):
            cancer = self.check_cancer(target)
            if cancer:
                detail["cancer"] = cancer
        if target.entity_type == "怪物" and target.is_alive:
            redemption = self.check_redemption(target)
            if redemption:
                detail["redemption"] = redemption

        return detail

    def _recover_dormant_yaoguai_on_monster_death(
        self, monster: Entity, death_ctx: EffectContext,
    ) -> list[dict]:
        """以死亡怪物血限为总恢复池，整数平分给当前所有休眠妖怪。

        每份恢复独立受目标血限封顶，溢出不二次分配；此过程只增加生命，
        绝不清除 is_dormant 或 is_alive=False，唤醒只能走主人的主动行动。
        """
        dormant = [entity for entity in owned_yaoguai(self.state)
                   if getattr(entity, "is_dormant", False)]
        if not dormant:
            return []
        pool = max(0, int(monster.blood_limit))
        shares = self._divide_flat(pool, len(dormant))
        recovery = []
        for being, amount in zip(dormant, shares):
            detail = being.heal(amount)
            # 防御性保持休眠不变量，即使未来 Entity.heal 增加其他生命逻辑。
            being.is_alive = False
            being.is_dormant = True
            being.is_summoned = False
            heal_ctx = make_context(
                timing=death_ctx.timing, source="妖怪休眠", source_type="rule",
                actor=death_ctx.actor, target=being, owner=death_ctx.owner,
                mechanic="heal", subtype="monster_death_recovery", amount=amount,
                tags={"yaoguai", "dormant_recovery"},
                parent_event_id=death_ctx.event_id,
            )
            detail.update({"yaoguai": being.name, "runtime_id": being.runtime_id,
                           "recovery_pool": pool, "dormant_count": len(dormant),
                           "is_dormant": True, "heal_ctx": heal_ctx.to_dict()})
            self.state.emit_combat_event(
                CombatEventType.HEAL_APPLIED,
                actor=death_ctx.actor, target=being, ctx=detail["heal_ctx"],
                heal_amount=amount, actual_heal=detail["actual_heal"],
                overheal=detail["overheal"], hp_before=detail["hp_before"],
                hp_after=detail["hp_after"], dormant_recovery=True,
                recovery_pool=pool, dormant_count=len(dormant),
            )
            recovery.append(detail)
        return recovery

    def _on_entity_death(self, entity: Entity, ctx: Optional[EffectContext | dict] = None) -> None:
        """统一死亡触发；妖怪命零改入休眠，重复通知通过实体标记幂等。"""
        if self._enter_yaoguai_dormancy(entity, ctx):
            return
        if getattr(entity, "_death_triggers_emitted", False):
            return
        # 【送别】（2026-12-12 批次二裁定）：朋友/员工死亡或离场时，持有者继承其剩余法力。
        self._settle_farewell(entity)
        parent = normalize_context(ctx)
        # 死因优先级：离场原因 > 调用方显式给出的死亡上下文 subtype > 兜底 hp_zero。
        # （【迷失】【迷失·命零】【凡庸】【尸爆】等特殊死因靠这一步才能留在 _death_ctx 里。）
        subtype = getattr(entity, "departure_reason", "")
        if not subtype and parent is not None and parent.subtype:
            if parent.mechanic == "death":
                subtype = parent.subtype
            elif parent.mechanic in self.NAMED_DEATH_MECHANICS:
                subtype = self.NAMED_DEATH_MECHANICS[parent.mechanic]
        death_ctx = make_context(
            timing=parent.timing if parent else self._current_context_timing(),
            source=parent.source if parent else "legacy_death",
            source_type=parent.source_type if parent else "legacy",
            actor=parent.actor if parent else None,
            target=entity,
            owner=parent.owner if parent else None,
            mechanic="death",
            subtype=subtype or "hp_zero",
            amount=0,
            tags=(set(parent.tags) if parent else {"legacy_context"}),
            parent_event_id=parent.event_id if parent else None,
        )
        entity._death_ctx = death_ctx.to_dict()
        entity._death_triggers_emitted = True
        self._grant_kill_reward(entity, parent.actor if parent else None)
        # 性格特征生命周期（2026-08-26）：命零即随实例清除（幂等）。
        # 挂在统一死亡管线里，AI/事件系统/查询接口此后都读不到该角色性格；
        # 不写模板、不跨实例继承、不留永久人格历史。
        remove_personality(self.state, entity)
        if getattr(self, "produce_death_pages", True):
            produce_death_page(self.state, entity, cause=death_ctx.source)
        self._emit(
            CombatEventType.ENTITY_DIED, actor=death_ctx.actor, target=entity,
            ctx=entity._death_ctx, entity_type=entity.entity_type,
            cause=death_ctx.subtype,
        )
        # 乱葬岗·招魂：记录本场所有已命零角色（旧字段名 dead_monsters 保持存档兼容）。
        if not getattr(self.state, "dead_monsters", None):
            self.state.dead_monsters = []
        if entity not in self.state.dead_monsters:
            self.state.dead_monsters.append(entity)
        if entity.entity_type == "怪物":
            # 烬翼（消耗品，2026-10-23）：任意怪物［命零］时耐久+1（不超过上限）。
            ember = note_ember_wing_monster_death(self.state, entity)
            if ember:
                entity._death_ctx["ember_wing_recharge"] = ember
            yaoguai_recovery = self._recover_dormant_yaoguai_on_monster_death(entity, death_ctx)
            if yaoguai_recovery:
                entity._death_ctx["yaoguai_recovery"] = yaoguai_recovery

    def _grant_kill_reward(self, victim: Entity, killer) -> Optional[dict]:
        """击杀产点（敌我同规则）：击杀者当场获得败者面板折算值的 20%。

        没有击杀者（自己支付的代价、凡庸、事件致死等）则消散；雕塑/癌变/还债/
        永久离场不视为击杀。玩家的进账记入统一属性点池，其他角色记在自身。
        """
        if isinstance(killer, str):
            killer = next((e for e in self.state.get_all_player_side()
                           + self.state.get_all_enemy_side() if e.name == killer), None)
        if (killer is None or killer is victim or victim.is_departed or victim.is_sculptured
                or victim.removed_without_kill or victim.is_proliferated or victim.is_debt_bound):
            return None
        reward = math.ceil(int(victim.attribute_points_total) * 0.2)
        to_pool = killer is self.state.player
        if to_pool:
            self.state.attribute_points += reward
        else:
            killer.attribute_points += reward
        death_event = (getattr(victim, "_death_ctx", None) or {}).get("event_id")
        reward_ctx = make_context(
            timing=self._current_context_timing(), source="命零属性点奖励", source_type="system",
            actor=killer, target=victim, mechanic="combat_resolution",
            subtype="death_attribute_point_reward", amount=reward,
            tags={"death", "attribute_points"},
            parent_event_id=death_event)
        entry = {"name": victim.name, "killer": killer.name, "reward": reward,
                 "pool": to_pool, "ctx": reward_ctx.to_dict()}
        self.state.event_modifiers.setdefault("kill_rewards", []).append(entry)
        return entry

    def _spawn_huhuan_creations(self, caster, count: int) -> list[Entity]:
        """与召唤共用造物入场管线，并保留独立的创生结算帧。"""
        from ..derivatives import calculation
        with resolution_frame(self, KIND_SPLIT, "呼唤", caster.name, count):
            return self._spawn_summon_creatures(caster, count, calculation("呼唤", count))

    def _spawn_summon_creatures(self, caster, count: int, calc: dict) -> list[Entity]:
        """同一批造物共用面板，名字、运行身份和后续状态各自独立。"""
        creations = []
        existing_names = {
            entity.name for entity in (
                [self.state.player] + list(self.state.friends) + list(self.state.employees)
                + list(self.state.temp_friends) + list(self.state.enemies)
            ) if entity is not None
        }
        base_name = f"{caster.name}·" + ("胚兽" if calc["dao_wen"] == "召唤" else "造物")
        name, suffix = base_name, 2
        mana, blood = calc["creation_mana_limit"], calc["creation_blood_limit"]
        for _ in range(count):
            while name in existing_names:
                name = f"{base_name}{suffix}"
                suffix += 1
            existing_names.add(name)
            creation = Entity(
                name=name, entity_type="造物",
                blood_limit=blood, current_hp=blood,
                mana_limit=mana, current_mana=mana,
                copy_creator_runtime_id=caster.runtime_id,
            )
            # §6【长明芯】：造物召唤时授予的功能遗物（常驻被动、无耐久）。故意不加
            # 防盗：它按普通遗物可被【豪夺】/【封印】/【明灭】，别人抢到照样能用。
            from ..models import LONG_MING_XIN, LONG_MING_XIN_EFFECT
            creation.relics.append(Relic(name=LONG_MING_XIN, effect=LONG_MING_XIN_EFFECT,
                                         tags=["造物", "功能遗物"]))
            self._bind_hp_hook(creation)
            if self.state.on_enemy_side(caster):
                self.state.enemies.append(creation)
            else:
                self.state.temp_friends.append(creation)
            creations.append(creation)
        return creations

    # ---- F2 全量：罪孽/扭曲专属道纹的公共辅助 ----
    def _resolve_reflect_aftermath(self, attacker: Entity, amount: int,
                                   damage_ctx: EffectContext, reflector: Entity) -> dict:
        """千荆甲反噬落地（直接失血，绕过格挡/护盾/减伤，与旧【爆裂】Hook 同口径）。

        - 【第一杯】失血倍率照常生效；
        - 计入 attacker.hp_lost_this_round（【活血】等按本回合失血结算的效果看得见）；
        - 失血账与死因**记【千荆甲】**（2026-10-03 归因口径，沿用爆裂改记来源的做法）；
        - 不走受到伤害/失去生命的反应窗口（与旧爆裂一致：反噬不是"挨了一下"）。
        """
        prev_hp = attacker.current_hp
        # amount 已含【第一杯】倍率（由 reflect_attack_damage 换算），这里只扣一次。
        loss = amount
        self._hp_loss_recording += 1
        try:
            attacker.current_hp = max(0, attacker.current_hp - loss)
        finally:
            self._hp_loss_recording -= 1
        lost = prev_hp - attacker.current_hp
        if lost > 0:
            attacker.hp_lost_this_round += lost
            consume_holder_passive_durability(reflector, "千荆甲", state=self.state)
        # 归因口径沿用 2026-10-03 裁定（爆裂改记来源时的做法）：这笔失血记【千荆甲】，
        # parent 直接挂本次伤害的 event_id，不额外造中间层。
        hp_loss_ctx = self._record_hp_loss_event(
            attacker, lost, damage_ctx, subtype="relic_reflect",
            source_override="千荆甲", source_type_override="relic",
            actor_override=reflector, owner_override=reflector,
            tags_extra={"relic", "reflect"})
        result = {"hp_before": prev_hp, "hp_after": attacker.current_hp,
                  "reflected": lost, "hp_loss_ctx": hp_loss_ctx}
        if attacker.current_hp <= 0:
            self._check_hp_zero_death(attacker, ctx=make_context(
                timing=damage_ctx.timing, source="千荆甲", source_type="relic",
                actor=reflector, target=attacker, owner=reflector, mechanic="death",
                subtype="relic_reflect", tags={"relic", "reflect"},
                parent_event_id=damage_ctx.event_id))
            result["died"] = True
        elif lost > 0:
            redemption = self.check_redemption(attacker)
            if redemption:
                result["redemption"] = redemption
        return result

    def _attribute_points_of(self, entity: Entity) -> int:
        """实体可失去/被夺取的属性点量；假属性点优先，负债不抵消仍可支付的假属性点。"""
        if entity is self.state.player:
            return self.state.fake_attribute_points + max(0, self.state.attribute_points)
        return entity.fake_attribute_points + max(0, entity.attribute_points)

    def _lose_attribute_points_of(self, entity: Entity, amount: int) -> int:
        """实体失去属性点（假属性点优先，玩家走 state.lose_attribute_points）。返回实际失去的真属性点数。"""
        if entity is self.state.player:
            return self.state.lose_attribute_points(amount)
        return entity.lose_attribute_points(amount)

    def _raw_hp_loss(
        self, entity: Entity, amount: int,
        ctx: Optional[EffectContext | dict] = None,
    ) -> dict:
        """直接生命损失（绕过格挡；爆裂反射/遗物灾厄轮盘用），计入失血追踪，含命零判定。"""
        before = entity.current_hp
        reaction_logs: list = []
        # 「失去生命前」自动反应窗口：直接失血（反噬/遗物灾厄轮盘等），生命尚未扣减。
        if amount > 0 and entity.is_alive:
            reaction_logs = self._fire_before_life_lost(entity, ctx) or []
        self._hp_loss_recording += 1  # 直接失血由 _record_hp_loss_event 接管，抑制兜底钩子
        previous_hp_loss_ctx = self._hp_loss_ctx
        self._hp_loss_ctx = normalize_context(ctx)
        try:
            # 【第一杯】：直接失血（爆裂反射/遗物灾厄轮盘等）同样属于「失去的生命」。
            scaled = max(0, amount) * self.state.life_loss_multiplier(entity)
            entity.current_hp = max(0, entity.current_hp - apply_final_life_loss_cap(scaled, entity, "直接失血"))
        finally:
            self._hp_loss_recording -= 1
            self._hp_loss_ctx = previous_hp_loss_ctx
        lost = before - entity.current_hp
        entity.hp_lost_this_round += lost
        parent = normalize_context(ctx)
        hp_loss_ctx = self._record_hp_loss_event(entity, lost, parent, subtype="raw")
        # died 的口径与重构前保持一致：只看生命是否归零（已命零者仍报 True）；
        # 真正的死亡通知交给统一入口，重复通知由 _on_entity_death 幂等吸收。
        died = entity.current_hp <= 0
        if died:
            self._check_hp_zero_death(entity, ctx=context_only(hp_loss_ctx or parent))
        result = {"hp_before": before, "hp_after": entity.current_hp, "lost": lost, "died": died}
        if hp_loss_ctx:
            result["hp_loss_ctx"] = hp_loss_ctx
        if reaction_logs:
            result["reaction_logs"] = reaction_logs
        if ctx is None and lost > 0:
            result["context_warning"] = "直接失去生命缺少EffectContext；已按legacy来源兼容记录"
        if lost > 0 and not died and entity.entity_type == "怪物":
            redemption = self.check_redemption(entity)
            if redemption:
                result["redemption"] = redemption
        return result

    def _seal_one_relic(self, target: Entity, rounds: int) -> str:
        """抵扣X：封印目标拥有的一件遗物，持续X回合。返回被封印的遗物名；目标无遗物返回\"\"。

        2026-09-28：旧【抵扣】改名【豪夺】并改为"夺取"，但封印路径仍保留给旧事件/状态使用。
        """
        if target is self.state.player:
            holder = self.state
            owned = [r.name for r in self.state.relics]
        else:
            holder = target
            owned = [r.name for r in getattr(target, "relics", [])]
        # 目标无遗物 → 无效果；已被夺取的遗物也不再属于该目标，不算可封印目标
        if not owned:
            return ""
        # 2026-12-11 用户裁定：【偏执】遗物不可被【封印】等外部操作作用——
        # 封印是"别人对该遗物的操作"，与豪夺/明灭同一守卫口径。
        items = {r.name: r for r in
                 ([*self.state.relics] if holder is self.state
                  else list(getattr(target, "relics", []) or []))}
        eligible = [n for n in owned
                    if not getattr(items.get(n), "is_eternal", False)
                    and getattr(items.get(n), "personality", "") != "偏执"]
        if not eligible:
            return ""
        stolen_set = {k for k, v in (getattr(holder, "stolen_relics", {}) or {}).items()
                      if v.get("remaining", 0) > 0 and v.get("kind", "relic") == "relic"}
        # 封印第一件未在封印/未被夺取走的遗物
        for rname in eligible:
            if holder.sealed_relics.get(rname, 0) <= 0 and rname not in stolen_set:
                holder.sealed_relics[rname] = max(1, rounds)
                return rname
        first = eligible[0]
        holder.sealed_relics[first] = max(holder.sealed_relics.get(first, 0), rounds)
        return first

    def _relic_steal_candidates(self, target: Entity) -> list[str]:
        """【豪夺】可夺取的遗物名（目标真正持有、未被封印、未被夺走）。

        夺取候选的唯一定义点：发动前的能力校验与实际夺取必须读同一份列表，
        否则会出现"校验通过、实际无可夺对象"的空放。
        """
        if target is None:
            return []
        if target is self.state.player:
            tgt_list, tgt_sealed, tgt_stolen = (self.state.relics,
                                                self.state.sealed_relics,
                                                self.state.stolen_relics)
        else:
            tgt_list = list(getattr(target, "relics", None) or [])
            tgt_sealed = getattr(target, "sealed_relics", None) or {}
            tgt_stolen = getattr(target, "stolen_relics", None) or {}
        if not tgt_list:
            return []
        sealed_names = {k for k, v in (tgt_sealed or {}).items() if v > 0}
        already_stolen = {k for k, v in (tgt_stolen or {}).items()
                          if isinstance(v, dict) and v.get("remaining", 0) > 0}
        # 2026-12-11 用户裁定：【偏执】遗物不可被【豪夺】等外部操作夺取。
        return [relic.name for relic in tgt_list
                if relic.name not in sealed_names and relic.name not in already_stolen
                and not bool(getattr(relic, "is_eternal", False))
                and getattr(relic, "personality", "") != "偏执"]

    def _consumable_container_of(self, entity: Entity) -> list:
        """实体实际存放消耗品的列表（玩家侧 = GameState.consumables）。"""
        if entity is self.state.player:
            return self.state.consumables
        lst = getattr(entity, "consumables", None)
        if lst is None:
            entity.consumables = lst = []
        return lst

    def _consumable_steal_candidates(self, target: Entity) -> list[str]:
        """【豪夺】可夺取的消耗品名（目标真正持有、耐久未尽、未被夺走）。

        与遗物候选同一口径：借来的（在目标自己的被夺账本里）不算其所有，
        不能被再夺；耐久 0 的空壳没有可夺价值，不入候选。
        """
        if target is None:
            return []
        tgt_list = self._consumable_container_of(target)
        if not tgt_list:
            return []
        tgt_stolen = (self.state.stolen_relics if target is self.state.player
                      else getattr(target, "stolen_relics", None) or {})
        already_stolen = {k for k, v in tgt_stolen.items()
                          if isinstance(v, dict) and v.get("remaining", 0) > 0}
        return [item.name for item in tgt_list
                if item.name not in already_stolen
                and int(getattr(item, "current_uses", 0)) > 0
                and not bool(getattr(item, "is_eternal", False))
                and getattr(item, "personality", "") != "偏执"]

    def _item_steal_candidates(self, target: Entity) -> list[tuple[str, str]]:
        """【豪夺】可夺对象 [(种类, 名称)]：遗物在前、消耗品在后。

        加强后这是唯一的候选定义点：发动前校验、怪物代选与
        实际夺取都读它，避免「校验只认遗物、结算能夺消耗品」的脱节。
        """
        return ([("relic", n) for n in self._relic_steal_candidates(target)]
                + [("consumable", n) for n in self._consumable_steal_candidates(target)])

    # 旧 `_haoduo_status_of(holder, name)` 已由 `find_haoduo_status(name)` 取代：
    # 后者全场定位（【流动】可能把镜像搬到别人身上），"只在持有者身上找"正是
    # 报告 P2-5 的脱节来源。

    def _return_stolen_relic(self, holder: Entity, holder_list: list,
                             relic_name: str, info: dict) -> str:
        """把到期的豪夺遗物还给原持有者；返回遗物名（找不到原位时也返回，便于记账）。

        2026-11-07：账本可记消耗品（info["kind"]=="consumable"）——物件在
        消耗品容器间搬家（按归还时剩余耐久），其余口径与遗物相同。
        """
        if info.get("kind") == "consumable":
            holder_box = self._consumable_container_of(holder)
            item_obj = next((c for c in holder_box if c.name == relic_name), None)
            if item_obj is None:
                return ""
            holder_box.remove(item_obj)
            if info.get("target_is_player"):
                self.state.consumables.append(item_obj)
                # C6 回归重放：【痴迷】遗物归还即再次排他丢弃＋锁定。
                if getattr(item_obj, "personality", "") == "痴迷":
                    self.state.apply_obsession_exclusivity(self.state.player, item_obj)
                return relic_name
            for lst in (self.state.enemies, getattr(self.state, "friends", []),
                        getattr(self.state, "employees", []),
                        getattr(self.state, "temp_friends", [])):
                owner = next((e for e in lst if e.name == info.get("from_entity_name")), None)
                if owner is not None:
                    self._consumable_container_of(owner).append(item_obj)
                    if getattr(item_obj, "personality", "") == "痴迷":
                        self.state.apply_obsession_exclusivity(owner, item_obj)
                    break
            return relic_name
        relic_obj = next((r for r in holder_list if r.name == relic_name), None)
        if relic_obj is None:
            return ""
        holder_list.remove(relic_obj)
        if info.get("target_is_player"):
            self.state.relics.append(relic_obj)
            # C6 回归重放：被夺期间新得的其他遗物在归还时丢弃并重新锁定。
            if getattr(relic_obj, "personality", "") == "痴迷":
                self.state.apply_obsession_exclusivity(self.state.player, relic_obj)
            return relic_name
        # 回给对应实体：按 from_entity_name 在 enemies/friends/employees/temp_friends 里找
        for lst in (self.state.enemies, getattr(self.state, "friends", []),
                    getattr(self.state, "employees", []),
                    getattr(self.state, "temp_friends", [])):
            owner = next((e for e in lst if e.name == info.get("from_entity_name")), None)
            if owner is not None:
                if not hasattr(owner, "relics"):
                    owner.relics = []
                owner.relics.append(relic_obj)
                if getattr(relic_obj, "personality", "") == "痴迷":
                    self.state.apply_obsession_exclusivity(owner, relic_obj)
                break
        return relic_name

    def _stolen_ledger(self, holder: Entity) -> dict:
        """某个实体身上"被夺遗物"的账本（玩家侧账本在 GameState 上）。"""
        if holder is self.state.player:
            return self.state.stolen_relics
        ledger = getattr(holder, "stolen_relics", None)
        if ledger is None:
            holder.stolen_relics = ledger = {}
        return ledger

    def _stolen_relic_list(self, holder: Entity) -> list:
        """某个实体实际存放遗物的列表（玩家侧 = GameState.relics）。"""
        if holder is self.state.player:
            return self.state.relics
        if not hasattr(holder, "relics") or holder.relics is None:
            holder.relics = []
        return holder.relics

    def find_haoduo_status(self, relic_name: str) -> tuple[Optional[Entity], Optional[StatusEffect]]:
        """全场定位某件被夺遗物的【豪夺】镜像状态（可能已被【流动】搬到别人身上）。"""
        if not relic_name:
            return None, None
        for entity in self._combat_entity_refs().values():
            for status in list(getattr(entity, "status_effects", []) or []):
                if (status.name == "豪夺" and not status.is_expired
                        and status.effect_data.get("relic_name") == relic_name):
                    return entity, status
        return None, None

    def _release_stolen_relic(self, holder: Entity, relic_name: str, *,
                              reason: str = "manual") -> Optional[dict]:
        """立即归还一件被夺遗物：清账本 + 摘掉任意持有者身上的镜像状态 + 送回原主。

        2026-11-02 修复3：**状态与账本必须同时对同一件遗物生效**。
        【遗忘】把【豪夺】状态移除时立刻走这里，不让遗物在账本里"裸奔"到期。
        """
        ledger = self._stolen_ledger(holder)
        info = ledger.pop(relic_name, None)
        if not isinstance(info, dict):
            return None
        _, status = self.find_haoduo_status(relic_name)
        if status is not None:
            for entity in self._combat_entity_refs().values():
                if status in (getattr(entity, "status_effects", []) or []):
                    entity.status_effects.remove(status)
        returned = self._return_stolen_relic(
            holder, self._stolen_relic_list(holder), relic_name, info)
        return {"type": "haoduo_returned", "relic": relic_name,
                "returned_to": returned or "",
                "from": holder.name, "reason": reason,
                "round": self.state.current_round}

    def _release_stolen_relic_anywhere(self, relic_name: str, *,
                                       reason: str = "manual") -> Optional[dict]:
        """按遗物名归还：先看镜像状态所在实体，再扫全场账本。

        【豪夺】的镜像状态可以被【流动】搬到别的角色身上，账本却留在遗物所在的
        角色身上；两条线都必须能找到对方，才谈得上"真账本"。
        """
        status_holder, _status = self.find_haoduo_status(relic_name)
        candidates: list[Entity] = []
        if status_holder is not None:
            candidates.append(status_holder)
        candidates.append(self.state.player)
        candidates.extend(e for e in self._combat_entity_refs().values()
                          if e is not self.state.player)
        for entity in candidates:
            if entity is None:
                continue
            ledger = (self.state.stolen_relics if entity is self.state.player
                      else getattr(entity, "stolen_relics", None))
            if isinstance(ledger, dict) and relic_name in ledger:
                return self._release_stolen_relic(entity, relic_name, reason=reason)
        return None

    def _tick_stolen_relics(self, holder: Entity) -> list[str]:
        """持有者账本里的豪夺遗物递减 1 回合，到期归还。

        2026-11-02 修复3：**`remaining_rounds` 是唯一计时准绳**，账本只记
        "谁夺了谁的什么东西"。【豪夺】状态可能被【流动】搬到别人身上、被
        【回响】延长、被【遗忘】抹掉——三种情况都以状态自身的回合数为准：
          - 状态还在（无论在哪）：递减它，账本同步镜像；
          - 状态没了（遗忘/剥离）：立即提前归还，不等账本倒计时。
        【回终】与【大梦】额外回合都走这里，保证只有一处计时。
        """
        ledger = (self.state.stolen_relics if holder is self.state.player
                  else getattr(holder, "stolen_relics", None))
        if not isinstance(ledger, dict):
            return []
        returned: list[str] = []
        for relic_name, info in list(ledger.items()):
            if not isinstance(info, dict):
                ledger.pop(relic_name, None)
                continue
            _status_holder, status = self.find_haoduo_status(relic_name)
            if status is None:
                # 镜像被移除 → 提前归还（真账本与状态同生共死）
                released = self._release_stolen_relic(holder, relic_name, reason="status_gone")
                if released and released.get("returned_to"):
                    returned.append(relic_name)
                continue
            status.remaining_rounds = int(status.remaining_rounds) - 1
            if status.remaining_rounds < 0:
                status.remaining_rounds = 0
            info["remaining"] = int(status.remaining_rounds)
            if info["remaining"] > 0:
                continue
            ledger.pop(relic_name, None)
            for entity in self._combat_entity_refs().values():
                if status in (getattr(entity, "status_effects", []) or []):
                    entity.status_effects.remove(status)
            name = self._return_stolen_relic(
                holder, self._stolen_relic_list(holder), relic_name, info)
            if name:
                returned.append(name)
        return returned

    def _steal_one_relic(
        self, caster: Entity, target: Entity, rounds: int, relic_name: str = "",
    ) -> str:
        """豪夺X（2026-09-28）：消耗5X属性点，夺取[目标]1件遗物持续X回合。
        夺取期间施法者真正持有该遗物（享受其被动），目标暂时失去；回终递减回合，到期归还。
        返回被夺取的遗物名；目标无遗物可夺返回\"\"。

        必须由施法者显式指定夺哪一件（`relic_name`）；
        旧调用方（怪物阶段/直连 apply）未指定时沿用"取第一件可夺遗物"的兼容口径，
        玩家侧 API 在扣费前已强制要求显式提交，故不会再出现替玩家挑选。
        """
        # 定位遗物容器
        if target is self.state.player:
            tgt_list = self.state.relics
            tgt_sealed = self.state.sealed_relics
            tgt_stolen = self.state.stolen_relics
        else:
            tgt_list = getattr(target, "relics", None) or []
            tgt_sealed = target.sealed_relics
            tgt_stolen = target.stolen_relics
        if caster is self.state.player:
            cst_list = self.state.relics
            cst_stolen = self.state.stolen_relics
        else:
            if not hasattr(caster, "relics"):
                caster.relics = []
            cst_list = caster.relics
            cst_stolen = caster.stolen_relics
        # 过滤出真正"在目标身上、未被封印、未被夺取走"的候选（唯一定义点）
        allowed = set(self._relic_steal_candidates(target))
        candidates = [r for r in tgt_list if r.name in allowed]
        if not candidates:
            return ""
        wanted = str(relic_name or "").strip()
        if wanted:
            stolen = next((r for r in candidates if r.name == wanted), None)
            if stolen is None:
                return ""
        else:
            stolen = candidates[0]
        # C6：施法者持有【痴迷】遗物期间遗物栏锁定，豪夺获取同样被拦截。
        if self.state.relic_acquisition_locked(caster, incoming=stolen):
            return ""
        target.pin_race()
        caster.pin_race()
        # 从目标列表移除
        tgt_list.remove(stolen)
        # 加入施法者列表（标记为"豪夺来的"，到期归还）
        cst_list.append(stolen)
        # C6：统一触发——夺得【痴迷】遗物即对夺取方排他（丢弃其其他遗物，
        # 【偏执】保留）；目标失去持有后锁定随派生解除。
        if getattr(stolen, "personality", "") == "痴迷":
            self.state.apply_obsession_exclusivity(caster, stolen)
        cst_stolen[stolen.name] = {
            "remaining": max(1, rounds),
            "from_entity_ref": id(target),
            "from_entity_name": target.name,
            "target_is_player": target is self.state.player,
            "kind": "relic",
        }
        # 持续回合的对外可见载体：挂一个同名状态在**夺取方**身上，
        # 使【回响】能按通用"持续Y"口径选中并延长。2026-11-02 修复3：
        # 状态自身的 remaining_rounds 是唯一计时准绳（`_tick_stolen_relics`
        # 每回终手动递减它），账本只记"谁夺了谁的什么"，两边一一对应。
        caster.add_status(StatusEffect(
            name="豪夺", remaining_rounds=max(1, int(rounds)),
            value=max(1, int(rounds)), source=caster.name,
            effect_data={"source_daowen": "豪夺", "relic_name": stolen.name,
                         "from_entity_name": target.name,
                         # 由 _tick_stolen_relics 手动递减，通用回终不再减一次。
                         "manual_round_countdown": True}))
        return stolen.name

    def _steal_one_consumable(
        self, caster: Entity, target: Entity, rounds: int, item_name: str = "",
    ) -> str:
        """豪夺消耗品（2026-11-07 加强）：夺取[目标]1件消耗品持续X回合。

        与遗物同一套账本/镜像状态/到期归还：物件本体在消耗品容器间搬家，
        夺取期间施法者可使用；到期按归还时剩余耐久还回（用完只剩空壳，一并归还）。
        账本 kind="consumable"，归还走 `_return_stolen_relic` 的消耗品分支。
        返回被夺取的消耗品名；目标无可夺消耗品返回""。
        """
        tgt_list = self._consumable_container_of(target)
        cst_list = self._consumable_container_of(caster)
        cst_stolen = self._stolen_ledger(caster)
        allowed = set(self._consumable_steal_candidates(target))
        candidates = [c for c in tgt_list if c.name in allowed]
        if not candidates:
            return ""
        wanted = str(item_name or "").strip()
        if wanted:
            stolen = next((c for c in candidates if c.name == wanted), None)
            if stolen is None:
                return ""
        else:
            stolen = candidates[0]
        # C6：持有【痴迷】遗物期间遗物栏锁定，豪夺消耗品同样被拦截。
        if self.state.relic_acquisition_locked(caster, incoming=stolen):
            return ""
        tgt_list.remove(stolen)
        cst_list.append(stolen)
        # C6：夺得【痴迷】消耗品同样触发夺取方排他。
        if getattr(stolen, "personality", "") == "痴迷":
            self.state.apply_obsession_exclusivity(caster, stolen)
        cst_stolen[stolen.name] = {
            "remaining": max(1, rounds),
            "from_entity_ref": id(target),
            "from_entity_name": target.name,
            "target_is_player": target is self.state.player,
            "kind": "consumable",
        }
        caster.add_status(StatusEffect(
            name="豪夺", remaining_rounds=max(1, int(rounds)),
            value=max(1, int(rounds)), source=caster.name,
            effect_data={"source_daowen": "豪夺", "relic_name": stolen.name,
                         "item_kind": "consumable",
                         "from_entity_name": target.name,
                         "manual_round_countdown": True}))
        return stolen.name

    def _tick_sealed_and_stolen_relics(self) -> dict:
        """[回终]处理封印/豪夺遗物的回合递减，到期归还（2026-09-28 加入豪夺归还）。

        2026-11-01 修复：`expired_seals` / `expired_steals` 必须在**函数入口**初始化。
        原实现在 for 循环体内定义，玩家被【沉溺】阻断时 `break` 会跳过定义，
        函数末尾的 return 随即抛 UnboundLocalError，整场战斗卡死。
        """
        returned: list[str] = []
        expired_seals: list[str] = []
        expired_steals: list[str] = []
        # —— 己方（state）——
        if not self.chenni_round_blocked(self.state.player):
            # 封印递减
            sealed_attr = self.state.sealed_relics
            for name in list(sealed_attr.keys()):
                sealed_attr[name] -= 1
                if sealed_attr[name] <= 0:
                    expired_seals.append(name)
                    del sealed_attr[name]
            # 豪夺递减（玩家侧持有别人遗物），到期归还
            returned.extend(self._tick_stolen_relics(self.state.player))
        expired_steals = list(returned)
        # —— 每个非玩家实体：递减其自身 sealed_relics / stolen_relics ——
        # 2026-11-01：豪夺改用与玩家侧同一个 _tick_stolen_relics（账本唯一事实源 +
        # 同步移除镜像状态 + 按 from_entity_name 归还），不再在这里另写一套递减。
        for entity in self._combat_entity_refs().values():
            if entity is self.state.player or self.chenni_round_blocked(entity):
                continue
            sealed = getattr(entity, "sealed_relics", None)
            if isinstance(sealed, dict):
                for name in list(sealed.keys()):
                    sealed[name] = sealed[name] - 1
                    if sealed[name] <= 0:
                        del sealed[name]
                        expired_seals.append(name)
            returned.extend(self._tick_stolen_relics(entity))
        return {"expired_seals": expired_seals, "returned_steals": returned}

    def _xijie_steal(self, caster: Entity, target: Entity, damage_amount: int) -> int:
        """洗劫X：造成伤害时夺取[目标]等量[属性点]（假属性点优先由目标侧扣减；夺取量=min(目标属性点,伤害)）"""
        if damage_amount <= 0 or target is caster or not caster.has_status("洗劫"):
            return 0
        avail = self._attribute_points_of(target)
        if avail <= 0:
            return 0  # 若[目标]没有[属性点]则夺取无效
        steal = min(avail, damage_amount)
        self._lose_attribute_points_of(target, steal)
        if caster is self.state.player:
            self.state.attribute_points += steal
        else:
            caster.attribute_points += steal
        return steal

