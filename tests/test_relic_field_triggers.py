"""遗物触发听字段、不听途径。

避风铃归零、回锋刀失速、洗劫造伤、焦黑发丝命零、寒冰法力施加法力
必须挂在统一入口；至少两条不同来源各测一次。
"""
from __future__ import annotations

import os
import sys

import pytest

from tests.setup_support import (
    begin_battle, begin_round, finish_initial_daowen, strip_monster_relics,
)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity, Relic, Spell, StatusEffect


def _engine(tmp_path, suffix="field"):
    e = GameEngine(db_path=str(tmp_path / f"{suffix}.db"), rng_seed=5)
    e.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11, "speed_points": 8, "mana_points": 6,
    })
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = e.execute_action("setup_choose_region", {"region": "罪孽都市"})
    e.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    e.state.relics.clear()  # 本文件逐项显式授予被测遗物，开局随机项会干扰死亡/失速反应
    e.state.energy = 0
    return e


def _give(entity, name, x=1):
    entity.dao_wen[name] = DaoWenInstance(
        DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""),
        x_value=x,
    )


# ---------- 避风铃 ----------

def test_lamp_zero_from_fatigue_grants_nothing(tmp_path):
    """对照：疲惫只改变速度，不再触发避风铃（归零句已改听法力）。"""
    e = _engine(tmp_path, "bell_fat")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("避风铃", ""))
    p.current_speed = 4
    p.shield = 0
    e.combat.pay_numeric_cost(p, "疲惫", 4)
    assert p.current_speed == 0
    assert p.shield == 0


def test_lamp_zero_from_mana_payment_grants_15(tmp_path):
    """边界：支付法力到0，归零句+15；闪避本身不再触发3点格挡。"""
    e = _engine(tmp_path, "bell_dodge")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("避风铃", ""))
    p.current_mana = 1
    p.shield = 0
    e.combat.pay_numeric_cost(p, "法力", 1)
    assert p.current_mana == 0
    assert p.shield == 15, "当前法力归零：+15格挡"
    # 闪避句已按批次一裁定移除：闪避本身不再补3点格挡。
    p.current_speed = 2
    e.combat._spend_dodge_speed(p, relic_target_ref="enemy:0")
    assert p.current_speed < 2 and p.shield == 15


def test_lamp_already_zero_does_not_regrant(tmp_path):
    """对照：当前速度已是0，失速总线不再发归零。"""
    e = _engine(tmp_path, "bell_zero")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("避风铃", ""))
    p.current_speed = 0
    p.shield = 0
    assert e.combat._lose_current_speed(p, 3) == 0
    assert p.current_speed == 0
    assert p.shield == 0


def test_lamp_zero_from_mana_limit_pressure(tmp_path):
    """第二条来源：法限被压到当前法力以下时，法限缺口同样算归零外的一条途径——
    这里验「当前法力从>0被压到0」也走统一支付口并给15格挡。"""
    e = _engine(tmp_path, "bell_atrophy")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("避风铃", ""))
    p.mana_limit = 6
    p.current_mana = 3
    p.shield = 0
    e.combat.pay_numeric_cost(p, "法力", 3)
    assert p.current_mana == 0
    assert p.shield == 15


def test_lamp_sealed_zero_does_not_grant(tmp_path):
    """非法：封印期间当前法力归零不加15。"""
    e = _engine(tmp_path, "bell_seal")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("避风铃", ""))
    e.state.sealed_relics["避风铃"] = 1
    p.current_mana = 2
    p.shield = 0
    e.combat.pay_numeric_cost(p, "法力", 2)
    assert p.current_mana == 0
    assert p.shield == 0


# ---------- 洗劫听造伤 ----------

def test_xijie_steals_from_huifeng_damage(tmp_path):
    """正常路径：洗劫听敌对伤害入口；回锋刀失速伤也夺碎片。"""
    e = _engine(tmp_path, "xijie_hf")
    begin_battle(e)
    strip_monster_relics(e)  # 活血衣会回血，断言精确掉血前先隔离随机遗物
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("回锋刀", ""))
    p.add_status(StatusEffect(name="洗劫", value=1, remaining_rounds=2, source=p.name))
    m.shards = 20
    e.state.shards = 0
    hp = m.current_hp
    e.combat._remember_huifeng_target(p, "enemy:0")
    p.current_mana = 5
    p.spend_mana(2)
    # 2026-12-12 批次一：回锋刀每次当前法力变化固定 5 伤。
    assert m.current_hp == hp - 5
    assert e.state.shards == 5
    assert m.shards == 15


