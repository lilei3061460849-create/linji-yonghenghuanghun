"""角色化消耗品结算与NPC战斗决策。绝不交换state.player或共享NPC库存。

怪物显式攻击提交完整结算后再作物品决策，避免自动击杀/改变法力破坏prepare契约。
朋友/员工与地图互战本身自主选动作，在选择攻击前使用；策略不是每回合使用上限。
局外、DM/自定义决策与逃跑不自动发动；万钧印走攻击反应入口。

**三个消耗品模块的分工（2026-11-03 补注，只写注释不改行为）**：

| 模块 | 负责什么 | 什么时候动它 |
| --- | --- | --- |
| `engine/consumables.py` | 消耗品**被动/触发**声明表（自愈X、翼类耐久与模式常量、战终/目标死亡等时机） | 新增一种"挂在某个时机上自动生效"的消耗品 |
| `engine/npc_consumables.py` | **角色化**消耗品结算与 NPC 决策（谁用、何时用、不能越权用） | 改怪物/朋友/员工的用物品策略或合法性 |
| `engine/world_consumables.py` | 副本地图上的**投放与独占拾取**、死者之页持有记录 | 改地图掉落密度/拾取归属 |

三者互不替代：不要在 `npc_consumables` 里再写一份被动表，也不要在 `consumables.py`
里塞地图投放逻辑。历史上有过把同一判定写两遍的返工，护栏测试会盯"同一口径只有一个实现"。
"""
from __future__ import annotations
import re
from typing import Any
from . import custom_resources
from .models import StatusEffect, is_pure_passive_relic, can_operate_relic
from .enums import GamePhase
from .consumables import WING_MODES, WING_STATUS_LIFESTEAL, WING_STATUS_SUPPRESS

# 引擎自主决策的提交者标识：不是任何具体角色，代表"引擎按规则自动选"。
# 被【操纵】的角色需要选中时，自动扫描不能代替控制者指定目标。
AUTONOMOUS_SUBMITTER = "engine:auto"

TOOL_NAMES = frozenset({"反怪物电击枪", "备用血泵", "强光探照灯", "高压水枪", "储能电池", "急救箱", "干扰仪", "高爆手雷"})
NAMED_COMBAT_ITEMS = frozenset({"定命丸", "灼罪钉", "怒火针", "破障晶"})


