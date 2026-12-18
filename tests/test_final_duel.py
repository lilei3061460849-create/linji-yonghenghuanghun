"""
pytest 风格测试 - 里程碑7：最终的冠冕 / 第8场最终死斗

原文：
"完成第7场后触发【最终的冠冕】：若无封存候选，本次轮回角色被完整封存，玩家以新的轮回者重新开始；
若已有封存候选，双方进入死斗。先手顺序：[法限]→[血限]→当前生命。每轮交替消耗出手次数，
残韵可任意时刻插队，无法逃跑。死斗只允许一名轮回者离开。胜者进入下一阶副本，败者失去轮回者身份，
触发【死者之页】。"

设计要点(已与用户逐条确认)：
1. 持久化：JSON文件(sealed_candidate_path)，可在不同GameEngine实例间共享，模拟跨playthrough持久化。
2. 死斗范围：双方各自带队伍(朋友/员工)一起参战，不是严格1v1。
3. 交替出手：新增state.in_final_duel/duel_turn，attack/use_daowen强制按边交替，
   非当前出手方的行动一律拒绝。
4. 二阶及以上副本未实现：胜者同样被完整封存(而非接入不存在的下一阶内容)，
   成为下一位挑战者的候选人，形成擂台循环。

注：第二位候选人到达触发死斗时，引擎先从队列取出擂主快照（候选文件可能暂时为空）；
死斗结算后：胜者进入下一阶级封存槽；守擂成功（挑战者落败）的擂主按 规则正文放回队首
重新封存（2026-08-22 修复：此前擂主被无声吞掉）。因此清理代码统一用 _cleanup() 做存在性检查再删除。

运行方式：
    python -m pytest tests/test_final_duel.py -v
"""
import os
from tests.setup_support import finish_initial_daowen
os.makedirs("/tmp/linji_tests", exist_ok=True)
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from tests.attack_support import resolve_attack as resolve_player_attack, arm_attacker
from tests.setup_support import begin_round, hand_priority_to_player, hand_priority_to_enemy
from engine.api import GameEngine
from engine.models import Entity, DaoWen, DaoWenInstance, StatusEffect


def finish_duel_round(engine):
    engine.state.combat_subphase = "await_round_end"
    return engine.execute_action("round_end", {})


def _cleanup(path):
    if os.path.exists(path):
        os.remove(path)


