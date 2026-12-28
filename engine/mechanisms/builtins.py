"""已迁移到声明层的机制（以下包含历史迁移说明，已注销的机制以注册表为准：灼罪钉施加的加害状态、龙鳞、帮派令、
焦黑发丝、洞察·结算、狂暴·标记、洗劫·夺属性点、缄默面具、龙爪、
灾厄轮盘·结算（遗物被动）；清算结算/对账已于2026-10-27随道纹删除；删【逼债】，
【逼债·结算/对账】与【三相残韵盘·战终】随道纹/遗物删除一并移除；缄默面具现为法限增量翻倍；
畸变·结算/畸变·标记已于2026-12-20随攻击面板退役删除——【畸变】状态不再有任何结算）。

迁移协议（迁移前后必须同时满足）：
  1. 规则语义与旧实现完全一致（加害：amount+状态值；龙鳞已改为遗物固定减1、不读状态值；
     帮派令：[战始]获得【洗劫3】；
     衰败：[回始]对自己造成 ceil(当前生命×10X/100) 点伤害，走完整伤害管线；
     焦黑发丝：怪物命零 → 玩家获得2点法力（经统一法入口）；
     洞察·结算：[回始]待结算法力经 mana 动词获得（含上限钳制）；
     狂暴·标记随【狂暴】道纹删除）；
  2. priority 保持原值或按旧代码位置固化：加害=20、龙鳞遗物=30（固定减伤先于道纹状态链）；
     衰败=10、洞察·结算=20（狂暴·标记随道纹删除）
     （勾魂=40 已于 2026-08-30 随【勾魂】改版移除：不再回始扣法力）
     （回始效果循环，现已全部声明化）；帮派令=10（战始遗物段）；
     焦黑发丝=10（命零反应第一位）；
  3. 执行路径唯一：伤害相位经 CombatHookManager 上的 MechanismHookAdapter，
     回合/战始/回终相位经 CombatEngine._dispatch_phase，事件机制经 TriggerBus
     （订阅于战斗实例构造时）——旧类/旧 if 已删除。
     洞察·结算只消费规则流程已登记的 pending。
"""
from __future__ import annotations

import math

from ..combat_events import CombatEventType
from ..effect_context import context_only
from ..models import (BLOOD_CURSE_RELIC, LONG_MING_XIN, StatusEffect,
                     consume_holder_passive_durability)
from ..rule_engine import (
    DAOWEN_RULES, STATUS_DAMAGE_RULES, DamageResolutionContext, RULE_EXECUTOR, rule_matches,
)
from .conditions import (
    all_, any_, damage_type_not, entity_type, has_status, is_alive,
    not_, relic_active,
)
from .registry import MECHANISMS, Mechanism
from .targets import RANDOM_ALL, SELF, TARGET, roll_pick
from .triggers import Phase, Trigger, TriggerContext
from .verbs import apply_verb

def _shouyedeng_effect(ctx: TriggerContext, targets: list) -> str:
    """守夜灯：每当持有者经历一个回合，获得等同于当前世界回合数的法力。"""
    entity = ctx.target
    amount = max(0, int(getattr(ctx.state, "current_round", 0) or 0))
    if entity is None or not entity.is_alive or entity.entity_type != "轮回者" or amount <= 0:
        return ""
    before = entity.current_mana
    apply_verb(ctx.combat, "mana", {"target": entity, "delta": amount}, {
        "timing": "round_increase", "source": "守夜灯", "source_type": "relic",
        "actor": entity, "target": entity, "owner": entity,
        "mechanic": "mana", "subtype": "shouyedeng", "amount": amount,
        "tags": {"relic", "round_increase"},
    })
    actual = entity.current_mana - before
    consume_holder_passive_durability(entity, "守夜灯", state=ctx.state)
    return f"守夜灯：{entity.name}获得{actual}点法力（声明{amount}）"


SHOUYEDENG = Mechanism(
    name="守夜灯", when=Trigger.phase(Phase.ROUND_INCREASE), target=SELF,
    condition=relic_active("守夜灯", of="target"), effect=_shouyedeng_effect, priority=10)