def consume_tool(combat, item, params, actor, opponents):
    name = item.name
    player = actor
    if not player or not player.is_alive:
        return {"success": False, "error": "没有存活的使用者"}
    def selected_enemy():
        target = combat._combat_entity_refs().get(params.get("target_ref", ""))
        if target in opponents:
            return target
        legacy = params.get("target", "")
        matches = [entity for entity in opponents if entity.name == legacy]
        return matches[0] if len(matches) == 1 else None
    # 急救箱的“清除一种”必须由AI显式选择，先校验后扣耐久。
    aid_status = None
    if name == "急救箱":
        # 第2批Q19：持续∞计入持续X——永久状态（-1）同为可清除的持续效果。
        negative = [s for s in player.status_effects
                    if s.remaining_rounds > 0 or s.is_permanent
                    or s.name in ("坏死", "退化", "伤痕", "蒙蔽")]
        selected = params.get("remove_status")
        if negative:
            if not isinstance(selected, str) or selected not in [s.name for s in negative]:
                return {"success": False,
                        "error": f"急救箱必须显式提交remove_status，可选{[s.name for s in negative]}"}
            aid_status = next(s for s in negative if s.name == selected)
        elif selected not in (None, ""):
            return {"success": False, "error": "当前没有可由急救箱清除的负面状态"}

    # 阴阳分配校验（全部参数合法后才扣耐久）：hit_damages 只约束主段
    # （电击枪主段阴阳5；飞行追加段阴阳4固定默认分配）。
    yinyang_base_names = {"反怪物电击枪", "高爆手雷"}
    if name in yinyang_base_names:
        _total = 25 if name == "反怪物电击枪" else 15
        try:
            combat._relic_yinyang_hits(_total, params.get("hit_damages"))
        except ValueError as exc:
            return {"success": False, "error": str(exc)}

    # 全部参数合法后统一扣耐久。
    remaining = item.use()
    result: dict[str, Any] = {"tool": name, "uses_remaining": remaining, "is_depleted": item.is_depleted}
    # 1. 反怪物电击枪：主段阴阳5；目标飞行时追加一段阴阳4。
    #
    if name == "反怪物电击枪":
        target = selected_enemy()
        if target is None:
            item.current_uses += 1
            return {"success": False, "error": "找不到敌方target_ref"}
        # 只有当前飞行状态算飞行；仅“持有”飞行道纹不算已经飞行。
        flying = bool(target.is_flying or target.has_status("飞行"))
        detail = combat._apply_relic_yinyang_damage(
            player, target, 25, source_name="反怪物电击枪",
            hit_damages=params.get("hit_damages"), allow_flying_target=True,
            source_type="consumable", subtype="consumable", tags=("relic", "consumable"))
        bonus_detail = None
        flying_bonus = 0
        if flying and target.is_alive:
            bonus_detail = combat._apply_relic_yinyang_damage(
                player, target, 15, source_name="反怪物电击枪·飞行追加",
                allow_flying_target=True,
                source_type="consumable", subtype="consumable", tags=("relic", "consumable"))
            flying_bonus = int(bonus_detail["total"])
            detail = {**detail,
                      "hits": list(detail["hits"]) + list(bonus_detail["hits"]),
                      "total": int(detail["total"]) + flying_bonus,
                      "details": list(detail["details"]) + list(bonus_detail["details"]),
                      "sheltered_hits": int(detail["sheltered_hits"]) + int(bonus_detail["sheltered_hits"]),
                      "actual_damage": int(detail["actual_damage"]) + int(bonus_detail["actual_damage"]),
                      "hp_after": bonus_detail["hp_after"], "died": bonus_detail["died"]}
        result.update({"target": target.name, "damage": int(detail["total"]),
                       "flying_bonus": flying_bonus,
                       "yinyang": detail, "blocked": detail["sheltered_hits"] > 0,
                       "hp_after": target.current_hp, "detail": detail})
        # 2026-10-03：原“击落”（施【坠落1】）随道纹删除移除。
    # 2. 备用血泵：回复20（走 heal，计入癌变/战终回吐），≤30% 额外30格挡
    elif name == "备用血泵":
        heal_detail = combat.state.apply_heal(player, 20, ctx={
            "timing": combat.state.combat_subphase or combat.state.phase, "source": "备用血泵", "source_type": "consumable",
            "actor": player, "target": player, "mechanic": "heal", "subtype": "consumable",
            "amount": 20, "tags": {"consumable"},
        })
        healed = heal_detail["actual_heal"]
        shield_gained = 0
        if player.current_hp <= player.blood_limit * 0.3:
            player.gain_shield(30)
            shield_gained = 30
        cancer = combat.check_cancer(player)
        redemption = (combat.check_redemption(player)
                      if healed > 0 and player.is_alive else None)
        result.update({"healed": healed, "hp_after": player.current_hp,
                       "shield_gained": shield_gained, "heal": heal_detail,
                       "cancer": cancer, "redemption": redemption})
    # 3. 强光探照灯：目标蒙蔽2
    elif name == "强光探照灯":
        target = selected_enemy()
        if target is None:
            item.current_uses += 1
            return {"success": False, "error": "找不到敌方target_ref"}
        selection = combat.begin_hostile_selection(player, target) if combat.state.are_hostile(player, target) else None
        try:
            if selection is not None and not selection.get("selected", True):
                result.update({"target": target.name, "shelter": selection.get("shelter"), "blocked": True})
            else:
                target.add_status(StatusEffect(name="蒙蔽", value=2, remaining_rounds=-1, source="强光探照灯"))
                result.update({"target": target.name, "蒙蔽": 2})
        finally:
            if selection is not None:
                combat.end_hostile_selection(target, selection)
    # 4. 高压水枪：清除全场敌方所有持续X效果
    elif name == "高压水枪":
        cleared = []
        sheltered = []
        for m in opponents:
            if m.departure_reason == "救赎" or combat.is_redemption_pending(m):
                continue
            selection = combat.begin_hostile_selection(player, m) if combat.state.are_hostile(player, m) else None
            try:
                if selection is not None and not selection.get("selected", True):
                    sheltered.append(m.name)
                    continue
                # 第2批Q19：持续∞计入持续X——永久效果一并清除，仅过期者保留。
                removed = [s for s in m.status_effects
                           if s.remaining_rounds > 0 or s.is_permanent]
                m.status_effects = [s for s in m.status_effects
                                    if s.remaining_rounds <= 0 and not s.is_permanent]
                if removed:
                    combat._settle_removed_statuses(m, removed, moving=False)
                    cleared.append(m.name)
            finally:
                if selection is not None:
                    combat.end_hostile_selection(m, selection)
        result.update({"cleared_enemies": cleared, "sheltered": sheltered})
    # 5. 储能电池：使用后立即获得12法力
    elif name == "储能电池":
        # 2026-10-08：走统一入口，【勾魂】期间不生效
        gained = player.gain_mana(12)
        combat.clamp_immortal_body(player)
        result.update({"mana_gained": gained, "mana_after": player.current_mana})
    # 6. 急救箱：回复25（走 heal）并清一种负面持续
    elif name == "急救箱":
        heal_detail = combat.state.apply_heal(player, 25, ctx={
            "timing": combat.state.combat_subphase or combat.state.phase, "source": "急救箱", "source_type": "consumable",
            "actor": player, "target": player, "mechanic": "heal", "subtype": "consumable",
            "amount": 25, "tags": {"consumable"},
        })
        healed = heal_detail["actual_heal"]
        removed = None
        if aid_status is not None:
            player.status_effects.remove(aid_status)
            removed = aid_status.name
        cancer = combat.check_cancer(player)
        redemption = (combat.check_redemption(player)
                      if healed > 0 and player.is_alive else None)
        result.update({"healed": healed, "removed_status": removed,
                       "heal": heal_detail, "cancer": cancer, "redemption": redemption})
    # 7. 干扰仪：全场敌方本回合无法发动道纹（加干扰1状态）
    elif name == "干扰仪":
        jammed = []
        sheltered = []
        for m in opponents:
            selection = combat.begin_hostile_selection(player, m) if combat.state.are_hostile(player, m) else None
            try:
                if selection is not None and not selection.get("selected", True):
                    sheltered.append(m.name)
                    continue
                m.add_status(StatusEffect(name="干扰", value=1, remaining_rounds=1, source="干扰仪"))
                jammed.append(m.name)
            finally:
                if selection is not None:
                    combat.end_hostile_selection(m, selection)
        result.update({"jammed": jammed, "sheltered": sheltered})
    # 8. 高爆手雷：阴阳4造成伤害 + 本回合出手次数-1
    elif name == "高爆手雷":
        target = selected_enemy()
        if target is None:
            item.current_uses += 1
            return {"success": False, "error": "找不到敌方target_ref"}
        detail = combat._apply_relic_yinyang_damage(
            player, target, 15, source_name="高爆手雷",
            hit_damages=params.get("hit_damages"),
            source_type="consumable", subtype="consumable", tags=("relic", "consumable"))
        # 本回合出手-1，由 single_round_action_count 统一读取（至少一击未被庇护才结算）
        can_apply = (detail["sheltered_hits"] < len(detail["hits"])
                     and target.is_alive
                     and target.departure_reason != "救赎"
                     and not combat.is_redemption_pending(target))
        if can_apply:
            target.add_status(StatusEffect(name="手雷减攻", value=1, remaining_rounds=1, source="高爆手雷"))
        result.update({"target": target.name, "damage": int(detail["total"]), "yinyang": detail,
                       "blocked": detail["sheltered_hits"] > 0, "detail": detail,
                       "nade_minus": int(can_apply)})
    else:
        result.update({"note": "未知工具"})
    return {"success": True, "action": f"使用工具【{name}】", "result": result, "state": combat._get_combat_state()}



