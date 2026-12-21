#!/usr/bin/env python3
"""用「真实的一阶胜者」真手操乱葬岗（二阶）。

用户要求：测试二阶必须用真实的一阶胜者（从一阶一个个跑出来的胜者快照），
不能用初始角色。本脚本：
1. 加载 data/real_winners/winner_XX.json（真实一阶胜者快照）
2. 以该快照的 player+friends+employees+遗物+属性点 作为起点进入乱葬岗
3. 真手操：每回合显式决策（有【杀伐】则优先使用，否则提交完整普攻；兼顾庇护与反应法术），
   与 TacticalAI 无关，决策全部来自本脚本的显式 execute_action 调用
4. 输出逐回合战报（数据全部取自引擎返回值）

用法：
    python3 sim/produce_open_world_winners.py --count 3 --max-games 50
    python3 sim/handplay_dungeon_with_winner.py --winner data/real_winners/winner_02.json --battles 1 --seed 7
"""
import argparse
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.setup_support import finish_initial_daowen

from engine.api import GameEngine
from engine.ai_tactics import choose_attack_target
from sim.monster_targets import (pick_monster_daowen_target,
                                 pick_wave_targets)  # noqa: E402
from sim.build_learner import _decline_spells, round_start_relic_choices
from sim.produce_real_winners import build_spell_choices
from sim.produce_open_world_winners import validate_open_world_winner_snapshot


_REST_HEAL_PERCENT = {1: 20, 2: 40, 3: 60}
_REST_SHARD_COST = {1: 0, 2: 10, 3: 25}


def _choose_rest_plan(blood_limit: int, current_hp: int, attribute_points: int) -> tuple[int, int]:
    """Choose a valid rest tier and its exact contract allocation.

    The API requires allocation of the tier's full heal amount even if the target
    has less missing HP (actual healing is capped). Prefer the cheapest tier that
    fills the gap; otherwise use the strongest affordable tier and repeat as needed.
    """
    missing_hp = blood_limit - current_hp
    if missing_hp <= 0:
        raise ValueError("rest is only applicable while HP is below the blood limit")

    heal_by_tier = {
        tier: math.ceil(blood_limit * percent / 100)
        for tier, percent in _REST_HEAL_PERCENT.items()
    }
    affordable = [
        tier for tier, cost in _REST_SHARD_COST.items()
        if cost == 0 or attribute_points >= cost
    ]
    covering = [tier for tier in affordable if heal_by_tier[tier] >= missing_hp]
    if covering:
        tier = min(covering, key=lambda candidate: (_REST_SHARD_COST[candidate], candidate))
    else:
        tier = max(affordable, key=lambda candidate: heal_by_tier[candidate])
    return tier, heal_by_tier[tier]


def _prepare_before_battle(e) -> None:
    """Apply bounded pre-battle actions; reject failures instead of retrying forever."""
    prep_action_limit = max(0, int(e.state.energy))
    prep_action_count = 0
    while e.state.energy > 0:
        prep_action_count += 1
        if prep_action_count > prep_action_limit:
            raise RuntimeError("局外行动未消耗精力，已触发安全上限并停止，避免死循环")
        p = e.state.player
        if p and p.current_hp < p.blood_limit:
            tier, heal_amount = _choose_rest_plan(
                p.blood_limit, p.current_hp, e.state.attribute_points)
            hp_before = p.current_hp
            energy_before = e.state.energy
            r = e.execute_action("pre_battle_action", {
                "sub_action": "休整", "tier": tier,
                "heal_allocations": [{"target_ref": "player:0", "amount": heal_amount}]})
            if not r.get("success"):
                raise RuntimeError(f"局外休整{tier}档失败：{r.get('error')}")
            if e.state.energy >= energy_before:
                raise RuntimeError("局外休整成功但精力未减少，已停止避免死循环")
            print(f"局外：休整{tier}档 分配{heal_amount}（实际恢复{p.current_hp - hp_before}）"
                  f"→ {p.current_hp}/{p.blood_limit}")
            continue
        pool_before = e.state.attribute_points
        r = e.execute_action("redeem_attribute_points",
                             {"allocations": {"blood_points": 0, "mana_points": 2}})
        if not r.get("success"):
            raise RuntimeError(f"局外兑换属性点失败：{r.get('error')}")
        if e.state.attribute_points >= pool_before:
            raise RuntimeError("局外兑换成功但属性点未减少，已停止避免死循环")
        print("局外：兑换属性点 → 法限+1")


