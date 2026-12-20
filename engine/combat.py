"""
战斗计算引擎
负责战斗中的数值对撞、回合推进、伤害结算
所有数值计算在此完成，AI禁止自行计算
"""
from __future__ import annotations
import math
import weakref
from typing import Optional, Any
from .models import Entity, StatusEffect, GameState, DaoWenInstance, DaoWen, Spell, Consumable
from .daowen import DaoWenEngine, ResonanceEngine
from .dice import DiceEngine
from .enums import (ActionPhase, TriggerTiming, InterruptType, DamageType,
                    EffectScope, EffectPolarity, CostType)
from .dm_rulings import Interrupt
from .combat_events import CombatEvent, CombatEventType, register_combat_event_observer
from .combat_hooks import CombatHookManager
from .effect_context import EffectContext, make_context, normalize_context
from .mechanisms import MECHANISMS, Phase, TriggerBus, TriggerContext, apply_verb
from .personality import remove_personality
from .resolution import KIND_EFFECT, ResolutionContext, resolution_frame
# 常量定义在 models（授予点在 Entity.__post_init__），此处只读取以判定效果。
from .models import MONSTER_MANA_RELIC
from .gamedata import REGION_EXCLUSIVE_DAOWEN as REGION_EXCLUSIVE_DAOWEN_DATA
from .selection import SelectionSequence

# 【凡庸】连续无净变化的回合阈值：自身行动与触发链连续 N 回合未使战场净状态变化 → 炸裂。这是**规则层**的反乌龟机制，必须优先于 sim 层的死锁
# 防护（后者只是防卡死的程序兜底，不得抢在规则之前结束战斗，更不得擅定胜负）。
# sim/duel_pvp.py 直接导入本常量推导兜底阈值，避免两处硬编码各自漂移。
# 阈值唯一事实源在 Entity（engine/models.py::Entity.MEDIOCRITY_ROUNDS）。
MEDIOCRITY_ROUNDS = Entity.MEDIOCRITY_ROUNDS


# 实现分片：方法体在 engine/combat_parts/*.py，本文件保留门面与核心结算
# （__init__ / 伤害与数值管线 / resolve_attack / 回合管理 / 死者之页 /
#  遗物结算 / 凡庸与目标合法性）。拆分不改变行为与对外契约：CombatEngine 仍是
# 唯一入口，全部引用方（含 self.combat.X 与 CombatEngine.X）经 MRO 解析不变。
# 新增分片时请同步 engine/validator.py 的机制护栏扫描范围。
from .combat_parts.cost_payment import CostPaymentMixin
from .combat_parts.damage_death import DamageDeathMixin
from .combat_parts.daowen_effect import DaowenEffectMixin
from .combat_parts.monster_life import MonsterLifeMixin
from .combat_parts.monster_phase import MonsterPhaseMixin
from .combat_parts.spells import SpellReactionMixin