def consume_named_combat_item(combat, item, params, actor, *, opponents=None, in_battle=False):
    player = actor
    refs = combat._combat_entity_refs()
    actor_ref = next((ref for ref, entity in refs.items() if entity is actor), None)
    name = item.name
    result: dict[str, Any] = {"item": name}
    if name == "定命丸":
        if (not in_battle and combat.state.phase != GamePhase.IN_COMBAT.value) or not player.is_alive:
            return {"success": False, "error": "定命丸只能由存活角色在战斗中使用"}
        if params.get("target_ref") not in (None, "", actor_ref):
            return {"success": False, "error": "定命丸仅对使用者自身生效"}
        item.use()
        player.status_effects[:] = [s for s in player.status_effects if s.name != "固执"]
        player.add_status(StatusEffect(name="固执", value=1, remaining_rounds=1, source=name))
        result.update({"target": player.name, "duration": 1, "max_life_loss": 1})
    elif name == "灼罪钉":
        target = refs.get(params.get("target_ref", ""))
        if target is None or not target.is_alive:
            return {"success": False, "error": "灼罪钉必须显式指定合法存活target_ref"}
        selection = None
        if combat.state.are_hostile(player, target):
            selection = combat.begin_hostile_selection(player, target)
            if not selection["selected"]:
                item.use()
                combat.end_hostile_selection(target, selection)
                result.update({"target": target.name, "shelter": selection.get("shelter"), "blocked": True})
                result.update({"uses_remaining": item.current_uses, "is_depleted": item.is_depleted})
                return {"success": True, "action": f"使用消耗品【{name}】", "result": result}
        try:
            item.use()
            target.add_status(StatusEffect(name="加害", value=1, remaining_rounds=2, source=name))
            result.update({"target": target.name, "duration": 2, "incoming_damage_bonus": 1})
        finally:
            if selection is not None:
                combat.end_hostile_selection(target, selection)
    elif name == "怒火针":
        target = refs.get(params.get("target_ref", ""))
        if target is None or not target.is_alive:
            return {"success": False, "error": "怒火针必须显式指定合法存活target_ref"}
        selection = None
        if combat.state.are_hostile(player, target):
            selection = combat.begin_hostile_selection(player, target)
            if not selection["selected"]:
                item.use()
                combat.end_hostile_selection(target, selection)
                result.update({"target": target.name, "shelter": selection.get("shelter"), "blocked": True})
                result.update({"uses_remaining": item.current_uses, "is_depleted": item.is_depleted})
                return {"success": True, "action": f"使用消耗品【{name}】", "result": result}
        try:
            item.use()
            target.add_status(StatusEffect(name="愤怒", value=1, remaining_rounds=2, source=name))
            result.update({"target": target.name, "duration": 2, "mana_cost_halved": True})
        finally:
            if selection is not None:
                combat.end_hostile_selection(target, selection)
    elif name == "破障晶":
        if (not in_battle and combat.state.phase != GamePhase.IN_COMBAT.value) or not player.is_alive:
            return {"success": False, "error": "破障晶只能由存活角色在战斗中使用"}
        mode = params.get("mode")
        if mode not in (None, "破障") or params.get("target_ref") not in (None, "", actor_ref):
            return {"success": False, "error": "破障晶仅对使用者自身生效"}
        item.use()
        player.status_effects[:] = [s for s in player.status_effects if s.name != "贯穿"]
        player.add_status(StatusEffect("贯穿", 1, value=1, source=name))
        result.update({"target": player.name, "duration": 1})
    else:
        return {"success": False, "error": "非通用战斗消耗品"}
    result.update({"uses_remaining": item.current_uses, "is_depleted": item.is_depleted})
    return {"success": True, "action": f"使用消耗品【{name}】", "result": result}