# 玩家自己回合的手操策略（不用TacticalAI，用最简显式规则）
# 若缺少输出道纹，走先天【阴阳】兜底；绝不能把「没有杀伐」当作「跳过行动」。

def _manual_innate_attack(e, log):
    """攻击兜底：独立普攻与【太极】已删（2026-12-09 裁定、Issue #150 P3），
    攻击＝先天【阴阳】（支付X法力，X次0~∞伤害、总和≤X²）——经正式 execute_action
    入口结算，出手预算与换边由引擎自行记账。
    """
    p = e.state.player
    refs = e.combat._combat_entity_refs()
    targets = [ent for ref, ent in refs.items()
               if ref.startswith("enemy:") and ent.is_alive
               and e.combat.is_targetable(p, ent)]
    if not targets:
        result = {"success": False, "error": "阴阳没有合法目标"}
        log.append(f"  阴阳未执行：{result['error']}")
        return result
    target = min(targets, key=lambda ent: ent.current_hp)
    target_ref = next(ref for ref, ent in refs.items() if ent is target)
    # 阴阳默认每击 X、总和 X²；取可支付的最大 X（=当前法力，至少1）。
    x = max(1, int(getattr(p, "current_mana", 0) or 0))
    r = e.execute_action("use_daowen", {
        "daowen_name": "阴阳", "x": x, "target_ref": target_ref,
        "target": target.name, "trigger_spell_choices": {},
    })
    if r.get("success"):
        dmg = sum(ef.get("actual_damage", 0) for ef in
                  (r.get("execution", {}).get("effects") or []))
        log.append(f"  阴阳X={x} 打{target.name} → {dmg}伤")
    else:
        log.append(f"  阴阳未能发动：{r.get('error')}")
    return r


def _pick_monster_daowen(engine, actor):
    """怪物按当前情形择优选道纹——委托 sim.monster_targets 统一入口（2026-08-22）。

    优先级分组表不再在本文件复制（此前多处各抄一份、版本变更后三处仍引用
    已删除的切割/冲击/缓慢）；统一口径见 sim.monster_targets.MONSTER_DAOWEN_*
    （DM裁定2026-08-18：自保→输出→控制→机制，含半血/收割/连续压制修正）。
    本文件仅保留候选过滤与空候选回退的原有语义。
    """
    # 独立普攻已删除（Issue #150 P3）：不再按「有攻击可提交」过滤补给项，
    # 所有可支付道纹都是合法候选（摘空 → 调用方提交 None 由引擎按无行动处理）。
    from sim.monster_targets import pick_monster_daowen_option
    opts = actor["daowen_options"]
    if not opts:
        return None
    m_idx = int(actor["actor_ref"].split(":", 1)[1]) if ":" in actor["actor_ref"] else 0
    enemies = engine.state.enemies
    monster = None
    if 0 <= m_idx < len(enemies):
        monster = enemies[m_idx]
    round_used = (engine.combat._monster_round_used(monster)
                  if monster is not None else set())
    cands = [o for o in opts if o["name"] not in round_used]
    if not cands:
        return None
    p = engine.state.player
    player_low = p is not None and p.is_alive and p.current_hp <= p.blood_limit * 0.5
    monster_low = monster is not None and monster.current_hp <= monster.blood_limit * 0.5
    
    return pick_monster_daowen_option(cands, player_low=player_low,
                                      monster_low=monster_low)


