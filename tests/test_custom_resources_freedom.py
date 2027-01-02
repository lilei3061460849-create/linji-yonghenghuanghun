# 层级：规则层
"""自定义资源「自由组合」（④）专项验收测试。

全部实例都是纯 JSON 字典（经 json.dumps→json.loads 往返后再提交 `define_resource`），
不改任何引擎代码、不写 Python 效果函数，只靠正式声明组合资源。

覆盖要点：
- 事件数值感知（actual_damage/actual_heal/delta/blood_limit_after）、四则/整除/除零安全、
  三元分支、双条件组合（top condition + trigger.condition）、效果逐候选 if、
  self/holder/target/source/uses 上下文、counter 读写阈值、status 的 value/rounds；
- trigger.subject 两种口径："target"（默认旧口径：持有者=ctx.target 本人）与
  "holder"（遍历每位持有启用本遗物者，各自独立判条件、付自己的代价、结算、扣自己耐久）；
- 真实自动事件链：damage_applied / heal_applied / blood_limit_changed / entity_died，
  以及实际分发的相位 `_dispatch_phase("round_end")`；
- 持久化：save_game→clear→load_game 后声明、遗物耐久与自定义计数器都恢复并继续累加；
- 随机种子可复现：random_enemy 走正式 DiceEngine 流，同种子两次运行逐回合序列完全一致；
- 付不起代价/条件不满足：被动静默跳过（不扣钱不扣耐久不动状态），主动返回失败且
  连 costs_action 出手都不扣（非事务沙盒 transaction=False 下验证靠预检而非回滚）；
- 结算五类别门禁、damage/hp_loss/cost/heal 与 settlement_category 严格匹配、
  direct_damage/mapping/reset_fields 与 INCOMING_ADJUST/MULTIPLIER_ADJUST 相位拒绝、
  AST 代码越权拒绝均在注册期拒绝；
- 修复接线坑回归：cost 动词透传 amount、status 透传 value/rounds、declares_x 只认标识符。
"""
from __future__ import annotations

import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import custom_resources as cr  # noqa: E402
from engine.api import GameEngine  # noqa: E402
from engine.mechanisms import apply_verb  # noqa: E402
from engine.models import Entity, Relic  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402


def _json(spec: dict) -> dict:
    """强制经 JSON 序列化往返：确保声明不夹带任何 Python 闭包或对象。"""
    return json.loads(json.dumps(spec, ensure_ascii=False))


# ==================== 纯 JSON 实例声明 ====================

# 实例 1（被动·默认 subject=target 旧口径）：谁戴着它、谁受伤，就给谁加盾。
JISHENG_SPEC = {
    "name": "记生鳞", "category": "遗物", "settlement_category": "无", "uses": 5,
    "uniqueness": "佩戴者本人受伤后把实际伤害折算为格挡（沿用 target 默认口径）",
    "trigger": {"kind": "event", "key": "damage_applied"},
    "effects": [{"verb": "shield", "target": "self",
                 "amount": "max(1, event.actual_damage)"}],
}

# 实例 2（被动·subject=holder 多人佩戴版）：旁人被打了，场上每位佩戴者各自掏法力反震攻击者。
# - trigger.condition 判佩戴者自己的状态（法力上限 >= 2）；
# - 顶层 condition 判事件目标不是佩戴者本人、伤害来源也不是佩戴者本人、计数未满；
# - cost 是佩戴者各自支付的法力；damage 打事件来源 source；counter 计到自己头上；
# - status 的 value 用 uses 分支（剩余耐久 >2 时为 1，快耗尽时变成 5），rounds 为 4。
GONGZHEN_SPEC = {
    "name": "共震佩", "category": "遗物", "settlement_category": "伤害", "uses": 8,
    "uniqueness": "每位佩戴者独自为旁人受击掏腰包反震攻击者，各积各的震纹",
    "trigger": {"kind": "event", "key": "damage_applied", "subject": "holder",
                "condition": "holder.mana_limit >= 2"},
    "condition": ("target != holder and source != holder and counter('gongzhen') < 10 "
                  "and has_status('共震源', target)"),
    "cost": {"type": "法力", "amount": 2},
    "effects": [
        {"verb": "damage", "target": "source", "amount": 3},
        {"verb": "counter", "key": "gongzhen", "amount": 1, "on": "holder"},
        {"verb": "status", "target": "holder", "name": "震纹",
         "value": "1 if uses > 2 else 5", "rounds": 4},
    ],
}

# 实例 3（被动·heal_applied + event.actual_heal + has_status 三元分支 + 计数跨存读档持久）：
LANTERN_SPEC = {
    "name": "拾遗铃", "category": "遗物", "settlement_category": "无", "uses": 6,
    "uniqueness": "佩戴者自己被有效治疗时把回复织成护盾并累计余荫层数",
    "trigger": {"kind": "event", "key": "heal_applied", "subject": "holder"},
    "condition": "target == holder and event.actual_heal > 0",
    "effects": [
        {"verb": "counter", "key": "harvest", "amount": "event.actual_heal", "on": "holder"},
        {"verb": "shield", "target": "holder",
         "amount": "event.actual_heal + 5 if has_status('余荫') else event.actual_heal"},
        {"verb": "status", "target": "holder", "name": "余荫", "value": 1, "rounds": 5},
    ],
}

