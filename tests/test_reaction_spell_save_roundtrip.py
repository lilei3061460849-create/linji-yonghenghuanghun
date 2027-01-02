# 层级：实现层
"""反应法术冻结字段的存档往返（2026-09-15 修复的回归用例）。

缺陷：`CombatEngine._freeze_spell_decision_branch` 曾把 **CombatEngine 活引用**
写进调用方的法术决策 dict（`_engine_branch_owner`）。该 dict 会随 params 进入
`action_history`，于是任何一次反应法术结算之后 `save_game()` 的 pickle 直接抛
`Can't pickle local object 'all_.<locals>.cond'`（MECHANISMS 里的闭包），
整局存档失败——引擎其余部分完全正常，属于纯序列化缺陷。

修复：归属标记改存字符串（`_branch_owner_token`），语义不变（同一进程内同一
实例仍能通过校验），冻结字段随存档可序列化。

本文件验证：
1. 反应法术结算后 `save_game` 成功、`load_game` 能读回同一局面；
2. 冻结字段本身可 pickle（`action_history` 不再夹带活对象）。
"""
import os
import pickle
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity, Spell
from tests.attack_support import deal_damage
from tests.setup_support import finish_initial_daowen


def _engine(tmp_path):
    e = GameEngine(db_path=str(tmp_path / "t.db"), rng_seed=11,
                   sealed_candidate_path=str(tmp_path / "s.json"))
    e.execute_action("setup_attributes", {
        "name": "白夜", "blood_points": 7,  "mana_points": 10})
    finish_initial_daowen(e)  # 开局：杀伐
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    e.execute_action("setup_choose_region", {"region": "扭曲都市"})
    p = e.state.player
    p.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=0)
    p.spells.append(Spell(name="先发制人", required_daowen=["杀伐"],
                          trigger_condition="受到伤害前",
                          effect_flow="受到伤害前→发动杀伐 X"))
    return e


def _fire_reaction_spell(e, spell_x=2):
    """第2批§3：伤害走统一管线，反打由「受到伤害前」自动反应触发。返回明细。"""
    # 2026-10-03：开局自动授予的遗物里新增了【活血衣】（挨打回血），会干扰本用例的
    # HP 断言；本用例只测反应法术冻结字段的序列化，故清空遗物。
    e.state.relics = []
    m = Entity(name="靶怪", entity_type="怪物", blood_limit=200, current_hp=200,
               )
    e.state.enemies.append(m)
    e.state.phase = "in_combat"
    e.state.combat_subphase = "player_actions"
    e.state.current_round = 2
    res = [deal_damage(e.combat, m, e.state.player, 3)]
    assert any(lg.get("spell") == "先发制人" and lg.get("execution")
               for lg in (res[0].get("reaction_logs") or [])), "先发制人应自动反打"
    return res, res[0]


def test_reaction_spell_freezes_branch_with_string_owner(tmp_path):
    """冻结字段必须是可序列化的字符串标记，而非引擎活引用。"""
    e = _engine(tmp_path)
    res, detail = _fire_reaction_spell(e)
    fired = [lg for hit in res for lg in (hit.get("reaction_logs") or [])
             if lg.get("spell") == "先发制人"]
    assert fired, "先发制人应当实际触发"
    # 冻结归属标记若出现在任何公开明细里必须是字符串（不得夹带引擎活引用）；
    # 整份明细与行动历史都必须可 pickle（缺陷期间这里会抛异常）。
    def _owners(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "_engine_branch_owner":
                    yield v
                yield from _owners(v)
        elif isinstance(node, (list, tuple)):
            for v in node:
                yield from _owners(v)
    for owner in _owners(detail):
        assert isinstance(owner, str) or owner is None, f"归属标记必须是字符串，实{type(owner).__name__}"
    pickle.dumps(detail)
    pickle.dumps(e._action_history)


def test_reaction_spell_save_and_load_roundtrip(tmp_path):
    """反应法术结算后仍能存档、读档（缺陷期间此处 pickle 直接抛异常）。"""
    e = _engine(tmp_path)
    _fire_reaction_spell(e)
    saved = e.save_game("rt")
    assert saved.get("success"), f"存档应成功：{saved}"
    assert os.path.exists(saved["filepath"])
    pickle.dumps(e._action_history)  # 历史里不得再夹带活对象
    loaded = e.load_game("rt")
    assert loaded.get("success"), f"读档应成功：{loaded}"
    assert e.state.player.name == "白夜"
    assert e.state.player.current_hp == 42 - 3, "靶怪那 3 点伤害应已落地并被存档保留"
