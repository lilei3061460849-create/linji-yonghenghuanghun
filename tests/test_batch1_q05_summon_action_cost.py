# 层级：规则层
"""第一批Q05：【召唤】占1次出手（原 daowen.py action_cost=0）。

五路一致：玩家直接发动、怪物阶段、友方指挥、法术步骤、AI 候选列表
都读同一 calc["action_cost"]；此处钉死 calc 口径与玩家侧实际扣账。
"""
from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.models import DaoWen, DaoWenInstance
from tests.test_f1_f2_f4_execution import finish_initial_daowen


def test_summon_calc_action_cost_is_one():
    calc = DaoWenEngine.resolve("召唤", 3, caster=None)
    assert calc["action_cost"] == 1


def test_player_summon_consumes_one_action():
    e = GameEngine(rng_seed=42)
    assert e.execute_action("setup_attributes",
                            {"blood_points": 11, "mana_points": 8})["success"]
    finish_initial_daowen(e)
    e.state.phase = "in_combat"
    p = e.state.player
    p.dao_wen["召唤"] = DaoWenInstance(
        DaoWen(name="召唤", formula="召唤X", cost_type="消耗",
               cost_formula="2X", effect_formula=""))
    p.actions_used_this_round = 0
    p.current_mana = p.mana_limit
    r1 = e.execute_action("use_daowen", {"daowen_name": "召唤", "x": 1})
    assert r1["success"], r1
    used = p.actions_used_this_round
    # 出手已占满：第二次必须因预算被拒（0出手旧口径下此处可再次发动）
    r2 = e.execute_action("use_daowen", {"daowen_name": "召唤", "x": 1})
    assert not r2["success"]
    assert used >= 1