def _new_candidate(db_suffix, sealed_path, speed_points=8, mana_points=6,
                   region="龙心谷", name=None, death_book_path=None):
    kwargs = dict(db_path=f"data/test_duel_{db_suffix}.db", rng_seed=1,
                  sealed_candidate_path=sealed_path)
    if death_book_path:
        kwargs["death_book_path"] = death_book_path
    engine = GameEngine(**kwargs)
    # DM裁定 2026-09-10：2属性点=1速限=1法限 → 速/法点数须为偶数，奇数余点归血限。
    # mana_points 可单独调节，用于构造新先手规则 [法限]→[血限]→当前生命。
    blood_points = 25 - speed_points - mana_points
    params = {"blood_points": blood_points, "speed_points": speed_points, "mana_points": mana_points}
    if name:
        params["name"] = name
    engine.execute_action("setup_attributes", params)
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": region})
    engine.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    # 死斗预算/交替测试会显式放置所需遗物；随机开局遗物不得抢占一手或改变伤害。
    engine.state.relics = []
    engine.state.player.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    # 2026-12-09 攻击流程删除：直伤只经【阴阳】；finish_initial_daowen 剥离了先天
    # 道纹，死斗夹具（挑战者与封存对手同走本入口）补上统一伤害载体。
    engine.state.player.dao_wen["阴阳"] = DaoWenInstance(
        DaoWen(name="阴阳", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    return engine


def _finish_battle_7(engine, *, priority="player_side"):
    """把角色推进到"第7场战终"并（显式）走旧封存/死斗入口。

    2026-10-31 规则变更：【最终的冠冕】不再是第7场后的强制死斗，而是世界地图上
    按时间刷新的争夺目标（见 engine/world.py 与 tests/test_final_crown.py）。
    战终不再自动触发死斗，因此本文件（测死斗机制本身）显式调用旧入口。普通
    机制用例通过此共享夹具声明轮回者一方先行动；验证真实先手键的用例传 priority=None。
    """
    if priority not in (None, "player_side", "opponent_side"):
        raise ValueError("priority须为None/player_side/opponent_side")
    engine.state.current_battle = 7
    engine.state.enemies.clear()
    engine.state.phase = "in_combat"
    result = engine.execute_action("battle_end", {})
    if result.get("success") and "final_crown" not in (result.get("result") or {}):
        result.setdefault("result", {})["final_crown"] = engine._trigger_final_crown()
    crown = (result.get("result") or {}).get("final_crown") or {}
    if result.get("success") and crown.get("outcome") == "duel_start":
        if priority == "player_side":
            hand_priority_to_player(engine)
        elif priority == "opponent_side":
            hand_priority_to_enemy(engine)
    return result


def _begin_duel_round(engine):
    """常规死斗机制用例：回始后用共享夹具显式声明轮回者优先权。"""
    return begin_round(engine, priority="player_side")


# ========================================================================
# 正常路径
# ========================================================================

def test_first_candidate_gets_sealed_and_state_resets():
    """正常路径：无封存候选时，完成第7场自动封存当前角色(含队伍)，玩家状态重置为可开新角色"""
    path = "data/test_duel_seal1.json"
    _cleanup(path)
    engine = _new_candidate("seal1", path, name="老张")
    engine.state.friends.append(Entity(name="队友甲", entity_type="朋友", blood_limit=30, current_hp=30))
    r = _finish_battle_7(engine)
    crown = r["result"]["final_crown"]
    assert crown["outcome"] == "sealed"
    assert crown["sealed_name"] == "老张"
    assert engine.state.player is None, "封存后应重置为空白状态，等待新轮回者"
    assert os.path.exists(path)
    _cleanup(path)


def test_second_candidate_triggers_duel_with_correct_first_mover():
    """正常路径：已有候选时，第二位到达者立即进入死斗；先手优先按法限比较。"""
    path = "data/test_duel_order.json"
    _cleanup(path)
    slow = _new_candidate("order_slow", path, speed_points=8, mana_points=4, name="低法限者")
    _finish_battle_7(slow)

    fast = _new_candidate("order_fast", path, speed_points=8, mana_points=8, name="高法限者")
    r = _finish_battle_7(fast, priority=None)
    crown = r["result"]["final_crown"]
    assert crown["outcome"] == "duel_start"
    assert fast.state.in_final_duel is True
    assert crown["first_mover"] == "player_side", "挑战者法限更高，应先手"
    assert fast.state.duel_turn == "player_side"
    assert crown["opponent_name"] == "低法限者"
    _cleanup(path)


def test_legacy_truth_eye_in_sealed_candidate_migrates_to_opponent_daowen():
    """旧封存候选中的真理眼遗物应迁为擂主的真理道纹。"""
    path = "data/test_duel_truth_eye_legacy.json"
    _cleanup(path)
    sealed = _new_candidate("truth_eye_legacy_sealed", path, name="旧擂主")
    sealed.state.grant_relic("真理眼", "旧版真理眼效果", tag="血族")
    _finish_battle_7(sealed)

    challenger = _new_candidate("truth_eye_legacy_challenger", path, name="新挑战者")
    result = _finish_battle_7(challenger)
    assert result["result"]["final_crown"]["outcome"] == "duel_start"
    opponent = next(entity for entity in challenger.state.enemies
                    if entity.entity_type == "轮回者")
    assert "真理" in opponent.dao_wen
    assert all(relic.name != "真理眼" for relic in challenger.state.opponent_relics)
    assert "真理" not in challenger.state.opponent_first_embrace_traits
    _cleanup(path)


def test_duel_includes_friends_and_employees_on_both_sides():
    """正常路径：死斗带队伍，双方的朋友/员工都应出现在各自阵营里"""
    path = "data/test_duel_teams.json"
    _cleanup(path)
    sealed = _new_candidate("teams_sealed", path, name="被封存者")
    sealed.state.friends.append(Entity(name="旧队友", entity_type="朋友", blood_limit=20, current_hp=20))
    _finish_battle_7(sealed)

    challenger = _new_candidate("teams_challenger", path, name="挑战者")
    challenger.state.friends.append(Entity(name="新队友", entity_type="朋友", blood_limit=20, current_hp=20))
    r = _finish_battle_7(challenger)
    assert r["result"]["final_crown"]["outcome"] == "duel_start"
    enemy_names = [e.name for e in challenger.state.enemies]
    assert "被封存者" in enemy_names
    assert "旧队友" in enemy_names, "对手的朋友应一同出现在敌方阵营"
    assert any(f.name == "新队友" for f in challenger.state.friends), "挑战者自己的朋友应保留在己方"
    _cleanup(path)


def test_strict_turn_alternation_enforced():
    """正常路径：交替出手——同一方连续行动第二次必须被拒绝，轮到对方后才能行动"""
    path = "data/test_duel_alt.json"
    _cleanup(path)
    sealed = _new_candidate("alt_sealed", path, speed_points=4, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("alt_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    opp = challenger.state.enemies[0]

    assert challenger.state.duel_turn == "player_side"
    r1 = resolve_player_attack(challenger, "挑战者", [])
    assert r1["success"] is True
    assert challenger.state.duel_turn == "opponent_side"

    r2 = resolve_player_attack(challenger, "挑战者", [])
    assert r2["success"] is False, "还没轮到自己这边，不能连续行动第二次"

    r3 = resolve_player_attack(challenger, opp.name, [])
    assert r3["success"] is True
    assert challenger.state.duel_turn == "player_side", "对方行动后应轮回挑战者"
    _cleanup(path)


def test_escape_forbidden_during_duel():
    """正常路径：死斗中无法逃跑"""
    path = "data/test_duel_escape.json"
    _cleanup(path)
    sealed = _new_candidate("escape_sealed", path, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("escape_challenger", path, name="挑战者")
    _finish_battle_7(challenger)

    # 死斗中【逃离】在支付前就被拒绝：不扣法力、不加层数（2026-12-07 裁定后的唯一脱战入口）。
    from engine.models import DaoWen, DaoWenInstance
    challenger.state.player.dao_wen["逃离"] = DaoWenInstance(
        DaoWen(name="逃离", formula="逃离X", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_free=True)
    challenger.state.duel_turn = "player_side"
    challenger.state.combat_subphase = "player_actions"
    mana_before = challenger.state.player.current_mana
    r = challenger.execute_action(
        "use_daowen", {"daowen_name": "逃离", "x": 1, "target_ref": "player:0"})
    assert r["success"] is False
    assert "最终死斗无法逃跑" in r["error"]
    assert challenger.state.player.current_mana == mana_before
    assert challenger.state.player.escape_layers == 0
    _cleanup(path)


def test_victory_seals_winner_forming_arena_cycle():
    """正常路径：胜利后先领取终音法器，再连同队伍完整封存，成为下一位挑战者的候选人(二阶未实现，用封存代替进阶)"""
    path = "data/test_duel_victory.json"
    _cleanup(path)
    sealed = _new_candidate("victory_sealed", path, name="手下败将")
    _finish_battle_7(sealed)
    winner = _new_candidate("victory_winner", path, name="常胜者")
    _finish_battle_7(winner)

    r = winner.execute_action("resolve_final_duel", {"outcome": "victory"})
    assert r["success"] is True
    assert r["result"]["pending_terminal_choice"] == "龙心谷"
    assert winner.state.player is not None, "领取终音法器前不应重置状态"

    r2 = winner.execute_action("choose_terminal_artifact", {"choice": 2})  # 2号=负岳碑，不涉及初拥之夜
    assert r2["success"] is True
    assert r2["result"]["seal"]["sealed_name"] == "常胜者"
    assert r2["result"]["seal"]["tier"] == 2, "一阶死斗胜者应进入二阶进阶封存"
    assert winner.state.player is None, "领取终音法器后应重置状态，等待下一次以新角色开始"
    assert os.path.exists(path), "胜者应进入进阶封存槽，等待对应阶级挑战者"

    import json
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    queue = data["candidates"]["2"]
    assert len(queue) == 1
    assert queue[0]["player"]["name"] == "常胜者"
    assert queue[0]["artifacts_owned"] == ["负岳碑"]
    _cleanup(path)


def test_defeat_triggers_reset_without_resealing():
    """正常路径：战败方触发死者之页并重置，不会被封存(封存槽位保持空缺)"""
    path = "data/test_duel_defeat.json"
    book_path = "data/test_duel_defeat_book.md"
    _cleanup(path)
    _cleanup(book_path)
    Path(book_path).write_text("# 死者之书\n\n## 死者之页\n\n当前没有死者之页。\n", encoding="utf-8")
    sealed = _new_candidate("defeat_sealed", path, name="对手", death_book_path=book_path)
    _finish_battle_7(sealed)
    loser = _new_candidate("defeat_loser", path, name="失败者", death_book_path=book_path)
    _finish_battle_7(loser)

    legacy = {"text": "最终死斗落败"}  # DM裁定 2026-08-31：遗言改单句（≤20字）
    r = loser.execute_action("resolve_final_duel", {"outcome": "defeat", "death_book_entry": legacy})
    assert r["success"] is True
    interrupt = r.get("interrupt") or {}
    assert interrupt.get("interrupt_type") == "死者之页"
    ruling = loser.submit_ruling("死者之页", "通过", {"action": "approve", **legacy})
    assert ruling["success"] is True
    written = ruling["death_book"]["legacy"]
    # 2026-10-24：一页 = 生平（引擎自动总结）＋遗言（本人自定义，原样不改）
    assert written["text"] == legacy["text"]
    assert written.get("life")
    assert loser.state.player is None
    # 败者（挑战者）不应被封存；但擂主卫冕成功须按 规则正文回到队首重新封存——
    # 此前的实现把擂主无声吞掉，封存队列越打越空（2026-08-22 修复）。
    assert os.path.exists(path), "擂主卫冕成功后必须回到封存队列"
    import json as _json
    slots = _json.loads(Path(path).read_text(encoding="utf-8"))["candidates"]
    heads = [q[0]["player"]["name"] for q in slots.values() if q]
    assert "对手" in heads, f"卫冕擂主应回到队首（队首列表：{heads}）"
    assert "失败者" not in [p["player"]["name"] for q in slots.values() for p in q]
    assert "最终死斗落败" in Path(book_path).read_text(encoding="utf-8")
    _cleanup(book_path)


# ========================================================================
# 边界条件
# ========================================================================

def test_priority_tiebreak_falls_through_to_current_hp():
    """边界：法限/血限相同后，按当前生命决出先手"""
    path = "data/test_duel_tiebreak.json"
    _cleanup(path)
    a = _new_candidate("tie_a", path, speed_points=8, name="甲")  # 血10 速8 法7 -> 相同分配
    _finish_battle_7(a)
    b = _new_candidate("tie_b", path, speed_points=8, name="乙")
    b.state.player.current_hp -= 1  # 乙当前生命比甲低
    r = _finish_battle_7(b, priority=None)
    crown = r["result"]["final_crown"]
    assert crown["first_mover"] == "opponent_side", "法限/血限相同时，当前生命更高的甲应先手"
    _cleanup(path)


def test_name_collision_between_challenger_and_opponent_is_resolved():
    """边界：双方轮回者同名(默认都叫"轮回者")时，引擎必须能正确区分，不能把伤害错发给自己"""
    path = "data/test_duel_collision.json"
    _cleanup(path)
    sealed = _new_candidate("collision_sealed", path)  # 不传name，走默认"轮回者"
    _finish_battle_7(sealed)
    challenger = _new_candidate("collision_challenger", path, speed_points=12)  # 同样默认"轮回者"
    _finish_battle_7(challenger)

    opp = challenger.state.enemies[0]
    assert opp.name != challenger.state.player.name, "同名对手必须被改名以保证可寻址"
    rs = _begin_duel_round(challenger)
    assert rs["success"] is True, rs
    hp_before = opp.current_hp
    r = challenger.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 3, "target": opp.name})
    assert r["success"] is True, r
    assert opp.current_hp == hp_before - 9, "伤害必须真正命中改名后的对手，而不是误伤自己"  # 杀伐3→X²=9
    assert challenger.state.player.current_hp == challenger.state.player.blood_limit, "挑战者自己不应被误伤"
    _cleanup(path)


# ========================================================================
# 错误输入 / 非法配置
# ========================================================================

def test_resolve_final_duel_rejected_without_active_duel():
    """错误输入：没有进行中的死斗时调用resolve_final_duel必须报错"""
    engine = GameEngine(db_path="/tmp/linji_tests/test_duel_noactive.db", rng_seed=1,
                         sealed_candidate_path="data/test_duel_noactive.json")
    engine.execute_action("setup_attributes", {"blood_points": 11, "speed_points": 8, "mana_points": 6})
    finish_initial_daowen(engine)
    r = engine.execute_action("resolve_final_duel", {"outcome": "victory"})
    assert r["success"] is False


def test_resolve_final_duel_rejects_invalid_outcome():
    """错误输入：outcome必须是victory/defeat"""
    path = "data/test_duel_badoutcome.json"
    _cleanup(path)
    sealed = _new_candidate("bad_sealed", path, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("bad_challenger", path, name="挑战者")
    _finish_battle_7(challenger)

    r = challenger.execute_action("resolve_final_duel", {"outcome": "tie"})
    assert r["success"] is False
    assert challenger.state.in_final_duel is True, "非法输入不应改变进行中状态"
    _cleanup(path)


def test_action_from_non_duel_side_entity_rejected():
    """错误输入：指令一个既不在挑战者阵营也不在对手阵营的实体行动，必须报错"""
    path = "data/test_duel_ghost.json"
    _cleanup(path)
    sealed = _new_candidate("ghost_sealed", path, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("ghost_challenger", path, name="挑战者")
    _finish_battle_7(challenger)

    r = resolve_player_attack(challenger, "路人甲", [])
    assert r["success"] is False
    _cleanup(path)


def test_duel_opponent_reincarnator_can_cast_with_full_pool():
    """正常路径：死斗对手是轮回者，开场各得满一池法力（不再靠[回始]回填），
    对手可发动杀伐打到挑战者。"""
    path = "data/test_duel_oppcast.json"
    _cleanup(path)
    sealed = _new_candidate("oppcast_sealed", path, speed_points=4, name="封存贾凡")
    _finish_battle_7(sealed)
    challenger = _new_candidate("oppcast_challenger", path, speed_points=12, name="挑战贾凡")
    r = _finish_battle_7(challenger)
    assert r["result"]["final_crown"]["outcome"] == "duel_start"
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")

    assert challenger.state.player.current_mana == challenger.state.player.mana_limit
    assert opp.current_mana == opp.mana_limit
    rs = _begin_duel_round(challenger)
    assert rs["success"] is True
    assert [e for e in rs["result"].get("effects", []) if e.get("type") == "mana_refill"] == [], \
        "一池制：[回始]不再回填法力"
    assert challenger.state.player.current_mana == challenger.state.player.mana_limit

    # 测试夹具已显式声明挑战者优先权；轮回者让出一手后再由对手杀伐
    skip = challenger.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1, "target": opp.name,
    })
    assert skip["success"] is True, skip
    hp_before = challenger.state.player.current_hp
    cast = challenger.execute_action("use_daowen", {
        "actor": opp.name, "daowen_name": "杀伐", "x": 3, "target": "挑战贾凡",
    })
    assert cast["success"] is True, cast
    assert challenger.state.player.current_hp == hp_before - 9   # 杀伐3→X²=9（2026-09-13）
    assert opp.current_mana == opp.mana_limit - 3
    assert challenger.state.duel_turn == "player_side"
    _cleanup(path)


def test_duel_opponent_wave_hits_player_side_not_self():
    """边界：对手发动波及标记挑战者一侧后，其道纹同时作用于标记者（数值平分），不能打到自己"""
    path = "data/test_duel_oppwave.json"
    _cleanup(path)
    sealed = _new_candidate("oppwave_sealed", path, speed_points=4, name="封存贾凡")
    sealed.state.player.dao_wen["波及"] = DaoWenInstance(
        DaoWen(name="波及", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    sealed.state.player.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    _finish_battle_7(sealed)
    challenger = _new_candidate("oppwave_challenger", path, speed_points=12, name="挑战贾凡")
    challenger.state.friends.append(Entity(name="队友乙", entity_type="朋友",
                                           blood_limit=60, current_hp=60))
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    # 单行动契约：基础 1 出手，本用例要对手同一回合先【波及】再【杀伐】，
    # 用【疯狂】+3 把对手预算抬到 4 出手（与挑战者侧同一套加成，不是特例）。
    opp.add_status(StatusEffect(name="疯狂", value=3, remaining_rounds=-1, source="test"))
    _begin_duel_round(challenger)
    skip = challenger.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1, "target": opp.name,
    })
    assert skip["success"] is True, skip
    player = challenger.state.player
    friend = challenger.state.friends[0]
    refs = challenger.combat._combat_entity_refs()
    friend_ref = next(ref for ref, e in refs.items() if e is friend)
    # 对手标记挑战者与队友乙（波及X=2 消耗 3X=6 法力；新口径下对手法限只有 3，
    # 2026-11-01 重构2 起 current_mana 写入处封顶在[法限]，必须先抬法限）
    opp.mana_limit = 20
    opp.current_mana = 20
    r = challenger.execute_action("use_daowen", {
        "actor": opp.name, "daowen_name": "波及", "x": 2,
        "dodge_targets": [
            {"target_ref": "player:0", "dodge": False, "blood_shadow": False},
            {"target_ref": friend_ref, "dodge": False, "blood_shadow": False},
        ],
    })
    assert r["success"] is True, r
    assert player.has_status("波及") and friend.has_status("波及")
    hp_self = opp.current_hp
    hp_player = player.current_hp
    hp_friend = friend.current_hp
    # 死斗交替出手：测试单元直接切回对手行动侧（跳过中间一次玩家出手）。
    challenger.state.duel_turn = "opponent_side"
    # 对手发动杀伐4X=8伤打挑战者：波及平分 → 挑战者4 + 队友4，对手自己不掉血
    r2 = challenger.execute_action("use_daowen", {
        "actor": opp.name, "daowen_name": "杀伐", "x": 4, "target_ref": "player:0",
        "dodge": False, "blood_shadow": False,
    })
    assert r2["success"] is True, r2
    assert r2["execution"].get("wave_spread")
    assert opp.current_hp == hp_self
    assert player.current_hp == hp_player - 8   # 杀伐4→X²=16，波及两目标各分摊8
    assert friend.current_hp == hp_friend - 8
    _cleanup(path)


def test_duel_target_daowen_can_be_dodged_with_speed():
    """正常路径：杀伐带[目标]，对手有速度时可闪避，法力与出手仍扣除，生命不变"""
    path = "data/test_duel_dodge.json"
    _cleanup(path)
    sealed = _new_candidate("dodge_sealed", path, speed_points=8, name="封存贾凡")
    _finish_battle_7(sealed)
    challenger = _new_candidate("dodge_challenger", path, speed_points=12, name="挑战贾凡")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    _begin_duel_round(challenger)
    hp = opp.current_hp
    spd = opp.current_speed
    mana = challenger.state.player.current_mana
    r = challenger.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 3, "target": opp.name, "dodge": True,
    })
    assert r["success"] is True, r
    assert r["dodge"]["fully_dodged"] is True
    assert opp.current_hp == hp
    assert opp.current_speed == spd - 1
    assert challenger.state.player.current_mana == mana - 3
    _cleanup(path)


def test_duel_target_daowen_no_speed_cannot_dodge():
    """边界：速度为0时声明闪避失败，杀伐照常结算"""
    path = "data/test_duel_nododge.json"
    _cleanup(path)
    sealed = _new_candidate("nododge_sealed", path, speed_points=8, name="封存贾凡")
    _finish_battle_7(sealed)
    challenger = _new_candidate("nododge_challenger", path, speed_points=12, name="挑战贾凡")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    _begin_duel_round(challenger)
    opp.current_speed = 0
    hp = opp.current_hp
    r = challenger.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 3, "target": opp.name, "dodge": True,
    })
    assert r["success"] is True, r
    assert r["dodge"].get("fully_dodged") is False
    assert opp.current_hp == hp - 9   # 杀伐3→X²=9
    _cleanup(path)


