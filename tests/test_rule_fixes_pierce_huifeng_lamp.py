# 层级：规则层
"""贯穿 / 回锋刀失速 / 守夜灯敌回 口径修正。

1. 贯穿：你造成的伤害（道纹/遗物/雕塑等）一律无视格挡，不只普攻。
2. 回锋刀：当前速度实际变化（增加或减少）即触发，每次固定5点伤害；折速疲惫必须提交目标。
3. 守夜灯：每经历一个回合，在[回增]加等同于当前世界回合数的法力，不清空。

每条覆盖正常路径 / 边界 / 非法输入。
"""
from __future__ import annotations

import math
import os
import sys

import pytest

from tests.setup_support import begin_battle, begin_round, finish_initial_daowen, strip_monster_relics
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.mechanisms import Phase
from engine.models import DaoWen, DaoWenInstance, Entity, Relic, StatusEffect


def _engine(tmp_path, suffix="fix"):
    e = GameEngine(db_path=str(tmp_path / f"{suffix}.db"), rng_seed=3)
    e.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11,  "mana_points": 6,
    })
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = e.execute_action("setup_choose_region", {"region": "罪孽都市"})
    e.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    # 各用例自行添加目标遗物，清空随机遗物以隔离无关被动效果。
    e.state.relics.clear()
    e.state.energy = 0
    return e


def _give(entity, name, x=1):
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""),
        x_value=x,
    )


def _monster_phase_no_attack(engine):
    prepared = engine.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    choices = []
    from engine.monster_phase_submit import daowen_choice_from
    for actor in prepared["result"]["actors"]:
        # 单槽＝一个道纹；独立攻击入口已删除（Issue #150 P3）。
        dw = daowen_choice_from(actor) if actor["daowen_options"] else None
        choices.append({"actor_ref": actor["actor_ref"], "daowen": dw})
    return engine.execute_action("resolve_monster_phase", {
        "token": prepared["result"]["token"], "choices": choices,
    })


# ---------- 贯穿 ----------

def test_shaifa_direct_life_loss_ignores_shield_with_pierce(tmp_path):
    """杀伐本身是直接失去生命；持贯穿不会把它重新变成伤害，格挡不动。"""
    e = _engine(tmp_path, "pierce_ok")
    begin_battle(e)
    begin_round(e)
    p, m = e.state.player, e.state.enemies[0]
    m.shield = 40
    m.current_hp = m.blood_limit = 80
    p.add_status(StatusEffect(name="贯穿", value=1, remaining_rounds=-1, source="test"))
    p.current_mana = 20
    hp, sh = m.current_hp, m.shield
    r = e.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 10, "target_ref": "enemy:0",
          "trigger_spell_choices": {},
    })
    assert r["success"], r
    assert m.shield == sh, "杀伐直接失去生命，不消耗格挡"
    assert m.current_hp == max(0, hp - 10 * 10)   # 杀伐X：直接失去X²生命


def test_pierce_does_not_rewrite_cost_damage(tmp_path):
    """边界：贯穿不把生命支付改成伤害；支付仍不消耗格挡。"""
    e = _engine(tmp_path, "pierce_bound")
    begin_battle(e)
    p = e.state.player
    p.add_status(StatusEffect(name="贯穿", value=1, remaining_rounds=-1, source="test"))
    p.shield = 30
    hp = p.current_hp
    e.combat.pay_numeric_cost(p, "生命", 8)
    assert p.shield == 30
    assert p.current_hp == hp - 8


def test_shaifa_direct_life_loss_ignores_shield_without_pierce(tmp_path):
    """对照：没有贯穿也一样，杀伐不经过伤害与格挡管线。"""
    e = _engine(tmp_path, "pierce_no")
    begin_battle(e)
    begin_round(e)
    p, m = e.state.player, e.state.enemies[0]
    m.shield = 40
    m.blood_limit = 80
    m.current_hp = 80
    p.current_mana = 20
    r = e.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 10, "target_ref": "enemy:0",
          "trigger_spell_choices": {},
    })
    assert r["success"], r
    assert m.shield == 40
    assert m.current_hp == max(0, 80 - 10 * 10)


# ---------- 回锋刀 ----------
# 2026-10-11 清理：这里原有 3 条用【苍白之花】战始疲惫5 驱动失速来测回锋刀的用例。
# 该战始触发点是硬编码的遗物联动（回锋刀挂在「苍白之花是否付疲惫5」上），
# 索引里回锋刀只有「每失去1点速度后」与[回始]两个触发点，故按 # 「按照索引重写程序」删除该联动，3 条用例随之删除。
# 两个合法触发点的覆盖：失速即时伤见 tests/test_speed_context_compat.py，
# 洗劫截取回锋刀伤害见 tests/test_relic_field_triggers.py，回始缺口伤见下面这条。