def consume_ordinary(combat, item, actor):
    # 普通消耗品：扣减耐久；异变类效果走统一入口 add_mutation
    # （裁定⑧= A4全量：任何角色的任何异变来源同一入口，达50层即【迷失】命零；
    #  其余效果仅限已经有机械解析器的回复/异变文本；未知效果在扣耐久前拒绝。）
    effect = item.effect or ""
    heal_match = (re.search(r"恢复(\d+)生命", effect)
                  or re.search(r"\[回复\]\s*(\d+)", effect)
                  or re.search(r"回复(\d+)", effect))
    mut_match = re.search(r"获得异变(\d+)", effect)
    if heal_match is None and mut_match is None:
        return {"success": False, "error": f"消耗品【{item.name}】没有已注册的效果处理器"}
    remaining = item.use()
    mutation_info = None
    heal_info = None
    cancer_info = None
    redemption = None
    if actor:
        if heal_match:
            amount = int(heal_match.group(1))
            heal_info = combat.state.apply_heal(actor, amount, ctx={
                "timing": combat.state.phase, "source": item.name, "source_type": "consumable",
                "actor": actor, "target": actor, "mechanic": "heal",
                "subtype": "consumable", "amount": amount, "tags": {"consumable"},
            })
            cancer = combat.check_cancer(actor)
            if cancer:
                cancer_info = cancer
                if not actor.is_alive and not combat.state.last_death_cause:
                    if actor is combat.state.player:
                        combat.state.last_death_cause = "cancer"
            if heal_info.get("actual_heal", 0) > 0 and actor.is_alive:
                redemption = combat.check_redemption(actor)
    mut_match = re.search(r"获得异变(\d+)", effect)
    if (mut_match and actor and actor.is_alive and not actor.is_departed
            and not combat.is_redemption_pending(actor)):
        layers = int(mut_match.group(1))
        mut = actor.add_mutation(layers)
        mutation_info = {
            "mutation_added": mut["mutation_added"],
            "mutation_total": mut["mutation_total"],
            "collapsed": mut["collapsed"],
            "lost": mut.get("lost", False),
        }
        if mut["collapsed"]:
            # 怪物持有者：异变达阈值崩溃直接死亡（2026-12-24 J2，走统一结算）
            combat._resolve_mutation_collapse(actor, {
                "timing": combat.state.combat_subphase or combat.state.phase,
                "source": "消耗品", "source_type": "consumable",
                "actor": actor, "target": actor,
                "mechanic": "cost", "subtype": "mutation", "amount": layers,
                "tags": {"consumable", "active_payment"}})
            mutation_info["note"] = (
                f"异变达{mut['mutation_total']}层触发【崩溃】，"
                f"{actor.name}崩溃，直接死亡")
        elif mut.get("lost"):
            # 非怪物：触发【迷失】——战斗中则变身/命零；局外则直接命零。
            if combat.state.phase == "in_combat":
                res = combat._resolve_mutation_lost(actor, {
                    "timing": combat.state.combat_subphase or combat.state.phase,
                    "source": "消耗品", "source_type": "consumable",
                    "actor": actor, "target": actor,
                    "mechanic": "cost", "subtype": "mutation", "amount": layers,
                    "tags": {"consumable", "active_payment"}})
                # 变身不产生"死亡"，不触发死者之页；命零才走 collapse 死因
                if res["lost"] == "death":
                    if actor is combat.state.player:
                        combat.state.last_death_cause = "collapse"
                mutation_info["note"] = res["note"]
                mutation_info["lost_transform"] = (res["lost"] == "transform")
                mutation_info["collapsed"] = (res["lost"] == "death")
            else:
                # 局外触发【迷失】无队友可战：直接命零。经统一入口收尾，避免
                # 把特殊死亡误作一次生命损失，同时保留既有 collapse 死亡上下文。
                lost_ctx = combat._lost_context(actor, {
                    "timing": combat.state.combat_subphase or combat.state.phase,
                    "source": "消耗品", "source_type": "consumable",
                    "actor": actor, "target": actor,
                    "mechanic": "cost", "subtype": "mutation", "amount": layers,
                    "tags": {"consumable", "active_payment"}}, subtype="collapse")
                combat._check_hp_zero_death(actor, ctx=lost_ctx, bypass_hp_floor=True)
                if actor is combat.state.player:
                    combat.state.last_death_cause = "collapse"
                mutation_info["collapsed"] = True
                mutation_info["note"] = (
                    f"异变达{mut['mutation_total']}层触发【迷失】，"
                    f"身边无可战之敌，{actor.name}直接命零")
    if mutation_info and actor:
        redemption = combat.check_redemption(actor) or redemption
    return {
        "success": True,
        "action": f"使用消耗品【{item.name}】",
        "result": {
            "effect": item.effect,
            "redemption": redemption,
            "uses_remaining": remaining,
            "is_depleted": item.is_depleted,
            "heal": heal_info,
            "cancer": cancer_info,
            "mutation": mutation_info,
            "note": "消耗品效果按其描述结算，使用不消耗出手",
        },
        "state": combat._get_combat_state(),
    }