# 实例 4（主动遗物·生命代价走 pay_numeric_cost + costs_action + heal 逐目标 if + status value/rounds）：
DEW_SPEC = {
    "name": "赎雾盏", "category": "遗物", "settlement_category": "回血", "uses": 3,
    "uniqueness": "以自身生命为代价换取只浇灌未满之血的雾疗并烙雾印",
    "costs_action": True,
    "condition": "self.current_hp > 10",
    "cost": {"type": "生命", "amount": 5},
    "effects": [
        {"verb": "heal", "target": "target", "amount": "self.blood_limit // 5 + 3",
         "if": "target.current_hp < target.blood_limit"},
        {"verb": "status", "target": "target", "name": "雾印",
         "value": "target.blood_limit // 10", "rounds": 2},
    ],
}

# 实例 5（血限下降自动事件 blood_limit_changed + event.delta / blood_limit_after + counter）：
BLOOD_SCALE_SPEC = {
    "name": "血移灯", "category": "遗物", "settlement_category": "无", "uses": 10,
    "uniqueness": "血限下降时把削减的血限刻成佩戴者身上的血移灯记并计数",
    "trigger": {"kind": "event", "key": "blood_limit_changed", "subject": "holder"},
    "condition": "event.delta < 0 and event.blood_limit_after < 50",
    "effects": [
        {"verb": "status", "target": "holder", "name": "血移灯记",
         "value": "0 - event.delta", "rounds": 3},
        {"verb": "counter", "key": "blood_cut", "amount": "0 - event.delta"},
    ],
}

# 实例 6（死亡自动事件 entity_died）：
FUNERAL_SPEC = {
    "name": "送葬针", "category": "遗物", "settlement_category": "回血", "uses": 10,
    "uniqueness": "场上任何单位死亡时给佩戴者回一点命（真实死亡事件驱动）",
    "trigger": {"kind": "event", "key": "entity_died", "subject": "holder"},
    "effects": [{"verb": "heal", "target": "holder", "amount": 5}],
}

# 实例 7（自定义道纹·hp_loss 直接失血 + X 缩放 + 条件 X>=2 在扣法力前拦截）：
DW_SPEC = {
    "name": "汲渊", "category": "道纹", "settlement_category": "直接失血",
    "base_daowen": "杀伐",
    "uniqueness": "引目标法力内潮冲垮生命，不格挡不被伤害减免，X≥2 方开闸",
    "condition": "X >= 2",
    "cost": {"type": "法力", "amount": "X"},
    "effects": [
        {"verb": "hp_loss", "target": "target", "amount": "2*X + target.current_mana // 5"},
        {"verb": "status", "target": "target", "name": "渊痕", "value": "3*X", "rounds": "X"},
    ],
}

# 实例 8（自定义道纹·cost 代价动词 + settlement_category=代价，X 改变扣费额度与挂盾）：
DW_COST_SPEC = {
    "name": "课征", "category": "道纹", "settlement_category": "代价",
    "base_daowen": "杀伐",
    "uniqueness": "向目标征收法力代价并凝成施法者护盾，X 越高征税越重",
    "cost": {"type": "法力", "amount": 1},
    "effects": [
        {"verb": "cost", "target": "target", "cost_type": "法力", "amount": "2*X + 2"},
        {"verb": "shield", "target": "holder", "amount": "X"},
    ],
}


@pytest.fixture(autouse=True)
def _clean_registry():
    cr.clear()
    yield
    cr.clear()


def _engine(seed: int = 42) -> GameEngine:
    engine = GameEngine(rng_seed=seed)
    engine.execute_action("setup_attributes", {"blood_points": 12, "mana_points": 10})
    finish_initial_daowen(engine)
    engine.state.current_region = "罪孽都市"
    engine.state.relics = []
    engine.state.consumables = []
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    p = engine.state.player
    p.blood_limit, p.current_hp = 80, 80
    p.mana_limit, p.current_mana = 60, 50
    return engine


def _define_ok(engine: GameEngine, spec: dict):
    res = engine.execute_action("define_resource", {"spec": _json(spec)})
    assert res["success"], res
    return res


def _monster(engine: GameEngine, name: str, hp: int = 100, mana: int = 30,
             fixed_id: str | None = None) -> Entity:
    m = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
               mana_limit=max(mana, 10))
    m.current_mana = mana
    m.relics = []
    m.consumables = []
    if fixed_id:
        m.runtime_id = fixed_id
    engine.state.enemies.append(m)
    return m