def _rule_context(rule, ctx: TriggerContext) -> DamageResolutionContext:
    amount = ctx.amount
    return DamageResolutionContext(
        event_id=f"mechanism:{rule.rule_id}:{getattr(ctx.target, 'name', '?')}",
        attacker=ctx.source,
        recipient=ctx.target,
        damage_type=ctx.damage_type or "普通",
        original_damage=amount,
        incoming_damage=amount,
        current_damage=amount,
        mode="commit",
    )


def _rule_condition(rule):
    def condition(ctx: TriggerContext) -> bool:
        status = next((item for item in getattr(ctx.target, "status_effects", ())
                       if item.name == rule.status_name and not item.is_expired), None)
        return rule_matches(rule, _rule_context(rule, ctx), status)
    return condition


def _rule_effect(rule):
    def effect(ctx: TriggerContext, targets: list) -> dict:
        context = _rule_context(rule, ctx)
        status = next((item for item in getattr(ctx.target, "status_effects", ())
                       if item.name == rule.status_name and not item.is_expired), None)
        RULE_EXECUTOR.execute(rule, context, status)
        return {"amount": context.current_damage}
    return effect


def _numeric_rule_mechanism(name: str) -> Mechanism:
    if name in ("加害", "固执"):
        # 【加害】不再是道纹；只保留由消耗品【灼罪钉】施加的状态结算。
        rule = next(rule for rule in STATUS_DAMAGE_RULES if rule.status_name == name)
    else:
        definition = DAOWEN_RULES[name]
        rule = definition.rules[0]
    return Mechanism(
        name=name,
        when=Trigger.phase(Phase.INCOMING_ADJUST),
        effect=_rule_effect(rule),
        target=TARGET,
        status_name=rule.status_name,
        condition=_rule_condition(rule),
        priority=rule.priority,
        rule_definition=rule,
    )



# 道纹数值事实共用 engine.rule_engine.DAOWEN_RULES；【加害】只桥接消耗品施加的同名状态。
# 这里仅保留 MechanismHookAdapter 兼容壳，不另写条件、运算或组合配方。
JIAHAI = _numeric_rule_mechanism("加害")
# 【龙鳞】已转为固定遗物。旧同名状态不再提供可叠加的X点减伤。
def _longlin_effect(ctx, targets):
    amount = ctx.amount
    new_amount = max(0, amount - 1) if amount > 0 else amount
    rc = getattr(ctx, "rule_context", None)
    if (amount > 0 and rc is not None and getattr(rc, "mode", "commit") == "commit"
            and getattr(rc, "passive_durability_commits", None) is not None):
        # 只在伤害规则窗口最终 commit 时扣一次耐久（内部 preview 上下文不扣）。
        rc.passive_durability_commits.append((ctx.target, "叠鳞甲"))
    return {"amount": new_amount}


LONGLIN = Mechanism(
    name="叠鳞甲", when=Trigger.phase(Phase.INCOMING_ADJUST), target=TARGET,
    condition=lambda ctx: (ctx.target is not None and ctx.damage_type != "代价"
                           and getattr(ctx.state, "_relic_active", lambda *_: False)(ctx.target, "叠鳞甲")),
    effect=_longlin_effect,
    priority=30, before_status_rules=True,
)
GUZHI = _numeric_rule_mechanism("固执")

def _gangpailing_effect(ctx: TriggerContext, targets: list) -> str:
    """旧 process_relics 帮派令块语义（逐字复刻）：

    player.add_status(StatusEffect("洗劫", 3, 3, "帮派令")) → 洗劫 value=3、
    remaining_rounds=3、source=帮派令；经统一 status 动词（统一状态授予入口），
    返回与旧代码完全相同的日志串。
    """
    apply_verb(ctx.combat, "status", {
        "target": ctx.target,
        "name": "洗劫",
        "duration": 3,   # 旧实现 StatusEffect("洗劫", 3, 3, "帮派令")：回合数=3
        "value": 3,      # 层数=3
        "source": "帮派令",
    })
    consume_holder_passive_durability(ctx.target, "帮派令", state=ctx.state)
    return "帮派令：获得洗劫3"




