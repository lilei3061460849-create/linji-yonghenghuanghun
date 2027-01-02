# 层级：规则层
"""第五节守护：十个特殊事件审计后的引擎口径。

- 最终死斗系统已删除：resolve_final_duel/activate_duel_relic 不再是行动，
  GameState 不再有 in_final_duel；角色封存（_finalize_victory_seal/封存槽）保留。
- 庇护消耗按同时结算口径 ordering_key 取首个；2026-12-27 B6 统一裁定后
  ordering_key = 生效先后（effect_sequence），不再看 daowen_order。
- 救赎接纳：员工面板 = 原怪物面板/2——血限与法限都取一半（向上取整）且满状态。
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import Entity, GameState, StatusEffect
from tests.test_redemption_and_setup import _engine, _ready_combat


def test_shelter_consumes_by_effect_sequence_order():
    """两个庇护：生效戳小者先被消耗，即使它道纹序列位置更靠后（B6 统一生效先后）。"""
    e = GameEngine(autosave=False)
    player = Entity("玩家", "轮回者", blood_limit=60, current_hp=60,
                    mana_limit=20, current_mana=20)
    enemy = Entity("对手", "怪物", blood_limit=60, current_hp=60,
                   mana_limit=20, current_mana=20)
    e.state = GameState(player=player, enemies=[enemy])
    e.combat.state = e.state
    e.state.phase = "in_combat"

    early_order = StatusEffect(name="庇护", remaining_rounds=3, value=2,
                                source="先生效", daowen_order=1, effect_sequence=9)
    late_order = StatusEffect(name="庇护", remaining_rounds=3, value=5,
                               source="后生效", daowen_order=5, effect_sequence=1)
    player.status_effects = [late_order, early_order]

    log = e.combat.consume_shelter_on_selection(player, enemy)
    assert log is not None
    assert late_order.value == 4, "应先消耗 effect_sequence 更小（先生效）的庇护（B6）"
    assert early_order.value == 2, "daowen_order 更小但生效更晚，不应先被消耗"
    assert log["charges_left"] == 4  # 后生效庇护（5层）被消耗1层，剩4


def test_final_duel_system_removed_but_sealing_kept():
    """死斗行动与状态标记已删；封存入口与封存槽仍在（冠冕通关与取用研究靠它）。"""
    e = GameEngine(autosave=False)
    assert not hasattr(e.state, "in_final_duel"), "死斗标记不应再存在"
    r = e.execute_action("resolve_final_duel", {"outcome": "victory"})
    assert r.get("success") is not True, "resolve_final_duel 已删除"
    r2 = e.execute_action("activate_duel_relic",
                          {"side": "player_side", "relic": "守夜灯", "use": True})
    assert r2.get("success") is not True, "activate_duel_relic 已删除"
    assert hasattr(e, "_finalize_victory_seal"), "通关封存入口必须保留"
    assert hasattr(e, "_load_seal_slots"), "封存槽必须保留"
    assert hasattr(e, "_serialize_full_character"), "封存快照序列化必须保留"


def test_redemption_employee_panel_includes_half_mana():
    """救赎接纳：血限81→41、法限7→4（均向上取整），且当前值=上限（满血满法）。"""
    engine = _ready_combat(_engine("s5_redemption_mana"))
    monster = Entity(name="悔怪二号", entity_type="怪物", blood_limit=81, current_hp=8,
                     mana_limit=7, current_mana=3)
    engine.state.enemies[:] = [monster]
    engine.combat.check_redemption(monster)
    assert engine.state.pending_redemption
    assert engine.state.pending_redemption.get("mana_limit") == 7

    r = engine.execute_action("resolve_redemption", {"option": 1, "name": "微光二号"})
    assert r["success"], r
    emp = next(e for e in engine.state.employees if e.name == "微光二号")
    assert emp.blood_limit == math.ceil(81 / 2) == 41
    assert emp.current_hp == 41, "接纳时满血"
    assert emp.mana_limit == math.ceil(7 / 2) == 4, "法限也取一半（向上取整）"
    assert emp.current_mana == 4, "接纳时满法"
    assert emp.is_deployed is False, "员工默认待命"


def test_first_embrace_seal_choice_does_not_heal():
    """初拥之夜选 7（封存血脉）只保留触发权，不回复 30%（除 7 外每次选择后才回复）。"""
    from tests.test_first_embrace import _grant, _new_engine

    engine = _new_engine(dbsuffix="section5_sealheal")
    player = engine.state.player
    player.current_hp = player.blood_limit - 30
    sealed = _grant(engine, 7)
    assert sealed["success"] is True
    assert sealed["result"]["healed"] == 0
    assert player.current_hp == player.blood_limit - 30
    assert engine.state.pending_first_embrace is True  # 触发权保留

    picked = _grant(engine, 1)
    assert picked["success"] is True
    assert picked["result"]["healed"] == math.ceil(player.blood_limit * 0.3)