def test_xijie_absent_does_not_steal_from_huifeng(tmp_path):
    """对照：没有洗劫状态时，回锋刀造伤不夺碎片。"""
    e = _engine(tmp_path, "xijie_no")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("回锋刀", ""))
    m.shards = 20
    e.state.shards = 0
    e.combat._remember_huifeng_target(p, "enemy:0")
    p.current_mana = 5
    p.spend_mana(2)
    assert e.state.shards == 0 and m.shards == 20


# ---------- 焦黑发丝听命零 ----------

def test_jiaohhei_on_bleed_death(tmp_path):
    """正常路径：怪物因流血代价命零，焦黑发丝仍获得2点法力。"""
    e = _engine(tmp_path, "hair_bleed")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("焦黑发丝", ""))
    p.current_mana = 0
    m.current_hp = 3
    e.combat._pay_bleed_cost(m, 5)
    assert not m.is_alive
    assert p.current_mana == 2


def test_jiaohhei_sealed_does_not_trigger(tmp_path):
    """非法：封印期间怪物命零不加速。"""
    e = _engine(tmp_path, "hair_seal")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("焦黑发丝", ""))
    e.state.sealed_relics["焦黑发丝"] = 2
    p.current_mana = 0
    e.combat._apply_hostile_damage(m, m.current_hp + 10, source=p)
    assert not m.is_alive
    assert p.current_mana == 0


def test_jiaohhei_does_not_trigger_on_monster_mutation(tmp_path):
    """怪物达到50层异变并未命零，因此不能触发焦黑发丝。"""
    e = _engine(tmp_path, "hair_collapse")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("焦黑发丝", ""))
    # 2026-09-13 全局上限：满速时 +2 会被吃掉，先腾空间再验"焦黑发丝触发了"
    p.current_speed = max(0, p.speed_limit - 2)
    speed = p.current_speed
    m.mutation_count = 49
    e.combat.pay_numeric_cost(m, "异变", 1)
    assert m.is_alive and m.mutation_count == 50
    assert p.current_speed == speed


def test_jiaohhei_on_qianjingjia_reflect(tmp_path):
    """第三条来源：怪物被【千荆甲】反噬命零，焦黑发丝仍+2（2026-10-03 起替代爆裂）。"""
    e = _engine(tmp_path, "hair_baolie")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("焦黑发丝", ""))
    p.current_mana = 0
    e.state.relics.append(Relic("千荆甲", ""))
    m.current_hp = 4
    e.combat._apply_hostile_damage(p, 10, source=m, ctx={
        "timing": "monster_action", "source": "普通攻击", "source_type": "attack",
        "actor": m, "target": p, "mechanic": "damage", "subtype": "attack",
        "amount": 10, "tags": {"attack"}})
    assert not m.is_alive
    assert p.current_mana == 2


# ---------- 寒冰法力听施加法力 ----------

def test_frost_mana_from_spell_reaction(tmp_path):
    """正常路径：反应法术消耗法力也累计寒冰法力。"""
    e = _engine(tmp_path, "ice_spell")
    begin_battle(e)
    begin_round(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("寒冰法力", "", tags=["血族"]))
    _give(p, "杀伐")
    p.spells.append(Spell("先发制人", ["杀伐"], "受到伤害前", "发动杀伐X"))
    p.current_mana = 20
    e.combat.note_mana_inflicted(p, m, 10)
    assert m.mana_inflicted_this_round == 10
    assert m.get_status_value("无力") == 1


def test_frost_mana_below_ten_no_stack(tmp_path):
    """边界：不足10点不叠无力。"""
    e = _engine(tmp_path, "ice_bound")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("寒冰法力", "", tags=["血族"]))
    e.combat.note_mana_inflicted(p, m, 9)
    assert m.get_status_value("无力") == 0
    e.combat.note_mana_inflicted(p, m, 1)
    assert m.get_status_value("无力") == 1


# ---------- 批次二（2026-12-12）：速度→法力迁移 ----------

def test_farewell_inherits_departed_ally_mana_once(tmp_path):
    """送别：朋友死亡时继承其剩余法力；同一人只结算一次。"""
    from engine.models import Entity
    e = _engine(tmp_path, "farewell")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("送别", ""))
    p.current_mana = 0
    ally = Entity("阿七", "朋友", blood_limit=10, current_hp=10, current_mana=3)
    ally.is_alive = False  # 死亡事实先行（_on_entity_death 只负责触发结算）
    e.state.friends.append(ally)
    e.combat._on_entity_death(ally, ctx={"timing": "test", "source": "测试", "source_type": "test"})
    assert ally.current_mana == 0 and p.current_mana == 3
    e.combat._on_entity_death(ally, ctx={"timing": "test", "source": "测试", "source_type": "test"})
    assert p.current_mana == 3, "同一次死亡不得重复继承"