def _has_dongcha_pending(ctx: TriggerContext) -> bool:
    return getattr(ctx.target, "_dongcha_pending", 0) > 0


def _dongcha_effect(ctx: TriggerContext, targets: list) -> dict:
    """旧 round_start 洞察块语义（逐字复刻）：

    待结算法力 pending 经 mana 动词获得（含上限钳制），随后清零；
    只有 轮回者 且 存活 且有 pending 才触发（与旧条件逐字同义）。
    """
    entity = ctx.target
    pending = getattr(entity, "_dongcha_pending", 0)
    apply_verb(ctx.combat, "mana", {"target": entity, "delta": pending})
    entry = {"type": "dongcha_mana", "entity": entity.name, "gained": pending}
    entity._dongcha_pending = 0
    return entry


DONGCHA = Mechanism(
    name="洞察·结算",
    when=Trigger.phase(Phase.ROUND_START),
    effect=_dongcha_effect,
    target=SELF,
    status_name="洞察",
    condition=all_(
        _has_dongcha_pending,
        entity_type("轮回者", of="self"),
        is_alive(of="self"),
    ),
    # 自愈删除后，洞察回始结算位前移；pending 仅从现行规则允许的来源结算。
    priority=30,
)



def _xijie_passive_effect(ctx: TriggerContext, targets: list) -> None:
    """旧 _apply_hostile_damage_inner 洗劫被动块语义（逐字复刻，承载方式迁移）：

    造成伤害的实体（事件 actor）经 _xijie_steal 夺取受伤目标等量属性点；
    _xijie_steal 内部保留全部既有门闩（damage<=0 / 自伤 / 无洗劫状态 /
    目标无属性点 → 无操作），是夺属性点的唯一实现。

    旧代码写回 detail["xijie_stolen"] 的孤儿诊断字段随迁移正式废弃
    （全仓零消费方，2026-08-19 审计确认）。
    """
    if ctx.source is None or ctx.target is None or ctx.event is None:
        return None
    actual = (ctx.event.data or {}).get("actual_damage", 0)
    ctx.combat._xijie_steal(ctx.source, ctx.target, actual)
    return None


XIJIE_PASSIVE = Mechanism(
    name="洗劫·夺属性点",
    when=Trigger.event(CombatEventType.DAMAGE_APPLIED),
    effect=_xijie_passive_effect,
    target=None,
    status_name="洗劫",
    status_owner="source",
    condition=has_status("洗劫", of="source"),
    # 旧位置=DAMAGE_APPLIED 发出点（伤害管线 emit 之后），事件机制在此同步执行
    priority=10,
)

def _silent_mask_effect(ctx: TriggerContext, targets: list) -> str:
    """缄默面具：今后每次获得[法限]时，实际增加量翻倍。"""
    player = ctx.target
    object.__setattr__(player, "_silent_mask_active", True)
    return "缄默面具：后续法限增加量翻倍"


SILENT_MASK = Mechanism(
    name="缄默面具",
    when=Trigger.phase(Phase.BATTLE_START),
    effect=_silent_mask_effect,
    target=SELF,
    condition=relic_active("缄默面具", of="target"),
    priority=5,
)


def _dragon_claw_effect(ctx: TriggerContext, targets: list) -> str:
    """【龙族利爪】（第2批Q14）：造成的伤害翻倍。

    战始挂「龙族利爪」状态作标记；伤害入口按状态顺序折叠时对本次伤害×2
    （见 CombatEngine._apply_hostile_damage 来源侧折叠），对轮回者/怪物/
    朋友/员工同口径生效。旧「攻击力=当前法力×2」口径已删。
    """
    player = ctx.target
    player.add_status(StatusEffect(
        name="龙族利爪", value=1, remaining_rounds=999, source="龙族利爪"))
    return "龙族利爪：造成的伤害翻倍"


DRAGON_CLAW = Mechanism(
    name="龙族利爪",
    when=Trigger.phase(Phase.BATTLE_START),
    effect=_dragon_claw_effect,
    target=SELF,
    condition=relic_active("龙族利爪", of="target"),
    # 战始遗物段，排在缄默面具(5)之前无依赖，取 4
    priority=4,
)

