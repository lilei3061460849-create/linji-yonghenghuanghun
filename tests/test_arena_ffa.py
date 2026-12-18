"""养蛊场（怪物互斗训练模式）的引擎闸门与失败品判据。

覆盖三件事（全部由基础规则决定，引擎里没有「养蛊场模式」开关）：
  1. 二元敌我（默认阵营）：怪物的合法攻击目标只有玩家侧，怪物之间不能互相攻击；
  2. 多阵营：给每只怪物填不同的 `camp` 后，怪物按「阵营不同即敌对」互相攻击；
     观众用通用属性 `in_combat=False` 表达「不在场上」，不占出手权、不进合法目标；
  3. 「自己行动导致自己死亡＝失败品」：训练器把它记为 self_kill 且适应度 0。
"""
from __future__ import annotations
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "sim"))

import monster_arena as arena  # noqa: E402
from engine.models import StatusEffect  # noqa: E402
from engine.daowen import DaoWenEngine  # noqa: E402
from tests.setup_support import hand_priority_to_enemy  # noqa: E402


def _lineup(n: int = 2) -> list[dict]:
    """养蛊场出手/自由行动测试要求每只参赛怪至少有一条现行可发动道纹。"""
    DaoWenEngine.register_all()
    eligible = [d for d in arena.monster_pool()
                if any(name in DaoWenEngine._registry for name in d.get("dao_wen", []))]
    return [dict(d) for d in eligible[:n]]


def _prepare(e):
    prep = e.execute_action("prepare_monster_phase", {})
    assert prep["success"], prep.get("error")
    return prep["result"]


def test_default_battle_attack_targets_are_player_side_only():
    """默认（闸门关闭）：怪物的**攻击**合法目标只有玩家侧，且真的打不到别的怪物。

    道纹的 target_options 不在此断言：闸门关闭时该分支走的是改动前逐字节相同的旧代码，
    旧行为本来就允许怪物道纹把其它怪物列为可选目标（属既有语义，本次未动）。
    """
    e = arena.build_arena(_lineup(2))
    # 回到默认二元敌我：观众参战、所有怪物同属敌方阵营。
    e.state.player.in_combat = True
    for monster in e.state.enemies:
        monster.camp = ""
    hand_priority_to_enemy(e)   # 声明轮回者这一手已交出，敌方才能准备
    res = _prepare(e)
    assert res["actors"], "应当有可行动怪物"
    for actor in res["actors"]:
        refs = {t["ref"] for t in actor["attack_target_options"]}
        assert "player:0" in refs
        assert not any(r.startswith("enemy:") for r in refs), \
            "闸门关闭时怪物不得把其它怪物列为攻击目标"

    # 行为面复核：硬把攻击目标顶成另一只怪物，必须被拒
    actor = res["actors"][0]
    hit = {"dodge": False, "blood_shadow": False,
           "spell_choices": {"before": {}, "after": {}}}
    # 一次提交只含一个行动：这里测的是攻击目标闸门，故只提交攻击组。
    rogue = {"actor_ref": actor["actor_ref"], "daowen": None,
             "attack_actions": [{"hits": [dict(hit, target_ref="enemy:1")
                                          for _ in range(max(1, actor["base_hits_per_attack"]))]}
                                for _ in range(max(1, actor["base_attack_actions"]))]}
    out = e.execute_action("resolve_monster_phase", {"token": res["token"], "choices": [rogue]})
    assert not out["success"], "闸门关闭时怪物攻击另一只怪物必须被引擎拒绝"


