"""以【封印】为核心的自定义施法回归测试。"""
from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.ai_tactics import TacticalAI
from engine.models import DaoWen, DaoWenInstance, Entity
from tests.setup_support import finish_initial_daowen


def _engine():
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    e = GameEngine(db_path=tempfile.mktemp(prefix="seal_auto_", suffix=".db"), rng_seed=17)
    result = e.execute_action("setup_attributes", {
        "name": "自动封印测试者", "blood_points": 7,
        "speed_points": 6, "mana_points": 6,
    })
    assert result["success"], result
    finish_initial_daowen(e)
    p = e.state.player
    p.dao_wen["封印"] = DaoWenInstance(
        DaoWen(name="封印", formula="", cost_type="异变", cost_formula="X", effect_formula=""))
    e.state.current_region = "龙心谷"
    e.state.phase = "in_combat"
    e.state.combat_subphase = "await_round_start"
    e.state.enemies[:] = [Entity(
        name="测试怪", entity_type="怪物", blood_limit=500, current_hp=500,
        attack_count=1, attack_power=1, speed_limit=0, current_speed=0,
    )]
    return e


def _arm_seal_spell(e):
    e.state.phase = "in_combat"
    e.state.combat_subphase = "player_actions"
    defined = e.execute_action("define_spell", {"spell_name": "镇魔印"})
    assert defined["success"], defined
    assert "镇魔印" in [spell.name for spell in e.state.player.spells]
    e.state.combat_subphase = "await_round_start"


def test_seal_does_not_grant_a_spell_by_itself():
    e = _engine()
    assert e.state.player.spells == []
    e.state.combat_subphase = "player_actions"
    actions = e._get_combat_actions()
    seal_actions = [a for a in actions["actions"]
                    if a.get("action_type") == "use_daowen"
                    and a.get("params_schema", {}).get("daowen_name") == "封印"]
    assert seal_actions, "仅持有道纹时，封印仍应作为普通道纹候选；不能凭空多出法术"


def test_defined_seal_spell_triggers_at_own_turn_end():
    e = _engine()
    _arm_seal_spell(e)
    p = e.state.player
    assert e.execute_action("round_start", {})["success"]
    monster = e.state.enemies[0]

    speed_before = p.current_speed
    mutation_before = p.mutation_count
    hp_before = monster.current_hp
    # 真实 TacticalAI 执行本回合主动行动（单行动契约：一手主动道纹）；
    # 镇魔印不应被当作主动封印候选。
    actions = TacticalAI(e).take_turn()
    assert len(actions) == 1, actions
    # 2026-12-10：阴阳等先天道纹也是合法主动输出，不强绑定杀伐。
    assert any(k in actions[0].get("action", "") for k in ("杀伐", "阴阳", "普攻", "结算一轮攻击")), actions
    assert p.actions_used_this_round == p.action_count == 1   # 基础 1 出手
    assert p.current_speed == speed_before, "道纹不应消耗速度"
    # 注意：本夹具玩家遗物【蚀命刻尺】会让目标付 1 血限作代价，故与 blood_limit 比较
    # 会互相抵消——真实伤害以行动前快照为准。
    assert monster.current_hp < hp_before, "杀伐必须先造成真实伤害"

    # 「自身回合结束」触发点：本侧最后一次出手后自动结算，不需要手动 spell_choices。
    side_logs = actions[-1]["result"].get("side_turn_end_spell_logs", {})
    logs = side_logs.get("player_side", [])
    assert any(log.get("spell") == "镇魔印" and log.get("target") == monster.name
               for log in logs), side_logs
    assert p.mutation_count == mutation_before + 1, "封印的异变X必须由法术自己付"
    assert e.state.enemies == [], "自动法术结算后当前怪物应暂离"
    assert len(e.state.delayed_monster_reentries) == 1
    assert p.actions_used_this_round == 1, "自动法术不应额外消耗主动出手（仍只是那 1 出手）"


def test_automatic_seal_spell_does_not_need_manual_spell_choices():
    e = _engine()
    _arm_seal_spell(e)
    assert e.execute_action("round_start", {})["success"]
    # 单行动契约：一轮一次出手；这一手打完后「自身回合结束」法术即自动结算。
    r = e.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1,
                                        "target_ref": "enemy:0", "dodge": False,
                                        "blood_shadow": False,
                                        "trigger_spell_choices": {}})
    assert r["success"], r

    # prepare_monster_phase 不提交 spell_choices；已定义的“自身回合结束”法术
    # 在真实触发点自动选择参数，普通法术才继续走显式 spell_choices 契约。
    prepared = e.execute_action("prepare_monster_phase", {})
    assert prepared["success"], prepared
    assert prepared["result"]["actors"] == []