def _give_relic_to(engine: GameEngine, owner, name: str, uses: int):
    """给玩家/怪物放置一件指定耐久的遗物实例，落在 `_relic_active` 认可的槽位。"""
    item = Relic(name=name, current_uses=uses)
    if owner is engine.state.player:
        engine.state.relics.append(item)
    else:
        owner.relics.append(item)
    assert engine.combat._relic_active(owner, name)
    return item


def _ref_of(engine: GameEngine, entity: Entity) -> str:
    for key, value in engine.combat._combat_entity_refs().items():
        if value is entity:
            return key
    raise AssertionError(f"{entity.name} 不在参战引用表中")


def _held(engine: GameEngine, owner, name: str):
    return next(it for it in engine.state.held_relics(owner, durable=False)
                if it.name == name)


def _counter(engine: GameEngine, holder, key: str) -> int:
    return cr.evaluate(f"counter('{key}')", 1, holder=holder, combat=engine.combat)


# ==================== 1. 默认 subject=target 旧口径 ====================

def test_default_subject_target_only_holder_taking_damage_triggers_for_self():
    engine = _engine()
    _define_ok(engine, JISHENG_SPEC)
    p = engine.state.player
    m = _monster(engine, "持鳞者", hp=60)
    m_item = _give_relic_to(engine, m, "记生鳞", 5)
    attacker = _monster(engine, "行凶者", hp=60)

    # 玩家（非 ctx.target 持有者本人）挨打：m 的记生鳞不触发。
    hp_p0 = p.current_hp
    engine.combat._apply_hostile_damage(p, 8, source=attacker)
    assert p.current_hp < hp_p0
    assert m.shield == 0 and m_item.current_uses == 5

    # 怪物 m 自己（ctx.target）挨打且佩戴启用：加盾给 m、扣 m 那件耐久。
    hp_m0 = m.current_hp
    engine.combat._apply_hostile_damage(m, 8, source=attacker)
    taken = hp_m0 - m.current_hp
    assert taken > 0 and m.shield == max(1, taken)
    assert m_item.current_uses == 4


# ==================== 2. subject=holder 多人各自独立结算 ====================

def test_subject_holder_each_wearer_checks_pays_and_spends_own_durability():
    engine = _engine()
    _define_ok(engine, GONGZHEN_SPEC)
    p = engine.state.player
    p_item = _held(engine, p, "共震佩")
    assert p_item.current_uses == 8

    # 另一只怪也佩戴同名独立实例：会被 `combat._relic_holders` 扫到。
    monster_wearer = _monster(engine, "同佩怪", hp=100, mana=30)
    m_item = _give_relic_to(engine, monster_wearer, "共震佩", 5)

    attacker = _monster(engine, "打人凶手", hp=200, mana=30)
    victim = _monster(engine, "倒霉路人", hp=100, mana=30)
    # 给目标挂「共震源」标记：只有共震源持有者受伤才引发反震；反震打在凶手身上（无此标记）不会自激连锁。
    apply_verb(engine.combat, "status",
               {"target": victim, "name": "共震源", "value": 1, "duration": 50},
               ctx={"source": "测试"})
    p.mana_limit, p.current_mana = 30, 30

    # ① 旁人 victim（共震源携带者）被打：两位佩戴者各自满足条件、各付 2 法力、各反 3 伤、
    #    各涨自己的 counter、各扣自己那件遗物的耐久，并在自己（holder）身上挂震纹。
    ahp0 = attacker.current_hp
    engine.combat._apply_hostile_damage(victim, 6, source=attacker)
    assert attacker.current_hp == ahp0 - 6, "两位佩戴者各反震 3 点，凶手共掉 6 血"
    assert p.current_mana == 28 and monster_wearer.current_mana == 28
    assert p_item.current_uses == 7 and m_item.current_uses == 4
    assert _counter(engine, p, "gongzhen") == 1
    assert _counter(engine, monster_wearer, "gongzhen") == 1
    for holder, item_uses in ((p, 7), (monster_wearer, 4)):
        st = [s for s in holder.status_effects if s.name == "震纹"]
        assert len(st) == 1 and st[0].value == (1 if item_uses > 2 else 5)
        assert st[0].remaining_rounds == 4
    assert all(s.name != "震纹" for s in attacker.status_effects)

    # ② 玩家法力只剩 1（付不起 2 法力代价）：只跳过玩家自己；同佩怪照常独立触发。
    p.current_mana = 1
    ahp_before, m_uses_before, m_mana_before = (
        attacker.current_hp, m_item.current_uses, monster_wearer.current_mana)
    engine.combat._apply_hostile_damage(victim, 6, source=attacker)
    assert attacker.current_hp == ahp_before - 3
    assert p.current_mana == 1 and p_item.current_uses == 7
    assert _counter(engine, p, "gongzhen") == 1
    assert m_item.current_uses == m_uses_before - 1 and monster_wearer.current_mana == m_mana_before - 2
    assert _counter(engine, monster_wearer, "gongzhen") == 2

    # ③ 同佩怪那件遗物实例 enabled=False 停用后：不再触发；恢复法力的玩家继续触发。
    m_item.enabled = False
    p.current_mana = 30
    ahp_before, m_mana_before, p_uses_before = (
        attacker.current_hp, monster_wearer.current_mana, p_item.current_uses)
    engine.combat._apply_hostile_damage(victim, 6, source=attacker)
    assert monster_wearer.current_mana == m_mana_before
    assert p_item.current_uses == p_uses_before - 1 and p.current_mana == 28
    assert attacker.current_hp == ahp_before - 3

    # ④ trigger.condition 单独拦截：同佩怪重新启用，但它的 mana_limit 被压到 1（不满足 holder.mana_limit >= 2），
    #    哪怕它法力当前有 10、顶层 condition 也满足，trigger.condition 不过照样不触发、不扣代价与耐久。
    m_item.enabled = True
    monster_wearer.mana_limit, monster_wearer.current_mana = 1, 10
    m_uses_before, m_cur_before = m_item.current_uses, monster_wearer.current_mana
    # 同时把玩家停用，只看同佩怪这一次是否绝对静默。
    p_item.enabled = False
    ahp_before = attacker.current_hp
    engine.combat._apply_hostile_damage(victim, 6, source=attacker)
    assert monster_wearer.current_mana == m_cur_before
    assert m_item.current_uses == m_uses_before and attacker.current_hp == ahp_before