GANGPAILING = Mechanism(
    name="帮派令",
    when=Trigger.phase(Phase.BATTLE_START),
    effect=_gangpailing_effect,
    target=SELF,
    condition=relic_active("帮派令", of="target"),
    # 旧位置=战始遗物段（缄默面具之后、负岳索之前）；后续战始遗物机制按 20/30/... 递增
    priority=10,
)

# 删除【衰败】道纹 → 其 ROUND_START 机制（priority 20）一并删除。
# 回始相位机制现为：洞察·结算(30)（畸变·标记已于2026-12-20随攻击面板退役删除）。

def _jiaohheifasi_effect(ctx: TriggerContext, targets: list) -> None:
    """【焦黑发丝】（用户裁定，2026-12-12 批次二）：每当场上有一个怪物死亡时，
    你获得2点法力。

    经 mana 动词走统一法入口（法限封顶、绑定钳制原样），来源 ctx 挂在死亡事件下
    （timing/parent_event_id 取自死亡事件 ctx）。速度字段随批次二删除。
    """
    death_ctx = (ctx.event.ctx or {}) if ctx.event is not None else {}
    player = ctx.resolve("player")
    apply_verb(ctx.combat, "mana", {
        "target": player,
        "delta": 2,
        "ctx": {
            "timing": death_ctx.get("timing", ""),
            "source": "焦黑发丝", "source_type": "relic",
            "actor": player, "target": player, "owner": player,
            "mechanic": "mana", "subtype": "current_mana", "amount": 2,
            "tags": {"relic", "death_trigger"},
            "parent_event_id": death_ctx.get("event_id"),
        },
    })
    consume_holder_passive_durability(player, "焦黑发丝", state=ctx.state)
    return None


JIAOHHEIFASI = Mechanism(
    name="焦黑发丝",
    when=Trigger.event(CombatEventType.ENTITY_DIED),
    effect=_jiaohheifasi_effect,
    target=None,   # 无目标列表：效果对象是玩家，经 ctx.resolve("player") 获取
    condition=all_(
        entity_type("怪物", of="target"),
        relic_active("焦黑发丝", of="player"),   # 玩家持有且未封印（抵扣X）
    ),
    # 旧位置=_on_entity_death 内 ENTITY_DIED 发出点（招魂/呼唤之前）；命零反应第一位
    priority=10,
)

# ==========================================================================
# 罪孽都市遗物【灾厄轮盘】回始结算；原逼债、清算账本机制均已删除。

def _duming_effect(ctx: TriggerContext, targets: list) -> dict | None:
    """遗物【灾厄轮盘】（原道纹【赌命】）的[回始]被动：按场上存活角色（玩家侧在前）投随机数，
    对应目标失去30%当前生命；持有者不在场时不会触发。

    随机目标经 targets.roll_pick（DiceEngine，池名含回合号 → 可复现）；一次调用只投一次，
    roll/of 直接进战报。伤害走 hp_loss 动词 = 旧 `_raw_hp_loss`（绕过格挡、计入失血追踪、
    含命零判定与「失去生命」反应窗口）。
    """
    holder = ctx.target
    state = ctx.state or getattr(ctx.combat, "state", None)
    stream = f"赌命_r{state.current_round}"
    picked = ctx.picks.get(stream)      # RANDOM_ALL 选择器已投过，这里只读结果
    if picked is None:
        return None
    tgt = picked["entity"]
    d = math.ceil(tgt.current_hp * 30 / 100)   # 2026-09-28 用户口径：失去30%**当前**生命
    if d <= 0:
        return None
    rd = apply_verb(ctx.combat, "hp_loss", {
        "target": tgt, "amount": d,
        "ctx": {"timing": "round_start", "source": "灾厄轮盘", "source_type": "relic",
                "actor": holder, "target": tgt, "mechanic": "hp_loss", "subtype": "percent",
                "amount": d, "tags": {"relic", "round_start"}},
    })
    consume_holder_passive_durability(holder, "灾厄轮盘", state=state)
    return {"type": "duming", "caster": holder.name, "target": tgt.name,
            "roll": picked["roll"], "of": picked["of"], "damage": rd["lost"], **rd}


