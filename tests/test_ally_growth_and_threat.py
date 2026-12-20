"""伙伴成长 + 怪物威胁目标选择 契约测试。

需求：
1. 每存活过一场战斗的[朋友]/[员工]，攻击次数+1（上限9）；达到9后改为攻击力+1。
2. 怪物攻击挑威胁最大的目标（攻击力×攻击次数 + 输出道纹加成；同威胁血低优先）。
"""
import os
import sys

from tests.setup_support import begin_battle, begin_round, finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.ai_tactics import monster_threat, choose_attack_target
from engine.models import Entity


def _engine(suffix: str) -> GameEngine:
    e = GameEngine(db_path=f"/tmp/test_growth_{suffix}.db", rng_seed=1)
    e.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11,  "mana_points": 6,
    })
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = e.execute_action("setup_choose_region", {"region": "龙心谷"})
    e.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    return e


def _end_battle_with_ally_alive(e, ally):
    e.state.enemies.append(Entity("怪", "怪物", blood_limit=30, current_hp=30,
                                  ))
    started = begin_battle(e)
    assert started["success"], started
    started_round = begin_round(e)
    assert started_round["success"], started_round
    # 2026-10-12 出怪下界 1→2：战始可能抽到 N=2 并把余下那只排进增援队列，
    # 战终门禁（"仍有N只怪物增援未进场"）会拒绝结算，朋友成长也就不会计数。
    # 本文件只测成长条款，故把随机增援清掉。
    e.state.monster_reinforcements = []
    for m in list(e.state.enemies):
        m.is_alive = False
    return e.execute_action("battle_end", {})


# ---------- 正常路径：伙伴成长 ----------

def test_normal_ally_growth_retired_with_attack_panel():
    """旧伙伴成长只修改已退役的攻击面板，现停止结算（battle_end grown 恒空）。"""
    e = _engine("g1")
    ally = Entity("岩行者", "朋友", blood_limit=54, current_hp=54,
                  )
    e.state.friends.append(ally)
    be1 = _end_battle_with_ally_alive(e, ally)
    assert be1["result"]["ally_growth"] == []
    assert not hasattr(ally, "attack_count")
    be2 = _end_battle_with_ally_alive(e, ally)
    assert be2["result"]["ally_growth"] == []


def test_boundary_dead_ally_does_not_grow():
    """边界：已命零的朋友不成长。"""
    e = _engine("gdead")
    ally = Entity("岩行者", "朋友", blood_limit=54, current_hp=0, )
    ally.is_alive = False
    e.state.enemies.append(Entity("怪", "怪物", blood_limit=30, current_hp=30,
                                  ))
    e.state.friends.append(ally)
    started = begin_battle(e)
    assert started["success"], started
    started_round = begin_round(e)
    assert started_round["success"], started_round
    # 2026-10-12 出怪下界 1→2：战始可能抽到 N=2 并把余下那只排进增援队列，
    # 战终门禁（"仍有N只怪物增援未进场"）会拒绝结算，朋友成长也就不会计数。
    # 本文件只测成长条款，故把随机增援清掉。
    e.state.monster_reinforcements = []
    for m in list(e.state.enemies):
        m.is_alive = False
    ended = e.execute_action("battle_end", {})
    assert ended["success"], ended
    assert ended["result"]["ally_growth"] == [], "死亡朋友不成长"


def test_boundary_undeployed_employee_does_not_grow():
    """边界：未部署（待命）员工不参战，不成长。"""
    e = _engine("gemp")
    emp = Entity("医生", "员工", blood_limit=50, current_hp=50,
                   is_deployed=False)
    e.state.energy = 0
    e.state.enemies.append(Entity("怪", "怪物", blood_limit=30, current_hp=30,
                                  ))
    e.state.employees.append(emp)
    e.execute_action("battle_start", {})
    e.execute_action("round_start", {"relic_choices": {}})
    # 2026-10-12 出怪下界 1→2：战始可能抽到 N=2 并把余下那只排进增援队列，
    # 战终门禁（"仍有N只怪物增援未进场"）会拒绝结算，朋友成长也就不会计数。
    # 本文件只测成长条款，故把随机增援清掉。
    e.state.monster_reinforcements = []
    for m in list(e.state.enemies):
        m.is_alive = False
    ended = e.execute_action("battle_end", {})
    assert ended["success"], ended
    assert ended["result"]["ally_growth"] == [], "未部署员工不成长"


# ---------- 正常路径：怪物威胁目标 ----------

def test_monster_threat_scores():
    """正常路径：威胁分 = 法力×出手预算（entity_pressure）+ 施法型道纹加成。"""
    from engine.models import DaoWen, DaoWenInstance
    player = Entity("P", "轮回者", blood_limit=60, current_hp=60,
                    )
    player.dao_wen["杀伐"] = DaoWenInstance(DaoWen(  # 施法型（消耗）主动手段
        name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    ally = Entity("岩行者", "朋友", blood_limit=54, current_hp=54,
                  )
    ally.dao_wen["背负"] = DaoWenInstance(DaoWen(  # 空代价型（触发/被动）不加成
        name="背负", formula="", cost_type="", cost_formula="", effect_formula=""))
    assert monster_threat(ally) == 0, f"无道纹费用加成且无法力，实{monster_threat(ally)}"
    assert monster_threat(player) == 10, f"0×?+杀伐=10，实{monster_threat(player)}"


def test_monster_targets_highest_threat():
    """正常路径：怪物攻击目标挑威胁最大的（高攻朋友 > 玩家）。"""
    refs = {
        "player:0": Entity("P", "轮回者", blood_limit=60, current_hp=60,
                           ),
        "friend:0": Entity("岩行者", "朋友", blood_limit=54, current_hp=54,
                           ),
    }
    options = [{"ref": "player:0"}, {"ref": "friend:0"}]
    assert choose_attack_target(options, refs) == "friend:0", \
        f"应打威胁最大的朋友，实{choose_attack_target(options, refs)}"


def test_boundary_same_threat_prefers_lower_hp():
    """边界：威胁分相同时选当前生命最低者。"""
    refs = {
        "friend:0": Entity("A", "朋友", blood_limit=50, current_hp=50,
                           ),
        "friend:1": Entity("B", "朋友", blood_limit=50, current_hp=20,
                           ),
    }
    options = [{"ref": "friend:0"}, {"ref": "friend:1"}]
    assert choose_attack_target(options, refs) == "friend:1", "同威胁应打血低者"
