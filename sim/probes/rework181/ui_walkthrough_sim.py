#!/usr/bin/env python3
"""返工单 #181-1 验收模拟器：为真实浏览器走查生成确定性点击计划。

策略：镜像网页开局（/api/new 的动作序列）与轮回卡按钮对应的动作调用，
并行扫描种子找出「4 个地区全程无战斗、无事件中断、玩家亲手带冠冕撤离」
的确定性种子；输出 JSON 点击计划供 .uitest/walkthrough.js 逐键回放。

计划的动作类型（与网页轮回卡按钮一一对应，全程不用高级指令）：
  {"t":"move","x":..,"y":..}          地图点格（world_move）
  {"t":"wait"}                        等待 1 回合按钮（world_wait turns=1）
  {"t":"artifact","choice":n}         轮回卡·领终音法器（choose_terminal_artifact）
  {"t":"region","name":..,"endless":bool} 轮回卡·选地区（setup_choose_region）
  {"t":"init"}                        轮回卡·生成地图（world_initialize）
  {"t":"end"}                         轮回卡·结束本次轮回（end_current_cycle）
开局 4 个动作（setup_attributes 等）由 /api/new 完成，不进计划。

避障口径（与引擎触发规则对齐）：
  - 遭遇＝玩家与敌对单位同格或正交相邻 → 路径不进敌对格、落脚不贴敌对格；
  - 事件＝踩到 kind=="event" 的地点格、或与商人 NPC 正交相邻 →
    路径不进 event 格，落脚不贴商人（resource/consumable 自动拾取，无害）。
"""
from __future__ import annotations

import json
import os
import sys
from collections import deque

_ROOT = os.path.dirname(os.path.abspath(__file__))
while _ROOT != os.path.dirname(_ROOT) and not os.path.isdir(os.path.join(_ROOT, "engine")):
    _ROOT = os.path.dirname(_ROOT)
sys.path.insert(0, _ROOT)

from engine.api import GameEngine
from engine.gamedata import REGION_TIERS
from engine.world import WorldState

BLOOD_POINTS = 11
MANA_POINTS = 6          # 网页开局表单默认值（66血限/3法限，Σ=17）
NAME = "轮回者"
REGIONS = [
    ("龙心谷", False),
    ("扭曲都市", False),
    ("罪孽都市", False),
    ("乱葬岗", True),      # 无尽远征
]
MAX_STEPS_PER_REGION = 300


def _open_engine(seed: int, tmp: str) -> GameEngine:
    """镜像 webapp/server.py::_new_engine 的开局动作序列。"""
    engine = GameEngine(
        db_path=os.path.join(tmp, f"e{seed}.db"), rng_seed=seed,
        sealed_candidate_path=os.path.join(tmp, f"s{seed}.json"),
        death_book_path=os.path.join(tmp, f"d{seed}.md"), autosave=False)
    setup = engine.execute_action(
        "setup_attributes", {"name": NAME, "blood_points": BLOOD_POINTS,
                             "mana_points": MANA_POINTS})
    assert setup["success"]
    relic_choices = setup["result"]["relic_choices"]
    engine.execute_action("choose_discovered_relic", {"relic_name": relic_choices[0]})
    if engine.state.resonance_core <= 0:
        engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    r = engine.execute_action("setup_choose_region", {"region": REGIONS[0][0]})
    assert r["success"], r.get("error")
    r = engine.execute_action("world_initialize", {})
    assert r["success"], r.get("error")
    return engine


def _adjacent(pos) -> set:
    x, y = pos
    return {(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)}


def _world(engine: GameEngine) -> WorldState:
    return WorldState.from_dict(engine.state.world_state)


def _danger_tiles(world: WorldState, player_id: str) -> set:
    """敌对单位所在格（走上去必触发遭遇）。"""
    return {a.position for a in world.actors.values()
            if a.alive and a.actor_id != player_id and a.kind != "merchant"
            and not a.is_illusion}


def _no_go_tiles(world: WorldState) -> set:
    """event 地点格（踩上必触发事件）。resource/consumable 自动拾取无害。"""
    return {(int(loc["x"]), int(loc["y"]))
            for loc in world.map.locations.values()
            if loc.get("kind") == "event" and loc.get("active", False)}


def _merchant_tiles(world: WorldState) -> set:
    return {a.position for a in world.actors.values()
            if a.alive and a.kind == "merchant"}