def test_round_start_gap_damage_is_separate_from_zhesu(tmp_path):
    """边界：失速即时伤与回始缺口伤是两条独立条款，不互相吞掉。

    2026-10-11：失速来源由已删除的战始联动改为战中失速，条款本身不变。
    """
    e = _engine(tmp_path, "hf_gap")
    e.state.relics.append(Relic("回锋刀", ""))
    p = e.state.player
    p.mana_limit = max(p.mana_limit, 8)
    begin_battle(e, relic_choices={})
    p.current_mana = p.mana_limit
    # 2026-10-12 出怪下界 1→2：第1场可能出 2 只怪。本条要验的是「失速即时伤」与
    # 「回始缺口伤」两条独立条款的数值，靶子必须唯一且活得过 30 点总伤，
    # 否则第二只怪参战/靶子提前阵亡都会把断言变成 0 == 负数。
    e.state.enemies[:] = e.state.enemies[:1]
    from tests.setup_support import strip_monster_relics
    strip_monster_relics(e)   # 任务单一后怪物随机遗物按 P 抽取，先隔离再断言精确数值
    m = e.state.enemies[0]
    m.blood_limit = max(m.blood_limit, 200)
    m.current_hp = m.blood_limit
    # 战中失去法力5点（不依赖任何战始遗物联动）→ 回锋刀按"一次变化=5伤"即时结算
    e.combat._remember_huifeng_target(p, "enemy:0")
    p.current_mana -= 5
    p.notify_mana_changed(p.current_mana + 5, p.current_mana)
    after_loss = m.current_hp
    begin_round(e, relic_choices={"回锋刀": {"enemy_index": 0}})
    assert after_loss == m.blood_limit - 4      # 一次法力变化以阴阳2造成4伤，与幅度无关
    assert m.current_hp == after_loss - 15      # 回始按缺口(法限-当前法力)=5 再打15


def test_round_start_huifeng_fizzles_when_no_enemy_alive(tmp_path):
    """边界（2026-10-14 修 bone_angel/wushen 红）：回锋刀回始缺口伤>0，但场上
    无存活敌人（如【封印】暂离未回场）→ 不发 demand、直接哑火，不得整单报错。

    引擎此前要求不可能的提交（可选[]），整局 sim 被误标 invalid。
    任务单一（2026-12-29）后增援队列已废除；"战斗未结束"的等价前置改用封印暂离队列。
    """
    e = _engine(tmp_path, "hf_empty")
    e.state.relics.append(Relic("回锋刀", ""))
    p = e.state.player
    p.mana_limit = max(p.mana_limit, 8)
    p.current_mana = p.mana_limit - 5  # 缺口5 → 缺口伤15
    begin_battle(e, relic_choices={})
    e.state.enemies[:] = e.state.enemies[:1]
    m = e.state.enemies[0]
    m.is_alive = False
    m.current_hp = 0
    monster = Entity(name="暂离怪", entity_type="怪物", blood_limit=10, current_hp=10,
                     mana_limit=0, current_mana=0)
    e.state.delayed_monster_reentries.append(
        {"monster": monster, "return_round": 99, "delay_rounds": 5,
         "home": "enemies", "index": 0})   # 封印暂离未回场：战斗未结束
    r = begin_round(e, relic_choices={})
    assert r["success"], r.get("error")


# ---------- 守夜灯 ----------

def test_lamp_grants_at_round_increase_and_keeps_it(tmp_path):
    """正常路径：世界回合递增后的[回增]授予法力，怪物阶段不重复授予也不清空。"""
    e = _engine(tmp_path, "lamp_ok")
    e.state.relics.append(Relic("守夜灯", ""))
    begin_battle(e)
    p = e.state.player
    # 返工单 #181-5：罪孽都市怪物补充池新增【波及】等分摊支付型道纹（标记
    # 玩家后按规则分摊灯授予的法力），且怪物打中人会触发【饥荒的偏爱】削法限。
    # 本测试只关心灯的授予与保留——按仓库口径 strip_monster_relics、摘掉
    # 分摊型道纹，并把偏爱列表一并摘掉（饥荒的偏爱按 preferences 列表结算，
    # 只清遗物拦不住）。
    strip_monster_relics(e)
    share_daowen = {"波及", "豪夺", "典当", "点金", "交易"}
    for enemy in e.state.enemies:
        enemy.preferences = []
        for name in list(enemy.dao_wen):
            if name in share_daowen:
                del enemy.dao_wen[name]
    # 满池时授予会被上限全额吃掉，先花干净再看自然回合的[回增]授予。
    p.current_mana = 0
    begin_round(e)
    round_no = e.state.current_round
    expected = min(p.mana_limit, round_no)
    assert p.current_mana == expected
    # 所有战斗共用交替优先权：玩家显式跳过后才轮到敌方行动。
    skipped = e.execute_action("skip", {"actor_ref": "player:0"})
    assert skipped["success"], skipped
    phase = _monster_phase_no_attack(e)
    assert phase["success"], phase
    assert not [d for d in phase["result"]["details"] if d.get("type") == "shouyedeng_grant"]
    assert not [d for d in phase["result"]["details"] if d.get("type") == "shouyedeng_clear"]
    assert p.current_mana == expected


def test_lamp_grant_is_capped_by_mana_limit(tmp_path):
    """边界：授予量＝当前世界回合数，落地后不得超过[法限]。"""
    e = _engine(tmp_path, "lamp_bound")
    e.state.relics.append(Relic("守夜灯", ""))
    p = e.state.player
    p.mana_limit = 21
    p.current_mana = 0
    e.state.current_round = 11
    e.combat._dispatch_phase(Phase.ROUND_INCREASE, target=p)
    assert p.current_mana == 11
    # 贴着上限时溢出丢弃
    p.current_mana = 20
    e.state.current_round = 21
    e.combat._dispatch_phase(Phase.ROUND_INCREASE, target=p)
    assert p.current_mana == 21


def test_lamp_does_not_grant_without_the_relic(tmp_path):
    """非法/对照：没有守夜灯时[回增]不授予任何法力。"""
    e = _engine(tmp_path, "lamp_empty")
    e.state.relics.clear()
    begin_battle(e)
    e.state.enemies.clear()
    begin_round(e)
    p = e.state.player
    p.current_mana = 0
    e.combat._dispatch_phase(Phase.ROUND_INCREASE, target=p)
    assert p.current_mana == 0