# 【折速法印】的死斗发动用例随该遗物于 2026-09-13 一并删除——其"疲惫换法力"
# 效果已改为道纹【搏命】（2026-10-14 起并入【透支·疲惫通道】，搏命删除），回归见 tests/test_boming_removal.py。
# 2026-10-13：【三相残韵盘】删除，死斗开场已无可选遗物（optional_relics 恒为空）。


def test_duel_activate_relic_rejected_without_duel():
    """错误输入：没有死斗时不能发动死斗遗物"""
    engine = GameEngine(db_path="/tmp/linji_tests/test_duel_nrelic.db", rng_seed=1,
                         sealed_candidate_path="data/test_duel_nrelic.json")
    engine.execute_action("setup_attributes", {"blood_points": 11, "speed_points": 8, "mana_points": 6})
    finish_initial_daowen(engine)
    r = engine.execute_action("activate_duel_relic", {
        "side": "player_side", "relic": "猩红果实", "use": True,
    })
    assert r["success"] is False


def test_duel_opponent_cast_rejected_on_wrong_turn_and_without_mana():
    """错误输入：没轮到对手时不能发动；法力不足必须失败"""
    path = "data/test_duel_opperr.json"
    _cleanup(path)
    sealed = _new_candidate("opperr_sealed", path, speed_points=4, name="封存贾凡")
    _finish_battle_7(sealed)
    challenger = _new_candidate("opperr_challenger", path, speed_points=12, name="挑战贾凡")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    _begin_duel_round(challenger)

    assert challenger.state.duel_turn == "player_side"
    r1 = challenger.execute_action("use_daowen", {
        "actor": opp.name, "daowen_name": "杀伐", "x": 1, "target": "挑战贾凡",
    })
    assert r1["success"] is False
    assert "交替出手" in r1["error"]

    _begin_duel_round(challenger)
    challenger.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1, "target": opp.name,
    })
    assert challenger.state.duel_turn == "opponent_side"
    opp.current_mana = 0
    r2 = challenger.execute_action("use_daowen", {
        "actor": opp.name, "daowen_name": "杀伐", "x": 3, "target": "挑战贾凡",
    })
    assert r2["success"] is False
    assert "无法完整承担法力" in r2["error"]
    _cleanup(path)