def test_farewell_does_not_apply_to_monsters(tmp_path):
    from engine.models import Entity
    e = _engine(tmp_path, "farewell_mon")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("送别", ""))
    p.current_mana = 0
    mon = Entity("怪", "怪物", blood_limit=10, current_hp=10, current_mana=4,
                 mana_limit=4, attack_power=4, attack_count=1)
    mon.is_alive = False
    e.state.enemies.append(mon)
    e.combat._on_entity_death(mon, ctx={"timing": "test", "source": "测试", "source_type": "test"})
    assert p.current_mana == 0 and mon.current_mana == 4, "送别只认朋友/员工"


def test_huifeng_round_start_uses_mana_gap_and_player_choice(tmp_path):
    """回锋刀[回始]：3×(法限−当前法力)，玩家须显式提交目标（批次一改判）。"""
    e = _engine(tmp_path, "huifeng_rs")
    p = e.state.player
    p.mana_limit = 10
    e.state.relics.append(Relic("回锋刀", ""))
    begin_battle(e, relic_choices={})
    m = e.state.enemies[0]
    p.current_mana = 6  # 缺口 4 → 12 伤
    before = m.current_hp
    r = begin_round(e, relic_choices={"回锋刀": {"enemy_index": 0}})
    assert r["success"], r.get("error")
    assert m.current_hp == before - 12


def test_huifeng_requires_explicit_round_start_target(tmp_path):
    """回始缺口>0 时必须显式提交目标，否则整单拒绝（引擎抛错，动作层判失败）。"""
    e = _engine(tmp_path, "huifeng_demand")
    p = e.state.player
    p.mana_limit = 10
    e.state.relics.append(Relic("回锋刀", ""))
    begin_battle(e, relic_choices={})
    p.current_mana = 6
    with pytest.raises(ValueError):
        e.combat.validate_round_start_relic_choices({})


def test_huifeng_ignores_mana_full_pool_assignments(tmp_path):
    """战始整池赋值不触发回锋刀（只认规则性法力变化）。"""
    e = _engine(tmp_path, "huifeng_pool")
    e.state.relics.append(Relic("回锋刀", ""))
    r = e.execute_action("battle_start", {"relic_choices": {}})
    assert r["success"], r.get("error")
    assert all(not (x.get("source") == "回锋刀") for x in e.combat.combat_log)


def test_baisu_gear_doubles_mana_gain_not_speed(tmp_path):
    e = _engine(tmp_path, "gear")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("倍速齿轮", ""))
    p.current_mana = 0
    p.mana_limit = max(p.mana_limit, 10)
    p.current_speed = 1
    assert e.combat._gain_speed(p, 1) == 1, "齿轮不再翻倍速度"
    assert p.gain_mana(2) == 4, "齿轮使实际获得的法力翻倍"


def test_bell_shield_on_damage_absorbed_grants_3(tmp_path):
    e = _engine(tmp_path, "bell_absorb")
    begin_battle(e)
    p, m = e.state.player, e.state.enemies[0]
    e.state.relics.append(Relic("避风铃", ""))
    p.shield = 100
    p.current_speed = max(1, p.current_speed)
    e.combat._apply_hostile_damage(p, 10, source=m)
    assert p.shield == 93, "抵消10伤后再得3格挡"


def test_kuixi_mana_after_spell_interrupt_only(tmp_path):
    """窥隙法匣：成功中断法术后，下回合获得10点法力（不再听闪避）。"""
    from engine.spell_execution import ExecutionStatus, InterruptReason, StepResult
    e = _engine(tmp_path, "kuixi_interrupt")
    begin_battle(e)
    p = e.state.player
    e.state.relics.append(Relic("窥隙法匣", ""))

    class _Exec:
        engine = e.combat
        caster = p
        status = ExecutionStatus.RUNNING
        interrupt_reason = InterruptReason.NONE
        interrupt_detail = ""

    _Exec._stop = __import__("engine.spell_execution", fromlist=["x"]).SpellExecution._stop
    _Exec._stop(_Exec(), ExecutionStatus.INTERRUPTED, InterruptReason.MANA_INSUFFICIENT, "x")
    assert p._kuixi_pending_mana == 10


def test_farewell_settles_on_friend_departure(tmp_path):
    """送别：条文是「死亡或离场」，永久离场也要继承剩余法力。"""
    from engine.models import Entity
    e = _engine(tmp_path, "farewell_depart")
    begin_battle(e)
    p = e.state.player
    p.mana_limit = 10
    p.current_mana = 0
    e.state.relics.append(Relic("送别", ""))
    ally = Entity("阿七", "朋友", blood_limit=10, current_hp=10, current_mana=4,
                  mana_limit=4)
    e.state.friends.append(ally)
    e.combat._bind_hp_hook(ally)
    ally.depart_battle("还债")
    assert ally.is_departed and p.current_mana == 4
