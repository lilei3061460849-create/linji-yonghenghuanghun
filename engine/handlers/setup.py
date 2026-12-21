"""
开局流程处理器（Setup Handler）
负责初始属性分配、残韵选择、副本选择与遗物发现初始化。
"""
from __future__ import annotations
from typing import Any, Dict
from ..models import Entity, RESONANCE_CORE_MAX_USES
from ..enums import EntityType
from ..gamedata import SHAFA_LOOP_DAOWEN, has_chosen_initial_daowen


def handle_setup_attributes(engine: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """分配初始属性点：1属性点=6血限，2属性点=1法限。"""
    retired_fields = {"speed_points", "speed_limit", "current_speed",
                      "attack_count", "attack_power"}
    supplied_retired = sorted(retired_fields.intersection(params))
    if supplied_retired:
        return {"success": False,
                "error": f"已退役的属性字段不接受：{', '.join(supplied_retired)}"}
    if engine.state.player is not None:
        return {"success": False, "error": "初始属性已经分配，不能重复开局"}
    blood_points = params.get("blood_points", 0)
    mana_points = params.get("mana_points", 0)
    total = blood_points + mana_points

    if total > 25:
        return {
            "success": False,
            "error": f"属性点总和不能超过25，当前为{total}",
            "instruction": "1属性点=6血限；2属性点=1法限；没花完的点会存进属性点池，之后随时可兑"
        }
    if mana_points % 2:
        return {
            "success": False,
            "error": f"法限按2属性点一档计价，点数必须是偶数（当前 法{mana_points}）",
            "instruction": "法限点数改成偶数即可；血限按1属性点=6血限，不限奇偶。"
                           "没花完的点会留在属性点池里，攒着之后随时兑"
        }

    blood_limit = blood_points * 6
    mana_limit = mana_points // 2

    player = Entity(
        name=params.get("name", "轮回者"),
        entity_type=EntityType.REINCARNATOR.value,
        earned_attribute_points=mana_points + blood_points,
        blood_limit=blood_limit,
        current_hp=blood_limit,
        mana_limit=mana_limit,
        current_mana=mana_limit,
    )

    engine.state.player = player
    # 战始快照/深拷贝会剔除弱引用；建号后先给轮回者接回【庇护】/【脆弱】的
    # 失血拦截钩子（不绑完整引擎，避免同时改变封顶与「失去生命后」反应）。
    engine.combat._bind_intercept_hook(player)
    # 只允许把未分配的点数留存；后续兑换仅支持血限与法限。
    # 2026-12-21 货币统一：原「20[属性点]」起始额并入属性点池（属性点机制已取消）。
    engine.state.attribute_points = 25 - total + 20
    engine.state.allocated_blood = blood_limit

    engine._init_relic_pool()
    discovery = engine._offer_relic_discovery("开局发现")
    if not discovery.get("success"):
        return discovery

    return {
        "success": True,
        "action": "分配属性点",
        "result": {
            "name": player.name,
            "blood_limit": blood_limit,
            "mana_limit": mana_limit,
            "action_count": player.action_count,
            "attribute_points_banked": engine.state.attribute_points,
            "attribute_points": engine.state.attribute_points,
            "relic_choices": discovery["choices"],
        },
        "next_actions": ["choose_discovered_relic"],
        "note": "属性已分配；开局先发现遗物：请从随机列出的3件遗物候选中显式选择1件，随后再发现初始道纹。",
    }


def handle_setup_choose_region(engine: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """选择副本（开局遗物与初始道纹均已在此前发现完毕）"""
    if engine.state.player is None:
        return {"success": False, "error": "请先分配初始属性"}
    if not engine.state.relics:
        return {"success": False, "error": "选择副本前必须先完成开局遗物发现"}
    if not engine.state.player.dao_wen or engine.state.resonance_core <= 0:
        return {"success": False, "error": "选择副本前必须先获得初始道纹与残韵核心"}
    region = params.get("region", "")
    valid = engine.unlocked_regions()
    if region not in valid:
        from ..gamedata import REGION_TIERS
        if region not in getattr(engine, "monster_pool", {}):
            return {"success": False,
                    "error": f"副本【{region}】尚未接入运行时（未实现草案），只能从{valid}中选择"}
        from ..monsters import PROGRESSION_ENABLED
        if (PROGRESSION_ENABLED and not engine.state.endless_mode
                and int(REGION_TIERS.get(region, 1)) > int(engine.state.unlocked_tier)):
            need = int(REGION_TIERS.get(region, 1)) - 1
            return {"success": False,
                    "error": f"副本【{region}】是{REGION_TIERS.get(region, 1)}阶，"
                             f"当前只解锁到{engine.state.unlocked_tier}阶"
                             f"（通过{need}阶最终死斗后解锁下一阶级）；只能从{valid}中选择"}
        return {"success": False, "error": f"只能从{valid}中选择"}
    engine.state.current_region = region
    engine.state.phase = "pre_battle"
    # 过路商人是独立中立角色，不是随机事件；首次进入本局副本时取得5件有限遗物库存。
    engine._initialize_merchant_inventory()
    owned = [r.name for r in engine.state.relics]
    endless_note = ""
    if engine.state.endless_mode:
        endless_note = (f"｜无尽模式第{engine.state.endless_cycle}轮：怪物池=全部已实现副本，强度逐轮递增")
    return {
        "success": True,
        "action": "选择副本",
        # relic_choices 为兼容回显：开局遗物已在属性分配后发现并选定（新流程：先遗物后道纹）。
        "result": {"region": region, "relic_choices": owned, "relics_owned": owned,
                   "unlocked_tier": int(engine.state.unlocked_tier),
                   "endless_mode": bool(engine.state.endless_mode),
                   "endless_cycle": int(engine.state.endless_cycle)},
        "next_actions": ["world_initialize"],
        "note": "副本已选择；开局配置完成（遗物与初始道纹均已在此前发现）。"
                "默认从开放地图进入本副本，下一步先执行world_initialize；"
                "下一步先执行world_initialize进入开放地图。" + endless_note,
    }


def handle_setup_choose_initial_daowen(engine: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """从开局发现的3个杀伐闭环候选中显式选择1种作为初始道纹。"""
    if engine.state.player is None:
        return {"success": False, "error": "请先分配初始属性"}
    choices = list(engine.state.pending_initial_daowen_choices)
    if not choices:
        return {"success": False, "error": "当前没有待选择的初始道纹发现"}
    # 出生自带道纹不算「已选过初始道纹」；口径与开局【发现】共用 gamedata 的唯一实现。
    if has_chosen_initial_daowen(engine.state.player):
        return {"success": False, "error": "初始道纹已经选择，不能重复选择"}
    name = params.get("daowen_name", "")
    if name not in choices:
        return {"success": False, "error": "只能选择本次发现列出的道纹", "choices": choices}
    if name not in SHAFA_LOOP_DAOWEN:
        return {"success": False, "error": f"【{name}】不属于杀伐闭环，不能作为初始道纹"}
    engine._grant_named_daowen(engine.state.player, name)
    engine.state.pending_initial_daowen_choices = []
    engine.state.pending_initial_daowen_source = ""
    return {
        "success": True,
        "action": "选择初始道纹",
        "result": {"daowen": name, "player_daowen": list(engine.state.player.dao_wen)},
        "next_actions": ["setup_choose_resonance"],
    }


def handle_setup_choose_resonance(engine: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """获得残韵核心（三种残韵合并后不再选择类型）。

    保留原行动名与 ``resonance_type`` 参数以兼容旧调用/AI/测试：类型只用于回显，
    不再影响库存；重复调用幂等，不会重复发核心。
    """
    if engine.state.player is None:
        return {"success": False, "error": "请先分配初始属性"}
    # 出生自带道纹不满足前置；必须先完成初始道纹发现（与发现侧同一口径）。
    if not has_chosen_initial_daowen(engine.state.player):
        return {"success": False, "error": "获得残韵核心前必须先发现初始道纹"}
    if engine.state.resonance_core <= 0:
        engine.state.resonance_core = RESONANCE_CORE_MAX_USES
    rtype = params.get("resonance_type", "")
    return {
        "success": True,
        "action": "获得残韵核心",
        "result": {"resonance_core": engine.state.resonance_core,
                   "resonance_type": rtype or None},
        "next_actions": ["setup_choose_region"]
    }