def test_duel_round_end_keeps_both_reincarnator_mana():
    """DM裁定 2026-09-09：法力一池制——[敌回终]不再清空，剩余法力留到下一回合。"""
    path = "data/test_duel_manaclear.json"
    _cleanup(path)
    sealed = _new_candidate("manaclear_sealed", path, speed_points=4, name="封存贾凡")
    _finish_battle_7(sealed)
    challenger = _new_candidate("manaclear_challenger", path, speed_points=12, name="挑战贾凡")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    player = challenger.state.player
    # 只测双方面板法力保留；候选快照里的随机遗物不属于本断言范围。
    challenger.state.relics.clear()
    challenger.state.opponent_relics.clear()

    rs = _begin_duel_round(challenger)
    assert rs["success"] is True
    assert player.current_mana == player.mana_limit
    assert opp.current_mana == opp.mana_limit
    # 2026-11-01 重构2：写入当前法力时封顶在[法限]，先确保两条上限足够。
    player.mana_limit = max(player.mana_limit, 9)
    opp.mana_limit = max(opp.mana_limit, 11)
    player.current_mana = 9
    opp.current_mana = 11

    re = finish_duel_round(challenger)
    assert re["success"] is True, re
    effects = re["result"].get("effects", [])
    assert [e for e in effects if e.get("type") == "mana_clear"] == [], "不得再有清空条目"
    assert player.current_mana == 9, f"剩余法力应保留，实{player.current_mana}"
    assert opp.current_mana == 11, f"剩余法力应保留，实{opp.current_mana}"
    _cleanup(path)