def test_arena_ffa_lets_monsters_fight_each_other():
    """打开闸门：怪物可以把其它怪物列为目标，并且真的能打掉对方的生命。"""
    e = arena.build_arena(_lineup(2))
    assert e.state.player.in_combat is False, "观众不参战（通用属性，不是模式开关）"
    assert e.state.camp_of(e.state.enemies[0]) != e.state.camp_of(e.state.enemies[1]), \
        "养蛊场里每只怪物自成一营，敌对关系由阵营推导"
    res = _prepare(e)
    actor = next(a for a in res["actors"] if a["actor_ref"] == "enemy:0")
    rival_refs = {t["ref"] for t in actor["attack_target_options"]}
    assert "enemy:1" in rival_refs, "养蛊场里 0 号怪必须能把 1 号怪列为攻击目标"
    assert "player:0" not in rival_refs, "观众（玩家侧）不参战，不该出现在目标里"

    rival = e.state.enemies[1]
    hp_before = rival.current_hp
    # 一次提交只含一个行动。裁定 B（2026-12-02）后怪物普攻＝【太极】且 prepare
    # 恒给 base_attack_actions=0（不持太极不能攻击），打怪改走单槽道纹。
    choice = {"actor_ref": "enemy:0",
              "daowen": {"name": "阴阳", "x": 1, "dodge": False, "blood_shadow": False,
                         "target_ref": "enemy:1"},
              "attack_actions": []}
    out = e.execute_action("resolve_monster_phase",
                           {"token": res["token"], "choices": [choice]})
    assert out["success"], out.get("error")
    assert e.state.enemies[1].current_hp < hp_before, "养蛊场里怪物应当能打掉对手生命"


def test_arena_ffa_allows_single_and_full_actor_submissions():
    """养蛊场既能逐个 actor 交替提交，也接受 prepare 快照的完整多 actor 批次。"""
    e = arena.build_arena(_lineup(2))
    res = _prepare(e)
    actor = res["actors"][0]
    # 裁定 B 后怪物普攻恒为 0 组（不持太极不能攻击）：合法单槽行动＝一个道纹。
    one = {"actor_ref": actor["actor_ref"],
           "daowen": {"name": "阴阳", "x": 1, "dodge": False, "blood_shadow": False,
                      "target_ref": actor["attack_target_options"][0]["ref"]},
           "attack_actions": []}
    ok = e.execute_action("resolve_monster_phase", {"token": res["token"], "choices": [one]})
    assert ok["success"], f"养蛊场应当接受单 actor 提交: {ok.get('error')}"
    assert e.state.combat_subphase == "player_actions", "还有怪物没出手，子阶段应退回玩家行动阶段"

    # 多 actor 批次必须覆盖完整 prepare 快照，且每个 actor 仍只提交一个真实行动。
    e2 = arena.build_arena(_lineup(2))
    res2 = _prepare(e2)
    both = []
    for a2 in res2["actors"]:
        ref2 = a2["attack_target_options"][0]["ref"]
        both.append({"actor_ref": a2["actor_ref"],
                     "daowen": {"name": "阴阳", "x": 1, "dodge": False,
                                "target_ref": ref2},
                     "attack_actions": []})
    out2 = e2.execute_action("resolve_monster_phase", {"token": res2["token"], "choices": both})
    assert out2["success"], f"完整多 actor 批次应被接受: {out2.get('error')}"
    assert e2.state.pending_monster_phase == {}, "完整批次成功后必须清除 pending token"
    assert len(out2["result"]["details"]) >= len(res2["actors"]), out2["result"]
    assert all(m.net_change_this_round for m in e2.state.enemies), "批次内每个真实行动者都应单独记净变化"


def test_ffa_self_kill_is_scored_zero():
    """自己折腾没了自己（连续空转喂出【凡庸】）＝失败品，适应度 0。

    场景控制（2026-12-09 迁移）：裁定 B 后怪物普攻＝【太极】且 prepare 恒给
    base_attack_actions=0，旧的「0 伤普攻空转」路径已不存在；改为摘光双方道纹
    （含先天天生的【逃离】【全力】），让全场都只能空转——回终的【凡庸】连续
    五回合无净变化把它们自己结算掉。回终由 run_match 的「整轮无人出手→强制
    回终」兜底推进，否则子阶段卡死、凡庸永远等不到结算。
    """
    def _setup(e):
        for monster in e.state.enemies:
            monster.dao_wen.clear()              # 摘光道纹（含先天）→ 双方空转
        idle = e.state.enemies[0]
        idle.blood_limit = idle.current_hp = 5_000   # 血厚：这条命不是对手拿走的
    res = arena.run_match(_lineup(2), dict(arena.DEFAULT_WEIGHTS), seed=0, max_rounds=7,
                          setup=_setup)
    assert res["stats"][0]["self_kill"] is True, "连续空转应当被【凡庸】判定为失败品"
    assert arena.fitness(res, 0, dict(arena.DEFAULT_WEIGHTS)) == 0.0


def _free_env(n=2):
    e = arena.build_arena(_lineup(n), free_actions=True)
    res = _prepare(e)
    return e, res


