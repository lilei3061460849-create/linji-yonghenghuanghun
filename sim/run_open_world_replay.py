#!/usr/bin/env python3
"""Run and export one deterministic, engine-backed open-world game.

The player is created through the canonical 25-point setup actions. World population,
map events, encounters and combat all come from the real engine; the script only
chooses deterministic player movement/actions and delegates final PvP to duel_pvp.
"""
from __future__ import annotations

import json
import os
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.api import GameEngine
from engine.replay import build_replay_payload
from engine.world import WorldState
from sim.build_learner import _resolve_pending_event
from sim.duel_pvp import run_duel_pvp
from sim.produce_real_winners import (
    _has_remaining_enemies,
    _resolve_monster_turn_with_spells,
)

SEED = 1
# 录像用的固定加点：原始怪物道纹收敛为 {全力, 必中} 后，1 号种子在默认面板
# (9/8/8) 下连一场普通遭遇都碰不上（另一名最终候选先被世界威胁淘汰，终局走
# sole survivor），回放校验因此不过。13/6/6 是同一颗种子里仍能打到普通遭遇、
# 且通过全部终局校验的那套面板。
CANONICAL_BUILD = {"blood_points": 13, "speed_points": 6, "mana_points": 6}
MAX_WORLD_TURNS = 120  # Safety ceiling only; hitting it is an incomplete run, never a win.
OUT = ROOT / "data" / "open_world_replay"
PLAYER_NAME = "测试轮回者"