def consume_infinite_meat(combat, item, actor):
    before_total = actor.total_healed
    before_battle_total = actor.healed_this_battle
    remaining = item.use()
    heal = combat.state.apply_heal(actor, 10, cancer_excluded=True, ctx={
        "timing": combat.state.phase, "source": item.name, "source_type": "consumable",
        "actor": actor, "target": actor, "mechanic": "heal",
        "subtype": "infinite_meat", "amount": 10,
        "tags": {"consumable", "exclude_cancer_accumulation"},
    })
    actor.total_healed = before_total
    actor.healed_this_battle = before_battle_total
    redemption = (combat.check_redemption(actor)
                  if heal.get("actual_heal", 0) > 0 and actor.is_alive else None)
    return {
        "success": True,
        "action": f"使用消耗品【{item.name}】",
        "result": {"uses_remaining": remaining, "heal": heal, "redemption": redemption,
                   "excluded_from_cancer_accumulation": True},
        "state": combat._get_combat_state(),
    }



def consume_wing(combat, item, params, actor):
    mode = params.get("mode")
    status = {"fly": "飞行", "lifesteal": WING_STATUS_LIFESTEAL,
              "suppress": WING_STATUS_SUPPRESS}.get(mode)
    if mode not in WING_MODES.get(item.name, {}) or status is None:
        return {"success": False, "error": "非法翼模式，逃跑须由战场入口校验"}
    remaining = item.use()
    actor.add_status(StatusEffect(name=status, value=1, remaining_rounds=1, source=item.name))
    result = {"mode": mode, "effect": WING_MODES[item.name][mode],
              "uses_remaining": remaining, "max_uses": item.max_uses, "is_depleted": item.is_depleted}
    if mode == "fly":
        result["flying_rounds"] = 1
    return {"success": True, "action": f"使用消耗品【{item.name}】（{WING_MODES[item.name][mode]}）",
            "result": result, "state": combat._get_combat_state()}


