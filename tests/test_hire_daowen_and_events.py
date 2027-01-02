# 层级：规则层
"""
pytest 风格测试 - 里程碑2b：雇佣diy后置步骤(发现并选择通用道纹) + 龙心谷"追求者"事件补全

范围声明：
1. 雇佣(罪孽都市)后，引擎自动"发现"3个未持有的通用道纹候选(DiceEngine.auto_roll抽取)，
   玩家通过 choose_hired_daowen 从中选1个赋予该员工。
2. 龙心谷专属事件"追求者"：选项1(雇佣)真正创建员工实体+固定面板+固定道纹；
   选项2(拿走口粮)登记state.forced_monsters_next_battle，供未来"出怪"逻辑读取
   (出怪系统本身未实现，这里只保证"效果被引擎真实记录"而非静默丢弃)。

不在本文件覆盖范围内：朋友/员工听从指令发动攻击/道纹(下一个里程碑)。

运行方式：
    python -m pytest tests/test_hire_daowen_and_events.py -v
"""
import os
import sys

from tests.setup_support import finish_initial_daowen
from tests.attack_support import NONPLAYER_DEFAULT_DAOWEN_SET
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from engine.api import GameEngine
from engine.gamedata import INNATE_DAOWEN
from engine.daowen import DaoWenEngine


def _new_engine(db_suffix: str, region: str = "罪孽都市") -> GameEngine:
    engine = GameEngine(db_path=f"data/test_hd_{db_suffix}.db", rng_seed=1)
    engine.execute_action("setup_attributes", {"blood_points": 11,  "mana_points": 6})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": region})
    engine.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    engine.state.energy = 3
    return engine


# ========================================================================
# 正常路径
# ========================================================================

def test_hire_discovers_distinct_choices_from_current_transformed_pool():
    """正常路径：雇佣后必须自动发现3个互不相同、且都属于七种通用道纹的候选"""
    engine = _new_engine("discover_ok")
    r = engine.execute_action("pre_battle_action", {
        "sub_action": "雇佣", "name": "小赵", "blood_alloc": 20, "atk_bundles": 0,
    })
    choices = r["result"]["discovered_daowen_choices"]
    assert len(choices) == min(3,len(DaoWenEngine.HIRE_COMMON_DAOWEN))
    assert len(set(choices)) == len(choices), "现行候选必须互不相同，不得复活废案补数"
    assert all(c in DaoWenEngine.HIRE_COMMON_DAOWEN for c in choices)


def test_choose_hired_daowen_attaches_to_employee():
    """正常路径：从候选中选1个后，该道纹必须真正出现在员工的dao_wen里"""
    engine = _new_engine("choose_ok")
    r = engine.execute_action("pre_battle_action", {
        "sub_action": "雇佣", "name": "小钱", "blood_alloc": 20, "atk_bundles": 0,
    })
    choice = r["result"]["discovered_daowen_choices"][1]
    r2 = engine.execute_action("choose_hired_daowen", {"name": "小钱", "daowen": choice})
    assert r2["success"] is True
    emp = next(e for e in engine.state.employees if e.name == "小钱")
    assert choice in emp.dao_wen
    assert "小钱" not in engine.state.pending_daowen_choices, "选择完成后应清除待选记录"


def test_zhuiqiuzhe_event_option1_hires_real_employee_with_fixed_panel():
    """正常路径：龙心谷"追求者"选项1必须创建真实员工，面板数值完全按文档写死

    道纹不再写死 X（X 由发动时自选，上限只受[法限]或代价限制）；
    角色面板只保留[血限]/[法限]，对应 副本/龙心谷.md 的「96/2」。
    """
    engine = _new_engine("zqz_hire", region="龙心谷")
    engine.state.attribute_points = 50
    engine.event_pool.current = "追求者"
    r = engine.execute_action("resolve_event", {"event": "追求者", "option_id": 1})
    assert r["success"] is True
    assert engine.state.attribute_points == 40, "应扣除10属性点"
    emp = next((e for e in engine.state.employees if e.name == "追求者"), None)
    assert emp is not None
    assert (emp.blood_limit, emp.mana_limit) == (96, 2)  # 速度/攻击面板已随 Issue #150 P3 退役
    assert not hasattr(emp, "attack_count") and not hasattr(emp, "attack_power")
    assert emp.is_deployed is False, "与DIY雇佣一致，默认待命"
    # 2026-10-03：【活血】删除，追求者面板剩 逆鳞/固执
    # 两条旧道纹已移到遗物/消耗品，不伪造道纹恢复；只剩出生自带的先天道纹。
    assert set(emp.dao_wen) == NONPLAYER_DEFAULT_DAOWEN_SET  # 先天 4 种＋过渡【太极】
    # 面板不写死 X：x_free 且 x_value 归零，由发动时自选
    assert all(getattr(v, "x_free", False) and v.x_value == 0
               for v in emp.dao_wen.values())