def test_trigger_cost_attribute_points_goes_through_pay_numeric_cost():
    """顶层 cost 支持 8 类 RELIC_COST_TYPES：以「属性点」代价验证真走正式支付管线（扣 state.attribute_points）。"""
    spec = {
        "name": "悟性灯", "category": "遗物", "settlement_category": "无", "uses": 4,
        "uniqueness": "别人受伤时烧持有者自身属性点换取少量格挡",
        "trigger": {"kind": "event", "key": "damage_applied", "subject": "holder"},
        "condition": "target != holder",
        "cost": {"type": "属性点", "amount": 2},
        "effects": [{"verb": "shield", "target": "holder", "amount": 3}],
    }
    engine = _engine()
    _define_ok(engine, spec)
    p = engine.state.player
    item = _held(engine, p, "悟性灯")
    engine.state.attribute_points = 3
    engine.state.fake_attribute_points = 0
    victim = _monster(engine, "路人乙", hp=80)
    attacker = _monster(engine, "拳手", hp=80)

    # 第一次别人受伤：属性点 3 >= 2 → 扣 2（剩 1），玩家得 3 盾、扣 1 耐久。
    engine.combat._apply_hostile_damage(victim, 3, source=attacker)
    assert engine.state.attribute_points == 1 and p.shield == 3 and item.current_uses == 3

    # 第二次属性点只剩 1（不够 2）：付不起跳过，属性点、盾、耐久都不动。
    p.shield = 0
    engine.combat._apply_hostile_damage(victim, 3, source=attacker)
    assert engine.state.attribute_points == 1 and p.shield == 0 and item.current_uses == 3


# ==================== 3. blood_limit_changed / entity_died 真实自动事件 ====================

def test_blood_limit_changed_real_event_condition_and_counter():
    engine = _engine()
    _define_ok(engine, BLOOD_SCALE_SPEC)
    p = engine.state.player
    item = _held(engine, p, "血移灯")

    # 血限从 80 扣到 76（下降但 blood_limit_after=76 未 <50）：条件不满足，不触发。
    apply_verb(engine.combat, "blood_limit",
               {"target": p, "delta": -4, "polarity": "debuff", "source": "试"},
               ctx={"source": "试"})
    assert p.blood_limit == 76
    assert _counter(engine, p, "blood_cut") == 0 and item.current_uses == 10

    # 再扣 30 → blood_limit 46（<50 且 delta=-30）：触发！挂「血移灯记」value=30，blood_cut 累加 30。
    apply_verb(engine.combat, "blood_limit",
               {"target": p, "delta": -30, "polarity": "debuff", "source": "试"},
               ctx={"source": "试"})
    assert p.blood_limit == 46
    marks = [s for s in p.status_effects if s.name == "血移灯记"]
    assert marks and marks[0].value == 30 and marks[0].remaining_rounds == 3
    assert _counter(engine, p, "blood_cut") == 30 and item.current_uses == 9

    # 血限上升（delta > 0）：condition event.delta < 0 拦截，不动计数与耐久。
    apply_verb(engine.combat, "blood_limit",
               {"target": p, "delta": 10, "polarity": "buff", "source": "试"},
               ctx={"source": "试"})
    assert _counter(engine, p, "blood_cut") == 30 and item.current_uses == 9


def test_entity_died_real_event_heals_holder():
    engine = _engine()
    _define_ok(engine, FUNERAL_SPEC)
    p = engine.state.player
    p.current_hp = 30
    item = _held(engine, p, "送葬针")
    victim = _monster(engine, "将死者", hp=30)

    # 用正式直接失血 hp_loss 动词致其归零；第2批§2乙普通归零延迟命零，
    # 下回始仍0才走统一死亡管线，entity_died 在那时发出、送葬针回复随之生效。
    apply_verb(engine.combat, "hp_loss", {"target": victim, "amount": 50}, ctx={"source": "测试"})
    assert victim.is_alive and victim.current_hp == 0, "普通归零当回停0挂起"
    engine.combat.round_start()
    assert not victim.is_alive
    assert p.current_hp == 35 and item.current_uses == 9


