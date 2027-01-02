# 层级：规则层
"""公共目标选择契约端到端（Issue #150 二B：【操纵】只控制选中的目标）。

三类提交方共用同一套 plan/commit 契约，本文件补齐此前缺失的端到端：
- 怪物阶段提交：无人代交时欠计划 fail-closed，控制者代交才结算并扣次；
- 怪物波及多目标：计划数必须覆盖全部选中数，按实际选中逐次扣次（F1）；
- NPC 自动消耗品：自主决策不越权（被操纵即跳过），控制者代交则正常结算；
- 自定义遗物按效果声明的目标数计划校验（F2b：自默认目标也占名额）；
- 欠计划提交在名额尚存时拒绝整次行动，名额耗尽属正常裁剪（F4）。
夹具沿用 tests/test_caozuo_chizhi.py（只测控制权，预算用【疯狂】补足）。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import custom_resources  # noqa: E402
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity  # noqa: E402
from engine.monster_phase_submit import daowen_submission  # noqa: E402
from engine.npc_consumables import auto_use_consumables  # noqa: E402
from tests.setup_support import hand_priority_to_player  # noqa: E402
from tests.test_caozuo_chizhi import _remaining, apply_caozuo, setup  # noqa: E402
from tests.test_daowen_wiring import _give, _monster  # noqa: E402


def _monster_phase_ready(engine) -> None:
    """直接构造可 prepare 的怪物阶段（白板回合之后、敌方持有优先权）。"""
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.turn_side = "opponent_side"
    engine.state.pending_monster_phase = {}
    engine.state.current_round = 2


def _prepare(engine) -> dict:
    prep = engine.execute_action("prepare_monster_phase", {})
    assert prep["success"], prep
    return prep["result"]


def _pick_option(prepared: dict, actor_ref: str, name: str) -> dict:
    actor = next(a for a in prepared["actors"] if a["actor_ref"] == actor_ref)
    return next(o for o in actor["daowen_options"] if o["name"] == name)


def _give_monster_daowen(monster: Entity, name: str, x: int) -> None:
    monster.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""),
        x_value=x,
    )
    monster.attribute_points = 100


# ---------------------------------------------------------------- 怪物阶段提交

def test_monster_phase_submission_requires_controller():
    """怪物阶段：无人代交被拒绝且零副作用；控制者代交才结算并扣次。"""
    e, p, a = setup("monster_submit")
    ctrl = _monster(e, "控者怪", hp=60)
    ctrl.attribute_points = 10  # 操纵改属性点2X（第2批§5甲）
    ctrl.mana_limit = ctrl.current_mana = 10  # 操纵代价＝法限X，施术者自付
    a.mana_limit = a.current_mana = 30
    _give_monster_daowen(a, "烁金", x=2)
    apply_caozuo(e, ctrl, a, x=2)

    _monster_phase_ready(e)
    prepared = _prepare(e)
    option = _pick_option(prepared, "enemy:0", "烁金")
    choice = {"actor_ref": "enemy:0",
              "daowen": daowen_submission(option, target_ref="player:0")}

    # 控制者是另一只怪物：自动代交只认玩家，submitter 为空 → 欠计划拒绝
    with pytest.raises(ValueError, match="操纵"):
        e.combat.resolve_monster_phase([choice], prepared=prepared)
    # 回滚按快照副本顶替外部创建的怪物（既有语义）：重绑存活实体再断言
    a = next(x for x in e.state.enemies if x.runtime_id == a.runtime_id)
    ctrl = next(x for x in e.state.enemies if x.runtime_id == ctrl.runtime_id)
    assert _remaining(e, a) == 2, "被拒绝的提交不得消耗【操纵】名额"
    assert not e.combat._monster_round_used(a), "被拒绝的提交不得留下已发动痕迹"

    # 控制者代交 → 校验通过、真结算、按选中扣次
    ok = e.combat.resolve_monster_phase([choice], prepared=prepared,
                                        submitter_ref=str(ctrl.runtime_id))
    assert ok, ok
    assert _remaining(e, a) == 1


def test_monster_wave_manipulated_plans_all_targets():
    """怪物波及多目标（F1）：计划数覆盖全部选中，2 个目标扣 2 次名额。"""
    e, p, a = setup("monster_wave")
    friend = Entity(name="队友", entity_type="轮回者",
                    blood_limit=60, current_hp=60)
    e.state.friends.append(friend)
    a.mana_limit = a.current_mana = 30
    _give_monster_daowen(a, "波及", x=2)
    apply_caozuo(e, p, a, x=3)  # 控制者＝玩家

    _monster_phase_ready(e)
    prepared = _prepare(e)
    option = _pick_option(prepared, "enemy:0", "波及")
    dao = daowen_submission(option)  # per_target：按 prepare 的合法目标自动选满
    choice = {"actor_ref": "enemy:0", "daowen": dao}
    assert len(dao.get("targets") or []) == 2, dao

    # 玩家是控制者 → 提交层自动代交（submitter＝控制者），无需显式传参
    ok = e.combat.resolve_monster_phase([choice], prepared=prepared,
                                        submitter_ref=str(p.runtime_id))
    assert ok, ok
    assert _remaining(e, a) == 1, "波及 2 个目标必须按计划扣 2 次名额"


# ---------------------------------------------------------------- NPC 自动消耗品

def test_npc_auto_consumable_manipulated():
    """NPC 自动消耗品：自主决策不越权（跳过并保留名额）；控制者代交则结算扣次。"""
    e, p, a = setup("npc_auto")
    a.mana_limit = a.current_mana = 30
    a.relics = [Consumable("灼罪钉", "", 1, 1)]
    apply_caozuo(e, p, a, x=3)

    # 控制者（玩家）代交 → 公共契约校验通过，真使用并扣次
    logs = auto_use_consumables(e.combat, a, submitter_ref=str(p.runtime_id))
    assert logs, "控制者代交的定向消耗品应正常结算"
    assert _remaining(e, a) == 2

    # 自主决策（无控制者代交）→ 不越权，物品与名额原样保留
    b = _monster(e, "自主怪", hp=60)
    b.mana_limit = b.current_mana = 30
    b.relics = [Consumable("灼罪钉", "", 1, 1)]
    apply_caozuo(e, p, b, x=2)
    assert auto_use_consumables(e.combat, b) == []
    assert _remaining(e, b) == 2
    assert b.relics[0].current_uses == 1


# ---------------------------------------------------------------- 自定义遗物（F2b）

def test_custom_relic_self_target_manipulated():
    """自定义遗物自默认目标也占名额：无控制者拒绝，代交后结算并扣次。"""
    e, p, a = setup("custom_relic")
    spec = {
        "name": "操纵测试镜",
        "category": "遗物",
        "settlement_category": "回血",
        "uses": 2,
        "summary": "使自身获得 5 点回复",
        "effects": [{"verb": "heal", "target": "self", "amount": 5}],
    }
    try:
        custom_resources.register(spec)
        a.mana_limit = a.current_mana = 30
        a.current_hp = 50
        a.relics = [Consumable(spec["name"], spec["summary"], 2, 2)]
        apply_caozuo(e, p, a, x=3)

        # 未代交：计划数按效果声明＝1，无控制者 → 欠计划拒绝（不得绕过）
        blocked = e.execute_action("use_relic",
                                   {"actor_ref": "enemy:0", "name": spec["name"]})
        assert not blocked["success"] and "操纵" in blocked["error"], blocked
        assert _remaining(e, a) == 3

        ok = e.execute_action("use_relic",
                              {"actor_ref": "enemy:0", "name": spec["name"],
                               "controller_ref": "player:0"})
        assert ok["success"], ok
        assert a.current_hp == 55, "控制者代交后遗物必须真结算"
        assert _remaining(e, a) == 2
    finally:
        custom_resources.clear()


# ---------------------------------------------------------------- 玩家侧多目标

def test_player_wave_requires_controller_refs_and_deducts_each():
    """玩家波及多目标：无 controller_refs 拒绝；按选中顺序逐次校验并扣次。"""
    e, p, a = setup("player_wave")
    _give(p, "波及")
    _monster(e, "第二靶", hp=80)
    # 受术者（怪）付操纵属性点2X（第2批§5甲）：补其池
    for _e in e.state.enemies:
        if _e.name == "受术者":
            _e.attribute_points = 10
    apply_caozuo(e, a, p, x=2)  # 受术者是控制者
    hand_priority_to_player(e)  # 夹具默认把优先权交给敌方；本例玩家要出手
    e.combat._ended_turn_sides.discard("player_side")  # 撤销夹具的「玩家已交出」声明
    params = {
        "actor_ref": "player:0",
        "daowen_name": "波及",
        "x": 2,
        "targets": [{"target_ref": "enemy:0"}, {"target_ref": "enemy:1"}],
        "trigger_spell_choices": {},
    }

    blocked = e.execute_action("use_daowen", dict(params))
    assert not blocked["success"] and "操纵" in blocked["error"], blocked
    assert _remaining(e, p) == 2

    controller = str(a.runtime_id)
    ok = e.execute_action("use_daowen",
                          dict(params, controller_refs=[controller, controller]))
    assert ok["success"], ok
    assert _remaining(e, p) is None, "2 个选中必须逐次扣完 2 次名额（耗尽＝状态移除）"


# ---------------------------------------------------------------- 欠计划 fail-closed（F4）

def test_underplanned_commit_fail_closed_only_with_live_slots():
    """欠计划提交：名额尚存→拒绝整次；名额已在计划中耗尽→正常裁剪；未被操纵→不校验。"""
    e, p, a = setup("underplan")
    apply_caozuo(e, p, a, x=3)
    plan = e.combat.plan_selections(a, 1, {"controller_ref": str(p.runtime_id)})
    assert len(plan) == 1
    with pytest.raises(ValueError, match="计划"):
        e.combat.commit_actual_selections(a, plan, 2)
    assert _remaining(e, a) == 3, "被拒绝的提交不得扣次"

    # 名额恰好在计划中耗尽：实际选中多于计划属正常（状态已到期，由本人选择）
    b = _monster(e, "名额耗尽", hp=50)
    apply_caozuo(e, p, b, x=1)
    plan_b = e.combat.plan_selections(b, 1, {"controller_ref": str(p.runtime_id)})
    e.combat.commit_actual_selections(b, plan_b, 2)
    assert _remaining(e, b) is None, "名额耗尽＝状态移除（耗尽＝键不存在）"

    # 未被操纵：保持原行为，按实际数裁剪提交，不校验
    free = _monster(e, "无操纵", hp=60)
    e.combat.commit_actual_selections(free, [], 2)