def _monster_daowen_submission(e, actor, option):
    """Build one complete monster-daowen submission for both primary and retry paths."""
    dao = {
        "name": option["name"],
        "trigger_spell_choices": {
            holder: {spell["spell_name"]: {"use": False} for spell in spells}
            for holder, spells in option.get("trigger_spell_options", {}).items()
        },
    }
    if option["requires_target"]:
        dao["target_ref"] = pick_monster_daowen_target(e, actor["actor_ref"], option)
        from engine.monster_phase_submit import choose_daowen_extras
        choose_daowen_extras(option, dao)
    if option.get("target_submission") == "per_target":
        dao["targets"] = pick_wave_targets(option)
    return dao


def _wave_first(choices):
    """Stable-sort wave users before other monsters: phase actions execute in input order.

    A preceding monster can kill a target already frozen in a later wave's prepare
    snapshot. Resolve those per-target choices while their selected targets are alive.
    """
    choices.sort(key=lambda choice: 0 if "targets" in (choice.get("daowen") or {}) else 1)
    return choices


def _wave_actors_first(e, actors):
    """交替出手下逐个提交，因此排序必须作用于行动者本身（波及先于击杀者）。"""
    def rank(actor):
        option = _pick_monster_daowen(e, actor) if actor.get("daowen_options") else None
        return 0 if option is not None and option.get("target_submission") == "per_target" else 1
    return sorted(actors, key=rank)

def manual_player_turn(e, log):
    """满法输出并在需要时使用庇护保命（玩家回合）。返回出手列表。"""
    p = e.state.player
    if p is None or not p.is_alive:
        return []
    out = []
    shielded_this_round = False
    for _ in range(max(1, p.action_count)):
        if not p.is_alive:
            break
        enemies = [x for x in e.state.enemies if x.is_alive]
        if not enemies:
            break
        # 攻击面板已随 Issue #150 P3 退役：威胁观测改用「敌方当前法力」
        # （阴阳/杀伐的可支付 X 上界）作代理。
        threat = sum(int(getattr(x, "current_mana", 0) or 0) for x in enemies)
        lethal = threat > p.current_hp + p.shield
        # 1) 保命：仅在真的会被打死、且本回合还没上过盾时上盾
        if (lethal and not shielded_this_round and "庇护" in p.dao_wen
                and p.current_mana >= 2):
            r = e.execute_action("use_daowen", {"daowen_name": "庇护", "x": 2,
                                                "target": p.name,
                                                "trigger_spell_choices": {}})
            if r.get("success"):
                shield = sum(ef.get("amount", 0) for ef in
                             (r.get("execution", {}).get("effects") or []))
                log.append(f"  保命：庇护X=2 → 格挡+{shield}（盾{p.shield}）")
                out.append(r)
                shielded_this_round = True
                continue
        # 2) 输出：优先用【杀伐】；新生成的真实胜者可能没有杀伐，则走先天【阴阳】。
        if "杀伐" not in p.dao_wen:
            r = _manual_innate_attack(e, log)
            if r.get("success"):
                out.append(r)
                continue
            break
        target = min(enemies, key=lambda x: x.current_hp)
        x = max(1, p.current_mana - 2)  # 留2法力给反应法术
        r = e.execute_action("use_daowen", {"daowen_name": "杀伐", "x": x,
                                            "target": target.name,
                                            "trigger_spell_choices": {}})
        if r.get("success"):
            dmg = sum(ef.get("actual_damage", 0) for ef in
                      (r.get("execution", {}).get("effects") or []))
            log.append(f"  输出：杀伐X={x} 打{target.name} → {dmg}伤")
            out.append(r)
            continue
        # 失败的法术不得让角色空过本出手机会；改提交先天【阴阳】并保留失败诊断。
        log.append(f"  杀伐未能发动：{r.get('error')}；改用阴阳")
        fallback = _manual_innate_attack(e, log)
        if fallback.get("success"):
            out.append(fallback)
            continue
        break
    return out


