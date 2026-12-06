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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# 同一目录下的 lab.py：既是 `python3 webapp/server.py` 的脚本入口，也是
# `from webapp import server` 的包入口，所以目录本身也要在搜索路径上。
WEBAPP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(WEBAPP_DIR))

from engine.api import GameEngine  # noqa: E402
from engine.models import Entity  # noqa: E402
from engine.world import WorldState  # noqa: E402
# 2026-11-03：这两个纯函数从 sim/ 搬到 engine/。webapp 是生产入口，不该依赖
# sim（一次性探针/实验脚本目录），否则"跑网页"就要带着整个模拟工具链。
from engine.monster_phase_submit import (  # noqa: E402
    daowen_submission,
    decline_reaction_spell_choices,
)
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
                           "engine_shelf": {}}
LOCK = threading.Lock()

REGIONS = ("罪孽都市", "扭曲都市", "龙心谷", "乱葬岗")


# ---------------------------------------------------------------- 开局


def _new_engine(payload: dict[str, Any]) -> GameEngine:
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
    speed = int(payload.get("speed_points", 8))
    mana = int(payload.get("mana_points", 6))
    region = payload.get("region") if payload.get("region") in REGIONS else "罪孽都市"

    def call(action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        result = engine.execute_action(action, params or {})
        if not result.get("success"):
            raise RuntimeError(f"{action}失败：{result.get('error')}")
        return result

    setup = call("setup_attributes", {"name": name, "blood_points": blood,
                                      "speed_points": speed, "mana_points": mana})
    relic_choices = setup["result"]["relic_choices"]
    call("choose_discovered_relic", {"relic_name": relic_choices[0]})
    if engine.state.pending_initial_daowen_choices:
        call("setup_choose_initial_daowen",
             {"daowen_name": engine.state.pending_initial_daowen_choices[0]})
    if not engine.state.resonance:
        call("setup_choose_resonance", {"resonance_type": payload.get("resonance") or "转换"})
    call("setup_choose_region", {"region": region})

    # 2026-11-04 用户裁定：删掉"开局送演示同伴"。旧实现会凭空塞一个
    # entity_type="朋友" 的实体，并自己定攻次/攻力（speed//3、mana//2），
    # 与玩家口径（攻次=速、攻力=法）不一致，等于给网页版另开一套数值。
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
# 继续，不用重开战斗重调三维。引擎自带 save_game/load_game（state+随机源+战斗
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
        "speed": player.current_speed,
        "speed_limit": player.speed_limit,
        # 轮回者口径：攻次＝当前速度、攻力＝当前法力（面板字段只是占位）；
        # 界面必须显示实际生效值，否则演武场自定义出来的角色会显示成 0/0。
        "attack_count": player.effective_attack_count(),
        "attack_power": player.effective_attack_power(),
        "shards": engine.state.shards,
        "fake_shards": engine.state.fake_shards,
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
            "attack_count": entity.effective_attack_count(),
            "attack_power": entity.effective_attack_power(),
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
        "duel_turn": state.duel_turn or "player_side",
        # 回始前 duel_turn 只是占位值（引擎在 round_start 才按先手规则定方），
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
        "pending_attack": None,
    }
    if state.pending_attack:
        pending = state.pending_attack
        options = pending["options"]
        view["pending_attack"] = {
            "token": pending.get("token"),
            "hit_count": options["hit_count"],
            "damage_budget": options["damage_budget"],
            "target_options": options["target_options"],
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
    if state.resonance.get(derivative_rules.DERIVE_RESONANCE, 0) < derivative_rules.DERIVE_RESONANCE_COST:
        blockers.append(f"缺少【{derivative_rules.DERIVE_RESONANCE}】残韵1")
    if state.shards < derivative_rules.DERIVE_SHARD_COST:
        blockers.append(f"灵魂碎片不足（需{derivative_rules.DERIVE_SHARD_COST}，现有{state.shards}）")
    if player.blood_limit <= derivative_rules.DERIVE_BLOOD_LIMIT_COST:
        blockers.append(f"血限不足以支付血限{derivative_rules.DERIVE_BLOOD_LIMIT_COST}")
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
        "cost": "【转换】×1 ＋ 血限2 ＋ 灵魂碎片3",
        "refresh_cost": "血限2",
        "resonance": state.resonance.get(derivative_rules.DERIVE_RESONANCE, 0),
        "shards": state.shards,
        "pages_left": pages_left,
        "blood_limit": player.blood_limit,
        "refresh_affordable": player.blood_limit > derivative_rules.REFRESH_BLOOD_LIMIT_COST,
    }