# 删【逼债】：BIZHAI_SETTLE（【逼债·结算】）一并移除。

DUMING_SETTLE = Mechanism(
    name="灾厄轮盘·结算",
    when=Trigger.phase(Phase.ROUND_START_SETTLE),
    effect=_duming_effect,
    target=RANDOM_ALL,   # 持有遗物者触发一次；双方存活角色中随机取目标。
    status_name="",     # 遗物常驻被动，不挂状态，也不受道纹序列排序。
    condition=all_(relic_active("灾厄轮盘", of="target"),
                   entity_type("轮回者", of="target"), is_alive(of="target")),
    priority=30,
)


MECHANISMS.register(JIAHAI)
MECHANISMS.register(LONGLIN)
MECHANISMS.register(GUZHI)
MECHANISMS.register(GANGPAILING)
MECHANISMS.register(JIAOHHEIFASI)
MECHANISMS.register(DONGCHA)
MECHANISMS.register(XIJIE_PASSIVE)
MECHANISMS.register(SILENT_MASK)
MECHANISMS.register(DRAGON_CLAW)
MECHANISMS.register(DUMING_SETTLE)


# 2026-10-13：挂起机制的原位迁移。后段锚点不能合并到已有的前段相位。
from ..effect_context import make_context
from .conditions import entity_has_relic, player_run_relic_active, side_has


def _blood_lineage_effect(ctx: TriggerContext, targets: list) -> dict:
    entity = ctx.target
    if entity.damage_dealt_this_round > 0:
        detail = apply_verb(ctx.combat, "heal", {"target": entity, "amount": entity.damage_dealt_this_round}, {
            "timing": "round_end", "source": "血族血脉", "source_type": "relic",
            "actor": entity, "target": entity, "owner": entity,
            "mechanic": "heal", "subtype": "blood_lineage", "amount": entity.damage_dealt_this_round,
            "tags": {"relic", "round_end"}})
        return {"type": "blood_lineage_heal", "entity": entity.name,
                "amount": detail["actual_heal"], "heal_ctx": detail.get("heal_ctx")}
    # 自动生命支付付不起照扣，正常命零，不报错中断回终。
    payment = apply_verb(ctx.combat, "cost", {
        "payer": entity, "cost_type": "生命", "amount": 20, "forced": True,
        "cost_share_target_ref": (ctx.picks.get("blood_lineage_cost_share_target_ref", "")
                                  if entity is ctx.state.player else ""),
        "cost_context": {"timing": "round_end", "source": "血族血脉", "source_type": "relic", "tags": {"automatic"}}})
    return {"type": "blood_lineage_bleed", "entity": entity.name,
            "cost": payment, "amount": payment["actual_paid"]}


def _red_curse_effect(ctx: TriggerContext, targets: list) -> dict:
    """【血之诅咒】：持有该遗物的角色[回终]支付生命20。

    条件读遗物持有（relic_active），不读 entity_type——赤族就是「带着这件遗物的
    角色」，因此【明灭】停用、【封印】封住、【豪夺】夺走都会照常让它失效。
    """
    entity = ctx.target
    curse = make_context(timing="round_end", source=BLOOD_CURSE_RELIC, source_type="relic",
                         actor=entity, target=entity, owner=entity,
                         mechanic="cost", subtype="bleed", amount=20,
                         tags={"bloodline", "round_end", "automatic"})
    detail = apply_verb(ctx.combat, "direct_damage", {"target": entity, "amount": 20, "damage_type": "代价"})
    loss = ctx.combat._record_hp_loss_event(entity, detail.get("actual_damage", 0), curse, subtype="cost")
    if detail.get("died"):
        ctx.combat._check_hp_zero_death(entity, ctx=context_only(loss or curse))
    return {"type": "chizu_curse_bleed", "entity": entity.name,
            "amount": detail["actual_damage"], "died": detail["died"]}