def _path(world: WorldState, player_id: str, target, avoid: set) -> list | None:
    """BFS 最短路（4 邻接）；find_path 不支持绕障集合，这里自实现。"""
    origin = world.actors[player_id].position
    if origin == target:
        return []
    queue = deque([origin])
    prev = {origin: None}
    while queue:
        cur = queue.popleft()
        if cur == target:
            break
        x, y = cur
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nxt = (x + dx, y + dy)
            if nxt in prev:
                continue
            if not world.map.is_passable(nxt):
                continue
            if nxt in avoid and nxt != target:
                continue
            prev[nxt] = cur
            queue.append(nxt)
    if target not in prev:
        return None
    path = []
    cur = target
    while cur != origin:
        path.append(cur)
        cur = prev[cur]
    return list(reversed(path))


def _safe_step(engine: GameEngine, world: WorldState, player_id: str, nxt) -> bool:
    """落脚格：可达、不进敌对/event 格、不贴敌对单位与商人。"""
    if nxt in _no_go_tiles(world):
        return False
    hostiles = _danger_tiles(world, player_id)
    merchants = _merchant_tiles(world)
    if nxt in hostiles or nxt in merchants:
        return False
    for pos in hostiles | merchants:
        if pos in _adjacent(nxt):
            return False
    return True


def _tick_ok(engine: GameEngine) -> str | None:
    """每步之后的体检；返回失败原因或 None。"""
    player = engine.state.player
    if player is None or not player.is_alive:
        return "player dead"
    if engine.event_pool.current is not None:
        return "event triggered"
    world = _world(engine)
    pid = player.runtime_id
    if next((enc for enc in world.encounters.values()
             if enc.active and pid in enc.participants), None):
        return "encounter"
    if engine.state.dungeon_exit:
        holder = engine.state.dungeon_exit.get("actor_id", "")
        if holder != pid:
            return "crown taken by NPC"
    return None


def _tick(engine: GameEngine, plan: list, action: str, params: dict) -> str | None:
    result = engine.execute_action(action, params)
    if not result.get("success"):
        return f"{action} failed: {result.get('error')}"
    return _tick_ok(engine)


def _run_region(engine: GameEngine, plan: list) -> str | None:
    """在当前地区内走到冠冕撤离；返回失败原因或 None。"""
    player_id = engine.state.player.runtime_id
    for _step in range(MAX_STEPS_PER_REGION):
        world = _world(engine)
        if engine.state.dungeon_exit:
            holder = engine.state.dungeon_exit.get("actor_id", "")
            if holder != player_id:
                return "crown taken by NPC"
            return None  # 撤离完成（pending_terminal_region 由外层处理）
        if engine.event_pool.current is not None:
            return "event mid-walk"
        holding = world.crown_holder_id == player_id
        crown_loc = world.map.locations.get(world.crown_location_id) or {}
        if not holding and ("x" not in crown_loc or not crown_loc.get("active", True)
                            or not world.crown_spawned):
            # 冠冕还没刷：原地等（不动就不贴新怪，风险最低）。
            plan.append({"t": "wait"})
            reason = _tick(engine, plan, "world_wait", {"turns": 1})
            if reason:
                return reason
            continue
        target = (int(crown_loc["x"]), int(crown_loc["y"]))
        if holding:
            plan.append({"t": "wait"})
            reason = _tick(engine, plan, "world_wait", {"turns": 1})
            if reason:
                return reason
            continue
        if target not in _adjacent(world.actors[player_id].position):
            avoid = (_no_go_tiles(world) | _danger_tiles(world, player_id)
                     | _merchant_tiles(world)) - {target}
            path = _path(world, player_id, target, avoid)
            if not path:
                # 放宽：只绕敌对单位再试一次（可能被 event 格断路）。
                path = _path(world, player_id, target,
                             _danger_tiles(world, player_id) - {target})
            if not path:
                return "crown unreachable"
            nxt = path[0]
        else:
            nxt = target
        if not _safe_step(engine, world, player_id, nxt):
            # 本步贴怪/占怪：原地等一回合再重算（怪会走开）。
            plan.append({"t": "wait"})
            reason = _tick(engine, plan, "world_wait", {"turns": 1})
            if reason:
                return reason
            continue
        plan.append({"t": "move", "x": nxt[0], "y": nxt[1]})
        reason = _tick(engine, plan, "world_move", {"x": nxt[0], "y": nxt[1]})
        if reason:
            return reason
    return "step budget exhausted"