def test_zhuiqiuzhe_event_option2_queues_forced_monster_next_battle():
    """正常路径：选项2(拿走口粮)必须真实登记到forced_monsters_next_battle，而不是静默丢弃"""
    engine = _new_engine("zqz_food", region="龙心谷")
    engine.state.attribute_points = 0
    engine.event_pool.current = "追求者"
    r = engine.execute_action("resolve_event", {"event": "追求者", "option_id": 2})
    assert r["success"] is True
    assert engine.state.attribute_points == 50
    assert len(engine.state.forced_monsters_next_battle) == 1
    queued = engine.state.forced_monsters_next_battle[0]
    assert queued["name"] == "追求者"
    # 返工单 #181-6：怪物分支不再登记写死面板（96/2 是旧口径）——
    # 只登记名字，面板由战始按进地区快照的 P 用公式分配。
    assert queued == {"name": "追求者"}
    # 不应同时创建一个"员工"版本的追求者(选项2是怪物版，二者互斥)
    assert not any(e.name == "追求者" for e in engine.state.employees)


# ========================================================================
# 边界条件
# ========================================================================

def test_hire_multiple_employees_have_independent_discovery_pools():
    """边界：必须先完成前一名员工的道纹选择；两次发现各自独立。"""
    engine = _new_engine("discover_multi")
    r1 = engine.execute_action("pre_battle_action", {
        "sub_action": "雇佣", "name": "甲员工", "blood_alloc": 20, "atk_bundles": 0,
    })
    first_choices = r1["result"]["discovered_daowen_choices"]

    blocked = engine.execute_action("pre_battle_action", {
        "sub_action": "雇佣", "name": "乙员工", "blood_alloc": 20, "atk_bundles": 0,
    })
    assert blocked["success"] is False
    assert "乙员工" not in engine.state.pending_daowen_choices

    chosen = engine.execute_action("choose_hired_daowen", {
        "name": "甲员工", "daowen": first_choices[0],
    })
    assert chosen["success"] is True
    r2 = engine.execute_action("pre_battle_action", {
        "sub_action": "雇佣", "name": "乙员工", "blood_alloc": 20, "atk_bundles": 0,
    })
    assert r2["success"] is True
    assert "甲员工" not in engine.state.pending_daowen_choices
    assert "乙员工" in engine.state.pending_daowen_choices
    assert len(first_choices) == min(3,len(DaoWenEngine.HIRE_COMMON_DAOWEN))
    assert len(r2["result"]["discovered_daowen_choices"]) == len(first_choices)


# ========================================================================
# 错误输入 / 非法配置
# ========================================================================

def test_choose_hired_daowen_rejects_option_outside_discovered_choices():
    """错误输入：选择一个不在3个候选范围内的道纹，必须被拒绝"""
    engine = _new_engine("choose_bad")
    r = engine.execute_action("pre_battle_action", {
        "sub_action": "雇佣", "name": "小孙", "blood_alloc": 20, "atk_bundles": 0,
    })
    choices = set(r["result"]["discovered_daowen_choices"])
    illegal = "愤怒"  # 已退役的旧道纹节点，即使池已全展示仍必须拒绝。
    r2 = engine.execute_action("choose_hired_daowen", {"name": "小孙", "daowen": illegal})
    assert r2["success"] is False
    emp = next(e for e in engine.state.employees if e.name == "小孙")
    assert illegal not in emp.dao_wen


def test_choose_hired_daowen_rejects_unknown_employee():
    """错误输入：对未雇佣过/不存在的员工调用选择动作，必须报错而不是静默创建状态"""
    engine = _new_engine("choose_unknown")
    r = engine.execute_action("choose_hired_daowen", {"name": "根本不存在的人", "daowen": "弱化"})
    assert r["success"] is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))


def test_hire_with_one_available_transformed_choice_never_rolls_empty_pool(monkeypatch):
    monkeypatch.setattr(DaoWenEngine,"HIRE_COMMON_DAOWEN",["破碎"])
    engine=_new_engine("single_pool")
    r=engine.execute_action("pre_battle_action",{"sub_action":"雇佣","name":"单候选",
        "blood_alloc": 20, "atk_bundles": 0})
    assert r["success"],r
    assert r["result"]["discovered_daowen_choices"]==["破碎"]


def test_empty_hiring_pool_rejects_before_creating_employee_and_refunds_energy(monkeypatch):
    monkeypatch.setattr(DaoWenEngine,"HIRE_COMMON_DAOWEN",[])
    engine=_new_engine("empty_pool");before=engine.state.energy
    r=engine.execute_action("pre_battle_action",{"sub_action":"雇佣","name":"空候选",
        "blood_alloc": 20, "atk_bundles": 0})
    assert not r["success"] and engine.state.energy==before
    assert not engine.state.employees and not engine.state.pending_daowen_choices