# ==================== 4. 存读档往返：声明、计数器、耐久一并恢复 ====================

def test_lantern_spec_survives_save_load_and_counters_keep_accumulating(tmp_path):
    engine = _engine()
    engine.save_dir = str(tmp_path)
    _define_ok(engine, LANTERN_SPEC)
    holder = engine.state.player
    item = _held(engine, holder, "拾遗铃")

    holder.current_hp, holder.shield = 50, 0
    detail = engine.state.apply_heal(holder, 6)
    heal1 = detail["actual_heal"]
    assert heal1 == 6
    # 第一次身上还没有「余荫」→ 走三元 else 分支，盾 = actual_heal。
    assert holder.shield == heal1
    assert _counter(engine, holder, "harvest") == heal1
    assert item.current_uses == 5

    assert engine.save_game("freedom_rt")["success"]
    cr.clear()
    assert cr.get("拾遗铃") is None
    load_res = engine.load_game("freedom_rt")
    assert load_res["success"], load_res

    holder2 = engine.state.player
    item2 = _held(engine, holder2, "拾遗铃")
    assert _counter(engine, holder2, "harvest") == 6
    assert item2.current_uses == 5 and item2 is not item

    # 读档后第二次治疗：余荫已在身上 → 走三元 then 分支（actual_heal + 5）；
    # 证明 restore_specs 恢复了声明、机制重新挂回事件总线、计数与条件上下文完整。
    holder2.shield = 0
    detail2 = engine.state.apply_heal(holder2, 5)
    heal2 = detail2["actual_heal"]
    assert _counter(engine, holder2, "harvest") == 6 + heal2
    assert holder2.shield == heal2 + 5
    assert item2.current_uses == 4


# ==================== 5. 主动遗物失败零副作用（含非事务沙盒） ====================

def test_active_custom_relic_condition_and_cost_failures_are_zero_side_effect():
    engine = _engine()
    _define_ok(engine, DEW_SPEC)
    holder = engine.state.player
    item = _held(engine, holder, "赎雾盏")
    target = _monster(engine, "伤员", hp=60)
    target.current_hp = 30
    tref = _ref_of(engine, target)

    def snapshot():
        return (
            holder.current_hp, holder.blood_limit, holder.current_mana, holder.mana_limit,
            holder.attribute_points, holder.shield, holder.actions_used_this_round,
            [(s.name, s.value, s.remaining_rounds) for s in holder.status_effects],
            item.current_uses, item.enabled,
            target.current_hp,
            [(s.name, s.value, s.remaining_rounds) for s in target.status_effects],
        )

    # ① 条件不满足（self.current_hp > 10，压到 10）：连生命代价/出手/耐久都没扣，目标也不回血。
    holder.current_hp = 10
    base_low = snapshot()
    r_cond = engine.execute_action("use_relic", {"name": "赎雾盏", "target_ref": tref})
    assert not r_cond["success"] and "条件" in r_cond["error"]
    assert snapshot() == base_low
    # 非事务沙盒下同样零副作用
    r_cond_sandbox = engine._execute_action_core(
        "use_relic", {"name": "赎雾盏", "target_ref": tref}, transaction=False)
    assert not r_cond_sandbox["success"] and snapshot() == base_low

    # ② 条件通过但法力代价付不起（另注册要 999 法力的同结构主动遗物）：
    poor_spec = copy.deepcopy(DEW_SPEC)
    poor_spec["name"] = "渴泽盏"
    poor_spec["cost"] = {"type": "法力", "amount": "self.mana_limit * 20 + 999"}
    _define_ok(engine, poor_spec)
    poor_item = _held(engine, holder, "渴泽盏")
    holder.current_hp = 60
    holder.shield = 0

    def snap_poor():
        return (
            holder.current_hp, holder.current_mana, holder.actions_used_this_round,
            [(s.name, s.value, s.remaining_rounds) for s in holder.status_effects],
            item.current_uses, poor_item.current_uses, target.current_hp,
        )

    base_p = snap_poor()
    r_sandbox = engine._execute_action_core(
        "use_relic", {"name": "渴泽盏", "target_ref": tref}, transaction=False)
    assert not r_sandbox["success"] and "代价" in r_sandbox["error"]
    assert snap_poor() == base_p, "非事务沙盒中预检失败必须在扣血/扣出手/扣耐久前拦住"
    r_tx = engine.execute_action("use_relic", {"name": "渴泽盏", "target_ref": tref})
    assert not r_tx["success"] and snap_poor() == base_p


# ==================== 6. 主动遗物成功路径 + activate_resource 共用入口 + 效果 if ====================