def _hit(ref):
    return {"dodge": False, "blood_shadow": False,
            "spell_choices": {"before": {}, "after": {}}, "target_ref": ref}


def test_free_actions_switch_no_longer_allows_bundled_submission():
    """一次提交＝一个真实行动：旧的「攻击×2／道纹×2／一攻一道纹」候选必须被拒。

    沿革：2026-10-03 的「怪物行动自由化（每回合 2 槽）」已被统一交替出手取代——
    《规则正文·战斗行动》第 7 条／怪物条目要求「按当前优先权每次只提交一个行动，
    不得把攻击与道纹打包」。引擎里没有任何「自由行动」开关，
    `attack_slots + dao_slots != 1` 对所有战斗硬拒。
    """
    # 攻击×2（把两组命中塞进同一次提交）→ 必须被拒
    e, res = _free_env()
    a = next(x for x in res["actors"] if x["actor_ref"] == "enemy:0")
    ref = a["attack_target_options"][0]["ref"]
    hits = max(1, a["base_hits_per_attack"])
    out = e.execute_action("resolve_monster_phase", {"token": res["token"], "choices": [
        {"actor_ref": "enemy:0", "daowen": None,
         "attack_actions": [{"hits": [_hit(ref) for _ in range(hits)]} for _ in range(2)]}]})
    assert not out["success"], "两组攻击不得打包进一次提交"
    assert "1个行动" in out["error"] or "attack_actions" in out["error"], out["error"]

    # 一攻一道纹 → 必须被拒
    e, res = _free_env()
    a = next(x for x in res["actors"] if x["actor_ref"] == "enemy:0")
    opt = a["daowen_options"][0]
    ref = a["attack_target_options"][0]["ref"]
    hits = max(1, a["base_hits_per_attack"])

    def dao(o):
        cand = {"name": o["name"], "x": 1, "dodge": False, "blood_shadow": False}
        if o["name"] == "变形":
            cand["identity"] = "怪物"
        if o.get("requires_target"):
            cand["target_ref"] = ref
        return cand

    out = e.execute_action("resolve_monster_phase", {"token": res["token"], "choices": [
        {"actor_ref": "enemy:0", "daowen": dao(opt),
         "attack_actions": [{"hits": [_hit(ref) for _ in range(hits)]}]}]})
    assert not out["success"], "道纹与攻击不得打包成同一次提交"
    # 打包必被拒；报错文案取决于哪条闸门先命中（base_attack_actions=0 的
    # 「attack_actions必须为空」或单行动契约的「1个行动」）。
    assert "1个行动" in out["error"] or "attack_actions" in out["error"], out["error"]

    # 同一次提交塞两个道纹 → 必须被拒
    e, res = _free_env()
    a = next(x for x in res["actors"] if x["actor_ref"] == "enemy:0")
    opts = a["daowen_options"]
    if len(opts) >= 2:
        out = e.execute_action("resolve_monster_phase", {"token": res["token"], "choices": [
            {"actor_ref": "enemy:0", "daowen": dao(opts[0]), "daowen_2": dao(opts[1]),
             "attack_actions": []}]})
        assert not out["success"], "一次提交只能有一个道纹行动"
        assert "1个行动" in out["error"], out["error"]

    # 单槽：一个道纹（无攻击）与一组攻击，都必须能正常结算
    e, res = _free_env()
    a = next(x for x in res["actors"] if x["actor_ref"] == "enemy:0")
    ok = e.execute_action("resolve_monster_phase", {"token": res["token"], "choices": [
        {"actor_ref": "enemy:0", "daowen": dao(a["daowen_options"][0]), "attack_actions": []}]})
    assert ok["success"], ok.get("error")