def _collect_artifact(engine: GameEngine, plan: list) -> str | None:
    """撤离收尾第一步：领终音法器（不选触发初拥的猩红尖牙）。

    领完法器阶段才回到 setup，才能选下一个地区——计划顺序必须与此一致。
    """
    pending = getattr(engine.state, "pending_terminal_region", "")
    if not pending:
        return None
    options = engine.TERMINAL_ARTIFACTS.get(pending, [])
    choice = next((i + 1 for i, (n, _f) in enumerate(options)
                   if n != "猩红尖牙"), None)
    if choice:
        plan.append({"t": "artifact", "choice": choice})
        if not engine.execute_action("choose_terminal_artifact",
                                     {"choice": choice}).get("success"):
            return "choose_terminal_artifact failed"
    return None


def finish_cycle(engine: GameEngine, plan: list) -> str | None:
    """最后一个地区：领终音法器 + 结束本次轮回；返回失败原因或 None。"""
    reason = _collect_artifact(engine, plan)
    if reason:
        return reason
    plan.append({"t": "end"})
    result = engine.execute_action("end_current_cycle", {})
    if not result.get("success"):
        return f"end_current_cycle: {result.get('error')}"
    seal = result["result"]["seal"]
    expected_tier = REGION_TIERS["乱葬岗"]
    if seal["tier"] != expected_tier:
        return f"seal tier {seal['tier']} != {expected_tier}"
    return None


def try_seed(seed: int, tmp: str, verbose: bool = False) -> list | None:
    engine = _open_engine(seed, tmp)
    plan: list = []
    for index, (region, endless) in enumerate(REGIONS):
        if index > 0:
            reason = _collect_artifact(engine, plan)
            if reason:
                if verbose:
                    print(f"  region {REGIONS[index-1][0]}: {reason}")
                return None
            plan.append({"t": "region", "name": region, "endless": endless})
            r = engine.execute_action("setup_choose_region",
                                      {"region": region, "endless": endless})
            if not r.get("success"):
                if verbose:
                    print(f"  region {region}: {r.get('error')}")
                return None
            plan.append({"t": "init"})
            if not engine.execute_action("world_initialize", {}).get("success"):
                return None
        reason = _run_region(engine, plan)
        if reason:
            if verbose:
                print(f"  region {region}: {reason}")
            return None
    reason = finish_cycle(engine, plan)
    if reason:
        if verbose:
            print(f"  finish: {reason}")
        return None
    return plan


def _scan_worker(args):
    start, count, out_path = args
    import tempfile
    found = []
    with tempfile.TemporaryDirectory(prefix="uiwalk_", dir="/tmp") as tmp:
        for seed in range(start, start + count):
            try:
                plan = try_seed(seed, tmp)
            except Exception as exc:   # 引擎异常＝该种子废
                print(f"seed {seed}: {type(exc).__name__}: {exc}", flush=True)
                continue
            if plan:
                found.append((seed, plan))
                break
    if found and out_path:
        seed, plan = found[0]
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seed": seed, "blood_points": BLOOD_POINTS,
                                 "mana_points": MANA_POINTS, "name": NAME,
                                 "regions": [r for r, _e in REGIONS],
                                 "plan": plan}, ensure_ascii=False) + "\n")
    return found


def main() -> None:
    from multiprocessing import Pool
    start = int(sys.argv[1]) if len(sys.argv) > 1 else 1
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 200
    out_path = sys.argv[3] if len(sys.argv) > 3 else "/tmp/walkthrough_plans.jsonl"
    if os.path.exists(out_path):
        os.remove(out_path)
    workers = min(8, max(1, count))
    chunk = (count + workers - 1) // workers
    jobs = [(start + i * chunk, chunk, out_path) for i in range(workers)]
    with Pool(workers) as pool:
        results = pool.map(_scan_worker, jobs)
    hits = [hit for group in results for hit in group]
    if not hits:
        raise SystemExit("未找到可用种子")
    seed, plan = hits[0]
    kinds = {}
    for item in plan:
        kinds[item["t"]] = kinds.get(item["t"], 0) + 1
    print(f"SEED {seed} OK: {len(plan)} 动作 {kinds} -> {out_path}")


if __name__ == "__main__":
    main()