def test_deew_active_relic_heals_by_formula_status_value_rounds_and_if_filter():
    engine = _engine()
    _define_ok(engine, DEW_SPEC)
    holder = engine.state.player
    item = _held(engine, holder, "赎雾盏")
    hurt = _monster(engine, "伤员", hp=60)
    hurt.current_hp = 30
    full = _monster(engine, "满血怪", hp=60)
    h_ref = _ref_of(engine, hurt)
    f_ref = _ref_of(engine, full)

    # 对伤员正常用：扣 5 生命代价、1 出手、1 耐久；回 80//5+3=19，雾印 value=60//10=6、rounds=2。
    r1 = engine.execute_action("use_relic", {"name": "赎雾盏", "target_ref": h_ref})
    assert r1["success"], r1
    assert holder.current_hp == 75
    assert hurt.current_hp == 30 + (80 // 5 + 3)
    st = [s for s in hurt.status_effects if s.name == "雾印"]
    assert len(st) == 1 and st[0].value == 6 and st[0].remaining_rounds == 2, \
        "status 必须透传显式 value 与 rounds（修复前 value 被 amount 覆盖、rounds 被忽略）"
    assert item.current_uses == 2 and holder.actions_used_this_round == 1

    # 对满血怪通过 activate_resource 入口用：heal 步骤被 if 过滤（满血怪血仍满），
    # 但其余步骤（雾印）和生命代价与耐久照常结算——证明「步骤 if 只跳过该步」而非整次中断。
    # （新起一局战斗周期余手归零、行动方切回玩家侧；costs_action=True 仍需再付 1 次出手预算）
    engine.state.turn_side = "player_side"
    holder.actions_used_this_round = 0
    hp_full_before = full.current_hp
    hp_h0 = holder.current_hp
    r2 = engine.execute_action("activate_resource", {"name": "赎雾盏", "target_ref": f_ref})
    assert r2["success"], r2
    assert full.current_hp == hp_full_before, "满血目标 heal 步骤被 if 跳过"
    assert holder.current_hp == hp_h0 - 5 and item.current_uses == 1
    assert holder.actions_used_this_round == 1, "第二次从另一入口使用同样计出手"
    assert any(s.name == "雾印" for s in full.status_effects)

    # 被动遗物不能手动使用（保留原契约）。
    _define_ok(engine, JISHENG_SPEC)
    engine.state.turn_side = "player_side"
    holder.actions_used_this_round = 0
    denied = engine.execute_action("use_relic", {"name": "记生鳞"})
    assert not denied["success"] and "被动" in denied["error"]


# ==================== 7. cost 动词 → pay_numeric_cost（含预检跳过付不起目标） ====================

def test_verb_cost_runs_pay_numeric_cost_and_skips_targets_who_cannot_pay():
    engine = _engine()
    holder = engine.state.player
    rich = _monster(engine, "阔佬", hp=50, mana=20)
    poor = _monster(engine, "穷鬼", hp=50, mana=1)
    effects = [{"verb": "cost", "target": "all_enemies", "cost_type": "法力", "amount": 5}]
    logs = cr.apply_effects(engine.combat, effects, actor=holder, target=None,
                            holder=holder, source_entity=holder, x=1, source="抽税测试")
    assert rich.current_mana == 15, "cost 动词 amount 已透传给 pay_numeric_cost（修复前 KeyError）"
    assert poor.current_mana == 1, "付不起的目标被预检跳过而不是扣到负数或直接报错"
    assert any(l.get("verb") == "cost" and l.get("target") == "穷鬼" and l.get("skipped") for l in logs)


# ==================== 8. 自定义道纹：hp_loss 道纹 与 cost 动词道纹 ====================

def test_custom_daowen_hp_loss_condition_blocks_mana_before_payment():
    engine = _engine()
    _define_ok(engine, DW_SPEC)
    holder = engine.state.player
    holder.current_mana = 50
    target = _monster(engine, "渊靶", hp=100, mana=25)
    tref = _ref_of(engine, target)

    # x=1 不满足 X>=2：法力/目标血/出手全不动（非事务沙盒也验证一次）。
    m0, hp0, act0 = holder.current_mana, target.current_hp, holder.actions_used_this_round
    r1 = engine.execute_action("use_daowen", {"daowen_name": "汲渊", "x": 1, "target_ref": tref})
    assert not r1["success"] and "条件" in r1["error"]
    assert holder.current_mana == m0 and target.current_hp == hp0 and holder.actions_used_this_round == act0

    # x=2 正常：施法者扣 2 法力，目标 hp_loss = 2*2 + 25//5 = 9，渊痕 value=3*2=6, rounds=X=2。
    r2 = engine.execute_action("use_daowen", {"daowen_name": "汲渊", "x": 2, "target_ref": tref})
    assert r2["success"], r2
    assert holder.current_mana == m0 - 2
    assert target.current_hp == hp0 - 9
    marks = [s for s in target.status_effects if s.name == "渊痕"]
    assert marks and marks[0].value == 6 and marks[0].remaining_rounds == 2


def test_custom_daowen_cost_verb_settlement_cost():
    engine = _engine()
    _define_ok(engine, DW_COST_SPEC)
    holder = engine.state.player
    holder.current_mana = 50
    target = _monster(engine, "被课征怪", hp=60, mana=40)
    tref = _ref_of(engine, target)

    r = engine.execute_action("use_daowen", {"daowen_name": "课征", "x": 2, "target_ref": tref})
    assert r["success"], r
    # 施法者道纹法力 cost=1，经 pay_numeric_cost 扣目标 2*2+2=6 法力，施法者 shield 加 X=2。
    assert holder.current_mana == 50 - 1
    assert target.current_mana == 40 - 6
    assert holder.shield == 2


def test_custom_daowen_x_scaling_in_status_value_or_rounds_validates():
    spec = {
        "name": "刻纹", "category": "道纹", "settlement_category": "无",
        "base_daowen": "杀伐", "uniqueness": "X 只改变施加状态持续回合",
        "cost": {"type": "法力", "amount": 1},
        "effects": [{"verb": "status", "target": "target", "name": "刻印",
                     "value": 2, "rounds": "2*X"}],
    }
    assert cr.validate_spec(spec)["name"] == "刻纹"


# ==================== 9. 随机种子复现（走正式 DiceEngine 流 + _dispatch_phase） ====================

RANDOM_SPEC = {
    "name": "劫数铃", "category": "遗物", "settlement_category": "无", "uses": 30,
    "uniqueness": "回终相位随机抽一个敌人失 3 点法力，并记录共鸣层数上限",
    "trigger": {"kind": "phase", "key": "round_end"},
    "condition": "counter('resonance') < 6",
    "effects": [
        {"verb": "mana", "target": "random_enemy", "amount": -3},
        {"verb": "counter", "key": "resonance", "amount": 1},
    ],
}


def _run_random_sequence(seed: int) -> list[list[int]]:
    cr.clear()
    engine = _engine(seed)
    for i in range(4):
        _monster(engine, f"号码怪{i}", hp=80, mana=40, fixed_id=f"fixed-mon-{i}")
    holder = engine.state.player
    holder.runtime_id = "fixed-player-id"
    _define_ok(engine, RANDOM_SPEC)
    trace = []
    for _ in range(8):
        engine.combat._dispatch_phase("round_end", target=holder)
        trace.append([m.current_mana for m in engine.state.enemies])
    return trace


def test_random_target_fixed_seed_reproduces_exact_sequence():
    trace_a = _run_random_sequence(2026)
    trace_b = _run_random_sequence(2026)
    assert trace_a == trace_b, "同种子两次运行每回合怪物法力快照序列必须完全一致"
    # 计数上限 6：trace[i] 是第 i+1 轮结束后的快照。
    # 第 6 轮（trace[4]→trace[5]）扣最后一次 3；第 7、8 轮（trace[5]→trace[6]→trace[7]）已被 counter('resonance')<6 拦截。
    sixth_drop = sum(a - b for a, b in zip(trace_a[4], trace_a[5]))
    after_cap = sum(a - b for a, b in zip(trace_a[5], trace_a[6]))
    assert sixth_drop == 3 and after_cap == 0 and trace_a[7] == trace_a[5]
    assert sum(trace_a[5]) == 4 * 40 - 18


# ==================== 10. 五类别门禁、旁路与相位拒绝、批量原子性 ====================

def _relic_payload(effects, settlement_category, **extra):
    spec = {
        "name": "门禁铃", "category": "遗物", "settlement_category": settlement_category,
        "uses": 2, "effects": effects,
    }
    spec.update(extra)
    return spec


@pytest.mark.parametrize("category,verb,extra", [
    ("无", "damage", {"amount": 3}),
    ("回血", "damage", {"amount": 3}),
    ("伤害", "heal", {"amount": 3}),
    ("无", "heal", {"amount": 3}),
    ("伤害", "hp_loss", {"amount": 3}),
    ("无", "hp_loss", {"amount": 3}),
    ("直接失血", "damage", {"amount": 3}),
    ("代价", "hp_loss", {"amount": 3}),
    ("伤害", "cost", {"cost_type": "法力", "amount": 3}),
    ("无", "cost", {"cost_type": "生命", "amount": 3}),
])
def test_five_category_violations_rejected_at_registration(category, verb, extra):
    eff = {"verb": verb, "target": "target", **extra}
    spec = _relic_payload([eff], category)
    with pytest.raises(cr.CustomResourceError) as exc_info:
        cr.register(copy.deepcopy(spec))
    assert "settlement_category" in str(exc_info.value)

    engine = _engine()
    res = engine.execute_action("define_resource", {"spec": spec})
    assert not res["success"] and "settlement_category" in res["error"]
    assert cr.get("门禁铃") is None


@pytest.mark.parametrize("verb", ["direct_damage", "mapping", "reset_fields"])
def test_bypass_verbs_rejected_for_custom_declarations(verb):
    eff = {"verb": verb, "target": "target", "amount": 10,
           "mapping": {}, "key": "x", "fields": {"current_hp": 999}}
    spec = _relic_payload([eff], "伤害" if verb == "direct_damage" else "无")
    with pytest.raises(cr.CustomResourceError) as exc_info:
        cr.validate_spec(spec)
    assert verb in str(exc_info.value)


@pytest.mark.parametrize("phase_key", ["incoming_adjust", "multiplier_adjust"])
def test_damage_modifier_hook_phases_rejected_for_passive_trigger(phase_key):
    from engine.mechanisms import Phase
    real_key = Phase.INCOMING_ADJUST if phase_key == "incoming_adjust" else Phase.MULTIPLIER_ADJUST
    spec = _relic_payload([{"verb": "shield", "target": "self", "amount": 1}], "无",
                          trigger={"kind": "phase", "key": real_key})
    with pytest.raises(cr.CustomResourceError):
        cr.validate_spec(spec)


def test_unknown_verb_still_reports_unregistered():
    spec = _relic_payload([{"verb": "not_a_verb", "amount": 1}], "无")
    with pytest.raises(cr.CustomResourceError, match="未注册"):
        cr.validate_spec(spec)


def test_valid_settlement_categories_pairing_accepted():
    cases = [
        ("伤害", [{"verb": "damage", "amount": 3}, {"verb": "status", "name": "痕", "value": 1}]),
        ("直接失血", [{"verb": "hp_loss", "amount": 3}]),
        ("代价", [{"verb": "cost", "cost_type": "法力", "amount": 4}]),
        ("回血", [{"verb": "heal", "amount": 4}]),
        ("无", [{"verb": "mana", "amount": 2}, {"verb": "status", "name": "印", "rounds": 3}]),
    ]
    for i, (cat, effs) in enumerate(cases):
        spec = _relic_payload(copy.deepcopy(effs), cat, name=f"合礼铃{i}")
        assert cr.validate_spec(spec)["settlement_category"] == cat


def test_define_resource_batch_atomic_when_one_spec_violates_category():
    engine = _engine()
    good = _relic_payload([{"verb": "mana", "target": "self", "amount": 1}], "无", name="好人铃")
    bad = _relic_payload([{"verb": "damage", "target": "self", "amount": 2}], "无", name="藏刀铃")
    res = engine.execute_action("define_resource", {"specs": [good, bad]})
    assert not res["success"]
    assert cr.get("好人铃") is None and cr.get("藏刀铃") is None
    assert all(it.name not in ("好人铃", "藏刀铃") for it in engine.state.relics)


def test_relic_cost_with_x_rejected_and_relic_cost_types_whitelist():
    spec = _relic_payload([{"verb": "mana", "amount": 2}], "无")
    spec["cost"] = {"type": "法力", "amount": "2*X"}
    with pytest.raises(cr.CustomResourceError, match="X"):
        cr.validate_spec(spec)

    bad_type = copy.deepcopy(spec)
    bad_type["cost"] = {"type": "冷却", "amount": 1}  # 遗物 cost 只准 8 类 RELIC_COST_TYPES（冷却仅限道纹）
    with pytest.raises(cr.CustomResourceError):
        cr.validate_spec(bad_type)
    assert len(cr.RELIC_COST_TYPES) == 8


# ==================== 11. 表达式沙箱与 declares_x ====================

@pytest.mark.parametrize("expr", [
    "__import__('os').system('true')",
    "open('/tmp/x')",
    "X.real",
    "self.__class__",
    "event.data",
    "min.__globals__",
    "item.__dict__",
    "[1, 2][0]",
    "sum(1)",
    "abs(1, 2)",
    "counter()",
])
def test_expression_ast_whitelist_blocks_code_and_unknown_attrs(expr):
    with pytest.raises(cr.CustomResourceError):
        cr.evaluate(expr, 1)
    spec = _relic_payload([{"verb": "mana", "amount": 1}], "无", condition=expr)
    with pytest.raises(cr.CustomResourceError):
        cr.validate_spec(spec)


def test_expression_branch_compare_and_safe_division():
    assert cr.evaluate("2*X + (3 if X > 1 else 8)", 1) == 10
    assert cr.evaluate("2*X + (3 if X > 1 else 8)", 2) == 7
    assert cr.evaluate("10 // (X - X)", 3) == 0
    assert cr.evaluate("10 % 0", 1) == 0
    h = type("H", (), {"current_hp": 7})()
    t = type("T", (), {"blood_limit": 30})()
    assert cr.evaluate("min(self.hp, target.blood_limit)", 1, holder=h, target=t) == 7
    assert cr.eval_condition("self.hp > 5 and not (target.hp > 0)", holder=h, target=t) is True


def test_declares_x_checks_identifier_not_substring():
    assert cr.declares_x("2*X") is True
    assert cr.declares_x("max(x, 1)") is True
    assert cr.declares_x("tax*2") is False
    assert cr.declares_x("3") is False