class CombatEngine(DamageDeathMixin, CostPaymentMixin,
                   MonsterLifeMixin, DaowenEffectMixin, SpellReactionMixin,
                   MonsterPhaseMixin):
    """战斗计算引擎（门面；实现见 engine/combat_parts/*.py）"""
    
    # 副本专属道纹：唯一事实源在 gamedata；复制集合避免调用方修改时污染全局配置。
    # 不再单独维护含已退役【消灾】的第二份名单，战始碎片计算与学习到门禁保持同源。
    REGION_EXCLUSIVE_DAOWEN = {
        region: set(names) for region, names in REGION_EXCLUSIVE_DAOWEN_DATA.items()
    }
    
    # 怪物异变代价道纹：仅用于怪物发动时的异变代价倍率，不代表道纹归属类别。
    # 怪物出厂自带的原始道纹（配置集合；代价一律取自各道纹自己的条文，
    # 不存在「怪物专用倍率」）。异变代价的数值只由 DaoWenEngine 的 cost_mutation 给出：
    # 全力异变5X、必中异变X、飞行冷却X、封印异变X……全员同口径。
    MONSTER_MUTATION_COST_DAOWEN = ("全力", "必中", "飞行")
    ORIGINAL_MONSTER_DAOWEN = MONSTER_MUTATION_COST_DAOWEN  # 旧代码/测试兼容别名
    # 【原初X】的固有汇率：借用道纹本身支付异变5X，这是原初条文的一部分，
    # 与「怪物身份」无关（轮回者经残韵/事件发动原初同样付 5X）。
    YUANCHU_COST_RATE = 5
    # 波及X（2026-08-21）：你发动的道纹同时作用于所有拥有波及效果的目标。
    # 数值键：效果的总数值在所有目标（本次[目标]+波及目标，均排除施法者自身）
    # 之间平均分配；无法整除时余数按随机数分配。多目标不会复制或增加总数值。
    # 状态类效果（减速减半/固定面板/持续状态等）对波及目标原样生效，不入下表。
    WAVE_NUMERIC_KEYS = (
        "target_damage", "total_damage", "hits", "aoe_damage", "hp_percent_loss",
        "target_heal", "heal_percent", "mutation_reduction",
        "target_shield", "shield_drain", "extend_duration", "tamper_activations",
        "blood_limit_reduction", "hp_reduction", "blood_limit_increase", "blood_limit_penalty",
        "attack_boost", "attack_reduction",
        "speed_boost", "speed_penalty",
        "self_attack_count", "invalid_damage_hits",
    )
    
    def __init__(self, state: GameState, dice: DiceEngine):
        self.state = state
        self.dice = dice
        self.combat_log: list[dict] = []  # 完整战斗日志
        self.hook_manager = CombatHookManager()
        self.mechanism_bus = TriggerBus()
        for mechanism in MECHANISMS.event_mechanisms():
            self.mechanism_bus.register(mechanism)
        # 唯一事件分发点：本引擎作为 GameState 的事件观察者，所有经
        # state.emit_combat_event 发出的事件（_emit 的三种 + apply_heal 的
        # HEAL_APPLIED）统一进入 TriggerBus，杜绝双发路径。
        # 观察者是可 pickle 的模块级类实例（持引擎 id，经弱引用表解析），
        # 不会把引擎带进存档/快照（见 combat_events.py 注释）。
        register_combat_event_observer(self.state, self)
        # 残韵改写：entity_id → {源道纹: 变化后道纹}，只改下一次发动结算，不改持有
        self._resonance_rewrites: dict[int, dict[str, str]] = {}
        # 效果链深度保险丝（见 MAX_EFFECT_CHAIN_DEPTH / engine/resolution.py）。
        # 2026-09-20：不再是独立计数器——ResolutionContext 是唯一事实源
        # （下面的 self.resolution 创建之后，`_effect_chain_depth` 只是它的视图）。
        # AFTER_LIFE_LOST(失去生命后) 反应法术在“非攻击失血”路径的自动触发状态：
        #   _resolving_life_lost_reactions > 0 表示正在结算某次反应法术——反应
        #     自身引发的失血不得再次触发反应（否则以牙还牙/连击会互相连锁死循环）。
        #   _attack_after_window_target 是当前攻击中、其失血由 resolve_attack 的
        #     反应窗口结算的目标；该目标失血不再重复走 hook（避免与窗口双发）。
        # 【逃离】脱战回调：由 GameEngine 注入 _force_disengage（见 api.GameEngine.__init__）。
        # 刻意放实例属性而非 state/存档，避免引擎随快照被序列化。
        self._disengage_hook = None
        self._resolving_life_lost_reactions = 0
        # 自由结晶代价结算窗口内，仅延迟被支付对象的救赎。
        self._redemption_deferred: set[str] = set()
        self._attack_after_window_target = None
        # 「失去生命后」统一拦截（2026-08-30）：
        #   _hp_loss_recording>0 表示当前正由既有降血入口（_record_hp_loss_event /
        #     _apply_blood_limit_change / _apply_numeric_cost_part / 血限压迫等）接管，
        #     Entity.__setattr__ 的兜底钩子被抑制，避免与既有触发点双发。
        #   _hp_loss_ctx 是当前一次降血的来源上下文，供兜底钩子还原 attacker。
        self._hp_loss_recording = 0
        self._hp_loss_ctx = None
        # 主动施法的可暂停执行栈；栈顶是当前开放敌方插队的法术。
        self._spell_stack = []
        self._spell_window_serial = 0
        self._resuming_spell_stack = False
        self._priority_passes = 0
        self._ended_turn_sides = set()
        # 【回锋刀】缺省目标用"当前法术步骤的主目标"（2026-11-02）：单步道纹结算
        # 期间临时写入，结算完立刻还原；哨兵初值必须是 None，否则预演沙盒的
        # 全图零污染检查会把它当成新出现的引擎状态。
        self._huifeng_spell_target = None
        # 把本引擎绑定到已有战斗实体上：之后任何 current_hp 下降都会经
        # Entity._fire_hp_loss → _on_entity_hp_fallen 上报（仅对引擎自有的实体生效）。
        self._bind_existing_hp_hooks()
        # 怪物战斗记述的实例化（2026-08-23）：这三个集合原本是类属性，
        # 仅靠 reset_monster_activation 在战始降级为实例属性——绕过战始的引擎
        # （测试夹具/模拟器直驱）会把 add() 写进跨实例共享的类集合，且 id()
        # 复用会让后建的怪物“被已进化”，发生跨用例/跨局串扰。
        self._monster_activated: dict = {}
        self._monster_evolved: set = set()
        self._monster_daowen_round_used: dict = {}
        # 效果结算生命周期（见 engine/resolution.py）：深度/预算保险丝 + trace。
        # 每个引擎一份；预演沙盒会在进出时保存/恢复它（engine/sandbox.py）。
        self.resolution = ResolutionContext()

    # 效果链深度上限。这是**防御性保险丝**，不是游戏规则：
    # 任何合法的 背负 重定向链都远低于此值（重定向每跳都会递减 _beifu_left，
    # 本身就收敛；【嫁祸】2026-10-11 已删除）。设成这么大是为了保证它永远不会改变任何现有战斗结果，
    # 只在真的出现 A→B→A→B 死循环时把它截断成一次可诊断的异常。
    # 2026-09-20：计数器迁到 ResolutionContext（engine/resolution.py），
    # 本常量作为兼容别名保留（同一数值）。
    MAX_EFFECT_CHAIN_DEPTH = ResolutionContext.MAX_DEPTH

    @property
    def _effect_chain_depth(self) -> int:
        """兼容别名（2026-09-20 起为 ResolutionContext.depth 的只读视图）。

        历史上这是一个实例属性，被 sim/win_only_ai.py 的沙盒保存/恢复、
        tests/test_effect_chain_audit.py 的保险丝用例直接读写。语义保持不变：
        进入结算 +1、离开 -1、越界抛 RecursionError（现在由 context 抛
        ResolutionDepthError，它是 RecursionError 的子类）。
        """
        return self.resolution.depth

    @_effect_chain_depth.setter
    def _effect_chain_depth(self, value: int) -> None:
        self.resolution._depth = int(value)

    @property
    def event_stream(self) -> list[CombatEvent]:
        """战斗事件流（“发生了什么”）。事实源在 state 上，随存档一起走。"""
        return self.state.combat_events

    def _emit(self, event_type: CombatEventType, *, actor=None, target=None,
              ctx: Optional[EffectContext | dict] = None, **data) -> CombatEvent:
        """登记一条 CombatEvent。ctx 只作为来源快照附带，不参与任何判定。

        机制分发由 GameState.emit_combat_event 内的事件观察者统一完成
        （见 __init__ 的 register_combat_event_observer）——本方法不再单独分发，
        避免同一事件被分发两次。
        """
        if isinstance(ctx, EffectContext):
            ctx = ctx.to_dict()
        return self.state.emit_combat_event(
            event_type, actor=actor, target=target, ctx=ctx, **data)

    def _dispatch_phase(self, phase: str, *, target=None, source=None,
                        amount: int = 0, damage_type: str = "", picks: Optional[dict] = None) -> list:
        """宣布一个管线相位时点（机制系统，通用分发，不含任何机制判断）。

        同一实体/相位的持续状态机制按「发动 X 降序、同 X 施加先后」执行；
        无状态锚点的遗物/系统机制才使用静态 priority 后备。自然相位本身并不
        倒流。返回值是各机制的报告条目（由调用点并入 effects/战报）。

        调用约定：管线只负责"在既有语义位置上宣布时点"，具体机制逻辑
        全部在声明层（engine/mechanisms/）。当前接线相位：
        INCOMING_ADJUST（Hook 路径）与 ROUND_START（本方法）。
        """
        results = []
        if self._chenni_skips_phase(target, phase):
            return results
        mechanisms = MECHANISMS.phase_mechanisms(phase)
        for mechanism in sorted(mechanisms, key=lambda item: item.ordering_key(target)):
            if target is not None and (target.departure_reason == "救赎" or self.is_redemption_pending(target)):
                continue
            ctx = TriggerContext(combat=self, state=self.state, phase=phase,
                                 target=target, source=source,
                                 amount=amount, damage_type=damage_type, picks=dict(picks or {}))
            if mechanism.condition is not None and not mechanism.condition(ctx):
                continue
            targets = mechanism.target.select(ctx) if mechanism.target is not None else []
            result = mechanism.effect(ctx, targets)
            if isinstance(result, list):
                results.extend(result)
            elif result is not None:
                results.append(result)
        return results

    def _dispatch_phase_all(self, phase: str, entities: list) -> list:
        """全场相位分发：同一待结算窗口按统一状态排序，而非旧机制优先循环。

        自然时机仍由调用点锚定（例如回始·全场结算）；进入该窗口后，带状态
        锚点的效果不论来自哪个实体均按发动 X、同 X 施加先后排列。遗物、账本等
        无状态锚点才保留 priority/实体列表顺序作为稳定后备。
        """
        results = []
        # 这里的实体×机制对会在同一个全场自然窗口内待结算；扁平化后才能让
        # 不同实体上的持续状态也遵守同一套 X/施加先后规则，而不是被旧的
        # 「一个机制跑完整个全场」循环人为隔开。没有状态锚点的账本/遗物仍按
        # 原 priority，再按实体列表顺序稳定落位。
        pending = [
            (mechanism, entity, entity_index)
            for mechanism in MECHANISMS.phase_mechanisms(phase)
            for entity_index, entity in enumerate(entities)
        ]
        pending.sort(key=lambda row: (*row[0].ordering_key(row[1]), row[2]))
        for mechanism, entity, _ in pending:
            if entity.departure_reason == "救赎" or self.is_redemption_pending(entity):
                continue
            if self._chenni_skips_phase(entity, phase):
                continue
            ctx = TriggerContext(combat=self, state=self.state, phase=phase, target=entity)
            if mechanism.condition is not None and not mechanism.condition(ctx):
                continue
            targets = mechanism.target.select(ctx) if mechanism.target is not None else []
            result = mechanism.effect(ctx, targets)
            if result is None:
                continue
            if isinstance(result, list):
                results.extend(result)     # 一次结算多笔账目 → 多条报告条目
            else:
                results.append(result)
        return results

    def _battle_delta(self, entity: Entity, field_name: str, delta: int,
                      source: str, polarity: str) -> int:
        """战斗中未注明永久且不是代价/伤害的面板变化统一登记为局内效果。"""
        return self.state.apply_scoped_delta(
            entity, field_name, delta,
            scope=EffectScope.BATTLE.value,
            polarity=polarity,
            source=source,
        )

    # ========== 伤害计算 ==========
    
    def calculate_attack_damage(
        self, 
        attacker: Entity, 
        target: Entity,
        hit_index: int = 0,
        is_must_hit: bool = False
    ) -> dict:
        """
        计算单次攻击伤害
        规则：
        - 闪避：消耗1点当前速度完全闪避（除非该次攻击显式标记为必定命中）
        - 【必中】：只封锁目标回合外发动道纹，不封锁闪避
        - 格挡：仅抵消外部伤害，不抵消代价
        - 伤害类型决定是否被格挡
        """
        result = {
            "attacker": attacker.name,
            "target": target.name,
            "hit_index": hit_index,
            "attack_power": attacker.attack_power,
            "is_must_hit": is_must_hit,
            # 【必中】仅封锁回合外发动道纹；不影响这次攻击的闪避、招架等反制。
            "out_of_turn_blocked": self.out_of_turn_blocked(target),
            "can_dodge": (not is_must_hit and not self.out_of_turn_blocked(target)
                          and target.current_speed >= 1),
            "dodge_available": target.current_speed >= 1,
        }
        
        return result
    
    def _is_flying(self, entity: Entity) -> bool:
        return bool(getattr(entity, "is_flying", False)
                    or entity.has_status("飞行"))

    def _wanjunyin_item(self, target: Entity):
        """被攻击角色实际持有【万钧印】效果的那一条消耗品；敌我同规则。

        【改造】会把万钧印并进另一件消耗品（万钧印本身从持有中消失），所以这里
        按 effect_sources() 判定——被动效果随条目携带，耐久由合成后的耐久池扣。
        """
        if target is None:
            return None
        for item in self._held_consumables(target):
            if item.is_depleted:
                continue
            if item.name == "万钧印" or item.source_named("万钧印") is not None:
                return item
        return None

    def _wanjunyin_holder(self, target: Entity) -> bool:
        """被攻击角色是否实际持有【万钧印】效果（含已改造并入的情形）。"""
        return self._wanjunyin_item(target) is not None

    def _held_consumables(self, entity):
        primary = self.state.consumables if entity is self.state.player else (getattr(entity, "consumables", None) or [])
        relic_pool = self.state.relics if entity is self.state.player else (getattr(entity, "relics", None) or [])
        seen: set[int] = set()
        out = []
        for pool in (primary, relic_pool):
            for item in pool:
                if id(item) in seen:
                    continue
                if isinstance(item, Consumable):
                    seen.add(id(item))
                    out.append(item)
        return out

    def _incoming_adjust(self, target: Entity, amount: int, damage_type: str = "普通") -> int:
        if amount <= 0 or damage_type == "代价" or target is None:
            return amount
        return self.hook_manager.apply_incoming_adjust(
            target, amount, damage_type, None, self.state)

    def _record_speed_change_event(
        self, entity: Entity, amount: int,
        ctx: Optional[EffectContext | dict] = None,
        *, field: str = "current_speed",
    ) -> Optional[dict]:
        if entity is None or amount == 0:
            return None
        parent = normalize_context(ctx)
        if parent is not None and parent.mechanic == "speed_change":
            speed_ctx = parent
        else:
            speed_ctx = make_context(
                timing=parent.timing if parent else self._current_context_timing(),
                source=parent.source if parent else "legacy_speed_change",
                source_type=parent.source_type if parent else "legacy",
                actor=parent.actor if parent else entity,
                target=entity,
                owner=parent.owner if parent else None,
                mechanic="speed_change",
                subtype=field,
                amount=amount,
                tags=(set(parent.tags) if parent else {"legacy_context"}),
                parent_event_id=parent.event_id if parent else None,
            )
        record = speed_ctx.to_dict()
        events = getattr(entity, "_speed_change_events", None)
        if events is None:
            entity._speed_change_events = []
            events = entity._speed_change_events
        events.append(record)
        return record

    def _record_mana_change_event(
        self, entity: Entity, amount: int,
        ctx: Optional[EffectContext | dict] = None,
    ) -> Optional[dict]:
        """记录一次当前法力变化（来源归因），与 `_record_speed_change_event` 同构。

        2026-12-12 批次二：焦黑发丝等遗物由速度改判为法力后，来源归因需要一条
        法力账（`_mana_change_events`），供死亡上下文/来源矩阵按来源断言。
        """
        if entity is None or amount == 0:
            return None
        parent = normalize_context(ctx)
        if parent is not None and (parent.subtype == "current_mana"
                                   or parent.mechanic == "mana_change"):
            mana_ctx = parent
        else:
            mana_ctx = make_context(
                timing=parent.timing if parent else self._current_context_timing(),
                source=parent.source if parent else "legacy_mana_change",
                source_type=parent.source_type if parent else "legacy",
                actor=parent.actor if parent else entity,
                target=entity,
                owner=parent.owner if parent else None,
                mechanic="mana_change",
                subtype="current_mana",
                amount=amount,
                tags=(set(parent.tags) if parent else {"legacy_context"}),
                parent_event_id=parent.event_id if parent else None,
            )
        record = mana_ctx.to_dict()
        events = getattr(entity, "_mana_change_events", None)
        if events is None:
            entity._mana_change_events = []
            events = entity._mana_change_events
        events.append(record)
        return record

    def on_mana_changed(self, entity: Entity, old: int, new: int) -> None:
        """规则性「当前法力实际变化」上报：触发【回锋刀】。

        改判依据（2026-12-12 批次一裁定）：【回锋刀】= 当前法力发生实际变化时，
        对目标造成 5 点伤害；[回始]对目标造成 3×(法限−当前法力) 点伤害。

        刻意**只**在规则性统一入口上报（获得/支付/失去/置零），不挂在
        `Entity.__setattr__` 上：战始与战终的整池赋值、读档复原、局外赋值都不是
        「当前法力实际变化」这条规则要听的对象。
        """
        if entity is None or old == new or not self._engine_owns(entity):
            return
        self._trigger_huifeng_on_mana_change(entity, new - old)

    def _gain_speed(
        self, entity: Entity, amount: int,
        ctx: Optional[EffectContext | dict] = None,
    ) -> int:
        if amount <= 0:
            return 0
        if entity.has_status("加速"):
            amount *= 2
        # 倍速齿轮已按批次二裁定改为法力翻倍（见 gain_mana / 法力支付口），不再监听速度。
        before = entity.current_speed
        entity.current_speed += amount
        self.clamp_immortal_body(entity)
        gained = entity.current_speed - before
        self._record_speed_change_event(entity, gained, ctx, field="current_speed")
        # 2026-12-12 批次一裁定：【回锋刀】改听当前法力变化，速度变化不再触发。
        return gained

    def _relic_active(self, entity: Entity, name: str) -> bool:
        """该实体身上的遗物【name】此刻是否生效（通用的封存判定，18 处调用）。

        注意：这是**通用助手**，不是某件遗物的专用逻辑。2026-10-11 摘除
        「苍白之花 → 回锋刀」战始联动时曾把它一并删掉，导致活血衣/增生药剂等
        全部走这条判定的遗物同时失效（628 个测试炸），故恢复。
        删联动要删的是**调用点**，不是这个共享判定本身。

        判定口径与 `GameState._relic_active` 完全一致（含 2026-10-22 启用
        归类：enabled=False 的遗物不生效），故直接委托状态层，不在此复制。
        """
        return self.state._relic_active(entity, name)

    def _relic_holders(self, name: str) -> list:
        """列出场上所有「实际生效」的该遗物持有者（玩家侧在前）。

        遗物按**持有者阵营**结算：轮回者持有时从玩家遗物池/敌方轮回者遗物池
        读取，其他实体读自身 `relics`；统一由 `_relic_active` 判定（含封印、
        `enabled` 槽位与归属）。全场效果（如【回锋刀】）应遍历
        本列表，而不是只看玩家。
        """
        entities = self.state.get_all_player_side() + self.state.get_all_enemy_side()
        seen: set[int] = set()
        holders: list = []
        for entity in entities:
            if id(entity) in seen:
                continue
            seen.add(id(entity))
            if self._relic_active(entity, name):
                holders.append(entity)
        return holders

    def _any_active_relic(self, name: str) -> bool:
        """查询场上是否存在未封印的该遗物持有者，用于“任意角色/所有角色”的全场效果。"""
        return bool(self._relic_holders(name))

    @staticmethod
    def has_bizhong_status(entity) -> bool:
        """目标是否持有仍生效的【必中】状态；不依赖效果发生在哪一回合。"""
        if entity is None:
            return False
        return any(status.name == "必中" and not status.is_expired
                   and (status.remaining_rounds or 0) != 0
                   for status in getattr(entity, "status_effects", []) or [])

    def out_of_turn_active_action_blocked(self, entity, *, out_of_turn: bool,
                                          automatic: bool = False) -> bool:
        """【必中】只拦目标必须主动采取的回合外行动；自动效果／预存状态不拦。

        是否回合外由调用入口给出，不能仅因效果在敌方回合结算就视为回合外行动。
        自动触发不需要目标主动决定，故即使该时点在回合外也继续生效。
        """
        return bool(out_of_turn and not automatic and self.has_bizhong_status(entity))

    def out_of_turn_daowen_blocked(self, entity) -> bool:
        """兼容旧方法名；正式口径已扩为禁止一切回合外主动行动。"""
        return self.out_of_turn_active_action_blocked(entity, out_of_turn=True)

    def out_of_turn_blocked(self, entity) -> bool:
        """旧查询只供历史反制预览兼容，不代表所有回合外主动行动。"""
        return False

    def mana_overflow_exempt(self, entity) -> bool:
        """当前法力是否允许超出[法限]（唯一豁免：遗物【苍白之花】）。

        `物品索引.md:110`「你的当前法力可以超出[法限]。」。
        只豁免**当前法力**这一项；当前速度≤[速限] 对持有者同样成立。
        当前生命≤[血限] 另有自己的豁免（2026-10-14【猩红果实】，见
        `GameState.hp_overflow_exempt`），不在本方法内。
        因为 [攻击力]=当前法力，溢出直接抬高普攻输出——这就是该遗物的全部效果。
        遗物被封印时豁免同时消失（sealed_relics 计数 > 0）。
        抽成方法是为了让代价路径（`cost_payment.py` 的【枯竭】）读同一条判定，
        避免两处各写一份而漂移。
        """
        # 2026-11-01 重构2：唯一实现搬到 GameState（局外也要能判），此处转调。
        return self.state.mana_overflow_exempt(entity)

    def clamp_immortal_body(self, entity: Entity) -> None:
        """任何属性都不得超过其上限（全局化）。

        原先这条只在持有【不朽之躯】时生效，其余情况允许当前法力/速度超池。
        现改为**无条件对所有角色生效**：当前生命≤[血限]、当前法力≤[法限]、
        当前速度≤[速限]。理由是上限不再只是"初始值"，它同时定义了攻次(速度)
        与攻力(法力)，超池等于凭空突破面板；【不朽之躯】的原文效果因此成为
        通用规则的一部分（该遗物本身保留，不再独占此项）。

        只限制"获得"的当前值，不动上限本身；属性点（修行/无所求）提升的是
        上限，不受本限制。方法名保留兼容既有 12 处调用点与测试。
        """
        if entity is None:
            return
        if not self.mana_overflow_exempt(entity):
            entity.current_mana = min(entity.current_mana, entity.mana_limit)
        entity.current_speed = min(entity.current_speed, entity.speed_limit)
        # 2026-10-14：【猩红果实】持有者当前生命可超出[血限]，与法力侧镜像。
        if not self.state.hp_overflow_exempt(entity):
            entity.current_hp = min(entity.current_hp, entity.effective_blood_limit())

    # ------------------------------------------------------------------
    # 【招架】已于 2026-12-10 用户裁定删除：不再保留道纹/状态/触发入口。
    # ------------------------------------------------------------------

    def charge_reaction_penalty(self, entity: Entity, label: str):
        """【迟滞】等「行动所需出手+1」修正对回合外防御行动的扣账。

        闪避等原本零出手的回合外防御行动；有该修正时按修正值真实记出手，剩余不足则本次防御
        不能进行。返回 None＝可继续；返回 dict＝不能进行及原因。
        全员同口径：怪物与其它角色一样有出手预算，也照此记账。
        """
        penalty = int(getattr(entity, "action_cost_penalty", 0) or 0)
        if penalty <= 0:
            return None
        budget = self.single_round_action_count(entity)
        if entity.actions_used_this_round + penalty > budget:
            return {"reason": f"【迟滞】{label}需{penalty}次出手",
                    "budget": budget, "used": entity.actions_used_this_round}
        entity.actions_used_this_round += penalty
        return None

    # ------------------------------------------------------------------
    # 【庇护】（2026-12-02 §六）：免疫敌方将其选为[目标]的下X次效果。
    # 每次敌方"选中"消耗 1 次：攻击按击（一击一次选中，与必中同口径）、道纹按一次
    # 发动。不在生命写入钩子上拦截失血。必中不拦庇护（庇护不是回合外行动）。
    # ------------------------------------------------------------------
    def _escape_blocked_reason(self) -> str:
        """【逃离】前置校验：最终死斗与【不离】不可脱离。返回错误文案，空串表示可脱离。"""
        if self.state.in_final_duel:
            return "最终死斗无法逃跑"
        if any(r.name == "不离" for r in self.state.relics
               if getattr(r, "enabled", True) and self.state.sealed_relics.get(r.name, 0) <= 0):
            return "【不离】：所有角色无法离场"
        return ""

    def _escape_disengage(self, reason: str = "逃离") -> dict:
        """【逃离】达标后的脱战收尾（与遗物【血翼】共用 GameEngine._force_disengage）。

        脱战的唯一实现是 GameEngine._force_disengage（含遗物临时突破收口），
        构造时以 `_disengage_hook` 注入；没有注入（脱离 GameEngine 的纯计算/
        沙盒场景）时退化为状态层清理，保证「脱离本场战斗」这条规则仍然成立。
        """
        hook = getattr(self, "_disengage_hook", None)
        if hook is not None:
            return hook(reason=reason)
        self.clear_action_carry()
        self.state.enemies.clear()
        self.state.temp_friends.clear()
        for emp in self.state.employees:
            if emp.is_alive and not emp.is_debt_bound:
                emp.is_deployed = False
                emp.deployed_at_round = 0
        for ally in self.state.friends + self.state.employees:
            ally.has_retreated = False
        self.state.phase = "pre_battle"
        self.state.combat_subphase = ""
        return {"note": "本场战斗结束，未击败任何怪物，不产生击杀碎片奖励", "reason": reason}

    # ==================== 【逃离】（先天道纹，2026-12-07 用户裁定）====================
    def enemy_top_mana_limit(self, escaper: Entity) -> int:
        """【逃离】门槛用的是「敌方法限」：敌方侧存活单位的最高[法限]，无存活敌方为0。

        口径与旧逃跑公式（已删除的 _escape_action_cost）一致，只换成层数判定：
        上限取**最高**（多怪取最高），不看当前法力、也不看速度。
        """
        if escaper is None:
            return 0
        escaper_on_player = self.state.on_player_side(escaper)
        everyone = self.state.get_all_player_side() + self.state.get_all_enemy_side()
        return max((int(entity.mana_limit) for entity in everyone
                    if entity is not escaper and entity.is_alive
                    and self.state.on_player_side(entity) != escaper_on_player),
                   default=0)

    def escape_threshold(self, escaper: Entity) -> int:
        """【逃离】的门槛：敌方法限 − 目标法限，负值或零按 0 收口。

        层数 ≥ 门槛即脱离本场战斗；门槛为 0 时任意正的X立刻脱离。
        """
        if escaper is None:
            return 0
        return max(0, self.enemy_top_mana_limit(escaper) - int(escaper.mana_limit))

    def add_escape_layers(self, entity: Entity, layers: int) -> int:
        """累加【逃离】层数，返回累加后的总层数。

        层数存在实体上（`escape_layers`），不随回合清空：未达门槛时保留，
        下次发动继续叠加，直到达到门槛才一次性脱离。
        """
        if entity is None:
            return 0
        entity.escape_layers = max(0, int(getattr(entity, "escape_layers", 0) or 0)
                                   + max(0, int(layers or 0)))
        return entity.escape_layers

    def consume_shelter_on_selection(self, target: Entity, actor: Optional[Entity]) -> Optional[dict]:
        """受庇护者被敌方选中时消耗 1 次并返回日志；不满足（无敌方/无余次）返回 None。"""
        if target is None or actor is None or not self.state.are_hostile(actor, target):
            return None
        statuses = [st for st in list(getattr(target, "status_effects", []) or [])
                    if st.name == "庇护" and not st.is_expired and st.value > 0]
        if not statuses:
            return None
        statuses.sort(key=lambda st: getattr(st, "effect_sequence", 0) or 0)
        status = statuses[0]
        status.value -= 1
        status.effect_data["blocked_selections"] = int(status.effect_data.get("blocked_selections", 0)) + 1
        status.effect_data["last_blocked_source"] = actor.name
        if status.value <= 0:
            target.status_effects.remove(status)
        return {"target": target.name, "source": actor.name, "charges_left": max(0, status.value)}

    def begin_selection_sequence(self, actor: Entity, *, source: str = "",
                                 expected_targets: list[Entity] | tuple[Entity, ...] | None = None
                                 ) -> SelectionSequence:
        """建立一次有序选择账本；目标单位由实际执行路径逐个提交。"""
        return SelectionSequence(self, actor, source=source,
                                 expected_targets=expected_targets)

    def resolve_selection_sequence(self, actor: Entity,
                                   targets: list[Entity] | tuple[Entity, ...], *,
                                   source: str = "", consume_shelter: bool = True,
                                   allow_flying_target: bool = False) -> SelectionSequence:
        """按实际有序目标／命中序列逐项结算；重复目标保留为独立选中。"""
        if not isinstance(targets, (list, tuple)):
            raise TypeError("实际目标／命中序列必须是有序 list 或 tuple")
        sequence = self.begin_selection_sequence(
            actor, source=source, expected_targets=targets)
        sequence.select_many(
            targets, consume_shelter=consume_shelter,
            allow_flying_target=allow_flying_target)
        return sequence

    def _resolve_selection_event(self, actor: Entity, target: Entity, *,
                                 consume_shelter: bool = True,
                                 allow_flying_target: bool = False,
                                 selection_index: int = 0,
                                 selection_source: str = "",
                                 selection_sequence: SelectionSequence) -> dict:
        """公共单次选择事件：先核资格，再登记选中，再由庇护拦截该次效果。"""
        actor_ref = str(getattr(actor, "runtime_id", "") or "")
        target_ref = str(getattr(target, "runtime_id", "") or "")
        if selection_sequence.actor is not actor or selection_sequence.combat is not self:
            raise ValueError("目标选择序列必须属于同一战斗引擎和行动者")
        result = {
            "ok": False,
            "selected": False,
            "selection_occurred": False,
            "effect_allowed": False,
            "selection_index": selection_index,
            "selection_source": selection_source,
            "actor_ref": actor_ref,
            "target_ref": target_ref,
            "target_name": getattr(target, "name", ""),
            "must_hit": False,
            "blocked_by": "",
            "reason": "",
            "log": {},
            "shelter": None,
            # 【必中】不在选择函数中消费；这里只记录状态快照。具体响应窗口
            # 仍须显式判定目标行动是否回合外、是否需要目标主动采取行动。
            "target_has_bizhong": False,
            "bizhong_consumed": False,
            "oot_blocked": False,
        }
        if not self.is_targetable(actor, target, allow_flying_target=allow_flying_target):
            result["blocked_by"] = "untargetable"
            result["reason"] = "untargetable"
            return result

        result["selection_occurred"] = True
        result["target_has_bizhong"] = self.has_bizhong_status(target)

        if consume_shelter and self.state.are_hostile(actor, target):
            shelter = self.consume_shelter_on_selection(target, actor)
            if shelter is not None:
                result["blocked_by"] = "shelter"
                result["reason"] = "shelter"
                result["shelter"] = shelter
                result["log"] = {"selected": True, "shelter": shelter}
                return result

        result["ok"] = True
        result["selected"] = True
        result["effect_allowed"] = True
        result["log"] = {"selected": True}
        return result

    def resolve_selection(self, actor: Entity, target: Entity, *, consume_shelter: bool = True,
                          allow_flying_target: bool = False,
                          selection_sequence: SelectionSequence | None = None,
                          source: str = "") -> dict:
        """Resolve one actual unit through the shared selection sequence contract.

        ``selection_occurred`` records a legal selection even when 【庇护】 blocks the
        effect. ``selected`` retains the compatibility meaning “the effect may proceed”.
        """
        sequence = selection_sequence or self.begin_selection_sequence(actor, source=source)
        if sequence.actor is not actor or sequence.combat is not self:
            raise ValueError("目标选择序列必须属于同一战斗引擎和行动者")
        return sequence.select(
            target, consume_shelter=consume_shelter,
            allow_flying_target=allow_flying_target)

    def begin_hostile_selection(self, actor: Entity, target: Entity, *,
                                consume_bizhong: bool = True,
                                allow_flying_target: bool = False,
                                selection_sequence: SelectionSequence | None = None,
                                source: str = "") -> dict:
        """兼容入口：实际选中统一转发到 resolve_selection。"""
        return self.resolve_selection(
            actor, target, consume_shelter=True,
            allow_flying_target=allow_flying_target,
            selection_sequence=selection_sequence, source=source)

    def end_hostile_selection(self, target: Entity, selection: Optional[dict]) -> None:
        """兼容空操作；选择账本在每次实际选择时同步追加结果。"""
        return None

    def resolve_hostile_selection(self, actor: Entity, target: Entity, *,
                                  selection_sequence: SelectionSequence | None = None,
                                  source: str = "") -> dict:
        """兼容入口：转发到 resolve_selection。"""
        return self.resolve_selection(actor, target, consume_shelter=True,
                                      selection_sequence=selection_sequence,
                                      source=source)

    def _note_dodge(self, entity: Entity, relic_target_ref: Optional[str] = None) -> dict:
        """闪避专属句：正文写「每次闪避后」的效果。失速/归零不在这里。

        【避风铃】与【守夜灯】很像（都是"被动白拿资源"），但**只对比、不合并**
        （2026-11-03 体检记录，避免后来者顺手抽公共函数）：

        | | 避风铃 | 守夜灯 |
        | --- | --- | --- |
        | 触发 | 每次**成功抵消伤害**后（`take_damage` 格挡吸收口）+ 当前法力**归零**时（法力支付口） | [回增]／[回终]相位，回合序号增加后统一结算 |
        | 资源 | 格挡（3 / 15） | 法力（= 增加后当前回合数） |
        | 结算层 | 战斗闪避管线 | 机制声明层（`engine/mechanisms/`） |

        三处都不同（触发点、资源、结算层），合成一条"被动给资源"的抽象反而要把
        闪避管线与相位管线焊在一起，改任一边都会牵动另一边。
        """
        extra = {}
        if entity.has_status("急速"):
            entity._jisu_dodges = getattr(entity, "_jisu_dodges", 0) + 1
            if entity._jisu_dodges >= 2:
                entity._jisu_dodges -= 2
                extra["jisu_speed"] = self._gain_speed(entity, 1, ctx={
                    "timing": self._current_context_timing(), "source": "急速", "source_type": "daowen",
                    "actor": entity, "target": entity, "mechanic": "speed_change", "subtype": "current_speed",
                    "amount": 1, "tags": {"daowen", "dodge_followup"},
                })
        # 洞察状态与【窥隙法匣】是两个独立来源：前者由 ROUND_START 的
        # 「洞察·结算」机制领取，后者由遗物回始结算。分开记账，避免遗物门闩
        # 清理时误删洞察 pending，或持有遗物时把洞察额度错误地当成遗物额度领取。
        if entity.has_status("洞察"):
            entity._dongcha_pending = getattr(entity, "_dongcha_pending", 0) + 10
            extra["dongcha_pending"] = entity._dongcha_pending
        if self._relic_active(entity, "窥隙法匣"):
            entity._kuixi_pending_mana = getattr(entity, "_kuixi_pending_mana", 0) + 10
            extra["kuixi_pending_mana"] = entity._kuixi_pending_mana
        return extra

    def _spend_dodge_speed(self, entity: Entity, relic_target_ref: Optional[str] = None) -> dict:
        """闪避：先走失速总线，再结算闪避专属句。"""
        extra = {}
        before = entity.current_speed
        previous_ref = getattr(self, "_speed_cost_relic_target_ref", None)
        self._speed_cost_relic_target_ref = relic_target_ref
        try:
            payment = self.pay_resource(
                entity, "速度", 1,
                ctx={"timing": self._current_context_timing(), "source": "闪避", "source_type": "action",
                     "actor": entity, "target": entity, "mechanic": "speed_change", "subtype": "current_speed",
                     "amount": -1, "tags": {"dodge", "active_payment"}})
        finally:
            self._speed_cost_relic_target_ref = previous_ref
        extra["lost_speed"] = before - entity.current_speed
        extra["payment"] = payment
        extra.update(self._note_dodge(entity))
        return extra

    def _huifeng_active(self, entity: Entity) -> bool:
        return self._relic_active(entity, "回锋刀")

    def _huifeng_ref_from_choice(self, decision: Any) -> str:
        if not isinstance(decision, dict):
            return ""
        ref = decision.get("target_ref") or decision.get("dodge_relic_target_ref") or ""
        if isinstance(ref, str) and ref:
            return ref
        index = decision.get("enemy_index")
        if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
            return f"enemy:{index}"
        return ""

    def _remember_huifeng_target(self, holder: Entity, ref: str) -> None:
        if not ref:
            return
        if holder is self.state.player:
            self.state.event_modifiers["huifeng_target_ref"] = ref
        elif holder is not None:
            holder._huifeng_target_ref = ref
            self.state.event_modifiers["huifeng_target_ref_opponent"] = ref

    def _huifeng_hostile_candidates(self, holder: Entity) -> list[tuple[str, Entity]]:
        """回锋刀可选伤害目标：全场存活的敌对实体（按稳定的 target_ref 顺序）。"""
        if holder is None:
            return []
        holder_side = self.state.on_player_side(holder)
        return [(ref, entity) for ref, entity in self._combat_entity_refs().items()
                if entity is not None and entity.is_alive and entity is not holder
                and self.state.on_player_side(entity) != holder_side]

    def _default_huifeng_target(self, holder: Entity) -> tuple[str, Optional[Entity]]:
        """回锋刀缺省目标。

        调用方没显式提交 `dodge_relic_target_ref` 时**不得抛错中断**——法术循环
        （例如1v1中并无独立的“选目标”步骤）。取目标的顺序：

          1. 当前法术步骤的主目标（若敌对且存活）；
          2. 全场唯一的敌对存活单位（1v1）；
          3. 仍无唯一解时取顺序最靠前的敌对存活单位（确定性，不做随机）。
        """
        spell_target = getattr(self, "_huifeng_spell_target", None)
        if (spell_target is not None and getattr(spell_target, "is_alive", False)
                and spell_target is not holder
                and self.state.on_player_side(spell_target)
                != self.state.on_player_side(holder)):
            for ref, entity in self._combat_entity_refs().items():
                if entity is spell_target:
                    return ref, spell_target
        candidates = self._huifeng_hostile_candidates(holder)
        if not candidates:
            return "", None
        return candidates[0]

    def _resolve_huifeng_target(self, holder: Entity, explicit_ref: Optional[str] = None):
        refs = self._combat_entity_refs()
        stored = ""
        if holder is self.state.player:
            stored = self.state.event_modifiers.get("huifeng_target_ref") or ""
        elif holder is not None:
            stored = (getattr(holder, "_huifeng_target_ref", "")
                      or self.state.event_modifiers.get("huifeng_target_ref_opponent")
                      or "")
        speed_ref = getattr(self, "_speed_cost_relic_target_ref", None) or ""
        for ref in (explicit_ref or "", stored, speed_ref):
            if not ref:
                continue
            target = refs.get(ref)
            if (target is not None and target.is_alive
                    and self.state.on_player_side(target) != self.state.on_player_side(holder)):
                return ref, target
        return self._default_huifeng_target(holder)

    def _trigger_huifeng_on_speed_change(
        self, holder: Entity, delta: int, explicit_ref: Optional[str] = None,
        *, require_target: bool = False,
        speed_ctx: Optional[dict] = None,
    ) -> Optional[dict]:
        """兼容旧名：按「当前法力实际变化」结算【回锋刀】。

        2026-12-12 批次一裁定：回锋刀由速度迁移到法力——「当前法力发生实际变化
        时，对目标造成5点伤害」。速度变化不再触发；旧调用点保留本名以免漏接，
        实际触发条件仍由法力变化给出（`delta` 只作日志字段）。
        """
        return self._trigger_huifeng_on_mana_change(
            holder, delta, explicit_ref, require_target=require_target,
            mana_ctx=speed_ctx)

    def _trigger_huifeng_on_mana_change(
        self, holder: Entity, delta: int, explicit_ref: Optional[str] = None,
        *, require_target: bool = False,
        mana_ctx: Optional[dict] = None,
    ) -> Optional[dict]:
        """【回锋刀】：当前法力**实际变化**时触发（增加与减少均算）。

        - 触发条件：结算后 `当前法力 != 变化前法力`，与变化幅度无关。
        - 伤害数值：每次固定 **5 点**。
        - 目标：显式提交 → 已记住的目标 → 当前法术步骤主目标 → 唯一/首个敌方
          存活单位。缺参数时**绝不抛错**（`require_target` 保留形参只为兼容旧
          调用点，不再raise）：法术循环与 1v1 里没有"选目标"这一步。
        """
        if not delta or not self._huifeng_active(holder):
            return None
        ref, target = self._resolve_huifeng_target(holder, explicit_ref)
        if target is None:
            return None
        self._remember_huifeng_target(holder, ref)
        damage = 5
        detail = self._apply_hostile_damage(target, damage, source=holder, ctx={
            "timing": (mana_ctx or {}).get("timing") or self._current_context_timing(),
            "source": "回锋刀", "source_type": "relic", "actor": holder, "target": target,
            "owner": holder, "mechanic": "damage", "subtype": "relic", "amount": damage,
            "tags": {"relic", "mana_change_followup"},
            "parent_event_id": (mana_ctx or {}).get("event_id"),
        })
        if holder is not None and detail.get("actual_damage", 0) > 0:
            holder.damage_dealt_this_round += detail["actual_damage"]
        return {"target": target.name, "mana_delta": delta, "damage": damage, **detail}

    def _trigger_huifeng_on_speed_loss(
        self, holder: Entity, lost: int, explicit_ref: Optional[str] = None,
        *, require_target: bool = False,
        speed_ctx: Optional[dict] = None,
    ) -> Optional[dict]:
        """兼容入口：失速方向的【回锋刀】触发（固定 5 点，见 speed_change 版本）。"""
        if lost <= 0:
            return None
        return self._trigger_huifeng_on_speed_change(
            holder, -lost, explicit_ref, require_target=require_target,
            speed_ctx=speed_ctx)

    def _lose_current_speed(
        self, entity: Entity, amount: int, relic_target_ref: Optional[str] = None,
        *, require_huifeng: bool = False,
        ctx: Optional[EffectContext | dict] = None,
    ) -> int:
        """失去当前速度的唯一入口（只记速度账；回锋刀已改听法力）。"""
        if entity is None or amount <= 0:
            return 0
        before = entity.current_speed
        entity.current_speed = max(0, entity.current_speed - amount)
        lost = before - entity.current_speed
        self._record_speed_change_event(entity, -lost, ctx, field="current_speed")
        # 冥气X：[目标]每失去一次速度[速限]-2，持续X。
        # 累计局内后果（同畸变/伤痕），经 BATTLE 账本登记，[战终]逆向清除。
        if lost and entity.has_status("冥气"):
            penalty = entity.get_status_value("冥气") or 0
            if penalty:
                self._battle_delta(entity, "speed_limit", -penalty, "冥气",
                                   EffectPolarity.DEBUFF.value)
                entity.current_speed = min(entity.current_speed, entity.speed_limit)
        return lost

    def _trigger_bifengling_mana_zero(self, entity: Entity) -> None:
        """避风铃：当前法力归零时获得15点格挡。只认支付后 从>0 变为0。"""
        if not self._relic_active(entity, "避风铃"):
            return
        entity.gain_shield(15)

    def note_mana_inflicted(self, source: Entity, target: Entity, amount: int) -> None:
        """寒冰法力：对[目标]每累计施加10法力，使其本回合出手次数-1。"""
        if amount <= 0 or source is None or target is None:
            return
        if not self._relic_active(source, "寒冰法力"):
            return
        before_tier = target.mana_inflicted_this_round // 10
        target.mana_inflicted_this_round += amount
        new_stacks = target.mana_inflicted_this_round // 10 - before_tier
        if new_stacks > 0:
            target.add_status(StatusEffect(
                name="无力", value=new_stacks, remaining_rounds=1, source="寒冰法力"))

    def _find_named(self, name: str) -> Optional[Entity]:
        for e in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if e.name == name:
                return e
        return None

    def _hostile_targeting(self, actor: Entity, target: Entity) -> bool:
        """目标记录所用的敌对关系：统一按阵营判定（阵营不同即敌对）。"""
        return self.state.are_hostile(actor, target)

    def note_target_lock(self, actor: Entity, target: Entity) -> None:
        """记录本场真实的敌对目标选择；仅枚举候选目标不调用此入口。"""
        if not self._hostile_targeting(actor, target):
            return
        history = getattr(target, "hostile_targeters_this_battle", None)
        if history is None:
            history = set()
            target.hostile_targeters_this_battle = history
        history.add(actor.runtime_id)

    def resolve_heavy_shackles_on_skip(self, actor: Entity) -> list[dict]:
        """主动跳过时，扣减本场曾以持有者为目标者的当前剩余出手。"""
        if actor is None or not self._relic_active(actor, "沉重枷锁"):
            return []
        targeters = getattr(actor, "hostile_targeters_this_battle", set()) or set()
        effects = []
        seen = set()
        for target in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if id(target) in seen or target.runtime_id not in targeters:
                continue
            seen.add(id(target))
            if not self._hostile_targeting(actor, target):
                continue
            before = self.single_round_action_count(target)
            remaining_before = max(0, before - target.actions_used_this_round)
            if remaining_before <= 0:
                continue
            target.heavy_shackles_action_penalty = (
                max(0, int(getattr(target, "heavy_shackles_action_penalty", 0))) + 1)
            after = self.single_round_action_count(target)
            effects.append({
                "type": "heavy_shackles", "target": target.name,
                "action_budget_before": before, "action_budget_after": after,
                "remaining_before": remaining_before,
                "remaining_after": max(0, after - target.actions_used_this_round),
            })
        return effects

    def _action_carry_entities(self, side: str) -> list[Entity]:
        """返回某阵营仍在场、能够拥有出手账本的实体，不按身份分支。"""
        entities = (self.state.get_all_player_side() if side == "player_side"
                    else self.state.get_all_enemy_side())
        result = []
        seen = set()
        for entity in entities:
            if id(entity) in seen:
                continue
            seen.add(id(entity))
            if (not entity.is_alive or getattr(entity, "has_retreated", False)
                    or not getattr(entity, "in_combat", True)
                    or self.state.is_sealed_away(entity)):
                continue
            result.append(entity)
        return result

    def save_skipped_action_carry(self, side: str) -> list[dict]:
        """跳过当前阵营回合：保存各实体当时尚未消耗的全部有效出手。

        只写入下一回合字段，不立即改动本回合预算。再次跳过时以“当前有效预算－
        已实际消耗”重新保存，因此已花出手不会被重复结转，连续跳过也会逐回合累积。
        """
        logs = []
        for entity in self._action_carry_entities(side):
            budget = self.single_round_action_count(entity)
            remaining = max(0, budget - entity.actions_used_this_round)
            entity.actions_carried_next_round = remaining
            logs.append({
                "entity": entity.name,
                "action_budget": budget,
                "actions_used": entity.actions_used_this_round,
                "carried_actions": remaining,
            })
        return logs

    def clear_action_carry(self) -> None:
        """战始／战终清理所有可能参战实体的结转，避免跨场继承。"""
        state = self.state
        delayed = [
            entry.get("monster")
            for entry in (getattr(state, "delayed_monster_reentries", []) or [])
            if isinstance(entry, dict)
        ]
        groups = (
            [state.player] if state.player is not None else [],
            state.friends, state.employees, state.temp_friends, state.enemies,
            getattr(state, "dead_monsters", []) or [],
            getattr(state, "world_enemy_reserve", []) or [],
            getattr(state, "world_encounter_entities", []) or [],
            delayed,
        )
        seen = set()
        for group in groups:
            for entity in group:
                if entity is None or id(entity) in seen:
                    continue
                seen.add(id(entity))
                entity.clear_action_carry()

    def single_round_action_count(self, entity: Entity) -> int:
        """所有角色共用基础1出手与同一套修正，不再按类型分预算。

        先把不含结转的正常预算与本回合已升格的结转相加，再应用遗物、全场及
        本回合扣减；回始保存的是扣减后的剩余量，下一回合再按“正常预算＋结转”计算。
        """
        if entity is None:
            return 0
        carried = max(0, int(getattr(entity, "actions_carried_this_round", 0) or 0))
        normal = getattr(entity, "normal_action_count", None)
        if normal is None:  # 兼容仅实现旧 action_count 接口的轻量测试实体
            normal = max(0, entity.action_count - carried)
        n = normal + carried
        if self._relic_active(entity, "癫狂之脑"):
            n += 1
        if self._any_active_relic("疯狂"):
            n += 1
        n -= entity.get_status_value("手雷减攻")  # 旧档状态名；仅扣本回合出手，不再改击数
        # 沉重枷锁不再全场被动减手，只读取主动跳过留下的本回合扣减。
        n -= max(0, int(getattr(entity, "heavy_shackles_action_penalty", 0)))
        return max(0, n)

    def validate_action_budget(
        self, entity: Entity, count: int, *, action_label: str | None = None,
        action_type: str | None = None, allow_zero: bool = False,
    ) -> Optional[dict]:
        """纯校验主动行动资格与实际出手成本，不支付资源、不触发事件。"""
        if (not isinstance(count, int) or isinstance(count, bool) or count < 0
                or (count == 0 and not allow_zero)):
            return {"success": False, "error": "出手消耗必须是正整数"}
        if self.chenni_round_blocked(entity):
            return {"success": False,
                    "error": f"{entity.name}的本次回合已被【沉溺】中断"}
        if (self._spell_stack and not self._resuming_spell_stack
                and self.out_of_turn_daowen_blocked(entity)):
            return {"success": False,
                    "error": f"{entity.name}被【必中】封锁，回合外无法发动道纹"}
        if not self.can_act(entity, action_type=action_type):
            return {"success": False, "error": f"{entity.name}当前无法出手"}
        budget = self.single_round_action_count(entity)
        cost = count + max(0, int(getattr(entity, "action_cost_penalty", 0) or 0))
        remaining = max(0, budget - entity.actions_used_this_round)
        if entity.actions_used_this_round + cost > budget:
            if count <= 1:
                error = (f"{entity.name}本回合出手已用完"
                         f"({entity.actions_used_this_round}/{budget}"
                         + (f"，本次行动需{cost}次" if cost > 1 else "") + ")")
            else:
                what = action_label if action_label else f"{count}阶法术"
                error = (f"{what}需一次付清{cost}次出手，{entity.name}本回合仅剩{remaining}次"
                         f"({entity.actions_used_this_round}/{budget})")
            return {"success": False, "error": error}
        return None

    def consume_action_budget(
        self, entity: Entity, count: int, *, action_label: str | None = None,
        action_type: str | None = None, apply_longxi: bool = True,
        allow_zero: bool = False,
    ) -> Optional[dict]:
        """主动行动统一扣账；先纯预检，再结算龙息，最后记出手。"""
        error = self.validate_action_budget(
            entity, count, action_label=action_label, action_type=action_type,
            allow_zero=allow_zero)
        if error:
            return error
        if apply_longxi:
            breath = self.apply_opposing_longxi(entity)
            if breath and not entity.is_alive:
                return {"success": False, "error": f"{entity.name}被龙息命零",
                        "dragon_breath": breath}
        # 龙息可能改变行动者状态；扣账前再校验一次，避免资格/预算被反应改变后仍成交。
        error = self.validate_action_budget(
            entity, count, action_label=action_label, action_type=action_type,
            allow_zero=allow_zero)
        if error:
            return error
        entity.actions_used_this_round += (
            count + max(0, int(getattr(entity, "action_cost_penalty", 0) or 0)))
        return None

    def _current_context_timing(self) -> str:
        forced = getattr(self, "_forced_context_timing", "")
        if forced:
            return forced
        if getattr(self.state, "phase", "") == "pre_battle":
            return "pre_battle"
        sub = getattr(self.state, "combat_subphase", "") or ""
        return sub or getattr(self.state, "phase", "") or "unknown"

    @staticmethod
    def _damage_context_subtype(damage_type: str) -> str:
        return {
            DamageType.NORMAL.value: "normal",
            DamageType.IGNORE_SHIELD.value: "ignore_shield",
            DamageType.IGNORE_DODGE.value: "ignore_dodge",
            DamageType.MUST_HIT.value: "must_hit",
            DamageType.REFLECT.value: "reflect",
            DamageType.COST.value: "cost",
            "无视格挡": "ignore_shield",
            "无视闪避": "ignore_dodge",
            "必中": "must_hit",
            "普通": "normal",
            "代价": "cost",
        }.get(damage_type, damage_type or "normal")

    def resolve_attack(
        self,
        attacker: Entity,
        target: Entity,
        hit_index: int = 0,
        is_must_hit: bool = False,
        dodge: bool = False,
        parry: bool = False,
        allocated_damage: Optional[int] = None,
        spell_choices: Optional[dict] = None,
        entity_refs: Optional[dict[str, Entity]] = None,
        dodge_relic_target_ref: Optional[str] = None,
        cost_share_target_ref: str = "",
        wanjunyin: Optional[bool] = None,
    ) -> dict:
        """攻击结算的公开入口（开帧后转实现体 `_resolve_attack_impl`）。"""
        with resolution_frame(self, KIND_EFFECT, "攻击",
                              getattr(attacker, "name", "?"),
                              "->", getattr(target, "name", "?")):
            result = self._resolve_attack_impl(
                attacker, target, hit_index, is_must_hit, dodge, parry, allocated_damage,
                spell_choices, entity_refs, dodge_relic_target_ref,
                cost_share_target_ref, wanjunyin)
            # 闪避、招架或万钧印改道都不抹掉已完成的攻击目标选择。
            self.note_target_lock(attacker, target)
            return result

    def _resolve_attack_impl(
        self,
        attacker: Entity,
        target: Entity,
        hit_index: int = 0,
        is_must_hit: bool = False,
        dodge: bool = False,
        parry: bool = False,
        allocated_damage: Optional[int] = None,
        spell_choices: Optional[dict] = None,
        entity_refs: Optional[dict[str, Entity]] = None,
        dodge_relic_target_ref: Optional[str] = None,
        cost_share_target_ref: str = "",
        wanjunyin: Optional[bool] = None,
        _wanjunyin_converted: bool = False,
    ) -> dict:
        """
        解析一次攻击（一击）
        dodge: 目标是否选择闪避（由AI决策）
        parry: 目标是否选择招架——通用规则（规则正文·§七），人人可用、不是道纹：
               逐击在伤害公开前支付1点当前速度；该击分配伤害>0 时免疫该击并返还1速度，
               =0 时不返还。同一击只能选一种防御；一次攻击内同一目标的闪避+招架总数
               不超过其当前速度。招架不抵消【代价】与非攻击伤害。
        【庇护】（2026-12-02 §六）在选中时整笔免疫（consume_shelter_on_selection）。
        """
        entity_refs = entity_refs or self._combat_entity_refs()
        spell_choices = spell_choices if spell_choices is not None else {"before": {}, "after": {}}
        # 攻击失血由本方法的反应窗口结算，标记在下方置位。先清掉可能残留的旧标记，
        # 避免异常中断后误伤后续失血的自动触发。
        self._attack_after_window_target = None
        result = {
            "attacker": attacker.name,
            "target": target.name,
            "hit_index": hit_index,
            "dodge_attempted": dodge,
            "dodge_success": False,
            "parry_attempted": parry,
            "parry_success": False,
            "allocated_damage": allocated_damage,
            "damage_dealt": 0,
            "shield_absorbed": 0,
            "hp_lost": 0,
            "target_died": False,
        }
        # 万钧印（消耗品，按物品索引=持有者选择）：应对窗口显式请求（wanjunyin=True）
        # 才把这一击改为攻击者对自己发动，触发消耗1点耐久；默认不触发。
        # 被改道的一次自攻不会再被改道（_wanjunyin_converted 防 A→B→A 递归）。
        if (not _wanjunyin_converted and wanjunyin is True
                and attacker is not target and attacker.is_alive
                and self._wanjunyin_holder(target)):
            item = self._wanjunyin_item(target)
            item.use()   # 改造合成条目：扣的是合成后共用的耐久池
            # 原受击者的反应提交随改道失效；自攻目标按自身可用反应法术生成
            # 显式「不发动」提交，避免把原目标的法术选择错配给攻击者。
            redirected_choices = {
                key: {name: {"use": False} for name in self._eligible_spell_flows(attacker, trigger)}
                for key, trigger in self._REACTION_SPELL_SLOTS
            }
            converted = self._resolve_attack_impl(
                attacker, attacker, hit_index, is_must_hit, False, False, allocated_damage,
                redirected_choices, entity_refs, None, cost_share_target_ref,
                None, True)
            converted["wanjunyin"] = {
                "relic": "万钧印", "original_target": target.name,
                "converted_to": attacker.name,
                "note": "万钧印：本次攻击改为攻击者对自己发动",
            }
            return converted

        # 反应法术提交必须按最终受击者校验。万钧印改道时，原目标并不承受攻击，
        # 不能拿原目标的 spell_choices 去校验攻击者对自己造成的自攻。
        self.validate_spell_reaction_submission(target, attacker, spell_choices, entity_refs)

        # 统一选中事件：目标合法性 -> 庇护（唯一入口）。必中不消耗/不穿透庇护。
        selection = self.resolve_selection(attacker, target)
        if not selection["selected"]:
            self.end_hostile_selection(target, selection)
            if selection.get("reason") == "untargetable":
                result["cant_target"] = True
                result["note"] = "目标当前不可被选中"
            else:
                shelter = selection.get("shelter")
                result["shelter"] = shelter
                result["note"] = (f"【庇护】：本次选中被免疫，本击失效（剩余 {shelter['charges_left']} 次）"
                                 if shelter else "目标当前不可被选中")
            return result

        try:
            # must_hit 仅来自显式参数；必中是目标侧持续状态（回合外无法发动道纹），不阻止闪避/不穿透庇护。
            must_hit = bool(is_must_hit)

            # 闪避判定（闪避不是发动道纹，不受必中封锁）
            if dodge:
                if must_hit:
                    result["dodge_success"] = False
                    result["dodge_fail_reason"] = "必中攻击无法闪避"
                elif (penalty := self.charge_reaction_penalty(target, "闪避")) is not None:
                    result["dodge_success"] = False
                    result["dodge_fail_reason"] = penalty["reason"]
                elif target.current_speed >= 1:
                    extra = self._spend_dodge_speed(target, dodge_relic_target_ref)
                    result["dodge_success"] = True
                    result["speed_after_dodge"] = target.current_speed
                    if extra:
                        result["dodge_extra"] = extra
                    # 「闪避时」开放可扩展触发：持有者成功闪避后触发。
                    result["spell_logs"] = self._fire_auto_reaction(
                        target, "闪避时", make_context(
                            timing=self._current_context_timing(), source="普通攻击",
                            source_type="attack", actor=attacker, target=target,
                            mechanic="dodge", subtype="dodge_success", amount=0,
                            tags={"attack", "dodge"}, parent_event_id=None))
                    return result
                else:
                    result["dodge_success"] = False
                    result["dodge_fail_reason"] = "速度不足"
        
            # 【招架】已于 2026-12-10 用户裁定删除；parry 参数仅为兼容旧调用保留，不再生效。
            if parry:
                result["parry_attempted"] = True
                result["parry_success"] = False
                result["parry_fail_reason"] = "招架已删除"

            # 伤害结算。新白刃战由攻击者为每击自由分配非负整数伤害（玩家侧与怪物阶段
            # 均显式传 allocated_damage）；未传的旧调用仍按当前攻击力结算，兼容
            # NPC 遭遇战等尚未接入逐击契约的入口。
            damage = (attacker.effective_attack_power()
                      if allocated_damage is None else allocated_damage)
            # 逆鳞（F2）：下次伤害+全部层数后清空
            if hasattr(attacker, "_nilin") and getattr(attacker, "_nilin", 0) > 0:
                bonus = attacker._nilin
                damage += bonus
                result["nilin_bonus"] = bonus
                attacker._nilin = 0
            # （蒙蔽已改为统一伤害入口拦截：engine/combat_parts/damage_death.py）

            # 检查贯穿（无视格挡）
            ignore_shield = attacker.has_status("贯穿")
            # 震岳龙躯（真龙之心遗物）：激活期间，自身受到超出15点的伤害无效
            if self.state.side_body_shield(target) > 0:
                damage = min(damage, 15)
            # 本次攻击造成的失血由 resolve_attack 的既有反应窗口结算；标记该目标，
            # 使失血后 hook 不再对同一目标重复触发。
            self._attack_after_window_target = target
            # 反应法术由攻击prepare列出、resolve显式提交；计算层不再自动选择X或目标。
            if damage > 0:
                slogs = self._resolve_spell_reactions(
                    ActionPhase.BEFORE_DAMAGE_TAKEN.value, target, attacker,
                    spell_choices["before"], entity_refs,
                )
                if slogs:
                    result["spell_logs"] = slogs
                if not attacker.is_alive:
                    damage = 0
            # 失去生命前：受到伤害前反应已结算完毕、伤害数值已最终确定，但生命尚未
            # 真正扣减——这是"失去生命前"与"受到伤害前"语义区分之处（前者关心
            # "即将失去多少生命"，后者关心"即将挨这一下打"）。复用同一套反应法术
            # 流水线，只是挂接点更靠近扣血这一刻。
            if damage > 0 and target.is_alive:
                slogs_life_before = self._resolve_spell_reactions(
                    ActionPhase.BEFORE_LIFE_LOST.value, target, attacker,
                    spell_choices.get("life_before", {}), entity_refs,
                )
                if slogs_life_before:
                    result.setdefault("spell_logs", []).extend(slogs_life_before)
                if not attacker.is_alive:
                    damage = 0
            damage_result = self._apply_hostile_damage(
                target, damage, "普通" if not ignore_shield else "无视格挡", attacker,
                ctx={"timing": self._current_context_timing(), "source": "普通攻击", "source_type": "attack",
                     "actor": attacker, "target": target, "mechanic": "damage", "subtype": "attack",
                     "amount": damage, "tags": {"attack"}})
            result["damage_dealt"] = damage_result["actual_damage"]
            result["shield_absorbed"] = damage_result["shield_absorbed"]
            result["hp_lost"] = damage_result["actual_damage"]
            result["target_died"] = damage_result["died"]
            result["target_hp_after"] = damage_result["hp_after"]
            # 撤退：朋友/员工即将命零时自动撤退（伤害清零、保留生命、退出本场），透传给战报渲染
            if damage_result.get("retreated"):
                result["retreated"] = True
            if damage_result["actual_damage"] > 0:
                attacker.damage_dealt_this_round += damage_result["actual_damage"]
            if "split" in damage_result:
                result["split"] = damage_result["split"]
            # 受到伤害后：这一击已经完整落地（格挡/固执/伤害减免均已算完），与
            # "受到伤害前"对称的挂接点。判定用damage（这一击最终确定的伤害数值，
            # 落地前就已确定，不受格挡是否吸收影响）而不是actual_damage——
            # 即使格挡把伤害全部吸收，也应算"受到了一次伤害"，只是生命没有
            # 实际减少（与"失去生命后"要求actual_damage>0严格区分）。
            if damage > 0 and target.is_alive:
                slogs_damage_after = self._resolve_spell_reactions(
                    ActionPhase.AFTER_DAMAGE_TAKEN.value, target, attacker,
                    spell_choices.get("damage_after", {}), entity_refs,
                )
                if slogs_damage_after:
                    result.setdefault("spell_logs", []).extend(slogs_damage_after)
            if damage_result["actual_damage"] > 0 and target.is_alive:
                slogs2 = self._resolve_spell_reactions(
                    ActionPhase.AFTER_LIFE_LOST.value, target, attacker,
                    spell_choices["after"], entity_refs,
                )
                if slogs2:
                    result.setdefault("spell_logs", []).extend(slogs2)
            self._attack_after_window_target = None
        
        finally:
            self.end_hostile_selection(target, selection)
        return result

    # ========== 回合管理 ==========

    def chenni_round_blocked(self, entity: Entity | None) -> bool:
        """目标当前这次回合是否已被【沉溺】标记为中断。"""
        # 标记在下一次回始统一清除，因此回始递增世界回合数前后的同一批
        # 目标循环都能识别本次阻断；无需把 world round 当成个人回合计数。
        return bool(entity is not None
                    and getattr(entity, "_chenni_blocked_world_round", 0))

    def _chenni_skips_phase(self, target: Entity | None, phase: str) -> bool:
        return bool(target is not None and self.chenni_round_blocked(target)
                    and phase in {
                        Phase.ROUND_START_PREPARE, Phase.ROUND_START,
                        Phase.ROUND_START_SETTLE, Phase.ROUND_INCREASE,
                        Phase.ROUND_END, Phase.ROUND_END_POST_MEDIOCRITY,
                        Phase.ROUND_END_RECONCILE, Phase.ROUND_END_TRACKING,
                    })

    def chenni_will_block_next_round(self, entity: Entity | None) -> bool:
        """回始提交前预测下一次阻断；只读状态，不提前消费。"""
        return bool(entity is not None and entity.is_alive and any(
            status.name == "沉溺" and status.value > 0
            for status in entity.status_effects
        ))

    def _consume_chenni_round(self, target: Entity, *, source: str,
                              round_number: int | None = None) -> dict | None:
        """在目标即将进入回合时消费一次阻断；归零的本次仍被中断。"""
        status = next((item for item in target.status_effects
                       if item.name == "沉溺" and item.value > 0), None)
        if status is None:
            return None
        status.effect_data["manual_round_countdown"] = True
        # 与篡改等次数型状态同构：remaining_rounds=-1只表示不按普通回终
        # 递减，真实剩余次数在 value；永恒的偏爱不会把次数字段永久化抹掉。
        status.value -= 1
        if status.value <= 0:
            target.status_effects.remove(status)
        remaining = sum(item.value for item in target.status_effects
                        if item.name == "沉溺" and item.value > 0)
        effect = {"type": "chenni_round_blocked", "target": target.name,
                  "interrupted_round": source, "remaining": remaining}
        if round_number is not None:
            effect["round"] = round_number
        return effect

    def _begin_chenni_world_round(self, entities: list[Entity]) -> list[dict]:
        """标记本世界回合被中断的角色；其他角色和世界回合计数不受影响。"""
        unique = list({entity.runtime_id: entity for entity in entities
                       if entity is not None}.values())
        next_round = self.state.current_round + 1
        # 旧标记对全场及暂离队列一律清零；只有场上 unique 会在下面消费新次数。
        # 否则「上轮被沉溺→随后封印→本轮回场」会把上轮阻断错误地带回来。
        all_known = (
            ([self.state.player] if self.state.player is not None else [])
            + list(self.state.friends) + list(self.state.employees)
            + list(self.state.temp_friends) + list(self.state.enemies)
            + [entry.get("monster") for entry in
               getattr(self.state, "delayed_monster_reentries", []) or []]
        )
        for entity in all_known:
            if entity is not None:
                entity._chenni_blocked_world_round = 0
        effects = []
        for entity in unique:
            if not entity.is_alive:
                continue
            effect = self._consume_chenni_round(
                entity, source="普通回合", round_number=next_round)
            if effect is not None:
                entity._chenni_blocked_world_round = next_round
                effects.append(effect)
        return effects

    def settle_deferred_damage(self, entity: Entity, entries: list[dict]) -> list[dict]:
        """将上回合延后的数值作为普通伤害结算，允许再次触发沙漏。"""
        effects = []
        for entry in entries:
            if not entity.is_alive:
                break
            detail = self._apply_hostile_damage(entity, entry["amount"], "普通", ctx={
                "timing": "round_start", "source": "缓厄沙漏", "source_type": "relic",
                "actor": None, "owner": entity, "target": entity, "mechanic": "damage",
                "subtype": "relic_damage", "amount": entry["amount"],
                "tags": {"relic"}})
            effects.append({"type": "relic", "relic": "缓厄沙漏",
                            "entity": entity.name, "detail": detail})
        return effects

    def entity_has_spell_action_option(self, entity: Entity) -> bool:
        """该角色是否还有可用于瞬发/自定义施法（含黄符授予）的道纹或法术。"""
        if any(instance.can_use() for instance in entity.dao_wen.values()):
            return True
        grants = self.state.huangfu_grants()
        return any((entity.runtime_id, spell.name) in grants for spell in entity.spells)

    def entity_can_take_active_action(self, entity: Entity) -> bool:
        """该角色本次是否还能主动行动。"""
        return self.can_act(entity)

    def side_can_act(self, side: str) -> bool:
        """该侧是否还有未用完的出手预算（存活且未撤退；get_all_* 已排除死者/撤退者）。

        交替出手与回始初始优先权共用本判定，避免两套口径互相矛盾。
        怪物同样按 `single_round_action_count` 计入预算（与出手门禁同一口径）。
        """
        if side in self._ended_turn_sides:
            return False
        entities = (self.state.get_all_player_side() if side == "player_side"
                    else self.state.get_all_enemy_side())
        # 通用规则：旁观者（`in_combat=False`）不在场上，不产生出手权。
        # 养蛊场的观众就是这样一个实体，因此不需要任何模式开关。
        return any(
            e.is_alive and not getattr(e, "has_retreated", False)
            and getattr(e, "in_combat", True)
            and e.actions_used_this_round < self.single_round_action_count(e)
            and self.entity_can_take_active_action(e)
            for e in entities)

    @staticmethod
    def _duel_priority_key_of(entity) -> tuple:
        """先手三项：法限→血限→当前生命，数值大者先手。"""
        return (entity.mana_limit, entity.blood_limit, entity.current_hp)

    def _stats_priority_side(self) -> str:
        """按先手属性决定回始先手——**通用规则**，所有战斗同一口径。

        规则正文·战斗行动：[法限]→[血限]→当前生命，数值大者先手；
        三项完全相同则随机首手、之后每回合交替（不再有
        「仅死斗适用」，也不再限制开放地图对局）。
        先手方若本回合已无出手权（沉溺/无力/预算耗尽），交给另一侧，避免死在
        「拿不到优先权」的一侧。
        """
        player = self.state.player
        player_key = (None if player is None or not player.is_alive
                      else self._duel_priority_key_of(player))
        enemy_keys = [self._duel_priority_key_of(e) for e in self.state.enemies
                      if e is not None and e.is_alive
                      and not getattr(e, "has_retreated", False)]
        enemy_key = max(enemy_keys) if enemy_keys else None
        if player_key is None and enemy_key is None:
            return "player_side"
        if enemy_key is None:
            side = "player_side"
        elif player_key is None:
            side = "opponent_side"
        elif player_key != enemy_key:
            side = "player_side" if player_key > enemy_key else "opponent_side"
        else:
            first = self.state.event_modifiers.get("duel_priority_tie_first")
            if not first:
                roll = self.dice.auto_roll(
                    "duel_priority_tie_first", ["player_side", "opponent_side"],
                    context="先手三项完全平局：随机首手")
                first = roll["selected"]
                self.state.event_modifiers["duel_priority_tie_first"] = first
            # 用「第几次平局」计数交替，不用 current_round 奇偶：回始时回合号已经
            # 递增过，奇偶会和「这是第几回合」错开一位。
            tied = int(self.state.event_modifiers.get("duel_priority_tie_rounds", 0))
            self.state.event_modifiers["duel_priority_tie_rounds"] = tied + 1
            side = first if tied % 2 == 0 else (
                "opponent_side" if first == "player_side" else "player_side")
        if not self.side_can_act(side):
            other = "opponent_side" if side == "player_side" else "player_side"
            if self.side_can_act(other):
                return other
        return side

    def _initial_priority_side(self) -> str:
        """回始先手：一律按先手属性判定（见 `_stats_priority_side`）。

        旧实现在这里写「轮回者侧优先」，那等于给玩家一个结构性先手红利，
        也把先手规则锁进了死斗兼容路径；两者都已按删除。
        """
        return self._stats_priority_side()

    def round_start(self, relic_choices: Optional[dict] = None) -> dict:
        """
        回始结算
        1. 【某人的偏爱】持有者获得等同当前法限的法力和异变（法力走统一获得入口）
        2. 结算回始类效果
        3. 返回需要决策的信息
        """
        # 读档／重来／沙盒恢复会剔除弱引用；回始统一重绑失血拦截钩子（幂等）。
        self._bind_intercept_hooks()
        effects = self._begin_chenni_world_round(
            self.state.get_all_player_side() + self.state.get_all_enemy_side())
        # 先取出本回合应造成的伤害；被沉溺中断者整笔留到下一次真正经历的回合。
        deferred_due = []
        seen_due = set()
        for entity in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if id(entity) not in seen_due:
                seen_due.add(id(entity))
                if self.chenni_round_blocked(entity):
                    continue
                deferred_due.append((entity, list(getattr(entity, "deferred_damage", []))))
                entity.deferred_damage = []
        player = self.state.player
        if player is not None:
            effects.extend(self._dispatch_phase(Phase.ROUND_START_PREPARE, target=player))

        # 活血追踪归零 + 出手预算归零（回始重置本回合已用出手次数）+ 血誓戒每回合限一次归零 + 血族血脉判定归零
        seen_entities: set[int] = set()
        for e in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            # 迷失变身后 player 引用可能同时出现在 enemies；每个持有者每回始只触发一次。
            if id(e) in seen_entities:
                continue
            seen_entities.add(id(e))
            if self.chenni_round_blocked(e):
                continue
            # 窥隙法匣：成功中断法术后记下的法力只在下一回始领取，不与当次即时结算。
            # 它使用独立 pending；绝不能清理洞察状态的 _dongcha_pending。
            pending_kuixi = int(getattr(e, "_kuixi_pending_mana", 0) or 0)
            if pending_kuixi > 0 and self._relic_active(e, "窥隙法匣"):
                before_mana = e.current_mana
                e.gain_mana(pending_kuixi)
                self.clamp_immortal_body(e)
                effects.append({"type": "relic", "relic": "窥隙法匣", "entity": e.name,
                                "mana_requested": pending_kuixi,
                                "mana_gained": e.current_mana - before_mana})
                e._kuixi_pending_mana = 0
            elif pending_kuixi > 0:
                # 遗物被移除/封印后，旧待领取额度不应凭空在以后生效。
                e._kuixi_pending_mana = 0
            # 2026-10-13：谁持有谁获得法限等量法力与异变；这不是代价，不走代价结算。
            # 兼容实体遗物、轮回者本局遗物及死斗对手遗物，并尊重玩家的遗物封印。
            owns_relic = (any(r.name == MONSTER_MANA_RELIC and getattr(r, "enabled", True) for r in e.relics)
                          or self._relic_active(e, MONSTER_MANA_RELIC))
            relic_unsealed = (e is not player
                              or self.state.sealed_relics.get(MONSTER_MANA_RELIC, 0) <= 0)
            e.net_change_this_round = False
            if e.mana_limit > 0 and owns_relic and relic_unsealed:
                amount = e.mana_limit
                mana_before = e.current_mana
                e.gain_mana(amount)  # 遵守法限与【勾魂】；异变不按实际回充量缩减
                self.clamp_immortal_body(e)
                mana_gained = e.current_mana - mana_before
                mutation = apply_verb(self, "mutation", {"target": e, "layers": amount}, {
                    "timing": "round_start", "source": MONSTER_MANA_RELIC,
                    "source_type": "relic", "actor": e, "target": e, "owner": e,
                    "mechanic": "mutation", "subtype": "relic_grant", "amount": amount,
                    "tags": {"relic", "round_start"},
                })
                effects.append({
                    "type": "relic", "relic": MONSTER_MANA_RELIC, "entity": e.name,
                    "mana_requested": amount, "mana_gained": mana_gained,
                    "mutation_added": mutation["mutation_added"],
                    "mutation_total": mutation["mutation_total"],
                    "log": f"{e.name}的【{MONSTER_MANA_RELIC}】：法力+{mana_gained}，"
                           f"异变+{amount}（累计{mutation['mutation_total']}层）",
                })
            if e.departure_reason == "救赎" or self.is_redemption_pending(e):
                continue
            # 上回合跳过保存的结转只在此回始升格； pending 不在跳过当回合生效。
            e.promote_action_carry()
            apply_verb(self, "reset_fields", {"target": e, "fields": {
                "hp_lost_this_round": 0,
                "_hp_loss_events": [], "_speed_change_events": [], "_blood_limit_events": [],
                "actions_used_this_round": 0, "heavy_shackles_action_penalty": 0,
                "blood_oath_used_this_round": False,
                "mana_inflicted_this_round": 0, "damage_dealt_this_round": 0}})
        # DM裁定 2026-09-09：[回始]不再回填法力。法力改为**一池制**——[战始]给满
        # 等同[法限]的一池，整场只出不进，[战终]复原（与[速度]同口径）。
        # 因这一段，"[回始]不获得法力"曾一度失去作用对象，【勾魂】在 2026-09-09
        # 改为消耗法力翻倍；恢复「无法获得[法力]」原意——
        # 战斗内已有多个法力来源（聚能/储能电池/守夜灯/承露盏/
        # 透支/法术），效果重新有对象。判定位见 models.py::gain_mana。

        # 延后的部分就是普通伤害：正常格挡、减伤、倍率，也正常再次触发沙漏。
        for entity, entries in deferred_due:
            if entity.departure_reason == "救赎" or self.is_redemption_pending(entity):
                # 尚未结算的延后伤害仍归该实体，避免因救赎候选而吞掉账本。
                entity.deferred_damage = entries + entity.deferred_damage
                continue
            effects.extend(self.settle_deferred_damage(entity, entries))

        # 遗物：回始触发（回锋刀按法限缺口造伤）。
        relic_logs = self.process_relics(TriggerTiming.ROUND_START, {"relic_choices": relic_choices or {}})
        effects.extend({"type": "relic", "log": l} for l in relic_logs)
        # 【守夜灯】改到[回终]结算（见 round_end），[回始]不再授予。

        # 结算回始效果
        for entity in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if (self.chenni_round_blocked(entity) or entity.departure_reason == "救赎"
                    or self.is_redemption_pending(entity)):
                continue
            # 蓄锐（2026-09-28）：上回合施放蓄锐积攒的 pending 转成【蓄锐·增】1回 buff（+1出手）。
            pending = int(getattr(entity, "_xurui_pending", 0) or 0)
            if pending > 0:
                entity._xurui_pending = 0
                existed = next((s for s in entity.status_effects if s.name == "蓄锐·增"), None)
                if existed is not None:
                    existed.remaining_rounds = 1
                    existed.value = (existed.value or 0) + pending
                else:
                    entity.add_status(StatusEffect(
                        name="蓄锐·增", remaining_rounds=1, value=pending,
                        source=entity.name))
                effects.append({"type": "xurui_burst", "entity": entity.name, "bonus": pending})
            # 机制系统：ROUND_START 相位分发。自愈删除后不再有回始回血机制。
            # round_start 只负责宣布时点，具体机制由声明层按 priority 执行；
            # 机制的报告条目并入 effects，战报格式与迁移前一致。
            effects.extend(self._dispatch_phase(Phase.ROUND_START, target=entity))

        # 遗物【灾厄轮盘】回始结算相位；原清算机制已删除。
        effects.extend(self._dispatch_phase_all(
            Phase.ROUND_START_SETTLE,
            self.state.get_all_player_side() + self.state.get_all_enemy_side()))

        self.state.current_round += 1
        # 【回增】统一相位：回合序号增加后触发，守夜灯等效果走声明机制层。
        effects.extend(self._dispatch_phase_all(
            Phase.ROUND_INCREASE,
            self.state.get_all_player_side() + self.state.get_all_enemy_side()))

        # 【封印X】延迟回场：在第 R+X 回合始把原实体放回它脱场前所在的阵营。
        # 封印的目标已不限于怪物，home/index 记录原址
        # （"player" 表示玩家位），一律回原址，不得一律塞回 enemies。
        # 回场当回合记录 spawned_round；取消白板后，回场当回合
        # 同样可以发动道纹（spawned_round 仅作出生回合记录）。
        delayed = list(getattr(self.state, "delayed_monster_reentries", []) or [])
        due = [entry for entry in delayed if entry.get("return_round", 0) <= self.state.current_round]
        if due:
            for entry in due:
                monster = entry["monster"]
                monster.is_alive = True
                monster.is_departed = False
                monster.departure_reason = ""
                monster.removed_without_kill = False
                monster.spawned_round = self.state.current_round
                monster.seal_reentered_round = self.state.current_round
                # home/index 缺省视为旧存档：那只可能是怪物，回 enemies。
                self.state.reattach_to_field(entry.get("home") or "enemies",
                                             entry.get("index"), monster)
                monster._delayed_by_seal = False
                self.state.delayed_monster_reentries.remove(entry)
                effects.append({"type": "seal_reentry", "entity": monster.name,
                                "round": self.state.current_round,
                                "delay_rounds": entry.get("delay_rounds", 0),
                                "home": entry.get("home") or "enemies"})

        # 出怪配方：增援在第 i 波 `T_i` 累加的回合进场，
        # 一波可进 R_i（≥1）只；旧的固定波次 R4/R7/R10 已废止。
        # 死斗无增援；增援怪进场当回合即可发动道纹（删除白板）。
        queue = list(getattr(self.state, "monster_reinforcements", []) or [])
        if queue and not self.state.in_final_duel:
            from .monsters import make_monster_entity
            due = [entry for entry in queue
                   if int(entry.get("arrive_round", 1)) <= self.state.current_round]
            for monster_def in due:
                self.state.monster_reinforcements.remove(monster_def)
                m = make_monster_entity(monster_def)
                m.spawned_round = self.state.current_round
                self.init_monster_shards(m)
                self.state.enemies.append(m)
                effects.append({"type": "wave_spawn", "entity": m.name,
                                "round": self.state.current_round,
                                "queued_left": len(self.state.monster_reinforcements)})

        self._priority_passes = 0
        self._ended_turn_sides.clear()
        if not self.state.in_final_duel:
            # 回始的初始出手权交给实际还能行动的一方：轮回者侧可能因【沉溺】、
            # 【封印】或出手预算为0而完全无法行动，此时把出手权留在无行动能力
            # 的一侧会让怪物阶段永远无法开始。双方都不能行动时保持轮回者侧，
            # 由统一子阶段门禁直接进入回终。
            self.state.duel_turn = self._initial_priority_side()
        return {
            "round": self.state.current_round,
            "phase": "回始",
            "effects": effects,
            "state": self._get_combat_state()
        }
    
    def advance_target_rounds(self, target: Entity, rounds: int, source: str = "大梦") -> list[dict]:
        """令单一目标额外经历若干回合。

        角色经历的回合数与世界回合数分离：这里不修改 state.current_round，也不执行
        全场回合结算、增援/封印计时或额外行动。每个额外回合只结算目标的角色回合相位、
        凡庸、有限状态到期与对应清理；回增机制读取的仍是当前世界回合数。
        """
        effects: list[dict] = []
        rounds = max(0, int(rounds))
        # 额外回合需要自己的周期记录，但不能覆盖正在进行的世界回合记录。
        # 例如目标已经在世界第10回合出手后再受到【大梦】，其额外回合应按
        # “没有在这个额外回合出手”推进凡庸；结算结束后，第10回合原始行动/伤害记录恢复。
        cycle_fields = (
            "hp_lost_this_round", "_hp_loss_events", "_speed_change_events",
            "_blood_limit_events", "actions_used_this_round",
            "actions_carried_this_round", "actions_carried_next_round",
            "heavy_shackles_action_penalty",
            "blood_oath_used_this_round", "mana_inflicted_this_round",
            "damage_dealt_this_round", "net_change_this_round",
        )
        saved_fields = {}
        for field_name in cycle_fields:
            if hasattr(target, field_name):
                value = getattr(target, field_name)
                saved_fields[field_name] = list(value) if isinstance(value, list) else value
        # 普通世界回合的阻断标记不能泄漏进大梦额外回合；额外回合只按自身
        # 进入前的沉溺次数决定。结束后恢复原标记，当前普通回终仍按原口径跳过。
        saved_chenni_marker = getattr(target, "_chenni_blocked_world_round", None)
        target._chenni_blocked_world_round = 0

        try:
            for index in range(rounds):
                if not target.is_alive or self.state.battle_over():
                    break
                blocked = self._consume_chenni_round(target, source=source)
                if blocked is not None:
                    blocked.update({"index": index + 1, "total": rounds})
                    effects.append(blocked)
                    continue

                # 这些字段属于单个角色经历的回合，不是世界时间。每次额外经历都从
                # 独立的周期记录开始；不运行全场 ROUND_START_SETTLE，因为其中包含
                # 灾厄轮盘等会影响其他角色的全局效果。
                target.hp_lost_this_round = 0
                if hasattr(target, "_hp_loss_events"):
                    target._hp_loss_events = []
                if hasattr(target, "_speed_change_events"):
                    target._speed_change_events = []
                if hasattr(target, "_blood_limit_events"):
                    target._blood_limit_events = []
                target.actions_used_this_round = 0
                target.promote_action_carry()
                target.heavy_shackles_action_penalty = 0
                target.damage_dealt_this_round = 0
                target.net_change_this_round = False
                target.blood_oath_used_this_round = False
                target.mana_inflicted_this_round = 0

                effects.extend(self._dispatch_phase(Phase.ROUND_START_PREPARE, target=target))
                effects.extend(self._dispatch_phase(Phase.ROUND_START, target=target))

                # 回增机制按角色经历回合触发，但读取的 current_round 始终是世界回合数。
                effects.extend(self._dispatch_phase(Phase.ROUND_INCREASE, target=target))
                effects.extend(self._dispatch_phase(Phase.ROUND_END, target=target))

                why = self._tick_mediocrity_counters(target) if target.is_alive else None
                if why:
                    effects.extend(self._apply_mediocrity(target, why))

                # 【初拥】：额外回合结算前先与施法者对齐生命/血限（同回终口径）。
                self._sync_chuyong(target)
                expired = target.tick_status_effects()
                effects.extend(self._settle_daowen_status_expiry(target, expired))
                if "熄事" in expired and target.entity_type == "怪物":
                    effects.extend(self.recheck_redemption_candidates())
                if expired:
                    if "无限法限" in expired and not self.state.mana_overflow_exempt(target):
                        before_mana = target.current_mana
                        target.current_mana = min(target.current_mana, target.mana_limit)
                        effects.append({
                            "type": "infinite_mana_limit_expired",
                            "entity": target.name,
                            "mana_limit": target.mana_limit,
                            "mana_before": before_mana,
                            "mana_after": target.current_mana,
                        })
                    if "饥饿" in expired and hasattr(target, "_hunger_original_blood_limit"):
                        restored_limit = int(target._hunger_original_blood_limit)
                        del target._hunger_original_blood_limit
                        self._apply_blood_limit_change(
                            target, restored_limit - int(target.blood_limit), "饥饿", "up",
                            source_type="daowen", subtype="hunger_expire",
                            tags={"daowen", "hunger"}, sync_current_hp=False)
                        effects.append({
                            "type": "hunger_expired", "entity": target.name,
                            "blood_limit": target.blood_limit,
                        })
                    if "无限血限" in expired and not self.state.hp_overflow_exempt(target):
                        before_hp = target.current_hp
                        target.current_hp = min(target.current_hp, target.blood_limit)
                        if target.current_hp <= 0 and target.is_alive:
                            self._check_hp_zero_death(target)
                        effects.append({"type": "infinite_blood_limit_expired", "entity": target.name,
                                        "blood_limit": target.blood_limit, "hp_before": before_hp,
                                        "hp_after": target.current_hp})
                    panel_modifier_sources = {"全力", "弱化"}
                    rolled_back = self.state.rollback_scoped_sources(target, set(expired) & panel_modifier_sources)
                    effects.append({"type": "status_expired", "entity": target.name,
                                    "expired_effects": expired, "rolled_back_deltas": rolled_back})
                    if "逆鳞" in expired and hasattr(target, "_nilin"):
                        target._nilin = 0
                    if "飞行" in expired and not self._is_flying(target):
                        target.is_flying = False

                if "无限血限" in expired and target.is_alive:
                    redemption = self.check_redemption(target)
                    if redemption:
                        effects.append(redemption)
                if target.departure_reason == "救赎" or self.is_redemption_pending(target):
                    continue
                effects.extend(self._dispatch_phase(Phase.ROUND_END_POST_MEDIOCRITY, target=target))
                effects.extend(self._dispatch_phase(Phase.ROUND_END_RECONCILE, target=target))
                # 【豪夺】的"持续X回合"跟随目标经历的回合递减：大梦额外回合里
                # 目标（或夺了他遗物的一方）同样到期归还，不再只认世界回终。
                stolen_returned = self._tick_stolen_relics(target)
                if stolen_returned:
                    effects.append({"type": "haoduo_returned", "entity": target.name,
                                    "returned": stolen_returned, "source": source})
                effects.append({"type": "extra_target_round", "source": source, "target": target.name,
                                "round": self.state.current_round, "index": index + 1, "total": rounds})
        finally:
            for field_name, value in saved_fields.items():
                setattr(target, field_name, value)
            if saved_chenni_marker is None:
                if hasattr(target, "_chenni_blocked_world_round"):
                    delattr(target, "_chenni_blocked_world_round")
            else:
                target._chenni_blocked_world_round = saved_chenni_marker

        return effects

    def round_end(self, blood_lineage_cost_share_target_ref: str = "") -> dict:
        """
        回终结算
        1. 回终类效果结算
        2. 格挡清空
        3. 持续X剩余回合-1
        """
        effects = []
        mediocrity_ready: list[tuple[Entity, str]] = []

        for entity in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if self.chenni_round_blocked(entity):
                continue
            # 蚀界残钟：场上有持有者时，每个角色在回终第一拍失去「当前法力×当前回合数」的血限。
            # 保持旧【畸变】的回终锚点，走统一血限变化/命零管线，不手改 current_hp。
            if entity.is_alive and self._any_active_relic("蚀界残钟"):
                erosion = max(0, int(entity.current_mana) * self.state.current_round)
                if erosion > 0:
                    change = self._apply_blood_limit_change(
                        entity, -erosion, "蚀界残钟", EffectPolarity.DEBUFF.value,
                        ctx={"timing": "round_end", "source": "蚀界残钟", "source_type": "relic",
                             "actor": entity, "target": entity, "owner": None,
                             "mechanic": "blood_limit_change", "subtype": "relic_round_end",
                             "amount": -erosion, "tags": {"relic", "round_end", "blood_limit_loss"}},
                    )
                    effects.append({"type": "relic", "relic": "蚀界残钟", "entity": entity.name,
                                    "blood_limit_loss": erosion, **change})
            # 机制系统：ROUND_END 相位分发。锚定语义：回终第一循环顶部、凡庸 tick 之前
            # （原畸变·结算位置）。凡庸之后的回终机制禁止注册到 ROUND_END
            # （会改变既有顺序），详见机制迁移台账。
            effects.extend(self._dispatch_phase(Phase.ROUND_END, target=entity))
            # 凡庸只在此拍更新计数；达阈值者稍后按「非轮回者优先」结算。
            if entity.is_alive:
                why = self._tick_mediocrity_counters(entity)
                if why:
                    mediocrity_ready.append((entity, why))

        # 多个角色同时触发凡庸时，非轮回者优先；同档保持原遍历顺序。
        # DM裁定（2026-08-18）：「非轮回者优先」的意义在于——按优先序逐个结算，
        # 一旦先炸裂的角色清空了某一方战场（战斗胜负因此已定），立即中断剩余凡庸结算；
        # 幸存侧尚未结算的待爆者不再炸裂（其计数随战斗结束清零）。
        # 注意：只有本拍凡庸「炸出来」的清空才中断；战场在结算开始前就已空置
        # （如战斗尚未开始的空场脚手架）不援引此裁定。
        mediocrity_ready.sort(key=lambda item: item[0].entity_type == "轮回者")
        decided_before_tick = self._mediocrity_battle_decided()
        for entity, why in mediocrity_ready:
            if not decided_before_tick and self._mediocrity_battle_decided():
                entity.no_action_rounds = 0
                entity.no_damage_rounds = 0
                entity.no_net_change_rounds = 0
                effects.append({
                    "type": "mediocrity_interrupted", "entity": entity.name,
                    "note": f"{why}，但战场已因先前的【凡庸】清空、战斗结束：剩余凡庸中断结算"})
                continue
            effects.extend(self._apply_mediocrity(entity, why))

        for entity in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if self.chenni_round_blocked(entity):
                continue
            # 凡庸之后的原第二实体循环；保持实体优先，不能提前到 ROUND_END。
            effects.extend(self._dispatch_phase(
                Phase.ROUND_END_POST_MEDIOCRITY, target=entity,
                picks={"blood_lineage_cost_share_target_ref": blood_lineage_cost_share_target_ref}))

            # DM裁定 2026-09-10：格挡不再[敌回终]每回合清除。
            # 原口径下 4 法力换 8 点格挡、一回合就被抹掉，等于没有价值；改为保留到
            # 被打掉或[战终]统一清除（api.py 战终处理里仍会 clear_shield）。
            # 注意：这使「庇护」的持续1回合失效为整场有效，是本次裁定的预期结果。
            
        # 法力清空（敌回终）
        # 规则：[法限]用于发动道纹与法术，法力[敌回终]清空。
        # 死斗双方都是轮回者，必须与回始同一套循环：每个存活轮回者各自清空。
        # 朋友/员工/怪物没有法限，不走这条。
        # DM裁定 2026-09-09：[敌回终]不再清空法力（法力一池制，只在[战终]复原）。
        
        # 熄事会随本轮状态递减过期；本回终仍受保护，但不抹去法力记录。
        suppressed_sculptures = {e.runtime_id for e in self.state.get_all_player_side() + self.state.get_all_enemy_side()
                                 if self.state.suppresses_special_events(e)}
        # 持续效果递减。
        for entity in self.state.get_all_player_side() + self.state.get_all_enemy_side():
            if self.chenni_round_blocked(entity):
                continue
            # 【初拥】：持续期间每逢回终结算先与施法者对齐生命/血限，再递减。
            self._sync_chuyong(entity)
            expired = entity.tick_status_effects()
            effects.extend(self._settle_daowen_status_expiry(entity, expired))
            if "熄事" in expired and entity.entity_type == "怪物":
                effects.extend(self.recheck_redemption_candidates())
            if expired:
                # 【涌潮】到期：当前法力压回原法限（无限法限只是"持续X回合"的豁免）。
                if "无限法限" in expired and not self.state.mana_overflow_exempt(entity):
                    before_mana = entity.current_mana
                    entity.current_mana = min(entity.current_mana, entity.mana_limit)
                    effects.append({
                        "type": "infinite_mana_limit_expired",
                        "entity": entity.name,
                        "mana_limit": entity.mana_limit,
                        "mana_before": before_mana,
                        "mana_after": entity.current_mana,
                    })
                # 【饥饿】到期：把施加前的[血限]还原（血限上涨不产生失血）。
                if "饥饿" in expired and hasattr(entity, "_hunger_original_blood_limit"):
                    restored_limit = int(entity._hunger_original_blood_limit)
                    del entity._hunger_original_blood_limit
                    self._apply_blood_limit_change(
                        entity, restored_limit - int(entity.blood_limit), "饥饿", "up",
                        source_type="daowen", subtype="hunger_expire",
                        tags={"daowen", "hunger"}, sync_current_hp=False)
                    effects.append({
                        "type": "hunger_expired", "entity": entity.name,
                        "blood_limit": entity.blood_limit,
                    })
                # 【增殖】到期后恢复基础血限；若当前生命超出基础血限，按恢复后的血限封顶。
                if "无限血限" in expired and not self.state.hp_overflow_exempt(entity):
                    before_hp = entity.current_hp
                    entity.current_hp = min(entity.current_hp, entity.blood_limit)
                    if entity.current_hp <= 0 and entity.is_alive:
                        self._check_hp_zero_death(entity)
                    effects.append({
                        "type": "infinite_blood_limit_expired",
                        "entity": entity.name,
                        "blood_limit": entity.blood_limit,
                        "hp_before": before_hp,
                        "hp_after": entity.current_hp,
                    })
                # 只有“持续期间直接改写面板”的效果到期即还原；畸变/伤痕等
                # 已经产生的累计局内后果保留到战终，再由battle作用域统一回滚。
                panel_modifier_sources = {"全力", "弱化"}
                rolled_back = self.state.rollback_scoped_sources(
                    entity, set(expired) & panel_modifier_sources)
                effects.append({
                    "type": "status_expired",
                    "entity": entity.name,
                    "expired_effects": expired,
                    "rolled_back_deltas": rolled_back,
                })
                # 逆鳞（F2）：状态到期时清空计层
                if "逆鳞" in expired and hasattr(entity, "_nilin"):
                    entity._nilin = 0
                if "飞行" in expired and not self._is_flying(entity):
                    entity.is_flying = False
                # 干扰/手雷减攻到期自动由 tick 清理，无需额外
            if "无限血限" in expired and entity.is_alive:
                redemption = self.check_redemption(entity)
                if redemption:
                    effects.append(redemption)
            if entity.departure_reason == "救赎" or self.is_redemption_pending(entity):
                continue
            # 通用回终对账相位，保留锚点，不再注册清算对账。
            effects.extend(self._dispatch_phase(Phase.ROUND_END_RECONCILE, target=entity))
            # F2：抵扣封印/豪夺夺取回合递减统一走 _tick_sealed_and_stolen_relics，
            # 不再在此处逐实体递减。
        # 统一处理：玩家侧 + 每个存活实体的封印/豪夺遗物回终递减与归还
        ticked = self._tick_sealed_and_stolen_relics()
        if ticked.get("returned_steals"):
            effects.append({"type": "haoduo_returned",
                            "returned": ticked["returned_steals"]})

        # 震岳龙躯：两边各自递减
        if self.state.dragon_body_shield_rounds > 0:
            self.state.dragon_body_shield_rounds -= 1
            effects.append({"type": "dragon_body_tick", "side": "player",
                            "remaining": self.state.dragon_body_shield_rounds})
        if self.state.opponent_dragon_body_shield_rounds > 0:
            self.state.opponent_dragon_body_shield_rounds -= 1
            effects.append({"type": "dragon_body_tick", "side": "opponent",
                            "remaining": self.state.opponent_dragon_body_shield_rounds})

        # 原皮衣记录→原逐实体追踪清理，保持机制优先的两个独立锚点顺序。
        effects.extend(self._dispatch_phase_all(
            Phase.ROUND_END_TRACKING,
            self.state.get_all_player_side() + self.state.get_all_enemy_side()))

        # 手术·强制移植：本场第三回终仍保持原移植道纹时转为怪物。
        if self.state.current_round >= 3:
            for entity in list(self.state.friends + self.state.employees):
                transplanted = getattr(entity, "_transplanted_daowen", "")
                if transplanted and transplanted in entity.dao_wen:
                    if entity in self.state.friends: self.state.friends.remove(entity)
                    if entity in self.state.employees: self.state.employees.remove(entity)
                    entity.entity_type = "怪物"; entity.is_deployed = True
                    self.state.enemies.append(entity)
                    effects.append({"type": "transplant_monster", "entity": entity.name,
                                    "daowen": transplanted})

        # 多路径胜利结算（雕塑/癌变/还债）
        settled = self.settle_victory_paths(suppressed_sculptures=suppressed_sculptures)
        if settled:
            effects.extend(settled)

        return {
            "round": self.state.current_round,
            "phase": "回终",
            "effects": effects,
            "state": self._get_combat_state()
        }
    
    # ========== 辅助方法 ==========
    

    # ========== 大流程：死者之页 ==========

    def trigger_death_legacy(self, legacy: dict[str, str] | str) -> dict:
        """新增一页遗言；一句话，上限=`state.death_book_capacity`（默认20字）。

        DM裁定 2026-08-31：遗言废止三段式，只留一句话。校验统一委托
        `engine/death_book.py::validate_legacy`（一个效果只有一个正式执行入口）。
        """
        from .death_book import validate_legacy

        normalized = validate_legacy(legacy, self.state.death_book_capacity)
        self.state.death_book_legacies.append(normalized)
        return {
            "triggered": True,
            "legacy": normalized,
            "total_legacies": len(self.state.death_book_legacies),
        }

    def validate_battle_start_relic_choices(self, choices: dict) -> None:
        """校验所有可选[战始]遗物参数；缺项不得由计算层猜测或代选。"""
        if not isinstance(choices, dict):
            raise ValueError("relic_choices必须是对象")
        active = {r.name for r in self.state.relics if getattr(r, "enabled", True) and self.state.sealed_relics.get(r.name, 0) <= 0}
        player = self.state.player
        # 【三相残韵盘】遗物删除，原战始显式决策分支一并移除。
        # 【苍白之花】改为纯被动（物品索引.md:110「你的当前法力可以
        # 超出[法限]。」），旧效果「战始可选择疲惫5；战终精力+1」废止——它不再出现在
        # 战始可选遗物里，也不再有 use 布尔值需要提交。
        # 【猩红果实】重做为纯被动（当前生命可超出[血限]），
        # 旧效果「战始可选流血10、战终血限+2」移交道纹【增殖】——战始 use 决策取消。
        refs = self._combat_entity_refs()
        if "负岳索" in active:
            decision = choices.get("负岳索")
            legal = {ref for ref, entity in refs.items()
                     if entity in self.state.friends + self.state.employees and entity.is_alive}
            if not isinstance(decision, dict) or decision.get("target_ref") not in legal:
                raise ValueError(f"负岳索必须显式选择朋友/员工target_ref，可选{sorted(legal)}")
        if "炉心坠" in active:
            decision = choices.get("炉心坠")
            hearts = {item.name for item in self.owned_dragon_hearts()}
            if not isinstance(decision, dict) or decision.get("heart_name") not in hearts:
                raise ValueError(f"炉心坠必须显式选择龙心heart_name，可选{sorted(hearts)}")
        if "烙痕钉" in active:
            decision = choices.get("烙痕钉")
            legal = {ref for ref, entity in refs.items() if self.state.on_enemy_side(entity)}
            target_ref = decision.get("target_ref") if isinstance(decision, dict) else None
            # 普通战斗的第一次战始静态校验发生在抽怪前，此时敌方引用尚未生成。
            # 允许形如 enemy:0 的稳定引用先通过语法校验；抽怪后 process_relics 会再次
            # 调用本校验，并按真实 enemies 集合完成存在性/存活性校验。
            deferred_enemy_ref = (
                not legal and isinstance(target_ref, str)
                and target_ref.startswith("enemy:") and target_ref[6:].isdigit()
            )
            if (not isinstance(decision, dict)
                    or (target_ref not in legal and not deferred_enemy_ref)):
                raise ValueError(f"烙痕钉必须显式选择敌方target_ref，可选{sorted(legal)}")
        # 按 物品索引.md 重写【回锋刀】——索引只给了
        # 「每失去1点速度后对[目标]造成3伤害」与「[回始]对[目标]造成3×([速限]-当前速度)伤害」，
        # 没有战始效果。原先这里的「苍白之花已发动 ⇒ 回锋刀必须提交目标」是遗物之间的
        # 硬编码联动（AI_EXPERIENCE.md 规则18 禁止），已删除。

    def validate_round_start_relic_choices(self, choices: dict) -> None:
        if not isinstance(choices, dict):
            raise ValueError("relic_choices必须是对象")
        if (self.chenni_round_blocked(self.state.player)
                or self.chenni_will_block_next_round(self.state.player)):
            return
        active = {r.name for r in self.state.relics if getattr(r, "enabled", True) and self.state.sealed_relics.get(r.name, 0) <= 0}
        player = self.state.player
        # 2026-12-12 批次一裁定：回锋刀[回始]按 3×(法限−当前法力) 造伤（原速限缺口）。
        damage = 3 * max(0, player.mana_limit - player.current_mana) if player else 0
        if "回锋刀" in active and damage > 0:
            legal = [i for i, enemy in enumerate(self.state.enemies) if enemy.is_alive]
            if not legal:
                # 2026-10-14（修 bone_angel/wushen 红）：回始场上无存活敌人
                # （如增援/延迟回场未到）→ 无目标可打，不发 demand；否则引擎要求
                # 不可能的提交，整局被误标 invalid。
                return
            decision = choices.get("回锋刀")
            index = decision.get("enemy_index") if isinstance(decision, dict) else None
            if (not isinstance(index, int) or isinstance(index, bool) or index < 0
                    or index >= len(self.state.enemies) or not self.state.enemies[index].is_alive):
                raise ValueError(f"回锋刀触发时必须显式提交合法relic_choices.回锋刀.enemy_index，可选{legal}")
        # 【余火印】整段删除（extra 方案废弃）——回始 use 决策取消。
        # 【共罪】删掉与道纹【透支】重合的「[回始]流血4X换X法力」，
        # 只保留「数值型代价可与朋友/员工平分」作为其主要功能。它因此不再是回始主动
        # 遗物，`共罪`/`对手共罪` 两个回始决策键随之取消（平分仍在各代价提交处走
        # cost_share_target_ref，不受影响）。

    def process_relics(self, trigger: str | TriggerTiming, ctx: dict = None) -> list:
        """遗物效果触发框架。可选效果只读取AI显式提交的ctx，不设置启发式默认值。"""
        timing_map = {
            TriggerTiming.BATTLE_START: "battle_start", TriggerTiming.BATTLE_END: "battle_end",
            TriggerTiming.ROUND_START: "round_start", TriggerTiming.ROUND_END: "round_end",
        }
        trigger = timing_map.get(trigger, trigger)
        ctx = ctx or {}
        player = self.state.player
        logs = []
        if not player:
            return logs
        # 抵扣X（F2）：被封印的遗物在封印期间不触发任何效果
        relics = {r.name for r in self.state.relics if getattr(r, "enabled", True) and self.state.sealed_relics.get(r.name, 0) <= 0}

        if trigger == "round_start":
            choices = ctx.get("relic_choices", {})
            # 【沉溺】只封锁玩家的[回始]遗物，敌方持有者的[回始]照常结算。
            if not self.chenni_round_blocked(player):
                self.validate_round_start_relic_choices(choices)
                if "回锋刀" in relics:
                    d = 3 * max(0, player.mana_limit - player.current_mana)
                    if d > 0 and any(enemy.is_alive for enemy in self.state.enemies):
                        enemy = self.state.enemies[choices["回锋刀"]["enemy_index"]]
                        self._remember_huifeng_target(player, f"enemy:{choices['回锋刀']['enemy_index']}")
                        self._apply_hostile_damage(enemy, d, source=player, ctx={
                            "timing": "round_start", "source": "回锋刀", "source_type": "relic",
                            "actor": player, "target": enemy, "owner": player,
                            "mechanic": "damage", "subtype": "round_start_gap", "amount": d,
                            "tags": {"relic", "round_start"},
                        })
                        logs.append(f"回锋刀：对{enemy.name}造{d}伤")
            # 【回锋刀】敌方持有者的[回始]段（遗物按持有者阵营结算）。
            # 敌方没有「显式提交目标」这一步，走 _resolve_huifeng_target 的确定性
            # 缺省目标（当前法术主目标 → 唯一/首个敌对存活单位），与法术循环同口径。
            for holder in self._relic_holders("回锋刀"):
                if holder is player or not holder.is_alive:
                    continue
                d = 3 * max(0, holder.mana_limit - holder.current_mana)
                if d <= 0:
                    continue
                ref, target = self._resolve_huifeng_target(holder)
                if target is None:
                    continue
                self._remember_huifeng_target(holder, ref)
                self._apply_hostile_damage(target, d, source=holder, ctx={
                    "timing": "round_start", "source": "回锋刀", "source_type": "relic",
                    "actor": holder, "target": target, "owner": holder,
                    "mechanic": "damage", "subtype": "round_start_gap", "amount": d,
                    "tags": {"relic", "round_start"},
                })
                logs.append(f"回锋刀：{holder.name}对{target.name}造{d}伤")
            # 【余火印】整段删除（extra 方案废弃），本分支移除。
        if trigger == "battle_start":
            choices = ctx.get("relic_choices", {})
            self.validate_battle_start_relic_choices(choices)
            # 【三相残韵盘】遗物删除（残韵生产改由道纹【典当】承接发现侧）。
            # 【猩红果实】重做为纯被动（当前生命可超出[血限]），
            # 旧「战始流血10→战终血限+2」移交道纹【增殖】，本分支移除。
            # 机制系统：BATTLE_START 相位分发。位置即原缄默面具/帮派令结算位置
            # （缄默面具=5、帮派令=10 同相位按 priority 保持原序；负岳索之前）——顺序与迁移前一致。
            # 帮派令已迁移为声明层 Mechanism（engine/mechanisms/builtins.py）；
            # process_relics 只宣布时点，具体机制条件/效果都在声明层。
            logs.extend(self._dispatch_phase(Phase.BATTLE_START, target=player))
            refs = self._combat_entity_refs()
            if "负岳索" in relics:
                target = refs[choices["负岳索"]["target_ref"]]
                target.add_status(StatusEffect("负岳索", -1, 1, "负岳索"))
                logs.append(f"负岳索：保护{target.name}首次受伤")
            if "炉心坠" in relics:
                heart = next(item for item in self.owned_dragon_hearts()
                             if item.name == choices["炉心坠"]["heart_name"])
                heart.current_uses += 10; heart.max_uses += 10
                logs.append(f"炉心坠：{heart.name}耐久+10")
            if "烙痕钉" in relics:
                self.state.event_modifiers["brand_nail_target_ref"] = choices["烙痕钉"]["target_ref"]
                logs.append("烙痕钉：已锁定目标")
            for ally in self.state.friends + self.state.employees:
                logs.extend(self._dispatch_phase(Phase.BATTLE_START_AFTER_CHOICES, target=ally))
        # 机制系统：BATTLE_END 相位分发。位置=战终遗物段顶部；
        # process_relics 只宣布时点，具体机制条件/效果都在声明层。
        if trigger == "battle_end":
            logs.extend(self._dispatch_phase(Phase.BATTLE_END, target=player))
        return logs

    # 【买路财】遗物删除；撤退现由【逃离】道纹独占（2026-12-07 用户裁定：
    # 旧的独立「逃跑」行动 declare_escape 整体删除，见 handlers/combat.py 的注记）。
    # 原 buyaicai_escape_cost
    # 与 api._action_retreat_via_toll 一并移除。

    def apply_opposing_longxi(self, actor: Entity) -> Optional[dict]:
        """若对方持有龙息，actor 行动前受 10×当前回合必中伤害。"""
        if actor is None or not actor.is_alive:
            return None
        foe_has = False
        if self.state.on_player_side(actor):
            foe_has = "龙息" in self.state.opponent_dragon_traits
        elif self.state.on_enemy_side(actor):
            foe_has = "龙息" in self.state.dragon_traits
        if not foe_has:
            return None
        dmg = 10 * max(1, self.state.current_round)
        source = (self.state.player if self.state.on_enemy_side(actor)
                  else next((e for e in self.state.enemies if e.entity_type == "轮回者"), None))
        detail = self._apply_hostile_damage(actor, dmg, "必中", source, ctx={
            "timing": self._current_context_timing(), "source": "龙息", "source_type": "relic",
            "actor": source, "target": actor, "mechanic": "damage", "subtype": "dragon_breath",
            "amount": dmg, "tags": {"relic", "must_hit"},
        })
        detail["dragon_breath"] = dmg
        return detail

    def _mediocrity_battle_decided(self) -> bool:
        """凡庸中断判定：战斗胜负已定（统一判定 GameState.battle_over）。

        DM裁定（2026-08-18）：非轮回者优先炸裂后若战斗胜负已定，
        另一方尚未结算的凡庸不再触发。
        """
        return self.state.battle_over()

    def _tick_mediocrity_counters(self, entity: Entity) -> Optional[str]:
        """本角色本回合的行动及其触发链未使战场发生净变化则累加。"""
        if entity.net_change_this_round:
            entity.no_net_change_rounds = 0
        else:
            entity.no_net_change_rounds += 1
        if entity.no_net_change_rounds >= MEDIOCRITY_ROUNDS:
            return "连续五回合未能使战场净状态变化"
        return None

    def _apply_mediocrity(self, entity: Entity, why: str) -> list[dict]:
        """结算一名角色的凡庸。调用方必须已按非轮回者优先排好序。"""
        if not entity.is_alive:
            return []
        # 【烬翼·熄事】：本回合不触发特殊事件（凡庸不结算，计数照常清零）。
        if self.state.suppresses_special_events(entity):
            entity.no_action_rounds = 0
            entity.no_damage_rounds = 0
            entity.no_net_change_rounds = 0
            return [{"type": "mediocrity", "entity": entity.name, "suppressed": True,
                     "note": f"{entity.name}受到【熄事】保护，本次不触发【凡庸】"}]
        self._hp_loss_recording += 1  # 凡庸直接命零=特殊死因，不触发「失去生命后」
        try:
            entity.current_hp = 0
        finally:
            self._hp_loss_recording -= 1
        self._check_hp_zero_death(entity, ctx={
            "timing": "round_end", "source": "凡庸", "source_type": "system",
            "actor": entity, "target": entity, "mechanic": "death", "subtype": "mediocrity",
            "amount": 0, "tags": {"system", "round_end", "mediocrity"}})
        entity.no_action_rounds = 0
        entity.no_damage_rounds = 0
        entity.no_net_change_rounds = 0
        if entity is self.state.player:
            self.state.last_death_cause = "mediocrity"
        effects = [{"type": "mediocrity", "entity": entity.name,
                    "note": f"{why}，触发【凡庸】：凭空全身炸裂，[命零]"}]
        if entity.entity_type == "怪物":
            # 旧【残骸】（恢复20生命+异变10）与旧【自由结晶】
            # （喂3次触发救赎）合并重做为单一【自由结晶】，效果见 物品索引.md。
            self.state.consumables.append(
                Consumable(name="自由结晶",
                           effect=("对[目标]使用后使其随机付出一种代价，共计10；"
                                   "若目标是生命≤20%血限的怪物，强制触发救赎事件"),
                           current_uses=1, max_uses=1))
            effects.append({"type": "mediocrity_loot", "entity": entity.name,
                            "note": "轮回者获得消耗品【自由结晶】(1/1)"})
        return effects

    def can_act(self, entity: Entity, action_type: str | None = None) -> bool:
        """判断实体能否执行主动行动；被【封印】暂离者不可行动。"""
        return (entity.is_alive
                and not self.state.is_sealed_away(entity)
                and not self.chenni_round_blocked(entity))

    def yapo_target_lock_holder(self, attacker: Entity, target: Entity) -> Optional[Entity]:
        """返回限制这次选目标的【压迫】持有者；没有压迫限制则返回None。

        压迫只豁免其[目标]：其他角色只能选择自己，不能选择压迫持有者或第三方。

        **所有被本次发动选中的[目标]构成同一个豁免集合**。
        波及/多目标提交时 {A, B} 各持一份【压迫】状态，A 与 B 互为"除目标外"，
        绝不能让 A 因为 B 身上有压迫就被锁死（那就是两个豁免目标互相压迫）。
        判定顺序：攻击者本人就在豁免集合内 → 不限制；否则场上任一压迫持有者
        即为限制来源。
        """
        if attacker is target:
            return None
        entities = (self.state.get_all_player_side() + self.state.get_all_enemy_side())
        holders: list[Entity] = []
        for holder in entities:
            if not holder.is_alive or self.state.is_sealed_away(holder):
                continue
            if any(status.name == "压迫" and not status.is_expired
                   for status in holder.status_effects):
                holders.append(holder)
        if not holders:
            return None
        if any(holder is attacker for holder in holders):
            # 攻击者本身是被豁免的[目标]：它可以正常选目标。
            return None
        return holders[0]

    def is_targetable(self, attacker: Entity, target: Entity, *,
                      allow_flying_target: bool = False) -> bool:
        """目标是否可被选中：统一结算飞行与压迫的目标限制。

        特定效果（如反怪物电击枪对飞行目标的加成）可显式允许选中飞行目标；
        旁观、封印与压迫等其它限制仍然生效。
        """
        if attacker is None or target is None:
            return False
        if not getattr(attacker, "in_combat", True) or not getattr(target, "in_combat", True):
            return False  # 旁观者不在场上：既不选人，也不被选
        if self.state.is_sealed_away(attacker) or self.state.is_sealed_away(target):
            return False
        if self.yapo_target_lock_holder(attacker, target) is not None:
            return False
        if self._is_flying(target):
            return allow_flying_target or self._is_flying(attacker)
        return True

    def _get_combat_state(self) -> dict:
        """获取当前战斗状态摘要（含封印暂离队列）。"""
        return {
            "round": self.state.current_round,
            "player_side": [e.to_dict() for e in self.state.get_all_player_side()],
            "enemy_side": [e.to_dict() for e in self.state.get_all_enemy_side()],
            "delayed_monster_reentries": [
                {"name": entry["monster"].name, "return_round": entry["return_round"],
                 "home": entry.get("home") or "enemies"}
                for entry in getattr(self.state, "delayed_monster_reentries", [])
            ],
        }