def _build_actor_choice(e, prepared, actor, log, *, decline_spells=False):
    """构建单个行动者的完整提交（Issue #150 P3：纯道纹契约，无 attack_actions）。"""
    dao = None
    option = _pick_monster_daowen(e, actor) if actor["daowen_options"] else None
    if option is not None:
        dao = _monster_daowen_submission(e, actor, option)
    return {"actor_ref": actor["actor_ref"], "daowen": dao}


def _resolve_monster_turn_hand(e, log):
    """怪物阶段：显式提交反应法术（先发制人/后发制人/生生不息）。

    交替出手规则下每次只能提交一个行动者（见《规则正文》），因此按行动者逐个
    prepare→resolve，直到敌方行动权用尽或轮回者阵亡。
    """
    results = []
    while True:
        player = e.state.player
        if player is None or not player.is_alive:
            break
        prepared = e.execute_action("prepare_monster_phase", {})
        if not prepared.get("success"):
            if not results:
                return prepared
            break  # 行动权已交回轮回者侧：本轮怪物阶段正常结束
        payload = prepared["result"]
        actors = _wave_actors_first(e, list(payload["actors"]))
        if not actors:
            break
        actor = actors[0]
        choice = _build_actor_choice(e, payload, actor, log)
        result = e.execute_action("resolve_monster_phase", {
            "token": payload["token"], "choices": [choice]})
        if not result.get("success"):
            primary_error = result.get("error", "未知怪物阶段错误")
            log.append(f"  怪物阶段首提被拒（状态已回滚）：{primary_error}")
            # 兜底：拒绝全部法术，但仍完整提交道纹契约（含波及的targets）。
            fallback_choice = _build_actor_choice(
                e, payload, actor, log, decline_spells=True)
            result = e.execute_action("resolve_monster_phase", {
                "token": payload["token"], "choices": [fallback_choice]})
            if result.get("success"):
                log.append("  （首提被拒，已按同一token拒绝反应法术后重交成功）")
            else:
                result["primary_error"] = primary_error
                result["error"] = (f"首提失败：{primary_error}；拒绝法术后的回退也失败："
                                   f"{result.get('error', '未知怪物阶段错误')}")
                log.append(f"  怪物阶段回退仍被拒：{result.get('error')}")
                return result
        results.append(result)
        # 记录法术触发
        for hit in (result.get("result", {}).get("details") or []):
            for lg in (hit.get("spell_logs") or []):
                if lg.get("used"):
                    log.append(f"    法术【{lg['spell']}】→ {lg.get('daowen')}X={lg.get('x')} 对{lg.get('target')}")
        if (result.get("result") or {}).get("player_dead"):
            break
    if not results:
        return {"success": True, "result": {"details": [], "player_dead": False},
                "monster_actions": 0}
    last = results[-1]
    merged = [d for r in results
              for d in ((r.get("result") or {}).get("details") or [])]
    out = dict(last)
    out["result"] = dict(last.get("result") or {})
    out["result"]["details"] = merged
    out["result"]["player_dead"] = any(
        (r.get("result") or {}).get("player_dead") for r in results)
    out["monster_actions"] = len(results)
    return out


def load_winner(e, snapshot):
    """把真实一阶胜者快照注入乱葬岗引擎（与 tests/test_sealed_candidate_in_dungeon.py 同法）。"""
    player = e._deserialize_entity_full(snapshot["player"])
    e.state.player = player
    for f in snapshot.get("friends", []):
        e.state.friends.append(e._deserialize_entity_full(f))
    for emp in snapshot.get("employees", []):
        e.state.employees.append(e._deserialize_entity_full(emp))
    e.state.attribute_points = snapshot.get("attribute_points", 20)
    e.state.resonance_core = int(snapshot.get("resonance_core") or 0)
    for r in snapshot.get("relics", []):
        from engine.models import Relic
        e.state.relics.append(Relic(name=r["name"], effect=r.get("effect", ""),
                                    tags=r.get("tags") or []))
    # 属性点继承
    e.state.attribute_points = snapshot.get("attribute_points", 0)
    e.state.artifacts_owned = list(snapshot.get("artifacts_owned") or [])
    # dragon_traits / first_embrace_traits 是对 relics 的只读视图（按 龙族/血族 tag），
    # 上面复制 relics 时已随 tag 一并带入，无需额外赋值。