def _snapshot(engine: GameEngine | None) -> dict[str, Any]:
    if engine is None:
        return {"started": False, "log": []}
    actions = engine.get_available_actions()
    return {
        "started": True,
        "phase": engine.state.phase,
        "player": _player_view(engine),
        "world": _world_view(engine),
        "battle": _battle_view(engine),
        "event": _event_view(engine, actions),
        "derivative": _derivative_view(engine, actions),
        "actions": actions,
        "manual_both": bool(
            engine.state.event_modifiers.get("lab_manual_both")),
        "direct": bool(engine.state.event_modifiers.get("lab_direct")),
        "log": SESSION["log"][-80:],
    }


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
    if action == "resolve_attack":
        dealt = [hit.get("damage_dealt") for hit in payload.get("hits", [])]
        return f"攻击落地伤害 {dealt}"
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


def _attack_view(engine: GameEngine) -> dict[str, Any] | None:
    """把引擎里那一手的 pending 翻译成界面要显示的这一步。

    逐击是引擎的通用规则（`attack_declare_hit` / `attack_respond_hit`），网页只做
    显示器：不自己攒状态，也没有「只有玩家能逐击」的特权。
    """
    pending = engine.state.pending_attack
    if not pending:
        return None
    options = pending["options"]
    legal = {entry["ref"]: entry for entry in options["target_options"]}
    done = list(pending.get("hits_done") or [])
    declared = pending.get("declared")
    hit_count = int(options["hit_count"])
    offset = int(pending.get("hit_index", 0))
    view: dict[str, Any] = {
        "actor": options["actor"],
        "actor_ref": options["actor_ref"],
        "phase": "respond" if declared else "declare",
        "hit_index": min(hit_count, offset + 1),
        "hit_count": hit_count,
        "remaining": max(0, hit_count - offset),
        "damage_budget": int(options["damage_budget"]),
        "damage_used": sum(int(hit.get("damage", 0)) for hit in done),
        "hits": [{
            "index": index + 1,
            "target": legal.get(hit.get("target_ref"), {}).get("name", "?"),
            "damage": int(hit.get("damage", 0)),
            "choice": ("dodge" if hit.get("dodge") else
                       "blood_shadow" if hit.get("blood_shadow") else "tank"),
        } for index, hit in enumerate(done)],
        "target_options": [{"ref": entry["ref"], "name": entry["name"],
                            "can_dodge": entry["can_dodge"],
                            "can_blood_shadow": entry["can_blood_shadow"],
                            # 【招架】：经「受到伤害前」反应法术发动（2026-12-02），不再是逐击字段
                            "parry_spells": [sp["spell_name"] for sp in (entry.get("spell_options") or {}).get("before") or []
                                             if any(slot.get("daowen") == "招架" for slot in sp.get("steps") or [])]}
                           for entry in options["target_options"]],
    }
    view["damage_left"] = view["damage_budget"] - view["damage_used"]
    if declared:
        defender = engine._attack_defender_options(pending, declared["target_ref"])
        view["current"] = {**defender, "damage": int(declared["damage"])}
    return view


def _ui_attack_prepare(params: dict[str, Any]) -> dict[str, Any]:
    """开始一次逐击出手（任何一方都可以：actor_ref 决定是谁出手）。"""
    engine: GameEngine = SESSION["engine"]
    if engine is None:
        return {"success": False, "error": "还没有开局"}
    if engine.state.pending_attack:
        return {"success": True, "attack": _attack_view(engine)}
    actor_ref = str(params.get("actor_ref") or "player:0")
    prepared = engine.execute_action("prepare_attack", {"actor_ref": actor_ref})
    _log(_describe("prepare_attack", {"actor_ref": actor_ref}, prepared))
    if not prepared.get("success"):
        return prepared
    return {"success": True, "attack": _attack_view(engine)}


