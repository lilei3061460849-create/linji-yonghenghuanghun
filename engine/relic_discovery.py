"""发现候选和局内临时遗物：同一库存，领取者是实际发动者。"""
from __future__ import annotations

from .death_pages import resource_keys
from .models import GameState, Relic, held_relic_containers


# 遗物池定义（27件；【发现】只列候选，效果在对应触发时点应用）
# 【买路财】改制为轮回者【逃跑】行动，【三相残韵盘】删除
# （发现侧由道纹【典当】承接），两件均移出遗物池。
RELIC_DEFS = [
    ("缓厄沙漏", "你受到的一半伤害转移到下回合承受。"),
    ("叠鳞甲", "你受到的所有伤害-1，最低为0。"),
    ("血誓戒", "[回始]首次主动支付生命时，获得等同于本次实际支付生命的格挡；若支付后生命≤30%，改为获得等量生命"),
    ("同魂笔", "当你对[目标]发动残韵时，可以选择另一个[目标]，使其拥有的一种道纹受到同种残韵影响。"),
    ("回锋刀", "每当你的当前法力发生实际变化时（增加或减少均算），对[目标]以阴阳2造成伤害；[回始]，对[目标]造成3×（你的[法限]-你的当前法力）的伤害。"),
    ("避风铃", "每次成功抵消伤害后获得3格挡；当前法力归零时获得15格挡"),
    ("守夜灯", "[回增]，你获得等同于增加后当前回合数的法力。"),
    ("无所求", "每当你在事件中选择「拒绝」类选项，永久获得1点属性点。"),
    ("忘忧香", "你受到溢出的回复时将其转化为等量格挡"),
    ("承露盏", "每累计失去10点生命，获得1点法力。本场累计，余数滚存，[战始]归零。"),
    # 2026-10-03 新增 5 件（承接被删道纹，全部加入通用遗物池）：
    ("千荆甲", "别人对你造成伤害前，攻击者失去等量生命。"),

    ("癫狂之脑", "你每回合的出手次数+1，受到的伤害翻倍"),
    ("活血衣", "你受到伤害后，恢复等同其一半的生命"),
    ("增生药剂", "你每次对自己造成伤害后，恢复10生命"),
    ("灾厄轮盘", "[回始]从场上存活角色（包括你）中随机选一名，使其失去30%当前生命"),
    # 2026-10-14：已裁定遗物化的道纹，统一加入通用遗物池。
    ("逆血龙鳞", "本回合你每失去1点生命，造成的伤害+1"),
    ("蚀命刻尺", "任意角色每次受伤时，其[血限]-1"),
    ("噬伤血囊", "任意角色受到伤害时，你回复该次实际伤害的20%"),
    ("倍速齿轮", "你获得法力时，实际获得的法力翻倍"),
    ("沉重枷锁", "当你选择跳过时，本场战斗中曾以你为目标的敌方角色出手-1。"),
    ("寂灭面具", "阻止命零触发的效果"),
    ("衰变沙漏", "任意角色每次发动道纹时，该次道纹数值降低1，最低为0"),
    ("蚀界残钟", "每回终，所有角色各自失去等同于其当前法力×当前回合数的血限"),
    ("窥隙法匣", "每次成功中断法术后，下回合获得10点法力"),
    # 引擎早有实现（combat_hooks 的造物吸血），此前漏登记，补进遗物池。
    ("共生血囊", "由你创造的造物造成伤害时，造物按目标实际减少的生命回复；"
                 "超出造物生命上限的回复量改为回复创造者"),
    # 两条旧怪物道纹遗物化，进通用遗物池。
    ("狂热", "所有角色每回合出手次数+1"),
    # 第2批Q23：逆命筹入通用遗物池（耐久1，由 _init_relic_pool 赋）。
    ("逆命筹", "使用后使下一次随机结算额外投掷一次，并以第二次结果为准。"),
]


def init_relic_pool(state: GameState, definitions=RELIC_DEFS) -> None:
    if state.relic_pool_initialized:
        return
    state.relics_pool = [
        Relic(name=name, effect=effect,
              **({"current_uses": 1, "max_uses": 1} if name == "逆命筹" else {}))
        for name, effect in definitions
    ]
    state.relic_pool_initialized = True


def draw_relic_choices(state, dice, source):
    remaining = list(state.relics_pool)
    choices = []
    for slot in range(min(3, len(remaining))):
        roll = dice.auto_roll(
            f"relic_discovery_{source}_{slot + 1}", [r.name for r in remaining],
            context=f"{source}：随机列出遗物候选{slot + 1}",
        )
        choices.append(remaining.pop(roll["record"]["selected_index"]))
    return choices


def offer_player_relic_discovery(state, dice, source):
    init_relic_pool(state)
    if state.pending_relic_choices:
        return {"success": False, "error": "已有待选择的遗物发现"}
    if not state.relics_pool:
        return {"success": False, "error": "遗物池已耗尽"}
    choices = [r.name for r in draw_relic_choices(state, dice, source)]
    state.pending_relic_choices = choices
    state.pending_relic_source = source
    return {"success": True, "choices": choices, "source": source}


def mark_battle_relic(relic) -> None:
    if "本场" not in relic.tags:
        relic.tags.append("本场")


def settle_battle_relic_discovery(state, dice, holder, source, count, result):
    """玩家分轮提交；NPC 从相同候选里即时领取，不写入玩家待选。"""
    if holder is state.player:
        offer = offer_player_relic_discovery(state, dice, source)
        if offer["success"]:
            state.pending_relic_discovery_rounds = count - 1
        result["effects"].append({"type": "relic_discovery", "rounds": count,
                                  "choices": offer.get("choices", []), "error": offer.get("error")})
        result["trade_discovery"] = (
            {"choices": offer["choices"], "remaining": state.pending_relic_discovery_rounds}
            if offer["success"] else {"error": offer["error"]})
        return

    init_relic_pool(state)
    inventory = state._relic_pool_for(holder)
    acquired = []
    for _ in range(count):
        if (not state.relics_pool or state.relic_acquisition_locked(holder)
                or len(resource_keys(holder, relics=inventory)) >= holder.load_capacity):
            break
        picked = draw_relic_choices(state, dice, source)[0]
        state.relics_pool.remove(picked)
        inventory.append(picked)
        state.note_relic_gained(picked, holder=holder)
        mark_battle_relic(picked)
        acquired.append(picked.name)
    result["effects"].append({"type": "relic_discovery", "rounds": count,
                              "holder": holder.name, "acquired": acquired})
    result["trade_discovery"] = {"holder": holder.name, "acquired": acquired}


def clear_battle_relics(state: GameState) -> list[str]:
    """从物理容器销毁，避免按名字或按清场后的阵营查找遗物。"""
    containers = [items for _, items in held_relic_containers(state)]
    for entry in getattr(state, "delayed_monster_reentries", ()) or ():
        holder = entry["monster"]
        containers.extend((holder.relics, holder.consumables))
    cleared: dict[int, str] = {}
    for items in containers:
        temporary = {id(relic): relic.name for relic in items if "本场" in relic.tags}
        if temporary:
            cleared.update(temporary)
            items[:] = [relic for relic in items if id(relic) not in temporary]
    if state.pending_relic_source == "交易":
        state.pending_relic_choices.clear()
        state.pending_relic_source = ""
        state.pending_relic_discovery_rounds = 0
    return list(cleared.values())