def play_dungeon(winner_path: str, battles: int, seed: int):
    with open(winner_path, encoding="utf-8") as f:
        snapshot = json.load(f)
    validate_open_world_winner_snapshot(snapshot)
    p0 = snapshot["player"]
    print("═" * 66)
    print(f"真实一阶胜者进入乱葬岗：{p0['name']} "
          f"血{p0['blood_limit']} 法{p0['mana_limit']} "
          f"属性点{snapshot.get('attribute_points')}")
    print(f"  道纹：{sorted(p0['dao_wen'])}")
    print(f"  法术：{[s['name'] for s in p0['spells']]}")
    print(f"  朋友：{len(snapshot.get('friends', []))}  遗物：{[r['name'] for r in snapshot.get('relics', [])]}")
    print("═" * 66)

    e = GameEngine(db_path=f"/tmp/hp_{seed}_{os.getpid()}.db", rng_seed=seed,
                   sealed_candidate_path="/tmp/hp_seal.json")
    e.execute_action("setup_attributes", {"name": p0["name"],
                                          "blood_points": 10,  "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    setup = e.execute_action("setup_choose_region", {"region": "乱葬岗"})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": setup["result"]["relic_choices"][0]})
    load_winner(e, snapshot)

    cleared = 0
    for b in range(1, battles + 1):
        if not e.state.player or not e.state.player.is_alive:
            print(f"\n❌ 第{b}场：轮回者已阵亡，本次乱葬岗挑战结束")
            break
        # 每场战斗前按现存行动休整/修行；已删除的【附煞】不再提交。
        _prepare_before_battle(e)
        print(f"\n──── 第{b}场 · 战始 ────")
        from sim.optional_actions import start_battle
        bs, _art = start_battle(e)
        if not bs.get("success"):
            print("battle_start失败:", bs.get("error"))
            break
        names = list(bs.get("enemies") or [])
        print("出怪：", names)

        won = False
        for rnd in range(1, 30):
            p = e.state.player
            if not p or not p.is_alive:
                break
            if not [x for x in e.state.enemies if x.is_alive]:
                won = True
                break
            from sim.optional_actions import start_round
            rs, _rsart = start_round(e)
            print(f"\nR{rnd} 回始：玩家 hp={p.current_hp}/{p.blood_limit} 法={p.current_mana} "
                  f"| 敌={[(x.name, x.current_hp) for x in e.state.enemies if x.is_alive]}")
            log = []
            manual_player_turn(e, log)
            for line in log:
                print(line)
            if not [x for x in e.state.enemies if x.is_alive]:
                won = True
                break
            if not p.is_alive:
                break
            e.execute_action("resolve_ally_phases", {})
            if not [x for x in e.state.enemies if x.is_alive]:
                won = True
                break
            mp = _resolve_monster_turn_hand(e, log)
            if not mp.get("success"):
                print("怪物阶段失败:", mp.get("error"))
                break
            print(f"  ← 怪物阶段后：玩家 hp={p.current_hp} 法={p.current_mana} "
                  f"敌={[(x.name, x.current_hp) for x in e.state.enemies if x.is_alive]}")
            e.execute_action("round_end", {})
            if not p.is_alive:
                break
        if won and e.state.player and e.state.player.is_alive:
            cleared += 1
            be = e.execute_action("battle_end", {})
            print(f"\n✅ 第{b}场通关！属性点+{be.get('result', {}).get('attribute_point_reward')} "
                  f"→ 共{e.state.attribute_points}")
        else:
            print(f"\n❌ 第{b}场失败（玩家{'阵亡' if not e.state.player or not e.state.player.is_alive else '未清场'}）")
            break
    print(f"\n结果：通关 {cleared}/{battles} 场")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--winner", required=True, help="当前引擎生成的标准一阶胜者快照路径")
    ap.add_argument("--battles", type=int, default=1)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    play_dungeon(a.winner, a.battles, a.seed)
