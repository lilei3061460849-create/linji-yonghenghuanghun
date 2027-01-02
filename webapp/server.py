#!/usr/bin/env python3
"""可玩网页界面：把引擎的开放世界接口包成 HTTP + 一张地图页面。

设计口径：
* 界面只是引擎的显示器与输入器，所有判定仍走 ``GameEngine.execute_action``；
* 玩家能做的事：在地图上走/等、与相邻单位交涉、向朋友/员工**建议**行为
  （是否照做由对方自己判定）、进入遭遇并打完整场战斗；
* 迷雾：只把 ``world_status`` 已公开的已知地形/可见单位发给浏览器，
  不把全地图数据提前泄漏给前端。

启动：``python3 webapp/server.py``（默认 127.0.0.1:8000，可用 HOST/PORT 覆盖；
默认只监听本机，因为界面无鉴权且单进程只有一个会话）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import traceback
from collections.abc import Callable
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# 同一目录下的 lab.py：既是 `python3 webapp/server.py` 的脚本入口，也是
# `from webapp import server` 的包入口，所以目录本身也要在搜索路径上。
WEBAPP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(WEBAPP_DIR))

from engine.api import GameEngine  # noqa: E402
from engine import world_time
from engine.models import Entity  # noqa: E402
from engine.world import WorldState  # noqa: E402
# 2026-11-03：这两个纯函数从 sim/ 搬到 engine/。webapp 是生产入口，不该依赖
# sim（一次性探针/实验脚本目录），否则"跑网页"就要带着整个模拟工具链。
from engine.monster_phase_submit import daowen_submission  # noqa: E402
from engine.settlement_choices import SettlementChoice, SettlementChooser, non_player_settlement_choice  # noqa: E402
import lab  # noqa: E402  自定义角色演武场（见 webapp/lab.py）
import character_sync  # noqa: E402  角色卡同步进 GitHub（见 webapp/character_sync.py）

# 默认只监听本机回环地址。界面没有鉴权、单进程只有一个会话（SESSION），
# 绑到 0.0.0.0 等于把"任何人都能覆盖并操作这一局"暴露给整个局域网/公网。
# 需要手机等同网设备访问时，显式设置 HOST=0.0.0.0，并自行承担风险（见 webapp/README.md）。
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))
INDEX_PATH = Path(__file__).resolve().parent / "index.html"
LAB_PATH = Path(__file__).resolve().parent / "lab.html"

SESSION: dict[str, Any] = {"engine": None, "log": [], "last_world": None,
                           "engine_shelf": {}, "settlement": None, "last_snapshot": None}
LOCK = threading.Lock()
SETTLEMENT_READY = threading.Condition(LOCK)

REGIONS = ("罪孽都市", "扭曲都市", "龙心谷", "乱葬岗")


# ---------------------------------------------------------------- 开局


def _new_engine(payload: dict[str, Any]) -> GameEngine:
    retired = {"speed_points", "speed_limit", "current_speed", "attack_count", "attack_power"}
    supplied_retired = sorted(retired.intersection(payload))
    if supplied_retired:
        raise ValueError(f"开局不接受已退役字段：{', '.join(supplied_retired)}")
    workdir = tempfile.mkdtemp(prefix="linji-play-")
    seed = payload.get("seed")
    engine = GameEngine(
        db_path=os.path.join(workdir, "rulings.db"),
        save_dir=os.path.join(workdir, "saves"),
        sealed_candidate_path=os.path.join(workdir, "sealed.json"),
        death_book_path=os.path.join(workdir, "death_book.md"),
        rng_seed=int(seed) if seed not in (None, "") else None,
        autosave=False,
    )
    name = str(payload.get("name") or "轮回者").strip()[:12] or "轮回者"
    blood = int(payload.get("blood_points", 11))
    mana = int(payload.get("mana_points", 6))
    region = payload.get("region") if payload.get("region") in REGIONS else "罪孽都市"

    def call(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        result = engine.execute_action(action, params or {})
        if not result.get("success"):
            raise RuntimeError(f"{action}失败：{result.get('error')}")
        return result

    setup = call("setup_attributes", {"name": name, "blood_points": blood,
                                      "mana_points": mana})
    relic_choices = setup["result"]["relic_choices"]
    call("choose_discovered_relic", {"relic_name": relic_choices[0]})
    if engine.state.resonance_core <= 0:
        call("setup_choose_resonance", {"resonance_type": payload.get("resonance") or "转换"})
    call("setup_choose_region", {"region": region})

    # 2026-11-04 用户裁定：开局不再凭空生成演示同伴。
    # 正式的朋友/员工一律走事件、雇佣与地图流程。

    width = int(payload.get("width", 21))
    height = int(payload.get("height", 21))
    call("world_initialize", {"width": width, "height": height})
    return engine


# ---------------------------------------------------------------- 快照


def _log(text: str) -> None:
    SESSION["log"].append(text)
    SESSION["log"] = SESSION["log"][-200:]


# ---------------------------------------------------------------- 存档架
# 「保存当前战斗并退出」——先存档再退出对局，之后随时读取
# 继续，不用重开战斗重调属性。引擎自带 save_game/load_game（state+随机源+战斗
# 运行态完整往返）；引擎实例暂存在进程内 shelf，同一会话内必可读回；
# 跨进程重启后，常规开局（save_dir=data/saves）仍可从磁盘读回。


def _safe_slot(name: Any) -> str:
    slot = str(name or "").strip()
    cleaned = "".join(ch for ch in slot if ch.isalnum() or ch in "-_ ·()（）")[:40]
    return cleaned


def _battle_saves() -> list[dict[str, Any]]:
    shelf: dict[str, GameEngine] = SESSION.get("engine_shelf") or {}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for slot, engine in shelf.items():
        seen.add(slot)
        state = engine.state
        out.append({
            "slot": slot, "source": "shelf",
            "phase": state.phase, "round": state.current_round,
            "battle": state.current_battle, "region": state.current_region,
            "player": (state.player.name if state.player else ""),
            "in_combat": state.phase == "in_combat",
        })
    saves_dir = Path("data/saves")
    if saves_dir.exists():
        for path in sorted(saves_dir.glob("save_*.json")):
            slot = path.stem[len("save_"):]
            if slot and slot not in seen:
                out.append({"slot": slot, "source": "file"})
    return out


def _battle_save(payload: dict[str, Any]) -> dict[str, Any]:
    engine: GameEngine | None = SESSION["engine"]
    if engine is None:
        return {"success": False, "error": "当前没有进行中的对局可保存"}
    slot = _safe_slot(payload.get("slot")) \
        or f"第{engine.state.current_battle}场·第{engine.state.current_round}回合"
    saved = engine.save_game(slot)
    if not saved.get("success"):
        return saved
    SESSION.setdefault("engine_shelf", {})[slot] = engine
    SESSION["engine"] = None
    _log(f"存档并退出：{slot}")
    return {"success": True, "slot": slot, "saves": _battle_saves(),
            "snapshot": _snapshot(None)}


def _battle_load(payload: dict[str, Any]) -> dict[str, Any]:
    slot = _safe_slot(payload.get("slot"))
    if not slot:
        return {"success": False, "error": "缺少存档名"}
    shelf: dict[str, GameEngine] = SESSION.get("engine_shelf") or {}
    engine = shelf.get(slot)
    if engine is not None:
        SESSION["engine"] = engine
        _log(f"读取存档：{slot}（本会话暂存）")
        return {"success": True, "slot": slot, "snapshot": _snapshot(engine)}
    # 跨进程：常规开局的存档落盘在 data/saves，用新引擎实例读回。
    from engine.api import GameEngine as _Engine
    engine = _Engine(db_path="data/dm_rulings.db", save_dir="data/saves",
                     autosave=False)
    loaded = engine.load_game(slot)
    if not loaded.get("success"):
        return loaded
    SESSION["engine"] = engine
    _log(f"读取存档：{slot}（磁盘）")
    return {"success": True, "slot": slot, "snapshot": _snapshot(engine)}


def _battle_save_delete(payload: dict[str, Any]) -> dict[str, Any]:
    slot = _safe_slot(payload.get("slot"))
    shelf: dict[str, GameEngine] = SESSION.setdefault("engine_shelf", {})
    engine = shelf.pop(slot, None)
    if engine is not None:
        try:
            os.remove(os.path.join(engine.save_dir, f"save_{slot}.json"))
        except OSError:
            pass
    else:
        path = Path("data/saves") / f"save_{slot}.json"
        try:
            path.unlink()
        except OSError:
            return {"success": False, "error": f"存档不存在：{slot}"}
    _log(f"删除存档：{slot}")
    return {"success": True, "saves": _battle_saves()}


def _player_view(engine: GameEngine) -> dict[str, Any] | None:
    player = engine.state.player
    if player is None:
        return None
    return {
        "name": player.name,
        "alive": bool(player.is_alive),
        "hp": player.current_hp,
        "hp_limit": player.blood_limit,
        "mana": player.current_mana,
        "mana_limit": player.mana_limit,
        "attribute_points": engine.state.attribute_points,
        "fake_attribute_points": engine.state.fake_attribute_points,
        "attribute_points": engine.state.attribute_points,
        "resonance_core": engine.state.resonance_core,
        "resonance_core_cap": max((relic.max_uses or 3 for relic in engine.state.relics
                                   if relic.name == "残韵核心"), default=3),
        "world_turns_lived": player.world_turns_lived,
        "units_per_day": world_time.UNITS_PER_DAY,
        "region": engine.state.current_region,
        "relics": [relic.name for relic in engine.state.relics],
        "daowen": list(player.dao_wen),
        "consumables": [{"name": item.name, "uses": item.current_uses,
                         "max_uses": item.max_uses} for item in engine.state.consumables],
    }


def _battle_view(engine: GameEngine) -> dict[str, Any] | None:
    state = engine.state
    if state.player is None or state.phase not in {"battle_start", "in_combat", "battle_end"}:
        return None
    player_side = ([state.player] + list(state.friends) + list(state.employees)
                   + list(state.temp_friends))
    refs = engine.combat._combat_entity_refs()
    ref_by_id = {id(entity): ref for ref, entity in refs.items()}
    sides = []
    for entity in player_side + list(state.enemies):
        if entity is None:
            continue
        sides.append({
            "ref": ref_by_id.get(id(entity)),
            "name": entity.name,
            "side": "player" if entity in player_side else "enemy",
            # 阵营自选后界面上要看得见谁是什么阵营。
            "faction": "轮回者" if entity.entity_type == "轮回者" else entity.entity_type,
            "hp": entity.current_hp,
            "hp_limit": entity.blood_limit,
            "alive": bool(entity.is_alive and not entity.is_departed),
            "actions_used": entity.actions_used_this_round,
            "action_budget": engine._action_budget_of(entity),
            # 协力施法填空位时要按角色列道纹；只给名字列表，条文走索引接口。
            "daowen": sorted(getattr(entity, "dao_wen", {}).keys()),
            # 状态层（含【脆弱】这种「下次失去生命重复X次」次数型状态）必须看得见，
            # 否则玩家没法知道还有几层、什么时候会被翻倍结算。
            "statuses": [
                {"name": status.name, "value": status.value,
                 "rounds": status.remaining_rounds}
                for status in getattr(entity, "status_effects", []) or []
                if not getattr(status, "is_expired", False)
            ],
            "actions_left": max(0, engine._action_budget_of(entity)
                                - entity.actions_used_this_round),
        })
    view: dict[str, Any] = {
        "round": state.current_round,
        "subphase": state.combat_subphase,
        "turn_side": state.turn_side or "player_side",
        # 单人排队：当前持有出手权的那一人。
        "current_ref": (ref_by_id.get(id(engine.combat.current_actor()))
                        if engine.combat.queue_active() else None),
        # 回始前 turn_side 只是占位值（引擎在 round_start 才按先手规则定方），
        # 界面据此把「当前行动方」写成未定，别让人以为默认 A 先手。
        "round_started": state.combat_subphase != "await_round_start",
        "manual_both": bool(state.event_modifiers.get("lab_manual_both")),
        # 演武场「直接对战」没有地图：界面据此隐藏地图卡，结算按钮也不再写「回到地图」。
        "direct": bool(state.event_modifiers.get("lab_direct")),
        "monster_pending": bool(state.pending_monster_phase),
        "combatants": sides,
        "actions_used": state.player.actions_used_this_round,
        "action_budget": engine._action_budget_of(state.player),
        "actions_left": max(0, engine._action_budget_of(state.player)
                            - state.player.actions_used_this_round),
        "enemies_alive": sum(1 for entity in state.enemies
                             if entity.is_alive and not entity.is_departed),
        "peaceful": state.phase == "battle_end",
    }
    if state.world_encounter_id:
        view["world_encounter_id"] = state.world_encounter_id
    # 协力施法（）：把未发动的协力法术摊平成界面好渲染的视图。
    # 槽位按引擎的深度优先顺序编号（if 分支的格子也连续编号），与 fill_spell.slot 对齐。
    from engine.handlers.coop_spell import _coop_flat_slots
    coop = []
    for spell in getattr(state, "open_spells", []):
        if spell.get("status") != "open":
            continue
        flat = _coop_flat_slots(spell.get("slots") or [])
        fills = spell.get("fills") or {}
        coop.append({
            "spell_id": spell["id"],
            "name": spell.get("name") or "协力法术",
            "caster_ref": spell.get("caster_ref"),
            "caster_name": spell.get("caster_name"),
            "cast_target": spell.get("cast_target_name") or None,
            "round": spell.get("round"),
            "slots": [{"slot": index} for index in range(len(flat))],
            "empty": [index for index in range(len(flat)) if str(index) not in fills],
            "fills": [
                {"slot": int(key), "daowen": fill.get("daowen_name"), "x": fill.get("x"),
                 "mode": fill.get("target_mode"),
                 "target": fill.get("target_name") or None,
                 "by": fill.get("filled_by_name"), "by_ref": fill.get("filled_by")}
                for key, fill in sorted(((int(k), v) for k, v in fills.items()))
            ],
        })
    view["coop_spells"] = coop
    return view


def _world_view(engine: GameEngine) -> dict[str, Any] | None:
    if not engine.state.world_state:
        return None
    status = engine.execute_action("world_status", {})
    if not status.get("success"):
        # 事件待结算时引擎会拒绝一切非 resolve_event 行动（含 world_status）。
        # 这时沿用上一帧地图：位置不会变，玩家只是在等事件选项。
        cached = SESSION.get("last_world")
        if cached:
            stale = dict(cached)
            stale["stale"] = True
            stale["blocked"] = status.get("error")
            return stale
        return None
    result = status["result"]
    if "self" not in result:
        # 最终生存阶段已结算：world_status 只返回胜者，不再有“自己”。
        # 用上一帧地图补齐画面，并明确标记这一局已经结束。
        merged = dict(SESSION.get("last_world") or {})
        merged.update(result)
        merged["ended"] = True
        SESSION["last_world"] = merged
        return merged
    vision = engine.execute_action("world_vision", {})
    if vision.get("success"):
        result["visible_cells"] = vision["result"].get("visible_cells", [])
        result["reported_sightings"] = vision["result"].get("reported_sightings", [])
    world = WorldState.from_dict(engine.state.world_state)
    result["facts"] = [
        {"world_turn": event.get("world_turn"), "type": event.get("type"),
         "details": event.get("details", {})}
        for event in world.event_log[-18:]
    ]
    SESSION["last_world"] = result
    result["encounter_for_player"] = next(
        ({"encounter_id": enc.encounter_id, "participants": list(enc.participants),
          "location": list(enc.location), "final_duel": enc.final_duel}
         for enc in world.encounters.values()
         if enc.active and result["self"]["actor_id"] in enc.participants),
        None)
    return result


def _event_view(engine: GameEngine, actions: dict[str, Any]) -> dict[str, Any] | None:
    if engine.event_pool.current is None:
        return None
    event = engine.event_pool.events[engine.event_pool.current]
    options = []
    for action in actions.get("actions", []):
        if action.get("action_type") != "resolve_event":
            continue
        schema = action.get("params_schema", {})
        fields = [{"key": key,
                   "hint": value if isinstance(value, (str, list, dict, int, float))
                   else str(value)}
                  for key, value in schema.items() if key not in {"event", "option_id"}]
        options.append({"option_id": schema.get("option_id"),
                        "text": action.get("option", ""),
                        "fields": fields})
    return {"name": engine.event_pool.current, "desc": event.get("desc", ""),
            "options": options,
            "queued": len(engine.state.pending_event_queue)}


def _derivative_view(engine: GameEngine, actions: dict[str, Any]) -> dict[str, Any] | None:
    """局内【衍生】：0 出手行动，界面必须能发起、领取、刷新、放弃。

    衍生是战斗内独立行动（不占出手、不结束回合、不耗精力）。
    引擎侧 action／pending 都已齐备，这里只把它摊平成界面好渲染的一份视图：
    可用的母本、缺什么代价、待领取的三个选项（含《全道纹索引》原文）。
    """
    from engine import derivatives as derivative_rules
    from engine.daowen_text import daowen_effects

    state = engine.state
    player = state.player
    if player is None or state.phase != "in_combat":
        return None
    parents = [name for name in derivative_rules.known_parents() if name in player.dao_wen]
    pending = list(getattr(state, "pending_derivative_choices", []) or [])
    spec = next((a for a in actions.get("actions", [])
                 if a.get("action_type") == "derive_daowen"), None)
    effects = daowen_effects()
    blockers: list[str] = []
    if not parents:
        blockers.append("还没有母本道纹（杀伐／透支／再生）")
    if state.resonance_core < derivative_rules.DERIVE_CORE_COST:
        blockers.append(f"残韵核心耐久不足（需{derivative_rules.DERIVE_CORE_COST}，现有{state.resonance_core}）")
    if state.attribute_points < derivative_rules.DERIVE_ATTRIBUTE_COST:
        blockers.append(f"属性点不足（需{derivative_rules.DERIVE_ATTRIBUTE_COST}，现有{state.attribute_points}）")
    pages_left = player.daowen_capacity - len(player.dao_wen)
    if pages_left <= 0:
        blockers.append("没有空余死者之页")
    if pending:
        blockers.append("还有一次衍生发现没处理（先领取、刷新或放弃）")
    if spec is not None and spec.get("available") is False and not blockers:
        blockers.append("当前不可发起衍生")
    return {
        "parents": parents,
        "available": bool(spec and spec.get("available")),
        "blockers": blockers,
        "pending": ({"parent": getattr(state, "pending_derivative_parent", ""),
                     "recipient": getattr(state, "pending_derivative_recipient", ""),
                     "choices": [{"name": name, "effect": effects.get(name, "")}
                                 for name in pending]}
                    if pending else None),
        "cost": "残韵核心耐久1 ＋ 属性点2",
        "refresh_cost": "属性点2",
        "resonance_core": state.resonance_core,
        "attribute_points": state.attribute_points,
        "pages_left": pages_left,
        "refresh_affordable": state.attribute_points >= derivative_rules.REFRESH_ATTRIBUTE_COST,
    }


def _cycle_view(engine: GameEngine) -> dict[str, Any]:
    """撤离/轮回链路的界面数据（返工单 #181-1）。

    把「领终音法器（含初拥之夜）→ 选下一个地区（无尽开关）→ 生成地图 →
    结束本次轮回」所需的全部选项一次性给前端，页面不需要任何高级指令。
    """
    state = engine.state
    actions = engine.get_available_actions().get("actions", [])
    action_types = {a.get("action_type") or a.get("type") for a in actions}
    region = str(state.pending_terminal_region or "")
    options = engine.TERMINAL_ARTIFACTS.get(region, []) if region else []
    embrace = engine.FIRST_EMBRACE_OPTIONS
    evacuated = list(getattr(state, "evacuated_regions_this_cycle", []) or [])
    return {
        "pending_terminal_region": region,
        "terminal_options": [{"index": i + 1, "name": name, "effect": effect}
                             for i, (name, effect) in enumerate(options)],
        "pending_first_embrace": bool(state.pending_first_embrace),
        "first_embrace_options": [{"index": key, "name": embrace[key][0],
                                   "effect": embrace[key][1]}
                                  for key in sorted(embrace)],
        "evacuated_regions_this_cycle": evacuated,
        "endless_available": len(evacuated) >= 3,
        "endless_mode": bool(state.endless_mode),
        "region_choices": next((a.get("params_schema", {}).get("region") or []
                                for a in actions
                                if (a.get("action_type") or a.get("type")) == "setup_choose_region"),
                               []),
        "can_choose_region": "setup_choose_region" in action_types,
        "can_initialize_world": "world_initialize" in action_types,
        "can_end_cycle": "end_current_cycle" in action_types,
    }


def _snapshot(engine: GameEngine | None) -> dict[str, Any]:
    if engine is None:
        SESSION["last_snapshot"] = None
        return {"started": False, "log": []}
    actions = engine.get_available_actions()
    snapshot = {
        "started": True,
        "phase": engine.state.phase,
        "player": _player_view(engine),
        "world": _world_view(engine),
        "battle": _battle_view(engine),
        "event": _event_view(engine, actions),
        "derivative": _derivative_view(engine, actions),
        "cycle": _cycle_view(engine),
        "actions": actions,
        "manual_both": bool(
            engine.state.event_modifiers.get("lab_manual_both")),
        "direct": bool(engine.state.event_modifiers.get("lab_direct")),
        "log": SESSION["log"][-80:],
    }
    if engine is SESSION["engine"]:
        # Keep the last public frame for refresh while an action is waiting.
        # Do not call world_status/world_vision a second time before each action.
        SESSION["last_snapshot"] = (engine, deepcopy(snapshot))
    return snapshot


# ---------------------------------------------------------------- 动作


def _describe(action: str, params: dict[str, Any], result: dict[str, Any]) -> str:
    if not result.get("success"):
        return f"✗ {action}：{result.get('error')}"
    payload = result.get("result") or {}
    if action == "world_move":
        return f"移动到 ({params.get('x')}, {params.get('y')})"
    if action == "world_wait":
        return f"等待 {params.get('turns', 1)} 回合"
    if action == "world_suggest_ally":
        verdict = "接受了" if payload.get("accepted") else "拒绝了"
        return (f"建议{payload.get('target')}「{payload.get('suggestion')}」→ "
                f"它{verdict}（采纳率 {payload.get('chance_percent')}%，"
                f"当前行为 {payload.get('behavior')}）")
    if action == "world_interact":
        return (f"与{payload.get('target')}交涉：{payload.get('choice')} → "
                f"{json.dumps(payload, ensure_ascii=False)[:200]}")
    if action == "world_initialize":
        return "开放世界已就绪"
    if action == "battle_start":
        return "战斗开始"
    if action == "resolve_monster_phase":
        return f"敌方阶段结算完毕：玩家 HP {payload.get('player_hp')}"
    if action == "round_end":
        return "本回合结算完毕"
    if action == "resolve_event":
        return "事件已结算"
    if action == "battle_end":
        return "战斗结束，回到地图"
    return f"{action} 完成"


def _execute(action: str, params: dict[str, Any]) -> dict[str, Any]:
    engine: GameEngine | None = SESSION["engine"]
    if engine is None:
        return {"success": False, "error": "还没有开局"}
    result = engine.execute_action(action, params or {})
    _log(_describe(action, params or {}, result))
    return result


def _monster_choices(actors: list[dict]) -> list[dict]:
    """把准备快照转成只包含道纹行动的合法提交。"""
    choices = []
    for actor in actors:
        options = actor.get("daowen_options") or []
        if not options:
            continue
        choices.append({"actor_ref": actor["actor_ref"],
                        "daowen": daowen_submission(options[0])})
    return choices


def _manual_monster_choices(engine: GameEngine, actors: list[dict],
                           params: dict[str, Any]) -> list[dict]:
    """推演模式：把**用户点选**翻译成 resolve_monster_phase 的合法提交。

    与 `_monster_choices`（AI 口径）并列，不做任何启发式：2026-12-09 攻击流程
    删除后，怪物侧唯一行动是发动道纹（直伤只经【阴阳】）——道纹必须落在
    prepare 给出的合法选项里，否则报错让用户重选（不替用户挑）。
    """
    choices: list[dict] = []
    for actor in actors:
        name = actor.get("monster") or actor["actor_ref"]
        daowen_name = str(params.get("daowen_name") or "")
        option = next((o for o in (actor.get("daowen_options") or [])
                       if o.get("name") == daowen_name), None)
        if option is None:
            available = "、".join(
                str(o.get("name") or "") for o in actor.get("daowen_options") or []) or "无"
            raise ValueError(
                f"{name}当前没有可用的道纹【{daowen_name}】"
                f"（残韵/代价不足或不在选项中；可选：{available}）")
        target_ref = str(params.get("target_ref") or "") or None
        if option.get("requires_target"):
            legal_refs = {str(t.get("ref")) for t in option.get("target_options") or []}
            if target_ref not in legal_refs:
                target_ref = None  # daowen_submission 回落到首个合法目标
        choices.append({"actor_ref": actor["actor_ref"],
                        "daowen": daowen_submission(
                            option, target_ref=target_ref)})
    return choices


def _ui_monster_prepare() -> dict[str, Any]:
    """推演模式：把敌方这一个真实行动的可选项交给前端，由用户点选。"""
    engine: GameEngine = SESSION["engine"]
    pending = engine.state.pending_monster_phase
    if pending:
        options = dict(pending["options"])
        options["token"] = pending.get("token")
        return {"success": True, "result": options}
    prepared = engine.execute_action("prepare_monster_phase", {})
    if not prepared.get("success"):
        _log(f"✗ 准备敌方行动：{prepared.get('error')}")
        return prepared
    result = prepared.get("result") or {}
    if not result.get("actors"):
        return {"success": True, "result": {"token": None, "actors": [],
                                            "skipped": True,
                                            "note": "敌方没有合法行动，可直接结束其回合"}}
    return {"success": True, "result": result}


def _ui_end_side(params: dict[str, Any]) -> dict[str, Any]:
    """推演模式：结束当前方的回合，保留并跨回合累积未消耗的出手（引擎【跳过】）。

    如果用户先点了「准备 B 方行动」又改主意，pending 快照会挡住 skip，
    所以这里先回滚 pending 再跳过（用户点的是界面按钮，不是 AI 重提）。
    """
    engine: GameEngine = SESSION["engine"]
    if engine.state.pending_monster_phase:
        engine._roll_back_monster_phase_pending()
    result = engine.execute_action("skip", {"actor_ref": params.get("actor_ref") or ""})
    _log(_describe("skip", params, result))
    return result


def _ui_monster_phase(params: dict[str, Any]) -> dict[str, Any]:
    engine: GameEngine = SESSION["engine"]
    # 上一次提交被拒时引擎保留 pending 与同一个 token：直接复用快照重交，
    # 而不是再 prepare（那会报"子阶段不符"并把玩家卡死）。
    pending = engine.state.pending_monster_phase
    if pending:
        actors = pending["options"]["actors"]
        token = pending["token"]
    else:
        prepared = engine.execute_action("prepare_monster_phase", {})
        if not prepared.get("success"):
            _log(f"✗ 敌方阶段：{prepared.get('error')}")
            return prepared
        actors = prepared["result"]["actors"]
        token = prepared["result"]["token"]
    if engine.state.event_modifiers.get("lab_manual_both") and params.get("manual"):
        try:
            choices = _manual_monster_choices(engine, actors, params)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
    else:
        choices = _monster_choices(actors)
    result = engine.execute_action("resolve_monster_phase",
                                   {"token": token, "choices": choices})

    _log(_describe("resolve_monster_phase", params, result))
    return result


def _start(payload: dict[str, Any]) -> dict[str, Any]:
    engine = _new_engine(payload)
    SESSION["engine"] = engine
    SESSION["log"] = []
    SESSION["last_world"] = None
    _log(f"开局：{engine.state.player.name} · {engine.state.current_region}")
    return _snapshot(engine)


def _install(prepared: dict[str, Any]) -> dict[str, Any]:
    """把演武场/对战生成好的引擎装进当前会话，返回响应体。"""
    SESSION["engine"] = prepared["engine"]
    SESSION["log"] = []
    SESSION["last_world"] = None
    for note in prepared["notes"]:
        _log(note)
    return {"success": True, "notes": prepared["notes"],
            "snapshot": _snapshot(SESSION["engine"])}


# ---------------------------------------------------------------- 控制台（调试）

# 控制台只改「数值面板」字段：不碰道纹/状态/pending 等结构化对象，
# 避免把引擎内部结构改坏。直接赋值绕过一切规则结算与代价——这是调试工具，
# 不是规则入口；界面上必须明示。
_DEBUG_ENTITY_INT_FIELDS = (
    "blood_limit", "current_hp", "mana_limit", "current_mana",
    "actions_used_this_round",
    "shield", "attribute_points", "fake_attribute_points",
)
_DEBUG_ENTITY_BOOL_FIELDS = ("is_alive", "is_departed")
_DEBUG_GLOBAL_INT_FIELDS = (
    "current_round", "current_battle", "attribute_points", "fake_attribute_points",
)


def _debug_entity_pairs(engine: GameEngine) -> list[tuple[str, Entity]]:
    """控制台实体清单：引用口径与战斗 refs 一致（player:0 / enemy:i …），
    但**包含已死亡/已离场单位**，否则复活、改死者数值都无从下手。"""
    state = engine.state
    pairs: list[tuple[str, Entity]] = []
    groups = [("player", [state.player] if state.player else []),
              ("friend", list(state.friends)),
              ("employee", list(state.employees)),
              ("temp_friend", list(state.temp_friends)),
              ("enemy", list(state.enemies))]
    for prefix, entities in groups:
        for index, entity in enumerate(entities):
            if entity is not None:
                pairs.append((f"{prefix}:{index}", entity))
    return pairs


def _debug_state(engine: GameEngine) -> dict[str, Any]:
    """控制台读数：全局变量 + 双方全部单位的可调字段当前值。"""
    state = engine.state
    entities = []
    for ref, entity in _debug_entity_pairs(engine):
        entities.append({
            "ref": ref,
            "name": entity.name,
            "type": entity.entity_type,
            "side": "player" if state.on_player_side(entity) else "enemy",
            "alive": bool(entity.is_alive),
            "departed": bool(entity.is_departed),
            **{field: int(getattr(entity, field, 0))
               for field in _DEBUG_ENTITY_INT_FIELDS},
            "daowen": list(entity.dao_wen),
        })
    return {
        "global": {
            "phase": state.phase,
            "combat_subphase": state.combat_subphase,
            "turn_side": state.turn_side or "",
            **{field: int(getattr(state, field, 0))
               for field in _DEBUG_GLOBAL_INT_FIELDS},
        },
        "entities": entities,
    }


def _debug_set(payload: dict[str, Any]) -> dict[str, Any]:
    """控制台写操作：直接改引擎状态，绕过规则结算（仅供调试）。

    payload: {"global": {字段: 值}, "entity_ref": "enemy:0", "fields": {字段: 值}}
    未知字段直接忽略并在返回里说明，不静默吞掉。
    """
    engine: GameEngine | None = SESSION["engine"]
    if engine is None:
        return {"success": False, "error": "还没有开局"}
    state = engine.state
    applied: list[str] = []
    ignored: list[str] = []
    for key, value in (payload.get("global") or {}).items():
        if key not in _DEBUG_GLOBAL_INT_FIELDS:
            ignored.append(f"全局.{key}")
            continue
        setattr(state, key, int(value))
        applied.append(f"全局.{key}={int(value)}")
    ref = str(payload.get("entity_ref") or "")
    fields = payload.get("fields") or {}
    if ref:
        entity = next((e for r, e in _debug_entity_pairs(engine) if r == ref), None)
        if entity is None:
            return {"success": False, "error": f"找不到单位引用 {ref}",
                    "applied": applied, "ignored": ignored}
        for key, value in fields.items():
            if key in _DEBUG_ENTITY_INT_FIELDS:
                setattr(entity, key, int(value))
                applied.append(f"{entity.name}.{key}={int(value)}")
            elif key in _DEBUG_ENTITY_BOOL_FIELDS:
                setattr(entity, key, bool(value))
                applied.append(f"{entity.name}.{key}={bool(value)}")
            else:
                ignored.append(f"{entity.name}.{key}")
    if applied:
        _log("控制台改动：" + "；".join(applied))
    return {"success": True, "applied": applied, "ignored": ignored,
            "state": _debug_state(engine)}


# ---------------------------------------------------------------- HTTP


# 这些 HTTP 入口可能正式结算伤害（包括回始／回终法术、地图或敌方行动）。
_PLAY_ROUTES: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "/api/action": lambda p: _execute(p["action"], p.get("params") or {}),
    "/api/ui_end_side": _ui_end_side,
    "/api/ui_monster_prepare": lambda _p: _ui_monster_prepare(),
    "/api/ui_monster_phase": _ui_monster_phase,
}
_LAB_START_ROUTES = {"/api/lab/start": lab.start, "/api/lab/duel": lab.duel}
_SETTLEMENT_BUSY = "有一笔结算等待答复，请回到游戏页完成该选择"


class _SettlementRun:
    """Keep one real execute_action stack alive across HTTP requests.

    All fields are protected by LOCK. Only an actual player choice releases that
    lock inside the engine; other requests cannot read or mutate a partial turn.
    """

    def __init__(self, path: str, payload: dict[str, Any]):
        self.engine: GameEngine | None = None
        self.previous_chooser: SettlementChooser | None = None
        self.path = path
        self.payload = payload
        cached = SESSION.get("last_snapshot")
        self.before = (cached[1] if cached is not None and cached[0] is SESSION["engine"]
                       else {"started": False, "log": []})
        self.prompt: dict[str, Any] | None = None
        self.answer: str | None = None
        self.response: tuple[dict[str, Any], int] | None = None
        self.player_decisions: list[str] = []

    def _attach(self, engine: GameEngine) -> None:
        self.engine = engine
        self.previous_chooser = engine.combat._settlement_chooser
        engine.set_settlement_chooser(self._choose)

    def _choose(self, request: SettlementChoice) -> str | None:
        assert self.engine is not None
        player = self.engine.state.player
        player_id = player.runtime_id if player else None
        if request.key != "damage_redirect" or request.holder_id != player_id:
            return non_player_settlement_choice(request, player_id=player_id)
        self.prompt = {"id": uuid4().hex, "key": request.key, "holder": request.holder_name,
                       "question": request.question, "options": request.options,
                       "context": dict(request.context)}
        SETTLEMENT_READY.notify_all()
        # No timeout, close-button, or dropped connection counts as a decision.
        SETTLEMENT_READY.wait_for(lambda: self.answer is not None)
        answer, self.answer = self.answer, None
        self.player_decisions.append("万钧印：已选择" + ("用" if answer == "use" else "不用"))
        return answer

    def _perform(self) -> tuple[dict[str, Any], int]:
        if starter := _LAB_START_ROUTES.get(self.path):
            # A sealed opponent may deal damage at battle_start, before the
            # new arena engine replaces the current public session.
            try:
                prepared = starter(self.payload, on_engine=self._attach)
            except ValueError as exc:
                return {"success": False, "error": str(exc), "settlement_complete": bool(self.player_decisions)}, 400
            prepared["notes"].extend(self.player_decisions)
            return _install(prepared), 200

        engine = SESSION["engine"]
        if engine is None:
            error = {"success": False, "error": "还没有开局"}
            return {**error, "result": error, "snapshot": _snapshot(None)}, 200
        self._attach(engine)
        result = _PLAY_ROUTES[self.path](self.payload)
        if result.get("success"):
            for note in self.player_decisions:
                _log(note)
        body = {"success": bool(result.get("success")), "result": result, "snapshot": _snapshot(engine)}
        if self.path == "/api/ui_monster_prepare":
            body.update(error=result.get("error"), prepare=result.get("result"))
        return body, 200

    def _run(self) -> None:
        with LOCK:
            try:
                self.response = self._perform()
            except Exception as exc:
                traceback.print_exc()
                self.response = {"success": False, "error": f"{type(exc).__name__}: {exc}"}, 500
            finally:
                if self.engine is not None:
                    self.engine.set_settlement_chooser(self.previous_chooser)
                SESSION["settlement"] = None
                SETTLEMENT_READY.notify_all()

    def _wait(self) -> tuple[dict[str, Any], int]:
        SETTLEMENT_READY.wait_for(lambda: self.prompt is not None or self.response is not None)
        if self.response is not None:
            return self.response
        return {"success": True, "settlement_choice": self.prompt}, 200

    def start(self) -> tuple[dict[str, Any], int]:
        worker = threading.Thread(target=self._run, name="play-settlement", daemon=True)
        SESSION["settlement"] = self
        try:
            worker.start()
        except Exception:
            SESSION["settlement"] = None
            raise
        return self._wait()

    def submit(self, payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
        prompt = self.prompt
        if prompt is None or payload.get("id") != prompt["id"]:
            return {"success": False, "error": "这项结算选择已经失效",
                    "settlement_choice": prompt}, 409
        if (answer := payload.get("answer")) not in prompt["options"]:
            return {"success": False, "error": "答案不在结算候选中"}, 400
        self.prompt = None
        self.answer = answer
        SETTLEMENT_READY.notify_all()
        return self._wait()


class Handler(BaseHTTPRequestHandler):
    server_version = "LinjiPlay/1.0"

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # 预览面板可能以跨源 iframe 嵌入：公开只读的单会话演示，允许任意源。
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload: dict[str, Any], status: int = 200) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_OPTIONS(self) -> None:  # noqa: N802
        """预检请求直接放行。

        页面用同源 fetch，本来不该有预检；但预览网关/某些移动端浏览器会先
        发 OPTIONS 探路，BaseHTTPRequestHandler 默认回 501，容易被中间层
        显示成错误页。这里统一回 204。
        """
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path in {"/", "/index.html"}:
            self._send(200, INDEX_PATH.read_bytes(), "text/html; charset=utf-8")
            return
        if path in {"/lab", "/lab.html"}:
            if not LAB_PATH.exists():
                self._send(404, "lab.html 不存在".encode("utf-8"), "text/plain; charset=utf-8")
                return
            self._send(200, LAB_PATH.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/api/lab/options":
            with LOCK:
                self._json({"success": True, "options": lab.options()})
            return
        if path == "/api/lab/characters":
            with LOCK:
                self._json({"success": True, "characters": lab.list_sheets(),
                            "sync": character_sync.status()})
            return
        if path == "/api/lab/sync":
            with LOCK:
                self._json({"success": True, "sync": character_sync.status()})
            return
        if path == "/api/snapshot":
            with LOCK:
                run = SESSION["settlement"]
                if run is None:
                    self._json(_snapshot(SESSION["engine"]))
                else:
                    data, _ = run._wait()
                    if prompt := data.get("settlement_choice"):
                        self._json({**run.before, "settlement_choice": prompt})
                    else:
                        self._json(data.get("snapshot", run.before))
            return
        if path == "/api/battle/saves":
            with LOCK:
                if SESSION["settlement"] is not None:
                    self._json({"success": False, "error": _SETTLEMENT_BUSY}, 409)
                else:
                    self._json({"success": True, "saves": _battle_saves()})
            return
        if path == "/api/debug/state":
            with LOCK:
                engine = SESSION["engine"]
                if SESSION["settlement"] is not None:
                    self._json({"success": False, "error": _SETTLEMENT_BUSY}, 409)
                elif engine is None:
                    self._json({"success": False, "error": "还没有开局"})
                else:
                    self._json({"success": True, **_debug_state(engine)})
            return
        self._send(404, b"not found", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json({"success": False, "error": "请求体不是合法JSON"}, 400)
            return
        if not isinstance(payload, dict):
            self._json({"success": False, "error": "请求体须为对象"}, 400)
            return
        try:
            with LOCK:
                run = SESSION["settlement"]
                if path == "/api/settlement_choice":
                    if run is None:
                        self._json({"success": False, "error": "没有待答复的结算选择"}, 409)
                    else:
                        self._json(*run.submit(payload))
                elif run is not None:
                    self._json({"success": False, "error": _SETTLEMENT_BUSY,
                                "result": {"error": _SETTLEMENT_BUSY}}, 409)
                elif path == "/api/new":
                    self._json({"success": True, "snapshot": _start(payload)})
                elif path == "/api/lab/roll":
                    try:
                        rolled = lab.roll_limits(payload)
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    self._json({"success": True, **rolled})
                elif path == "/api/lab/characters/save":
                    try:
                        record = lab.save_sheet(payload.get("character") or payload)
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    self._json({"success": True, "character": record,
                                "characters": lab.list_sheets(),
                                "sync": character_sync.status()})
                elif path == "/api/lab/characters/delete":
                    try:
                        removed = lab.delete_sheet(str(payload.get("id") or ""))
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    self._json({"success": removed,
                                "error": None if removed else "角色卡不存在",
                                "characters": lab.list_sheets(),
                                "sync": character_sync.status()})
                elif path == "/api/lab/seal/get":
                    try:
                        seal = lab.get_seal_motherboard(str(payload.get("id") or ""))
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    self._json({"success": True, "seal": seal})
                elif path == "/api/lab/seal/save":
                    try:
                        seal = lab.save_seal_motherboard(
                            str(payload.get("id") or ""), payload.get("snapshot") or {})
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    self._json({"success": True, "seal": seal,
                                "characters": lab.list_sheets(),
                                "sync": character_sync.status()})
                elif path == "/api/lab/seal/delete":
                    removed = lab.delete_seal_motherboard(str(payload.get("id") or ""))
                    self._json({"success": removed,
                                "error": None if removed else "封存母板不存在",
                                "characters": lab.list_sheets(),
                                "sync": character_sync.status()})
                elif path == "/api/lab/sync":
                    self._json({"success": True,
                                "sync": character_sync.sync("手动同步"),
                                "characters": lab.list_sheets()})
                elif path in _PLAY_ROUTES or path in _LAB_START_ROUTES:
                    action = payload.get("action")
                    if path == "/api/action" and (not isinstance(action, str) or not action):
                        self._json({"success": False, "error": "缺少action"}, 400)
                        return
                    self._json(*_SettlementRun(path, payload).start())
                elif path == "/api/debug/set":
                    result = _debug_set(payload)
                    self._json({**result,
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/battle/save":
                    result = _battle_save(payload)
                    self._json(result)
                elif path == "/api/battle/load":
                    result = _battle_load(payload)
                    self._json(result)
                elif path == "/api/battle/save/delete":
                    result = _battle_save_delete(payload)
                    self._json(result)
                else:
                    self._json({"success": False, "error": "未知接口"}, 404)
        except Exception as exc:  # 引擎异常也要回到前端，而不是留一个空响应
            traceback.print_exc()
            self._json({"success": False, "error": f"{type(exc).__name__}: {exc}"}, 500)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[play] " + fmt % args + "\n")


def main() -> None:
    if not INDEX_PATH.exists():
        raise SystemExit(f"找不到界面文件：{INDEX_PATH}")
    if not LAB_PATH.exists():
        raise SystemExit(f"找不到演武场界面文件：{LAB_PATH}")
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"可玩界面已启动：http://{HOST}:{PORT}/  （Ctrl+C 停止）", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
