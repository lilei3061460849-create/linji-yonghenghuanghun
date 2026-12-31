"""发现候选和局内临时遗物：同一库存，领取者是实际发动者。"""
from __future__ import annotations

from .death_pages import resource_keys
from .models import GameState, Relic, held_relic_containers


def init_relic_pool(state: GameState, definitions=None) -> None:
    if state.relic_pool_initialized:
        return
    if definitions is None:
        # 独立战斗（无 API 实例）首次需要时同样读取唯一的正式定义。
        from .api import GameEngine
        definitions = GameEngine.RELIC_DEFS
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