def _first_round_shield_effect(ctx: TriggerContext, targets: list):
    if ctx.state.current_round != 0:
        return None
    shield = apply_verb(ctx.combat, "mapping", {
        "mapping": ctx.state.event_modifiers, "key": "next_battle_first_round_shield", "op": "pop"})
    if shield:
        apply_verb(ctx.combat, "shield", {"target": ctx.target, "amount": shield})
        return {"type": "event_first_round_shield", "amount": shield}


def _leather_shield_effect(ctx: TriggerContext, targets: list):
    # 即使皮衣已丢失也照旧 pop，不能留下过期的下一回合奖励。
    shield = apply_verb(ctx.combat, "mapping", {
        "mapping": ctx.state.event_modifiers, "key": "leather_shield_next", "op": "pop"})
    from ..models import passive_relic_instances
    if shield and passive_relic_instances(ctx.target, "皮衣", state=ctx.state):
        apply_verb(ctx.combat, "shield", {"target": ctx.target, "amount": shield})
        consume_holder_passive_durability(ctx.target, "皮衣", state=ctx.state)
        return {"type": "leather_shield", "amount": shield}


def _leather_record_effect(ctx: TriggerContext, targets: list):
    events = getattr(ctx.target, "_hp_loss_events", []) or []
    event_loss = sum(int(e.get("amount") or 0) for e in events)
    loss = event_loss if event_loss > 0 else ctx.target.hp_lost_this_round
    if loss > 0:
        apply_verb(ctx.combat, "mapping", {
            "mapping": ctx.state.event_modifiers, "key": "leather_shield_next", "op": "set", "value": loss})


def _round_tracking_reset_effect(ctx: TriggerContext, targets: list):
    apply_verb(ctx.combat, "reset_fields", {"target": ctx.target, "fields": {
        "hp_lost_this_round": 0, "_hp_loss_events": [], "_blood_limit_events": []}})


def _bulletproof_effect(ctx: TriggerContext, targets: list) -> str:
    apply_verb(ctx.combat, "shield", {"target": ctx.target, "amount": 15})
    consume_holder_passive_durability(ctx.target, "防弹插板", state=ctx.state)
    return f"防弹插板：{ctx.target.name}+15格挡"


def _player_subject(ctx: TriggerContext) -> bool:
    return ctx.target is ctx.state.player and ctx.target is not None


def _changmingxin_target(ctx: TriggerContext, holder):
    """[回终]自动阴阳的目标：指挥者指定优先，缺省从敌对存活者里随机抽一名。

    指挥者的指定同时接受 `_combat_entity_refs` 的引用键（如 "enemy:0"）与 runtime_id。
    """
    state = ctx.state
    refs = dict(getattr(ctx.combat, "_combat_entity_refs", lambda: {})() or {}) if ctx.combat else {}
    by_id = {str(getattr(entity, "runtime_id", "")): entity for entity in refs.values()}
    on_enemy_side = getattr(ctx.combat, "on_enemy_side", lambda e: False)
    designated = ctx.picks.get("changmingxin_targets") or {}
    picked_ref = ""
    if isinstance(designated, dict):
        picked_ref = str(designated.get(str(getattr(holder, "runtime_id", ""))) or "")
    if not picked_ref:
        picked_ref = str(ctx.picks.get("changmingxin_target_ref") or "")
    if picked_ref:
        chosen = refs.get(picked_ref) or by_id.get(picked_ref)
        if chosen is not None and chosen.is_alive and chosen is not holder:
            return chosen, "指定"
    hostile_side = (state.get_all_player_side() if on_enemy_side(holder)
                    else state.get_all_enemy_side())
    candidates = [e for e in hostile_side if e is not None and e is not holder and e.is_alive]
    if not candidates:
        return None, ""
    dice = getattr(ctx.combat, "dice", None) if ctx.combat is not None else None
    if dice is None:
        return candidates[0], "首个"
    roll = dice.auto_roll(
        f"changmingxin_target_{getattr(holder, 'runtime_id', '')}_"
        f"{int(getattr(state, 'current_round', 0) or 0)}",
        [str(entity.runtime_id) for entity in candidates],
        context=f"{holder.name}长明芯[回终]续火：随机选择敌方目标")
    chosen = by_id.get(str(roll["selected"]))
    return (chosen, "随机") if chosen is not None else (candidates[0], "首个")


