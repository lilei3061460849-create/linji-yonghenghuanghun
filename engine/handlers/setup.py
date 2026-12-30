"""
开局流程处理器（Setup Handler）
负责初始属性分配、残韵核心发放与地区选择。

2026-12-24 最终版规格（G-3/B8）：出生自带【阴阳】；玩家开局另随机获得其余 5 先天中 1 种
（走引擎开局骰流，种子可复现）；选完开局遗物后照常获得残韵核心。
"""
from __future__ import annotations
from typing import Any, Dict
from ..models import DaoWen, DaoWenInstance, Entity, RESONANCE_CORE_MAX_USES
from ..gamedata import BIRTH_DAOWEN, INNATE_DAOWEN
from ..enums import EntityType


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
        # 轮回者是「持《死者之书》的微光者」这一身份，种族栏仍是微光者。
        entity_type="轮回者",
        earned_attribute_points=mana_points + blood_points,
        blood_limit=blood_limit,
        current_hp=blood_limit,
        mana_limit=mana_limit,
        current_mana=mana_limit,
    )

    # 出生配置（G-3）：玩家开局另随机其余5先天中1种；怪物/NPC 固定配置不走此路。
    _birth_pool = [n for n in INNATE_DAOWEN if n not in BIRTH_DAOWEN and n not in player.dao_wen]
    birth_innate = engine.dice.choice_world(_birth_pool) if _birth_pool else None
    if birth_innate:
        player.dao_wen[birth_innate] = DaoWenInstance(
            DaoWen(name=birth_innate, formula=f"{birth_innate}X",
                   cost_type="", cost_formula="", effect_formula=""),
            x_free=True)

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
            "birth_innate_daowen": birth_innate,
            "daowen": list(player.dao_wen),
        },
        "next_actions": ["choose_discovered_relic"],
        "note": f"属性已分配；出生自带【阴阳】，开局随机先天为【{birth_innate}】；请从随机列出的3件遗物候选中选择1件，随后获得残韵核心。",
    }


def handle_setup_choose_region(engine: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """选择地区（开局遗物与初始道纹均已在此前发现完毕）。

    任务单一（2026-12-29）：
    * 只开放 4 个实装地区，按阶进入的门禁废除（unlocked_tier 不再作条件）。
    * 无尽是选地区时的开关：本轮回已撤离地区数≥3 才允许；地图按所选地区，
      怪物池＝全部实装地区合并；无尽里的撤离不计数。
    * 撤离后队伍保留、回到这里重新选地区（同一地区也可再进，快照重算）。
    """
    if engine.state.player is None:
        return {"success": False, "error": "请先分配初始属性"}
    if not engine.state.relics:
        return {"success": False, "error": "选择地区前必须先完成开局遗物发现"}
    if engine.state.resonance_core <= 0:
        # 幂等补发残韵核心（与 setup_choose_resonance 同口径）。
        engine.state.resonance_core = RESONANCE_CORE_MAX_USES
    region = params.get("region", "")
    valid = engine.unlocked_regions()
    if region not in valid:
        if region not in getattr(engine, "monster_pool", {}):
            return {"success": False,
                    "error": f"地区【{region}】尚未实装，只能从{valid}中选择"}
        return {"success": False, "error": f"只能从{valid}中选择"}
    # 无尽是选地区时的开关（返工单 #181-2）：不传参数＝普通地区；
    # 传参时只认真值布尔/字符串，避免 "false" 被当成 True。
    raw_endless = params.get("endless", False)
    endless_requested = raw_endless not in (False, None, "", 0, "0", "false", "False")
    evacuated = list(getattr(engine.state, "evacuated_regions_this_cycle", []) or [])
    if endless_requested and len(evacuated) < 3:
        return {"success": False,
                "error": f"无尽尚未满足远征条件：需要本轮回已撤离地区数≥3（当前{len(evacuated)}）",
                "evacuated_regions_this_cycle": evacuated}
    switching = region != engine.state.current_region or endless_requested != bool(engine.state.endless_mode)
    if switching:
        # 换地区（或换无尽开关）：上一张地图与其怪物随之作废；
        # 商人库存与事件触发记录仍按"本轮回"计，不在此重置。
        engine.state.world_state = {}
        engine.state.region_monster_snapshot = {}
        engine.state.enemies.clear()
        engine.state.delayed_monster_reentries = []
        engine.state.pending_monster_phase = {}
        engine.state.dungeon_exit = {}
    engine.state.current_region = region
    engine.state.endless_mode = bool(endless_requested)
    engine.state.phase = "pre_battle"
    # 过路商人是独立中立角色，不是随机事件；库存按"本轮回"计——
    # 商人已存在（撤离后回选地区）时不重置，只有本轮回首次前往地区才开库存。
    if engine.state.merchant is None:
        engine._initialize_merchant_inventory()
    owned = [r.name for r in engine.state.relics]
    endless_note = ""
    if engine.state.endless_mode:
        endless_note = (f"｜无尽远征：地图=所选地区【{region}】，怪物池=全部实装地区合并；"
                        "无尽里的撤离不计入远征条件")
    return {
        "success": True,
        "action": "前往地区",
        # relic_choices 为兼容回显：开局遗物已在属性分配后发现并选定（新流程：先遗物后道纹）。
        "result": {"region": region, "relic_choices": owned, "relics_owned": owned,
                   "endless_mode": bool(engine.state.endless_mode),
                   "evacuated_regions_this_cycle": evacuated},
        "next_actions": ["world_initialize"],
        "note": f"已选择前往【{region}】；开局配置完成（出生【阴阳】与残韵核心均已具备）。"
                "下一步先执行world_initialize进入开放地图。" + endless_note,
    }


def handle_setup_choose_resonance(engine: Any, params: Dict[str, Any]) -> Dict[str, Any]:
    """获得残韵核心（三种残韵合并后不再选择类型）。

    保留原行动名与 ``resonance_type`` 参数以兼容旧调用/AI/测试：类型只用于回显，
    不再影响库存；重复调用幂等，不会重复发核心。
    """
    if engine.state.player is None:
        return {"success": False, "error": "请先分配初始属性"}
    # 2026-12-21 起不再要求先选初始道纹；出生自带【阴阳】即可照常获得残韵核心。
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