def _ui_attack_declare(params: dict[str, Any]) -> dict[str, Any]:
    """攻击方定这一击的目标与 X。"""
    engine: GameEngine = SESSION["engine"]
    pending = engine.state.pending_attack if engine else None
    if not pending:
        return {"success": False, "error": "请先点『准备攻击』"}
    result = engine.execute_action("attack_declare_hit", {
        "token": pending.get("token"),
        "target_ref": params.get("target_ref"),
        "damage": params.get("damage"),
    })
    if not result.get("success"):
        return result
    return {"success": True, "attack": _attack_view(engine)}


def _ui_attack_respond(params: dict[str, Any]) -> dict[str, Any]:
    """防守方选应对，本击立刻结算；还有余击就回到攻击方。"""
    engine: GameEngine = SESSION["engine"]
    pending = engine.state.pending_attack if engine else None
    if not pending:
        return {"success": False, "error": "没有进行中的攻击"}
    result = engine.execute_action("attack_respond_hit", {
        "choice": params.get("choice") or "tank",
        "cost_share_target_ref": params.get("cost_share_target_ref", ""),
        "dodge_relic_target_ref": params.get("dodge_relic_target_ref", ""),
        "item_name": params.get("item_name", ""),
        "item_target_ref": params.get("item_target_ref", ""),
        # 受击方经「受到伤害前」反应法术发动的条目（如【招架】）
        "use_spells": list(params.get("use_spells") or []),
    })
    _log(_describe("attack_respond_hit", params or {}, result))
    if not result.get("success"):
        return result
    view = _attack_view(engine)
    if view is not None:
        return {"success": True, "attack": view}
    return result          # 这一手打完了：返回逐击结算结果