def test_free_actions_round_advances_even_without_attacks():
    """只发道纹、不打人的回合也要正常走完（不得卡在玩家行动阶段）——引擎路由回归。

    交替出手下每只怪一步：prepare → 提交一个道纹 → 换下一只，全部走完才回终。
    """
    # 每只怪出厂只有 1 出手：发完一个道纹预算即尽，正好覆盖"没有攻击也能走完回合"。
    e = arena.build_arena(_lineup(2), free_actions=True, attack_budget=False)
    for _ in range(len(e.state.enemies)):
        res = _prepare(e)
        actor = next(a for a in res["actors"]
                     if e.state.enemies[int(a["actor_ref"].split(":")[1])]
                     .actions_used_this_round < 1)
        opts = actor["daowen_options"]
        assert opts, "测试怪应当有合法道纹"
        target_ref = actor["attack_target_options"][0]["ref"]
        dx = {"name": opts[0]["name"], "x": 1, "dodge": False, "blood_shadow": False}
        if opts[0]["name"] == "变形":
            dx["identity"] = "怪物"
        if opts[0].get("requires_target"):
            dx["target_ref"] = target_ref
        choice = {"actor_ref": actor["actor_ref"], "daowen": dx, "attack_actions": []}
        out = e.execute_action("resolve_monster_phase",
                               {"token": res["token"], "choices": [choice]})
        assert out["success"], out.get("error")
    assert e.state.combat_subphase == "await_round_end", \
        "全部怪物（只有道纹、没有攻击）出手后，回合应当可以推进到回终"
    assert e.execute_action("round_end", {})["success"]


def test_single_action_contract_rejects_bundling_without_any_switch():
    """单行动契约无需开关：单槽道纹照常合法，但「道纹＋攻击」打包仍被拒。

    裁定 B（2026-12-02）后怪物普攻＝【太极】且 prepare 恒给 base_attack_actions=0
    （不持太极不能攻击），养蛊场里合法的单槽行动只剩道纹——契约本身不变：
    一次提交恰好一个真实行动。
    """
    e = arena.build_arena(_lineup(2))
    res = _prepare(e)
    a = next(x for x in res["actors"] if x["actor_ref"] == "enemy:0")
    ref = a["attack_target_options"][0]["ref"]
    ok = e.execute_action("resolve_monster_phase", {"token": res["token"], "choices": [
        {"actor_ref": "enemy:0",
         "daowen": {"name": "阴阳", "x": 1, "dodge": False, "blood_shadow": False,
                    "target_ref": ref},
         "attack_actions": []}]})
    assert ok["success"], ok.get("error")

    e2 = arena.build_arena(_lineup(2))
    res2 = _prepare(e2)
    a2 = next(x for x in res2["actors"] if x["actor_ref"] == "enemy:0")
    ref2 = a2["attack_target_options"][0]["ref"]
    dx = {"name": "阴阳", "x": 1, "dodge": False, "blood_shadow": False,
          "target_ref": ref2}
    out = e2.execute_action("resolve_monster_phase", {"token": res2["token"], "choices": [
        {"actor_ref": "enemy:0", "daowen": dx,
         "attack_actions": [{"hits": [_hit(ref2) for _ in range(max(1, a2["base_hits_per_attack"]))]}]}]})
    assert not out["success"], "不得把道纹与攻击打包"
    # 打包必被拒；报错文案取决于哪条闸门先命中（base_attack_actions=0 的
    # 「attack_actions必须为空」或单行动契约的「1个行动」）。
    assert "1个行动" in out["error"] or "attack_actions" in out["error"], out["error"]


def test_self_kill_rule_has_teeth():
    """失败品判据「有牙」：同为「杀了两只后自己作死」，判 0 vs 不判 0 的差别可观测。"""
    stat = {"self_kill": True, "deaths": 1, "kills": 2, "zero_damage_rounds": 0,
            "dmg_out": 150, "dmg_taken": 40, "casts": 3, "rounds_acted": 4}
    res = {"stats": {0: dict(stat)}, "survivors": [1], "lineup": ["A", "B"], "rounds": 4}
    assert arena.fitness(res, 0, dict(arena.DEFAULT_WEIGHTS)) == 0.0
    assert arena.fitness(res, 0, dict(arena.DEFAULT_WEIGHTS), cull_self_kill=False) > 0.5


def test_ffa_kill_is_rewarded():
    """击杀对手 = 加分（适应度里含击杀项，且赢家不为 0）。"""
    res = arena.run_match(_lineup(2), dict(arena.DEFAULT_WEIGHTS), seed=0, max_rounds=8,
                          setup=lambda e: setattr(e.state.enemies[0], "current_hp", 1))
    killer = [i for i, s in res["stats"].items() if s["kills"] > 0]
    assert killer, "应当出现击杀"
    assert res["stats"][killer[0]]["self_kill"] is False
    assert arena.fitness(res, killer[0], dict(arena.DEFAULT_WEIGHTS)) > 0