def test_duel_leftover_actions_continue_when_other_exhausted():
    """正常路径：对手出手用尽后，挑战者余手连动，不换边、不作废"""
    path = "data/test_duel_leftover.json"
    _cleanup(path)
    sealed = _new_candidate("leftover_sealed", path, speed_points=4, name="对手")  # ceil(5/3)=2
    _finish_battle_7(sealed)
    challenger = _new_candidate("leftover_challenger", path, speed_points=12, name="挑战者")  # ceil(13/3)=5
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    # 本用例只量出手预算：敌方阵营收窄到那名轮回者，免得对手队友的余手让换边时机漂移。
    challenger.state.enemies = [e for e in challenger.state.enemies
                                if e is opp or e.entity_type != "轮回者"]
    challenger.state.enemies = [opp]
    player = challenger.state.player
    _begin_duel_round(challenger)

    # 本用例要验的是「对手出手用尽后余手连动」。所有角色基础出手 1，用【疯狂】制造出手差；
    # 2026-12-09 攻击流程删除后一次行动＝发动一次道纹＝付 1 出手：
    # 挑战者 1+3=4（4 次行动），对手夹具补到 2（2 次行动）。
    ATTACK_COST = 1
    player.add_status(StatusEffect(name="疯狂", value=3, remaining_rounds=-1, source="test"))
    arm_attacker(player)
    arm_attacker(opp)  # 对手：补预算（疯狂+1 → 2）
    # 本用例只量出手预算：阴阳 X=1 每次 1 点伤害、1 点法力，给足法力池隔离伤害。
    player.current_mana = 10
    opp.current_mana = 10
    player_budget = challenger.combat.single_round_action_count(player)
    opp_budget = challenger.combat.single_round_action_count(opp)
    assert player_budget > opp_budget, "本用例需要本侧出手多于对方"
    assert challenger.state.duel_turn == "player_side"
    opp_attacks = opp_budget // ATTACK_COST
    player_attacks = player_budget // ATTACK_COST
    assert opp_attacks >= 1 and player_attacks > opp_attacks

    for _ in range(opp_attacks):
        r_p = resolve_player_attack(challenger, "挑战者", [], arm=False)
        assert r_p["success"] is True, r_p
        assert challenger.state.duel_turn == "opponent_side"
        r_o = resolve_player_attack(challenger, opp.name, [], arm=False)
        assert r_o["success"] is True, r_o
        assert challenger.state.duel_turn == "player_side"


    assert opp.actions_used_this_round == opp_attacks * ATTACK_COST
    assert player.actions_used_this_round == opp_attacks * ATTACK_COST
    leftover = player_attacks - opp_attacks
    for index in range(leftover):
        rest = resolve_player_attack(challenger, "挑战者", [], arm=False)
        assert rest["success"] is True, rest
        if index < leftover - 1:
            assert challenger.state.duel_turn == "player_side", "对方出手已尽，本侧应连动"
    assert player.actions_used_this_round == player_attacks * ATTACK_COST
    # 双方出手都花完：进入统一回终，不再有哪一侧能继续行动。
    assert challenger.state.combat_subphase == "await_round_end"
    _cleanup(path)