def _ui_attack_auto(params: dict[str, Any]) -> dict[str, Any]:
    """省事：余下所有击按「硬扛」打出去（伤害按剩余预算均分）。"""
    engine: GameEngine = SESSION["engine"]
    pending = engine.state.pending_attack if engine else None
    if not pending:
        return {"success": False, "error": "没有进行中的攻击"}
    last: dict[str, Any] = {"success": False, "error": "没有需要结算的击"}
    guard = 0
    while engine.state.pending_attack and guard < 64:
        guard += 1
        pending = engine.state.pending_attack
        options = pending["options"]
        declared = pending.get("declared")
        if declared:
            last = engine.execute_action("attack_respond_hit", {"choice": "tank"})
            if not last.get("success"):
                return last
            continue
        remaining = max(1, int(options["hit_count"]) - int(pending.get("hit_index", 0)))
        left = int(options["damage_budget"]) - int(_attack_view(engine)["damage_used"])
        damage = max(0, left // remaining)
        target_ref = (pending["hits_done"][-1]["target_ref"] if pending.get("hits_done")
                      else options["target_options"][0]["ref"])
        last = engine.execute_action("attack_declare_hit", {
            "target_ref": target_ref, "damage": damage})
        if not last.get("success"):
            return last
    _log(_describe("attack_respond_hit", {"choice": "tank"}, last))
    return last


def _ui_attack(params: dict[str, Any]) -> dict[str, Any]:
    engine: GameEngine = SESSION["engine"]
    pending = engine.state.pending_attack
    if not pending:
        return {"success": False, "error": "请先点『准备攻击』"}
    options = pending["options"]
    legal = {entry["ref"]: entry for entry in options["target_options"]}
    target_ref = params.get("target_ref")
    if target_ref not in legal:
        target_ref = options["target_options"][0]["ref"]
    target = legal[target_ref]
    hit_count = int(options["hit_count"])
    raw = params.get("damages") or []
    damages = [max(0, int(raw[index])) if index < len(raw) else 0
               for index in range(hit_count)]
    if sum(damages) > int(options["damage_budget"]):
        return {"success": False,
                "error": f"总伤害 {sum(damages)} 超出本回合预算 {options['damage_budget']}"}
    spell_choices = {timing: {spell["spell_name"]: {"use": False} for spell in spells}
                     for timing, spells in (target.get("spell_options") or {}).items()}
    dodge_flags = list(params.get("dodge") or [])
    hits = []
    for index, damage in enumerate(damages):
        hits.append({
            "target_ref": target_ref, "damage": damage,
            "dodge": bool(dodge_flags[index]) if index < len(dodge_flags) else False,
            "blood_shadow": False,
            "spell_choices": json.loads(json.dumps(spell_choices)),
        })
    return _execute("resolve_attack", {"token": pending.get("token"), "hits": hits})


def _monster_choices(engine: GameEngine, actors: list[dict],
                     dodge_refs: set[str]) -> list[dict]:
    """把 prepare 快照转成合法提交。

    与 sim 助手同一口径，但**即使每次攻击的击数为 0 也要交出对应组数的
    attack_actions**（引擎要求组数正好等于 base_attack_actions，hits 可以为空）。
    攻击次数为 0 的敌人（例如刚被削速的轮回者）否则永远交不出合法提交。
    """
    choices = []
    for actor in actors:
        targets_ = actor.get("attack_target_options") or []
        # 【透支】只把资源换成法力、不改变战场：能普攻就不为它花掉唯一次出手
        # （与 sim 的怪物选道纹口径一致）。
        options = [o for o in (actor.get("daowen_options") or [])
                   if not (o.get("name") == "透支" and targets_)]
        option = options[0] if options else None
        dao = daowen_submission(option) if option else None
        action_count = int(actor.get("base_attack_actions") or 0)
        hit_count = int(actor.get("base_hits_per_attack") or 0)
        if option:
            if option.get("resolves_as") == "疯狂":
                action_count += int(option.get("x", 0) or 0)
            elif option.get("resolves_as") == "狂暴":
                action_count += 1
            elif option.get("resolves_as") == "变形":
                index = int(str(actor["actor_ref"]).split(":", 1)[1])
                hit_count = int(engine.state.enemies[index].attack_power)
        targets = actor.get("attack_target_options") or []
        if dao is not None:
            # 单行动契约：一手只能是道纹或一次攻击，不能同时提交。
            attack_actions: list[dict] = []
        elif not targets or action_count <= 0:
            attack_actions: list[dict] = []
        else:
            target_option = targets[0]
            base_spells = decline_reaction_spell_choices(target_option)
            dodge = actor["actor_ref"] in dodge_refs
            attack_actions = [
                {"hits": [{"target_ref": target_option["ref"], "dodge": dodge,
                           "blood_shadow": False,
                           "spell_choices": json.loads(json.dumps(base_spells))}
                          for _ in range(hit_count)]}
                for _ in range(action_count)
            ]
        choices.append({"actor_ref": actor["actor_ref"], "daowen": dao,
                        "attack_actions": attack_actions})
    return choices


def _manual_monster_choices(engine: GameEngine, actors: list[dict],
                           params: dict[str, Any]) -> list[dict]:
    """推演模式：把**用户点选**翻译成 resolve_monster_phase 的合法提交。

    与 `_monster_choices`（AI 口径）并列，不做任何启发式：目标就是用户选的
    目标；用户点「不使用」/「跳过」就交空组；道纹必须落在 prepare 给出的
    合法选项里，否则报错让用户重选（不替用户挑）。
    """
    choices: list[dict] = []
    for actor in actors:
        name = actor.get("monster") or actor["actor_ref"]
        daowen_name = str(params.get("daowen_name") or "")
        option = next((o for o in (actor.get("daowen_options") or [])
                       if o.get("name") == daowen_name), None)
        if daowen_name and option is None:
            raise ValueError(f"{name}当前没有可用的道纹【{daowen_name}】（残韵/代价不足或不在选项中）")
        if option is not None:
            choices.append({"actor_ref": actor["actor_ref"],
                            "daowen": daowen_submission(option),
                            "attack_actions": []})
            continue
        targets = actor.get("attack_target_options") or []
        action_count = int(actor.get("base_attack_actions") or 0)
        hit_count = int(actor.get("base_hits_per_attack") or 0)
        if not targets or action_count <= 0 or hit_count <= 0:
            # 没有合法攻击目标：引擎要求 actions 组数恰好等于 base_attack_actions，
            # 空组即「这次什么都不做」。
            choices.append({"actor_ref": actor["actor_ref"], "daowen": None,
                            "attack_actions": [{"hits": []}
                                               for _ in range(max(0, action_count))]})
            continue
        legal = {t["ref"]: t for t in targets}
        target_ref = str(params.get("target_ref") or "")
        if target_ref not in legal:
            target_ref = targets[0]["ref"]
        target_option = legal[target_ref]
        dodge = bool(params.get("dodge"))
        spells = decline_reaction_spell_choices(target_option)
        hits = [{"target_ref": target_ref, "dodge": dodge,
                 "blood_shadow": False,
                 "spell_choices": json.loads(json.dumps(spells))}
                for _ in range(hit_count)]
        choices.append({"actor_ref": actor["actor_ref"], "daowen": None,
                        "attack_actions": [{"hits": json.loads(json.dumps(hits))}
                                           for _ in range(action_count)]})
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
    """推演模式：结束当前方的回合并保留剩余出手（引擎【跳过】）。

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
        choices = _monster_choices(engine, actors, set(params.get("dodge_refs") or []))
    result = engine.execute_action("resolve_monster_phase",
                                   {"token": token, "choices": choices})
    if not result.get("success"):
        result["error"] = (result.get("error") or "") + "（闪避可能超出速度预算；取消闪避后重试）"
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
    "speed_limit", "current_speed", "actions_used_this_round",
    "shield", "shards", "fake_shards",
)
_DEBUG_ENTITY_BOOL_FIELDS = ("is_alive", "is_departed")
_DEBUG_GLOBAL_INT_FIELDS = (
    "current_round", "current_battle", "shards", "fake_shards",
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
            "duel_turn": state.duel_turn or "",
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
                self._json(_snapshot(SESSION["engine"]))
            return
        if path == "/api/battle/saves":
            with LOCK:
                self._json({"success": True, "saves": _battle_saves()})
            return
        if path == "/api/debug/state":
            with LOCK:
                engine = SESSION["engine"]
                if engine is None:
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
        try:
            with LOCK:
                if path == "/api/new":
                    self._json({"success": True, "snapshot": _start(payload)})
                elif path == "/api/lab/start":
                    try:
                        prepared = lab.start(payload)
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    self._json(_install(prepared))
                elif path == "/api/lab/duel":
                    try:
                        prepared = lab.duel(payload)
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    self._json(_install(prepared))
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
                    synced = character_sync.sync("保存角色")
                    self._json({"success": True, "character": record,
                                "characters": lab.list_sheets(), "sync": synced})
                elif path == "/api/lab/characters/delete":
                    try:
                        removed = lab.delete_sheet(str(payload.get("id") or ""))
                    except ValueError as exc:
                        self._json({"success": False, "error": str(exc)}, 400)
                        return
                    synced = character_sync.sync("删除角色") if removed else None
                    self._json({"success": removed,
                                "error": None if removed else "角色卡不存在",
                                "characters": lab.list_sheets(), "sync": synced})
                elif path == "/api/lab/sync":
                    self._json({"success": True,
                                "sync": character_sync.sync("手动同步"),
                                "characters": lab.list_sheets()})
                elif path == "/api/action":
                    action = payload.get("action")
                    if not isinstance(action, str) or not action:
                        self._json({"success": False, "error": "缺少action"}, 400)
                        return
                    result = _execute(action, payload.get("params") or {})
                    self._json({"success": bool(result.get("success")),
                                "result": result,
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_attack_prepare":
                    result = _ui_attack_prepare(payload)
                    self._json({"success": bool(result.get("success")),
                                "error": result.get("error"),
                                "attack": result.get("attack"),
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_attack_declare":
                    result = _ui_attack_declare(payload)
                    self._json({"success": bool(result.get("success")),
                                "error": result.get("error"),
                                "attack": result.get("attack"),
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_attack_respond":
                    result = _ui_attack_respond(payload)
                    self._json({"success": bool(result.get("success")),
                                "error": result.get("error"),
                                "attack": result.get("attack"),
                                "result": result if result.get("attack") is None else None,
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_attack_auto":
                    result = _ui_attack_auto(payload)
                    self._json({"success": bool(result.get("success")),
                                "result": result,
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_attack":
                    result = _ui_attack(payload)
                    self._json({"success": bool(result.get("success")), "result": result,
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_end_side":
                    result = _ui_end_side(payload)
                    self._json({"success": bool(result.get("success")), "result": result,
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_monster_prepare":
                    result = _ui_monster_prepare()
                    self._json({"success": bool(result.get("success")),
                                "error": result.get("error"),
                                "prepare": result.get("result"),
                                "snapshot": _snapshot(SESSION["engine"])})
                elif path == "/api/ui_monster_phase":
                    result = _ui_monster_phase(payload)
                    self._json({"success": bool(result.get("success")), "result": result,
                                "snapshot": _snapshot(SESSION["engine"])})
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