# Selection policy only. Execution has no new round/cooldown/use-limit rule.
# Unknown/custom/DM/pre-battle resources are deliberately not guessed at.
_AID_DEBUFFS = frozenset({"坏死", "勾魂", "退化", "伤痕", "蒙蔽", "束缚",
                         "弱化", "干扰", "手雷减攻", "加害", "大梦"})


def auto_use_consumables(combat, actor, opponents=None, *, submitter_ref: str = ""):
    """一次自主决策扫描实有物品；每个副本各尝试一次，不占出手/推进时间。

    怪物在本次完整提交后调用；自主盟友/地图NPC在选择动作前调用。
    未在战场的单位、耗尽/被动物品、无合适目标不使用、不扣耐久。

    【操纵】不阻止自主使用无目标遗物。需要选中时，自动决策不能越权。
    """
    state = combat.state
    if (actor is None or actor is state.player or not actor.is_alive
            or actor.is_departed or state.is_sealed_away(actor)):
        return []
    if opponents is None:
        if actor not in state.get_all_player_side() + state.get_all_enemy_side():
            return []
        opponents = (state.get_all_enemy_side() if state.on_player_side(actor)
                     else state.get_all_player_side())
    logs = []
    refs = combat._combat_entity_refs()
    for item in list(state.held_relics(actor, durable=True)):
        if not item.enabled or item.affected_by_status(actor, "锈蚀"):
            continue
        if (is_pure_passive_relic(item) or getattr(item, "personality", "") == "恐惧"
                or not can_operate_relic(item, actor, actor)):
            continue
        if not actor.is_alive or actor.is_departed:
            break
        enemies = [e for e in opponents if e is not actor and e.is_alive and not e.is_departed]
        if not enemies:
            break
        if (item.is_depleted or item.name in {
                "万钧印", "自由结晶", "绝息淤泥", "活性土壤", "假钞贴", "赤泉囊", "龙血瓶",
                "镇魂铁钉", "赶尸铃", "黄符", "逆命筹"}
                or custom_resources.get_relic(item.name) is not None):
            continue
        target = min(enemies, key=lambda e: (e.current_hp, e.runtime_id))
        target_ref = next((ref for ref, entity in refs.items() if entity is target), None)
        params = {"target_ref": target_ref}
        name = item.name
        targeted = name in {"反怪物电击枪", "高爆手雷", "强光探照灯", "怒火针", "灼罪钉"} or item.kind == "sculpture"
        selection_count = (1 if targeted else
                           len(enemies) if name in {"高压水枪", "干扰仪"} else 0)
        try:
            selections = combat.plan_selections(
                actor, selection_count, {"controller_ref": submitter_ref})
        except ValueError:
            continue
        selection_sequence = combat.begin_selection_sequence(
            actor, source=f"npc-relic:{name}")
        selection_start = len(selection_sequence.results)

        def _with_selection_scope(function, *args, **kwargs):
            with combat.selection_scope(selection_sequence):
                return function(*args, **kwargs)

        result = None
        # 【百炼】（2026-12-12）：这一次使用遗物的效果数值翻倍。与玩家路径
        # （handlers/items.py:_resolve_active_relic）使用同一标记、同一同步窗口；
        # 结算结束（含提前 continue/异常）无条件复位，不串到后续结算。
        bailian = item.affected_by_status(actor, "百炼")
        if bailian:
            state._consumable_effect_multiplier = 2
        try:
            if name in TOOL_NAMES:
                if name == "备用血泵" and (actor.current_hp >= actor.blood_limit or actor.has_status("坏死")):
                    continue
                if name == "急救箱":
                    debuffs = [s for s in actor.status_effects if s.name in _AID_DEBUFFS]
                    # The player tool validator requires an explicit status if *any* sustained effect exists.
                    # Never remove a beneficial effect just to satisfy it.
                    if actor.status_effects and not debuffs:
                        continue
                    if not debuffs and actor.current_hp >= actor.blood_limit:
                        continue
                    if debuffs:
                        params["remove_status"] = debuffs[0].name
                if name == "储能电池" and (actor.current_mana >= actor.mana_limit or actor.has_status("勾魂")):
                    continue
                if name == "强光探照灯" and target.has_status("蒙蔽"):
                    continue
                if name == "高压水枪" and not any(s.remaining_rounds > 0 or s.is_permanent for e in enemies for s in e.status_effects):
                    continue
                if name == "干扰仪" and not any(e.dao_wen and not e.has_status("干扰") for e in enemies):
                    continue
                if name in {"反怪物电击枪", "高爆手雷", "强光探照灯"} and target_ref is None:
                    continue
                result = _with_selection_scope(consume_tool, combat, item, params, actor, enemies)
            elif name in NAMED_COMBAT_ITEMS:
                if name == "定命丸":
                    if actor.has_status("固执"):
                        continue
                    params = {}
                elif name == "怒火针":
                    if actor.has_status("愤怒") or not actor.dao_wen:
                        continue
                    params["target_ref"] = next((ref for ref, e in refs.items() if e is actor), None)
                elif name == "灼罪钉":
                    if target_ref is None or target.has_status("加害"):
                        continue
                elif name == "破障晶":
                    # Piercing is useful before an autonomous attack. Using this after
                    # an explicit monster submission still prepares the next attack.
                    if actor.has_status("贯穿") or not any(e.shield > 0 for e in enemies):
                        continue
                    params = {"mode": "破障"}
                result = _with_selection_scope(
                    consume_named_combat_item, combat, item, params, actor,
                    opponents=enemies, in_battle=True)
            elif name in WING_MODES:
                if actor.has_status("飞行") or actor.is_flying:
                    continue
                result = consume_wing(combat, item, {"mode": "fly"}, actor)
            elif item.kind == "sculpture":
                result = _with_selection_scope(
                    combat.use_sculpture, item, target=target, mode="damage", actor=actor)
            elif item.kind == "infinite_meat":
                if actor.current_hp >= actor.blood_limit or actor.has_status("坏死"):
                    continue
                result = consume_infinite_meat(combat, item, actor)
            elif (re.search(r"恢复\d+生命|\[回复\]\s*\d+|回复\d+", item.effect or "")
                  and not re.search(r"获得异变\d+", item.effect or "")):
                if actor.current_hp >= actor.blood_limit or actor.has_status("坏死"):
                    continue
                result = consume_ordinary(combat, item, actor)
        finally:
            if bailian:
                state._consumable_effect_multiplier = 1
        action_events = selection_sequence.results[selection_start:]
        actual_selection_count = sum(
            bool(event.get("selection_occurred")) for event in action_events)
        if result and result.get("success"):
            if actual_selection_count:
                combat.commit_actual_selections(
                    actor, selections, actual_selection_count)
            if action_events:
                detail = result.get("result")
                if isinstance(detail, dict):
                    detail.setdefault("selection_results", [dict(event) for event in action_events])
                else:
                    result["selection_results"] = [dict(event) for event in action_events]
            logs.append({"type": "npc_consumable", "actor": actor.name,
                         "actor_id": actor.runtime_id, "item": name,
                         "uses_remaining": item.current_uses, "detail": result})
    return logs


def tick_world_item_statuses(state, entities, turn):
    """地图互战以世界回合作持续时间；同一世界回合重入不重复递减。

    只管理由本模块战斗物品施加的状态，不擅自推进道纹或玩家战斗。
    时钟在event_modifiers中随正常存档持久化。
    """
    clocks = state.event_modifiers.setdefault("npc_item_world_clocks", {})
    sources = TOOL_NAMES | NAMED_COMBAT_ITEMS | set(WING_MODES)
    for entity in entities:
        if entity is state.player:
            continue
        previous = clocks.get(entity.runtime_id, turn)
        elapsed = max(0, turn - previous)
        clocks[entity.runtime_id] = turn
        if not elapsed:
            continue
        for status in list(entity.status_effects):
            if status.source in sources and status.remaining_rounds > 0:
                status.remaining_rounds = max(0, status.remaining_rounds - elapsed)
                if status.is_expired:
                    entity.status_effects.remove(status)