def test_duel_round_end_zero_mana_no_crash():
    """边界：双方法力已是 0 时回终仍成功，不伪造清空"""
    path = "data/test_duel_zeromana.json"
    _cleanup(path)
    sealed = _new_candidate("zeromana_sealed", path, speed_points=4, name="封存贾凡")
    _finish_battle_7(sealed)
    challenger = _new_candidate("zeromana_challenger", path, speed_points=12, name="挑战贾凡")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    player = challenger.state.player
    # DM裁定 2026-09-09：死斗开场给满一池，故这里显式花光再造「0 法力」边界
    assert player.current_mana == player.mana_limit and opp.current_mana == opp.mana_limit
    player.current_mana = 0
    opp.current_mana = 0

    re = finish_duel_round(challenger)
    assert re["success"] is True, re
    effects = re["result"].get("effects", [])
    clears = [e for e in effects if e.get("type") == "mana_clear"]
    assert clears == []
    assert player.current_mana == 0
    assert opp.current_mana == 0
    _cleanup(path)


def test_duel_last_leftover_then_both_exhausted_rejects():
    """边界：余手打完后双方都没预算，任一侧再出手失败，不抛异常"""
    path = "data/test_duel_bothexhaust.json"
    _cleanup(path)
    sealed = _new_candidate("bothexhaust_sealed", path, speed_points=4, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("bothexhaust_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    player = challenger.state.player
    # 2026-10-13：遗物池删2件后随机发放漂移（双方万钧印→自伤致死触发死者之页，
    # 掩盖预算断言）；本测只关心出手预算，清空双方遗物钉死环境。
    challenger.state.relics = []
    challenger.state.opponent_relics = []
    player.relics = []
    opp.relics = []
    _begin_duel_round(challenger)

    # 2026-12-09：一次行动＝发动一次道纹＝付 1 出手。挑战者【疯狂】+5 → 预算 6
    # （6 次行动），对手夹具补到 2（2 次行动）；双方各打完后预算正好同时归零。
    player.add_status(StatusEffect(name="疯狂", value=5, remaining_rounds=-1, source="test"))
    arm_attacker(player)
    arm_attacker(opp)
    # 只量预算：阴阳 X=1 每次 1 点伤害、1 点法力，给足法力池免得余手没打完就断供。
    player.current_mana = 10
    opp.current_mana = 10
    # 严格交替两轮（各 2 手），随后对手耗尽、本侧余手连动 4 次。
    for _ in range(2):
        assert resolve_player_attack(challenger, "挑战者", [], arm=False)["success"]
        assert resolve_player_attack(challenger, opp.name, [], arm=False)["success"]
    for _ in range(4):
        r = resolve_player_attack(challenger, "挑战者", [], arm=False)
        assert r["success"] is True, r

    assert player.actions_used_this_round == 6
    assert opp.actions_used_this_round == 2

    extra_p = resolve_player_attack(challenger, "挑战者", [])
    assert extra_p["success"] is False
    assert "await_round_end" in extra_p["error"]

    extra_o = resolve_player_attack(challenger, opp.name, [])
    assert extra_o["success"] is False
    assert "await_round_end" in extra_o["error"]
    _cleanup(path)


def test_duel_still_rejects_wrong_side_while_other_has_actions():
    """错误输入：双方都有余手时，非当前边连出仍拒绝"""
    path = "data/test_duel_no_skip.json"
    _cleanup(path)
    sealed = _new_candidate("noskip_sealed", path, speed_points=4, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("noskip_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    _begin_duel_round(challenger)

    assert challenger.state.duel_turn == "player_side"
    first = resolve_player_attack(challenger, "挑战者", [])
    assert first["success"] is True
    assert challenger.state.duel_turn == "opponent_side"

    twice = resolve_player_attack(challenger, "挑战者", [])
    assert twice["success"] is False
    assert "交替出手" in twice["error"]
    assert challenger.state.player.actions_used_this_round == 1, "一次道纹行动付 1 出手"

    opp_ok = resolve_player_attack(challenger, opp.name, [])
    assert opp_ok["success"] is True
    _cleanup(path)


def test_duel_round_end_clears_nobody_mana():
    """对照（DM裁定 2026-09-09）：一池制下回终谁的法力都不清——朋友、双方轮回者一律保留。"""
    path = "data/test_duel_friendmana.json"
    _cleanup(path)
    sealed = _new_candidate("friendmana_sealed", path, speed_points=4, name="封存贾凡")
    _finish_battle_7(sealed)
    challenger = _new_candidate("friendmana_challenger", path, speed_points=12, name="挑战贾凡")
    _finish_battle_7(challenger)
    friend = Entity(name="旁观朋友", entity_type="朋友", blood_limit=20, current_hp=20,
                    mana_limit=10, current_mana=10)
    challenger.state.friends.append(friend)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    challenger.state.player.current_mana = 6
    opp.current_mana = 8

    re = finish_duel_round(challenger)
    assert re["success"] is True, re
    assert [e for e in re["result"].get("effects", []) if e.get("type") == "mana_clear"] == []
    assert friend.current_mana == 10
    assert challenger.state.player.current_mana == 6
    assert opp.current_mana == 8
    _cleanup(path)


def test_duel_opponent_dragon_bloodline_doubles_vs_challenger():
    """正常：对手持龙族血脉，打挑战者（非怪物）伤害翻倍；挑战者自己没有则不翻。"""
    path = "data/test_duel_opp_bloodline.json"
    _cleanup(path)
    sealed = _new_candidate("oppbl_sealed", path, speed_points=4, name="封存者")
    sealed.state.grant_relic("龙族血脉", "对非怪物翻倍", tag="龙族")
    _finish_battle_7(sealed)
    challenger = _new_candidate("oppbl_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    player = challenger.state.player
    assert challenger.state.side_has(opp, "龙族血脉")
    assert not challenger.state.side_has(player, "龙族血脉")
    # DM裁定 2026-09-10：轮回者[攻击力]=当前法力，写 attack_power 面板对轮回者无效，
    # 必须改 current_mana 才能真正设定其攻击力。
    opp.current_mana = 5
    dmg = challenger.combat.resolve_attack(opp, player, is_must_hit=True)
    assert dmg["damage_dealt"] == 10, "龙族血脉对轮回者翻倍：5×2"
    player.current_mana = 5
    dmg2 = challenger.combat.resolve_attack(player, opp, is_must_hit=True)
    assert dmg2["damage_dealt"] == 5, "无龙族血脉不翻倍"
    _cleanup(path)


def test_duel_opponent_blood_lineage_heals_at_round_end():
    """正常：对手持血族血脉，回终按本回合伤害回血；没造成伤害则流血20。"""
    path = "data/test_duel_opp_lineage.json"
    _cleanup(path)
    sealed = _new_candidate("opplin_sealed", path, speed_points=4, name="封存者")
    sealed.state.grant_relic("血族血脉", "回终回血或流血20", tag="血族")
    _finish_battle_7(sealed)
    challenger = _new_candidate("opplin_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    _begin_duel_round(challenger)
    opp.damage_dealt_this_round = 8
    opp.current_hp = max(1, opp.blood_limit - 20)
    hp = opp.current_hp
    re = finish_duel_round(challenger)
    heals = [e for e in re["result"]["effects"] if e.get("type") == "blood_lineage_heal"]
    assert any(e["entity"] == opp.name for e in heals)
    assert opp.current_hp == hp + 8

    _begin_duel_round(challenger)
    hp2 = opp.current_hp
    re2 = finish_duel_round(challenger)
    bleeds = [e for e in re2["result"]["effects"] if e.get("type") == "blood_lineage_bleed"]
    assert any(e["entity"] == opp.name for e in bleeds)
    assert opp.current_hp == hp2 - 20
    _cleanup(path)


def test_duel_opponent_longxi_hits_challenger_before_act():
    """正常：对手持龙息，挑战者行动前受 10×回合 必中伤害。"""
    path = "data/test_duel_opp_longxi.json"
    _cleanup(path)
    sealed = _new_candidate("opplx_sealed", path, speed_points=4, name="封存者")
    sealed.state.grant_relic("龙息", "敌方行动前受伤", tag="龙族")
    _finish_battle_7(sealed)
    challenger = _new_candidate("opplx_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    player = challenger.state.player
    _begin_duel_round(challenger)
    hp = player.current_hp
    r = challenger.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1, "target": opp.name,
    })
    assert r["success"], r
    assert player.current_hp == hp - 10
    _cleanup(path)


def test_duel_opponent_heart_and_tears_at_start():
    """正常：对手体外心脏翻自己；羔羊之泪开场打一轮全场50%。"""
    path = "data/test_duel_opp_art.json"
    _cleanup(path)
    sealed = _new_candidate("oppart_sealed", path, speed_points=4, name="封存者")
    sealed.state.artifacts_owned.extend(["体外心脏", "羔羊之泪"])
    base_bl = sealed.state.player.blood_limit
    base_hp = sealed.state.player.current_hp
    _finish_battle_7(sealed)
    challenger = _new_candidate("oppart_challenger", path, speed_points=12, name="挑战者")
    player_hp = challenger.state.player.current_hp
    r = _finish_battle_7(challenger)
    crown = r["result"]["final_crown"]
    assert crown["outcome"] == "duel_start"
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    assert opp.blood_limit == base_bl * 2
    assert opp.current_hp == base_hp  # 翻倍后再掉 50%
    assert challenger.state.player.current_hp == player_hp - (player_hp + 1) // 2
    _cleanup(path)


def test_duel_side_has_rejects_friend_and_missing_trait():
    """错误：朋友不继承轮回者袋子；没持有的名字 side_has 为假。"""
    path = "data/test_duel_sidehas_err.json"
    _cleanup(path)
    sealed = _new_candidate("sideerr_sealed", path, speed_points=4, name="封存者")
    sealed.state.grant_relic("龙族血脉", "", tag="龙族")
    _finish_battle_7(sealed)
    challenger = _new_candidate("sideerr_challenger", path, speed_points=12, name="挑战者")
    challenger.state.grant_relic("血族血脉", "", tag="血族")
    challenger.state.friends.append(Entity(
        name="跟班", entity_type="朋友", blood_limit=20, current_hp=20))
    _finish_battle_7(challenger)
    friend = next(f for f in challenger.state.friends if f.name == "跟班")
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    assert challenger.state.side_has(friend, "血族血脉") is False
    assert challenger.state.side_has(challenger.state.player, "龙族血脉") is False
    assert challenger.state.side_has(opp, "血族血脉") is False
    _cleanup(path)


def test_duel_deploy_employee_advances_turn():
    """正常：死斗派遣不花轮回者出手；本侧出手全花完后才换边（员工也有自己的出手）。

    规则正文·战斗行动：派遣[员工]「不消耗轮回者出手」。
    """
    path = "data/test_duel_deploy_turn.json"
    _cleanup(path)
    sealed = _new_candidate("deploy_sealed", path, speed_points=4, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("deploy_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    challenger.state.employees.append(Entity(
        name="打手", entity_type="员工", blood_limit=24, current_hp=24,
        attack_count=3, attack_power=6, is_deployed=False))
    _begin_duel_round(challenger)
    assert challenger.state.duel_turn == "player_side"
    r = challenger.execute_action("deploy_employee", {"name": "打手"})
    assert r["success"], r
    emp = next(e for e in challenger.state.employees if e.name == "打手")
    assert emp.is_deployed is True
    assert challenger.state.player.actions_used_this_round == 0, "派遣不消耗轮回者出手"
    assert challenger.state.duel_turn == "player_side"
    # 单行动契约：轮回者自己那一次出手用掉后立即换边；没轮到本侧时再出手被拒。
    player = challenger.state.player
    assert challenger.combat.single_round_action_count(player) == 1
    assert resolve_player_attack(challenger, "挑战者", [])["success"]
    assert challenger.state.duel_turn == "opponent_side"
    twice = resolve_player_attack(challenger, "挑战者", [])
    assert twice["success"] is False
    assert "交替出手" in twice["error"]
    # 派遣进来的打手有自己的出手预算：对手行动完、优先权回到本侧后仍可出手。
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    assert resolve_player_attack(challenger, opp.name, [])["success"]
    assert challenger.state.duel_turn == "player_side"
    assert resolve_player_attack(challenger, "打手", [])["success"]
    assert challenger.state.duel_turn == "opponent_side"
    _cleanup(path)


def test_duel_deploy_stays_when_opponent_exhausted():
    """边界：对手出手用尽后派遣不换边，本侧余手连动。"""
    path = "data/test_duel_deploy_leftover.json"
    _cleanup(path)
    sealed = _new_candidate("deployleft_sealed", path, speed_points=4, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("deployleft_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    opp = next(e for e in challenger.state.enemies if e.entity_type == "轮回者")
    challenger.state.employees.append(Entity(
        name="后援", entity_type="员工", blood_limit=24, current_hp=24,
        attack_count=3, attack_power=6, is_deployed=False))
    _begin_duel_round(challenger)
    # 同上：用【疯狂】+3 保证对手耗尽后挑战者仍有余手可派遣员工；
    # 2026-12-09 一次行动付 1 出手：对手基础预算 1，交替一轮正好打光。
    challenger.state.player.add_status(
        StatusEffect(name="疯狂", value=3, remaining_rounds=-1, source="test"))
    assert resolve_player_attack(challenger, "挑战者", [])["success"]
    assert resolve_player_attack(challenger, opp.name, [])["success"]
    assert opp.actions_used_this_round == 1, "对手基础预算 1 正好用尽"
    assert challenger.state.duel_turn == "player_side"
    r = challenger.execute_action("deploy_employee", {"name": "后援"})
    assert r["success"], r
    assert challenger.state.duel_turn == "player_side"
    _cleanup(path)


def test_duel_deploy_rejected_on_wrong_turn():
    """错误：没轮到挑战者时派遣必须拒绝，员工仍待命。"""
    path = "data/test_duel_deploy_wrong.json"
    _cleanup(path)
    sealed = _new_candidate("deploywrong_sealed", path, speed_points=4, name="对手")
    _finish_battle_7(sealed)
    challenger = _new_candidate("deploywrong_challenger", path, speed_points=12, name="挑战者")
    _finish_battle_7(challenger)
    challenger.state.employees.append(Entity(
        name="待命", entity_type="员工", blood_limit=24, current_hp=24,
        attack_count=3, attack_power=6, is_deployed=False))
    _begin_duel_round(challenger)
    assert resolve_player_attack(challenger, "挑战者", [])["success"]
    assert challenger.state.duel_turn == "opponent_side"
    r = challenger.execute_action("deploy_employee", {"name": "待命"})
    assert r["success"] is False
    assert "交替出手" in r["error"]
    emp = next(e for e in challenger.state.employees if e.name == "待命")
    assert emp.is_deployed is False
    assert challenger.state.player.actions_used_this_round == 1, "一次道纹行动付 1 出手"
    _cleanup(path)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