def call(engine: GameEngine, name: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    result = engine.execute_action(name, params or {})
    if not result.get("success"):
        raise RuntimeError(f"{name} failed: {result}")
    return result


def encounter_for_player(engine: GameEngine):
    world = WorldState.from_dict(engine.state.world_state)
    pid = engine.state.player.runtime_id
    return next((encounter for encounter in world.encounters.values()
                 if encounter.active and pid in encounter.participants), None)


def decline_spells(target_option: dict[str, Any]) -> dict[str, dict[str, dict[str, bool]]]:
    options = target_option.get("spell_options") or {}
    return {timing: {spell["spell_name"]: {"use": False}
                     for spell in (options.get(timing) or [])}
            for timing in ("before", "after")}


# 玩家侧没有【太极】时的攻击兜底候选（按序尝试）。
# 裁定 B（2026-12-02）：攻击＝【太极X】，没有"普攻"；轮回者出厂不持有【太极】
# （获取途径待裁定），所以只靠 prepare_attack 的 driver 会在遭遇里一手都打不出去。
# 2026-12-06 起【日灼】【月蚀】由先天【阴阳】取代，它是人人自带的真实伤害来源，
# 因此"打不了太极"不等于"没有可执行的攻击"——driver 必须改走它。
INNATE_ATTACK_FALLBACK = ("阴阳",)


def _cast_innate_attack(engine: GameEngine, actor_ref: str) -> dict[str, Any] | None:
    """用先天攻击道纹（当前只有【阴阳】）对首个合法敌对目标出手一次。

    返回成功时的行动结果；没有任何可付得起的先天攻击道纹时返回 None，
    交由调用方按"本轮确实无事可做"处理（不要静默当成胜利或失败）。
    """
    refs = engine.combat._combat_entity_refs()
    actor = refs.get(actor_ref)
    if actor is None or not actor.is_alive:
        return None
    target_ref = next((ref for ref, entity in refs.items()
                       if entity is not None and entity.is_alive
                       and entity is not actor
                       and engine.state.are_hostile(actor, entity)), "")
    if not target_ref:
        return None
    for name in INNATE_ATTACK_FALLBACK:
        instance = actor.dao_wen.get(name)
        if instance is None or not instance.can_use():
            continue
        # X 取"伤害总额最大"的那一档：阴阳每击伤害＝**支付后**的当前法力，
        # 所以一次付清（X=法力）会打出 0 点——总伤＝(法力−X)×X，在 X≈法力/2 处取峰。
        mana = int(actor.current_mana)
        best_x, best_damage = 0, 0
        for candidate in range(1, mana + 1):
            total = (mana - candidate) * candidate
            if total > best_damage:
                best_x, best_damage = candidate, total
        if best_x < 1:
            continue
        result = engine.execute_action("use_daowen", {
            "daowen_name": name, "x": best_x, "target_ref": target_ref,
            "actor_ref": actor_ref, "trigger_spell_choices": {},
        })
        if result.get("success"):
            return result
    return None


def _save_battle_replay(engine: GameEngine, encounter_id: str, outcome: str) -> dict[str, Any]:
    replay = build_replay_payload(engine.state, battle_no=engine.state.current_battle)
    replay["world_encounter_id"] = encounter_id
    replay["outcome"] = outcome
    return replay


def _crown_stop_reason(engine: GameEngine) -> str:
    """冠冕离场后的终止原因：玩家自己带走 = 通关；被别人抢走 = 困死副本。"""
    exit_record = dict(engine.state.dungeon_exit or {})
    player_id = getattr(engine.state.player, "runtime_id", "")
    if exit_record.get("actor_id") == player_id and not exit_record.get("player_trapped"):
        return "crown carried out"
    return "crown lost"


def fight(engine: GameEngine, encounter_id: str, timeline: list[dict[str, Any]],
          replays: list[dict[str, Any]]) -> str:
    """Resolve one active map encounter, using the existing engines for both battle types."""
    world = WorldState.from_dict(engine.state.world_state)
    encounter = world.encounters[encounter_id]
    start = call(engine, "battle_start", {"world_encounter_id": encounter_id})
    timeline.append({"type": "battle_start", "world_turn": world.clock.turn,
                     "battle": engine.state.current_battle,
                     "encounter_id": encounter_id,
                     "result": start})


    call(engine, "round_start")
    if engine.state.pending_redemption:
        redemption = call(engine, "resolve_redemption", {"option": "终结"})
        timeline.append({"type": "redemption", "result": redemption})
    guard = 0
    while engine.state.player.is_alive and _has_remaining_enemies(engine):
        guard += 1
        if guard > 400:
            # 打不动/打不完的局面不能把整局回放炸掉：如实记一次上限中止，
            # 由调用方按"这场遭遇没打出合法结果"处理。
            timeline.append({"type": "battle_action_cap", "battle": engine.state.current_battle,
                             "round": engine.state.current_round,
                             "actions": guard - 1})
            return "stopped"
        if engine.state.pending_redemption:
            redemption = call(engine, "resolve_redemption", {"option": "终结"})
            timeline.append({"type": "redemption", "result": redemption})
            continue
        if engine.state.combat_subphase == "await_round_end":
            call(engine, "round_end")
            if engine.state.pending_redemption:
                redemption = call(engine, "resolve_redemption", {"option": "终结"})
                timeline.append({"type": "redemption", "result": redemption})
            if not engine.state.player.is_alive:
                # fight() 的契约是返回结局字符串；此前这里返回 dict，
                # 调用方按 `outcome == "player_dead"` 判定时永远不成立，
                # 于是玩家阵亡被记成兜底的 "player died"（甚至误判为未结束）。
                replays.append(_save_battle_replay(engine, encounter_id, "player_dead"))
                return "player_dead"
            call(engine, "round_start")
            continue
        if engine.state.duel_turn == "player_side":
            prepared_result = engine.execute_action("prepare_attack", {})
            if not prepared_result.get("success"):
                # 轮回者出厂不持有【太极】（裁定 B：没有"普攻"），此时 prepare_attack
                # 必然报「不持有【太极】」，但这不等于玩家没有攻击手段——先天【阴阳】
                # 是人人自带的真实伤害来源，必须真的打出去。否则双方都交不出行动，
                # 连续五回合无净变化会直接触发【凡庸】把人炸死（种子 1 实测）。
                cast = _cast_innate_attack(engine, "player:0")
                if cast is not None:
                    timeline.append({"type": "player_daowen", "battle": engine.state.current_battle,
                                     "round": engine.state.current_round,
                                     "reason": prepared_result.get("error"), "result": cast})
                    continue
                # 场上只剩够不着的目标（如【飞行】：非飞行者不可选中）时，本 driver
                # 没有可执行的真实攻击；交出这次出手等对手行动，而不是崩掉整局。
                skipped = call(engine, "skip", {"actor_ref": "player:0"})
                timeline.append({"type": "player_skip", "battle": engine.state.current_battle,
                                 "round": engine.state.current_round,
                                 "reason": prepared_result.get("error"), "result": skipped})
                continue
            prepared = prepared_result["result"]
            refs = engine.combat._combat_entity_refs()
            target = next((candidate for candidate in prepared["target_options"]
                           if refs.get(candidate["ref"]) is not None
                           and refs[candidate["ref"]].is_alive), None)
            if target is None:
                call(engine, "skip", {"actor_ref": "player:0"})
                continue
            remaining = int(prepared["damage_budget"])
            hits = []
            for _ in range(int(prepared["hit_count"])):
                damage = min(max(0, int(engine.state.player.effective_attack_power())), remaining)
                remaining -= damage
                hits.append({"target_ref": target["ref"], "damage": damage,
                             "dodge": False, "blood_shadow": False,
                             "spell_choices": decline_spells(target)})
            resolved = call(engine, "resolve_attack", {"token": prepared["token"], "hits": hits})
            timeline.append({"type": "player_attack", "battle": engine.state.current_battle,
                             "round": engine.state.current_round, "result": resolved})
        else:
            monster_result = _resolve_monster_turn_with_spells(engine)
            if not monster_result.get("success"):
                raise RuntimeError(f"monster phase failed: {monster_result}")
            timeline.append({"type": "monster_phase", "battle": engine.state.current_battle,
                             "round": engine.state.current_round, "result": monster_result})
    if engine.state.pending_redemption:
        redemption = call(engine, "resolve_redemption", {"option": "终结"})
        timeline.append({"type": "redemption", "result": redemption})

    outcome = ("player_dead" if not engine.state.player.is_alive else
               "player_won" if not _has_remaining_enemies(engine) else "stopped")
    replays.append(_save_battle_replay(engine, encounter_id, outcome))
    timeline.append({"type": "battle_snapshot", "world_turn": world.clock.turn,
                     "battle": engine.state.current_battle, "outcome": outcome,
                     "event_count": replays[-1]["event_count"],
                     "round_count": replays[-1]["round_count"]})
    if outcome == "player_won":
        ended = call(engine, "battle_end")
        timeline.append({"type": "battle_end", "world_turn": world.clock.turn,
                         "result": ended})
    return outcome


def _setup_player(engine: GameEngine, *, region: str = "罪孽都市",
                  player_name: str = PLAYER_NAME, blood_points: int = 9,
                  speed_points: int = 8, mana_points: int = 8) -> dict[str, Any]:
    """Use public setup actions and validate the supplied 25-point attribute split."""
    setup = call(engine, "setup_attributes", {
        "name": player_name, "blood_points": blood_points,
        "speed_points": speed_points, "mana_points": mana_points,
    })
    relic_choices = setup["result"]["relic_choices"]
    relic_choice = relic_choices[0]
    relic = call(engine, "choose_discovered_relic", {"relic_name": relic_choice})
    daowen_choice = engine.state.pending_initial_daowen_choices[0]
    daowen = call(engine, "setup_choose_initial_daowen", {"daowen_name": daowen_choice})
    resonance = call(engine, "setup_choose_resonance", {"resonance_type": "转换"})
    region_result = call(engine, "setup_choose_region", {"region": region})

    # Learn through real engine actions before map time starts, so winner snapshots
    # contain an auditable progression build rather than only the initial DaoWen.
    growth_actions = []
    for name in ("庇护", "再生"):
        if name in engine.state.player.dao_wen:
            continue
        if len(engine.state.player.dao_wen) >= engine.state.player.daowen_capacity:
            break
        result = engine.execute_action("pre_battle_action", {
            "sub_action": "学习", "sub": "daowen", "tier": 1, "names": [name],
        })
        growth_actions.append({"kind": "daowen", "name": name,
                               "success": bool(result.get("success")),
                               "error": result.get("error")})
    spell_capabilities = [
        spell_name for spell_name, required in (
            ("先发制人", "杀伐"),
            ("生生不息", "再生"),
            ("后发制人", "庇护"),
        )
        if required in engine.state.player.dao_wen
    ]

    return {"attributes": {"blood_points": blood_points, "speed_points": speed_points,
                            "mana_points": mana_points,
                            "total": blood_points + speed_points + mana_points},
            "relic_candidates": relic_choices, "relic_choice": relic_choice,
            "relic_result": relic, "daowen_candidates": relic["result"]["daowen_choices"],
            "daowen_choice": daowen_choice, "daowen_result": daowen,
            "resonance_result": resonance, "region_result": region_result,
            "growth_actions": growth_actions, "spell_capabilities": spell_capabilities}


def _next_player_step(engine: GameEngine, world: WorldState) -> tuple[int, int] | None:
    """Deterministically approach the nearest reachable rival (or a hostile if needed)."""
    player_id = engine.state.player.runtime_id
    player_actor = world.actors[player_id]
    entity_by_id = {entity.runtime_id: entity for entity in engine.state.enemies
                    if entity.is_alive and not entity.is_departed}

    # 冠冕是唯一的收尾条件：地图上出现冠冕就去抢；自己抱着冠冕就原地等时钟走完。
    crown_location = world.map.locations.get(world.crown_location_id) or {}
    if world.crown_spawned and crown_location.get("active", True):
        crown_cell = (int(crown_location.get("x", -1)), int(crown_location.get("y", -1)))
        path = world.map.find_path(player_actor.position, crown_cell)
        if path and len(path) > 1:
            return path[1]
    if world.crown_holder_id == player_id:
        return None          # 已持有：等待世界回合计时

    rival_candidates = []
    for actor_id, entity in entity_by_id.items():
        if entity.entity_type != "轮回者":
            continue
        actor = world.actors.get(actor_id)
        if actor is None or not actor.alive:
            continue
        path = world.map.find_path(player_actor.position, actor.position)
        if path:
            rival_candidates.append((len(path), entity.name, path))
    if rival_candidates:
        return min(rival_candidates, key=lambda item: (item[0], item[1]))[2][1]

    hostile_paths = []
    for actor_id, entity in entity_by_id.items():
        actor = world.actors.get(actor_id)
        if actor is None or not actor.alive:
            continue
        path = world.map.find_path(player_actor.position, actor.position)
        if path:
            hostile_paths.append((len(path), entity.name, path))
    if hostile_paths:
        return min(hostile_paths, key=lambda item: (item[0], item[1]))[2][1]

    # No visible/reachable hostile is not a terminal condition. Explore the nearest
    # unvisited passable cell so NPCs and world threats can continue to evolve.
    frontier_paths = []
    for y in range(world.map.height):
        for x in range(world.map.width):
            cell = (x, y)
            if not world.map.is_passable(cell) or world.map.key(cell) in player_actor.visited_cells:
                continue
            path = world.map.find_path(player_actor.position, cell)
            if path and len(path) > 1:
                frontier_paths.append((len(path), y, x, path))
    if frontier_paths:
        return min(frontier_paths, key=lambda item: (item[0], item[1], item[2]))[3][1]
    return None


def _run_playthrough_impl(seed: int = SEED, max_world_turns: int = MAX_WORLD_TURNS,
                    *, region: str = "罪孽都市", player_name: str = PLAYER_NAME,
                    include_winner_snapshot: bool = False,
                    blood_points: int = 9, speed_points: int = 8,
                    mana_points: int = 8,
                    reincarnator_count: int | None = None) -> dict[str, Any]:
    """Return the full machine-readable game record; no output files are written here."""
    with tempfile.TemporaryDirectory(prefix="open-world-replay-") as temp_dir:
        engine = GameEngine(
            db_path=os.path.join(temp_dir, "rulings.db"),
            save_dir=os.path.join(temp_dir, "saves"),
            sealed_candidate_path=os.path.join(temp_dir, "sealed.json"),
            death_book_path=os.path.join(temp_dir, "death_book.md"),
            rng_seed=seed,
        )
        setup = _setup_player(engine, region=region, player_name=player_name,
                              blood_points=blood_points, speed_points=speed_points,
                              mana_points=mana_points)
        world_params = {"width": 21, "height": 21}
        if reincarnator_count is not None:
            world_params["reincarnator_count"] = reincarnator_count
        init = call(engine, "world_initialize", world_params)
        world = WorldState.from_dict(engine.state.world_state)
        timeline: list[dict[str, Any]] = [{
            "type": "world_initialized", "seed": seed, "setup": setup,
            "result": init, "player": engine.state.player.name,
        }]
        replays: list[dict[str, Any]] = []
        stop_reason = ""

        while engine.state.player.is_alive:
            # Autonomous map fights now use items too and may queue redemption.
            # Apply the same explicit replay policy as fight(), before any world
            # movement/wait; never bypass the engine's mandatory pending choice.
            if engine.state.pending_redemption:
                redemption = call(engine, "resolve_redemption", {"option": "终结"})
                timeline.append({"type": "redemption", "result": redemption})
            world = WorldState.from_dict(engine.state.world_state)
            if engine.state.dungeon_exit:
                stop_reason = _crown_stop_reason(engine)
                break
            if engine.event_pool.current is not None:
                event_name = engine.event_pool.current
                event_result = _resolve_pending_event(engine)
                timeline.append({"type": "map_event_resolution",
                                 "world_turn": world.clock.turn,
                                 "event": event_name, "result": event_result})
                if not event_result.get("success"):
                    stop_reason = f"map event could not resolve: {event_name}"
                    break
                if event_result.get("player_dead"):
                    stop_reason = f"player died during map event: {event_name}"
                    break
                continue
            if world.clock.turn >= max_world_turns:
                stop_reason = f"safety ceiling reached at world turn {max_world_turns}; run incomplete"
                break
            encounter = encounter_for_player(engine)
            if encounter is not None:
                outcome = fight(engine, encounter.encounter_id, timeline, replays)
                if outcome == "player_dead":
                    stop_reason = "player died in map encounter"
                    break
                if outcome == "duel_incomplete":
                    stop_reason = "final duel driver did not resolve a winner"
                    break
                if outcome == "stopped":
                    stop_reason = "map combat did not reach a legal battle end"
                    break
                continue
            destination = _next_player_step(engine, world)
            if destination is None:
                # Waiting lets autonomous rivals move and fight when no hostile is
                # immediately reachable; do not terminate a live world prematurely.
                wait_result = engine.execute_action("world_wait", {"turns": 1})
                timeline.append({"type": "world_wait", "turn": world.clock.turn,
                                 "result": wait_result})
                if not wait_result.get("success"):
                    stop_reason = f"world wait failed: {wait_result.get('error', 'unknown error')}"
                    break
                world = WorldState.from_dict(engine.state.world_state)
                if engine.state.dungeon_exit:
                    stop_reason = _crown_stop_reason(engine)
                    break
                continue
            moved = call(engine, "world_move", {
                "actor_id": engine.state.player.runtime_id,
                "x": destination[0], "y": destination[1],
            })
            move_result = moved["result"]
            timeline.append({"type": "world_move", "world_turn": move_result.get("world_turn"),
                             "destination": list(destination), "result": moved})

        world = WorldState.from_dict(engine.state.world_state)
        exit_record = dict(engine.state.dungeon_exit or {})
        player = engine.state.player
        player_carried_crown = (bool(exit_record)
                                and exit_record.get("actor_id") == player.runtime_id)
        if exit_record:
            stop_reason = _crown_stop_reason(engine)
        elif not player.is_alive:
            stop_reason = stop_reason or "player died"
        final = {
            "player": {"name": engine.state.player.name,
                       "runtime_id": engine.state.player.runtime_id,
                       "alive": engine.state.player.is_alive,
                       "hp": engine.state.player.current_hp,
                       "blood_limit": engine.state.player.blood_limit},
            "winner_id": (exit_record.get("actor_id") if player_carried_crown else None),
            "winner_name": (exit_record.get("actor_name") if player_carried_crown else None),
            "game_complete": player_carried_crown,
            "crown_exit": exit_record or None,
            "crown_taken_by": (exit_record.get("actor_name") if exit_record else None),
            "world_turn": world.clock.turn,
            "stop_reason": stop_reason or "run incomplete",
            "living_reincarnators_at_end": [
                {"name": actor.name, "actor_id": actor.actor_id,
                 "entity_alive": True, "map_present": actor.alive,
                 "position": list(actor.position),
                 "winner_departed": bool(exit_record)
                 and actor.actor_id == exit_record.get("actor_id")}
                for actor in world.actors.values()
                if actor.kind in {"player", "enemy", "friend", "employee", "temp_friend"}
                and any(entity.runtime_id == actor.actor_id and entity.entity_type == "轮回者"
                        and entity.is_alive and not entity.is_departed
                        for entity in ([engine.state.player] + engine.state.enemies
                                       + engine.state.friends + engine.state.employees
                                       + engine.state.temp_friends))],
            "battle_count": len(replays),
            "combat_event_count": sum(replay["event_count"] for replay in replays),
        }
        payload = {
            "title": "开放世界完整单局回放",
            "schema_version": 1,
            "seed": seed,
            "run_config": {"region": region, "map_size": [21, 21],
                            "reincarnator_count": init["result"].get("total_reincarnators"),
                            "max_world_turns": max_world_turns,
                            "max_world_turns_is_safety_only": True},
            "initial_population": {
                "monsters": init["result"]["spawned_monsters"],
                "other_reincarnators": init["result"]["spawned_reincarnators"],
                "special_locations": init["result"]["event_locations"],
            },
            "map": {"width": world.map.width, "height": world.map.height,
                    "final_ascii": map_text(world),
                    "locations": [{"location_id": location_id, **dict(location)}
                                  for location_id, location in world.map.locations.items()]},
            "final_state": final,
            "timeline": _chronological_timeline(world.event_log, timeline, replays),
            "driver_timeline": timeline,
            "world_event_log": world.event_log,
            "battles": replays,
        }
        if (include_winner_snapshot and player_carried_crown
                and final.get("winner_id") == engine.state.player.runtime_id
                and engine.state.player.is_alive):
            payload["winner_snapshot"] = engine._serialize_full_character()
        return payload


def run_playthrough(seed: int = SEED, max_world_turns: int = MAX_WORLD_TURNS,
                    *, region: str = "罪孽都市", player_name: str = PLAYER_NAME,
                    include_winner_snapshot: bool = False,
                    blood_points: int = 9, speed_points: int = 8,
                    mana_points: int = 8,
                    reincarnator_count: int | None = None) -> dict[str, Any]:
    """Seed Python's global random choices per run and restore the caller's RNG state."""
    previous_random_state = random.getstate()
    random.seed(seed)
    try:
        return _run_playthrough_impl(
            seed=seed, max_world_turns=max_world_turns, region=region,
            player_name=player_name, include_winner_snapshot=include_winner_snapshot,
            blood_points=blood_points, speed_points=speed_points, mana_points=mana_points,
            reincarnator_count=reincarnator_count,
        )
    finally:
        random.setstate(previous_random_state)


def _chronological_timeline(world_log: list[dict[str, Any]],
                           actions: list[dict[str, Any]],
                           battles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge world facts, player decisions and actual combat events by world time."""
    # Battle numbers are the engine's stable identifiers. The battle_start action is
    # the authoritative bridge from a combat event stream back to a world turn.
    battle_turns = {
        int(item.get("battle", 0)): int(item.get("world_turn", 0))
        for item in actions if item.get("type") == "battle_start"
    }
    merged: list[tuple[int, int, int, dict[str, Any]]] = []
    for event in world_log:
        turn = int(event.get("world_turn", 0))
        event_id = int(event.get("event_id", 0))
        merged.append((turn, 0, event_id, {
            "source": "world_fact", "world_turn": turn,
            "event_id": event_id, "event_type": event.get("type"),
            "actor_id": event.get("actor_id"), "details": event.get("details", {}),
        }))

    ignored_action_types = {"player_attack", "monster_phase", "redemption"}
    for index, action in enumerate(actions):
        action_type = action.get("type", "")
        if action_type in ignored_action_types:
            continue
        turn = int(action.get("world_turn", 0))
        phase = 1
        if action_type in {"battle_snapshot", "battle_end",
                           "pending_postgame_interrupt"}:
            phase = 3
        elif action_type == "battle_start":
            phase = 1
        merged.append((turn, phase, index, {
            "source": "world_action", "world_turn": turn,
            "action_type": action_type, "action": action,
        }))

    for battle in battles:
        battle_no = int(battle.get("battle_no", 0))
        turn = battle_turns.get(battle_no, 0)
        for event in battle.get("events", []):
            merged.append((turn, 2, int(event.get("sequence", 0)), {
                "source": "combat_event", "world_turn": turn,
                "battle_no": battle_no,
                "battle_round": int(event.get("round_no", 0)),
                "combat_sequence": int(event.get("sequence", 0)),
                "event": event,
            }))

    merged.sort(key=lambda item: (item[0], item[1], item[2]))
    return [{"sequence": index, **item[3]} for index, item in enumerate(merged)]


def map_text(world: WorldState) -> str:
    chars = {"floor": ".", "ruin": ":", "wall": "#", "building": "B", "void": " "}
    occupied = {}
    for actor in world.actors.values():
        if actor.alive:
            occupied[actor.position] = "P" if actor.kind == "player" else (
                "M" if actor.faction == "monster" else "$" if actor.faction == "neutral" else "R")
    return "\n".join("".join(occupied.get((x, y), chars.get(world.map.terrain_at((x, y)), "?"))
                              for x in range(world.map.width))
                      for y in range(world.map.height))


def write_replay(payload: dict[str, Any], out_dir: Path = OUT) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "open_world_full_replay.json"
    markdown_path = out_dir / "open_world_full_replay.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False),
                         encoding="utf-8")
    summary = payload["final_state"]
    rounds = [replay["round_count"] for replay in payload["battles"]]
    lines = ["# 开放世界完整单局回放", "",
             f"- 固定种子：{payload['seed']}",
             f"- 副本/地图：{payload['run_config']['region']} / "
             f"{payload['map']['width']}×{payload['map']['height']}",
             f"- 初始人口：怪物 {payload['initial_population']['monsters']}，"
             f"其他轮回者 {payload['initial_population']['other_reincarnators']}",
             f"- 世界回合：{summary['world_turn']}",
             f"- 战斗场数：{summary['battle_count']}",
             f"- 各战斗回合数：{rounds}",
             f"- 战斗事件数：{summary['combat_event_count']}",
             f"- 游戏完成：{summary['game_complete']}",
             f"- 胜者：{summary['winner_name']}",
             f"- 结束原因：{summary['stop_reason']}",
             f"- 玩家最终状态：{summary['player']}", "", "## 最终地图",
             "P=玩家位置（若仍在场），R=其他轮回者，M=怪物，$=中立单位；#=墙，:=废墟。", "",
             *("    " + line.rstrip() if line.strip() else ""
               for line in payload["map"]["final_ascii"].splitlines()),
             "", "## 回放说明",
             "JSON timeline 将世界事实账本、行动和引擎实际战斗事件按世界回合合并排序；driver_timeline 保留驱动器提交。",
             "每场战斗的回合数来自实际战斗事件，且与世界回合分开统计；世界事实未由叙事补造。", ""]
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, markdown_path


LEGAL_TERMINAL_REASONS = frozenset({"crown carried out", "crown lost"})


def validate_complete_playthrough(payload: dict[str, Any]) -> None:
    """Reject a replay that merely ran for a while instead of reaching a legal world ending.

    终止原因只有两个合法值（与 `_crown_stop_reason` 一致）：

    * `crown carried out` —— 玩家自己带冠冕离场（玩家胜局，`game_complete=True`）；
    * `crown lost` —— 冠冕被其他单位带出副本，留在里边的轮回者被困死
      （用户 2026-10-31 裁定"谁抢到谁带走，剩下人都死里边"）。这是**合法的世界终局**，
      不是"跑了一半"。

    2026-11-03 修正：旧实现先断言 `game_complete is True` 再允许 `crown lost`，
    而 `game_complete` 只在玩家带走冠冕时为真——两句互斥，`crown lost` 永远过不去，
    CI 的 open-world-full-playthrough-replay 因此长期必红（种子 1 实测：过路商人
    在世界回合 16 带出冠冕、玩家 `player_trapped`）。现在只按"是否为合法终局"判定；
    "玩家是否获胜"不再是本校验的通过条件。
    """
    final = payload.get("final_state") or {}
    population = payload.get("initial_population") or {}
    battles = payload.get("battles") or []
    terminal_reason = final.get("stop_reason")
    if terminal_reason not in LEGAL_TERMINAL_REASONS:
        raise RuntimeError(f"open-world run is incomplete: {terminal_reason or 'unknown stop'}")
    if terminal_reason == "crown carried out" and final.get("game_complete") is not True:
        raise RuntimeError("crown carried out was recorded but game_complete is not true")
    if int(population.get("monsters", 0)) < 1:
        raise RuntimeError("open-world run spawned no monsters")
    if int(population.get("other_reincarnators", 0)) < 2:
        raise RuntimeError("open-world run spawned fewer than two other reincarnators")
    if int(population.get("special_locations", 0)) < 1:
        raise RuntimeError("open-world run spawned no special locations")
    if not battles:
        raise RuntimeError("no battle replays were exported")
    if int(final.get("battle_count", 0)) != len(battles):
        raise RuntimeError("battle count does not match the exported battle replays")
    ordinary_encounters = [
        item for item in payload.get("driver_timeline", [])
        if item.get("type") == "battle_start"
    ]
    if not ordinary_encounters:
        raise RuntimeError("open-world run reached no ordinary map encounter using the combat engine")
    if int(final.get("combat_event_count", 0)) != sum(
            int(battle.get("event_count", 0)) for battle in battles):
        raise RuntimeError("combat event count does not match the exported battle replays")
    if int(battles[-1].get("round_count", 0)) < 1 or int(battles[-1].get("event_count", 0)) < 1:
        raise RuntimeError("last exported battle has no actual combat rounds/events")
    crown_exit = final.get("crown_exit") or {}
    if not crown_exit:
        raise RuntimeError("terminal world state has no recorded crown exit")
    exit_events = [event for event in payload.get("world_event_log", [])
                   if event.get("type") in {"dungeon_exited", "crown_left_world"}]
    if not exit_events:
        raise RuntimeError("crown exit was not recorded in the world event log")
    if terminal_reason == "crown carried out":
        if final.get("game_complete") is not True:
            raise RuntimeError("carrying the crown out must complete the run")
        if crown_exit.get("reason") != "最终的冠冕":
            raise RuntimeError("crown exit reason is not the final crown")
    if len(final.get("living_reincarnators_at_end", [])) > 1:
        raise RuntimeError("terminal world state still contains multiple living reincarnators")
    if terminal_reason == "crown lost":
        # 合法终局，但不是玩家胜局：把"冠冕被谁带走"明确打进 CI 日志，
        # 免得一条 lose 的回放被当成"通关"。
        print(f"note: 冠冕被 {final.get('crown_taken_by')} 带出副本，"
              f"玩家被困死（合法世界终局，非玩家胜局）", flush=True)


def main() -> None:
    payload = run_playthrough(SEED, **CANONICAL_BUILD)
    validate_complete_playthrough(payload)
    json_path, markdown_path = write_replay(payload)
    print(json.dumps({
        "final_state": payload["final_state"],
        "initial_population": payload["initial_population"],
        "world_events": len(payload["world_event_log"]),
        "timeline_entries": len(payload["timeline"]),
        "battle_round_counts": [battle["round_count"] for battle in payload["battles"]],
        "battle_event_counts": [battle["event_count"] for battle in payload["battles"]],
        "artifacts": [str(json_path.relative_to(ROOT)), str(markdown_path.relative_to(ROOT))],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