def _changmingxin_effect(ctx: TriggerContext, targets: list) -> dict | str:
    """【长明芯·回终续火】：持有者[回终]免费发动一次阴阳X。

    X＝持有者[法限]，受当前法力封顶（免扣不免校验，法限/法力为 0 就不发动）。
    目标默认随机敌方，指挥者可用 round_end 的 changmingxin_targets 指定。
    """
    holder = ctx.target
    if holder is None or not holder.is_alive or ctx.combat is None:
        return ""
    x = min(int(holder.mana_limit), int(holder.current_mana))
    if x < 1:
        return ""
    target, how = _changmingxin_target(ctx, holder)
    if target is None:
        return ""
    from ..daowen import DaoWenEngine
    calc = DaoWenEngine.calculate_yinyang(x, target, None)
    execution = ctx.combat.apply_daowen_effect("阴阳", calc, holder, target)
    return {"type": "changmingxin_yinyang", "entity": holder.name,
            "x": x, "target": target.name, "target_pick": how,
            "execution": execution}


BLOOD_LINEAGE = Mechanism(
    name="血族血脉·回终", when=Trigger.phase(Phase.ROUND_END_POST_MEDIOCRITY), target=SELF,
    # 只认「持有并生效中的【血族血脉】」——持有即血族；不再额外要求身份标签是轮回者，
    # 否则被【变形】改成血族的造物/朋友拿不到这条回终规则（§4：变形后按新种族跑）。
    condition=all_(side_has("血族血脉"), is_alive()), effect=_blood_lineage_effect, priority=10)
RED_CURSE = Mechanism(
    name="血之诅咒·回终", when=Trigger.phase(Phase.ROUND_END_POST_MEDIOCRITY), target=SELF,
    condition=all_(relic_active(BLOOD_CURSE_RELIC), is_alive()), effect=_red_curse_effect, priority=20)
FIRST_ROUND_SHIELD = Mechanism(
    name="事件·首回合格挡", when=Trigger.phase(Phase.ROUND_START_PREPARE), target=SELF,
    condition=_player_subject, effect=_first_round_shield_effect, priority=5)
LEATHER_SHIELD = Mechanism(
    name="皮衣·获得格挡", when=Trigger.phase(Phase.ROUND_START_PREPARE), target=SELF,
    condition=_player_subject, effect=_leather_shield_effect, priority=10)
LEATHER_RECORD = Mechanism(
    name="皮衣·记录", when=Trigger.phase(Phase.ROUND_END_TRACKING), target=SELF,
    condition=all_(_player_subject, side_has("皮衣")), effect=_leather_record_effect, priority=10)
ROUND_TRACKING_RESET = Mechanism(
    name="回终·计账清理", when=Trigger.phase(Phase.ROUND_END_TRACKING), target=SELF,
    effect=_round_tracking_reset_effect, priority=20)
CHANGMINGXIN = Mechanism(
    name="长明芯·回终续火", when=Trigger.phase(Phase.ROUND_END_POST_MEDIOCRITY), target=SELF,
    condition=all_(is_alive(), relic_active(LONG_MING_XIN)), effect=_changmingxin_effect,
    priority=30)
BULLETPROOF = Mechanism(
    name="防弹插板", when=Trigger.phase(Phase.BATTLE_START_AFTER_CHOICES), target=SELF,
    condition=all_(is_alive(), entity_has_relic("防弹插板")), effect=_bulletproof_effect, priority=10)
# 【龙族血脉·乘区】已删（第2批Q14）：对非怪物不再翻倍；对怪物造成伤害后
# 直接命零的斩杀走 combat_hooks 落地后管线。旧乘区机制随 Q14 一并移除。
# 【三相残韵盘】遗物删除，SANXIANG_END（【三相残韵盘·战终】）一并移除。

for _mechanism in (BLOOD_LINEAGE, RED_CURSE, CHANGMINGXIN, FIRST_ROUND_SHIELD, LEATHER_SHIELD,
                   LEATHER_RECORD, ROUND_TRACKING_RESET, BULLETPROOF, SHOUYEDENG):
    MECHANISMS.register(_mechanism)
