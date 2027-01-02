# 层级：规则层
"""守夜灯法力与反应法术。

现行规则：守夜灯在持有者每次经历回合的【回增】相位，获得等同于当前世界回合数的法力。
本文件验证：授予量＝世界回合数、怪物阶段不清空法力、以及"法力不足"在结算期表现为
带原因的 interrupted（不是提交错误、不吞成异常）。
（世界回合数由引擎在[回始]递增，测试里直接设定 `state.current_round` 取值。）

2026-12-09 裁定：攻击入口删除后，反应法术的触发载体改为道纹伤害——怪物提交【阴阳】
命中玩家，玩家侧反应法术经 `_fire_auto_reaction` 统一入口自动触发（显式 X 提交的
中断契约另见 tests/test_phase2_instant_cast.py、tests/test_spell_executor_semantics.py）。
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.mechanisms import Phase
from engine.models import Entity, DaoWen, DaoWenInstance, Relic, Spell
from tests.setup_support import finish_initial_daowen


def _grant_round_increase(e, player):
    """通过现行声明机制结算一次目标经历回合的回增相位。"""
    before = player.current_mana
    logs = [entry for entry in e.combat._dispatch_phase(Phase.ROUND_INCREASE, target=player)
            if entry]
    return {"gained": player.current_mana - before, "logs": logs}


def _engine(tmp_path):
    e = GameEngine(db_path=str(tmp_path / "t.db"), rng_seed=7,
                   sealed_candidate_path=str(tmp_path / "s.json"))
    e.execute_action("setup_attributes", {
        "name": "守夜者", "blood_points": 11,  "mana_points": 6})
    finish_initial_daowen(e)  # 开局：杀伐
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    e.execute_action("setup_choose_region", {"region": "扭曲都市"})
    # 开局会随机发现一件遗物；本文件只测守夜灯与反应法术，清掉随机遗物，
    # 避免【万钧印】等无关效果改写受击路径。
    e.state.relics.clear()
    p = e.state.player
    p.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=0)
    p.spells.append(Spell(name="先发制人", required_daowen=["杀伐"],
                          trigger_condition="受到伤害前",
                          effect_flow="受到伤害前→发动杀伐 X"))
    return e


def _monster_phase_submit(e, hit_damages=(3, 0)):
    """构造怪物【阴阳】命中玩家的提交（2026-12-09：直接伤害只经阴阳）。

    玩家侧反应法术在道纹伤害落地前经 `_fire_auto_reaction` 自动触发，无需显式
    spell_choices。hit_damages 为逐击自选伤害（总和 ≤ X²）。
    返回 (prepared, choice) 供 resolve 使用。
    """
    m = Entity(name="靶怪", entity_type="怪物", blood_limit=200, current_hp=200,
               mana_limit=50, current_mana=10)
    e.state.enemies.append(m)
    e.combat.reset_monster_activation()
    e.state.phase = "in_combat"
    e.state.combat_subphase = "player_actions"
    e.state.current_round = 2
    prepared = e.combat.prepare_monster_phase()
    actor = next(a for a in prepared["actors"] if a["actor_ref"] == "enemy:0")
    hits = list(hit_damages)
    choice = {"actor_ref": actor["actor_ref"],
              "daowen": {"name": "阴阳", "x": len(hits), "hit_damages": hits,

                         "trigger_spell_choices": {}, "target_ref": "player:0"}}
    return prepared, choice


def _reaction_logs(res):
    """从怪物阶段结算行里收集玩家侧自动反应法术日志。"""
    logs = []
    for row in res:
        for fx in ((row.get("execution") or {}).get("effects") or []):
            for hr in (fx.get("hit_reductions") or []):
                logs.extend(hr.get("reaction_logs") or [])
    return logs


def test_shouyedeng_mana_enables_reaction_spell(tmp_path):
    """守夜灯授予的法力可用于随后的怪物阶段反应法术。"""
    e = _engine(tmp_path)
    e.state.relics.append(Relic(name="守夜灯", effect="", tags=[]))
    p = e.state.player
    p.mana_limit = 20  # 第三批§2同步口径：先设上限再设当前值，避免上限同步抬高当前值
    p.current_mana = 0
    e.state.current_round = 10  # 世界第10回合，每次经历回合授予10点法力
    assert _grant_round_increase(e, p)["gained"] == 10
    assert p.current_mana == 10
    prepared, choice = _monster_phase_submit(e, hit_damages=(3, 0))  # 两击合计3点
    res = e.combat.resolve_monster_phase([choice], prepared)
    # 先发制人应已触发（怪物受到反打伤害）——道纹伤害的自动反应窗口
    logs = [lg for lg in _reaction_logs(res)
            if lg.get("spell") == "先发制人" and lg.get("execution")]
    assert logs, "先发制人应使用守夜灯法力触发"
    # 自动反应按可支付上限选 X：预算10 → 杀伐 X=10（0+10-10=0）；不再有[敌回终]清空
    assert logs[0]["x"] == 10
    assert p.current_mana == 0, f"法力应只被法术消耗，实{p.current_mana}"
    # 反打不抵消来袭：玩家应恰好掉 3 点（阴阳逐击自选 [3,0]）。
    assert p.current_hp == p.blood_limit - 3, \
        f"守夜灯法力被用于反打，玩家仍应受那 3 点伤害，实{p.blood_limit - p.current_hp}"


def test_shouyedeng_mana_persists_after_monster_phase(tmp_path):
    """守夜灯法力不再被清空：怪物阶段结束后没花掉的部分留在池里。"""
    e = _engine(tmp_path)
    e.state.relics.append(Relic(name="守夜灯", effect="", tags=[]))
    p = e.state.player
    p.mana_limit = 20  # 第三批§2同步口径：先设上限再设当前值，避免上限同步抬高当前值
    p.current_mana = 0
    e.state.current_round = 10
    _grant_round_increase(e, p)  # 第10回合＝10点法力
    assert p.current_mana == 10
    # 0 伤命中不触发反应（没有可扣的消耗），未花掉的法力应全部留在池里
    prepared, choice = _monster_phase_submit(e, hit_damages=(0,))
    res = e.combat.resolve_monster_phase([choice], prepared)
    assert not [x for x in res if x.get("type") == "shouyedeng_grant"], \
        "授予发生在经历回合的[回增]，怪物阶段不应再授予"
    assert not [x for x in res if x.get("type") == "shouyedeng_clear"], \
        "守夜灯法力不再清空"
    assert p.current_mana == 10, f"怪物阶段不应清空守夜灯法力，实{p.current_mana}"


def test_shouyedeng_grants_for_each_experienced_round(tmp_path):
    """同一世界回合内每额外经历一个回合均再次授予；实际法力仍受法限约束。"""
    e = _engine(tmp_path)
    e.state.relics.append(Relic(name="守夜灯", effect="", tags=[]))
    p = e.state.player
    p.mana_limit = 20  # 第三批§2同步口径：先设上限再设当前值，避免上限同步抬高当前值
    p.current_mana = 0
    e.state.current_round = 10
    first = _grant_round_increase(e, p)
    assert first["gained"] == 10
    assert p.current_mana == 10
    p.current_mana = 0
    second = _grant_round_increase(e, p)
    assert second["gained"] == 10
    assert p.current_mana == 10


def test_insufficient_real_mana_downgrades_x_at_runtime(tmp_path):
    """守夜灯授予量（2点）不足想要的大 X → 自动反应按可支付上限降 X 执行。

    资源问题不是提交错误、不吞成异常；显式提交路径的 mana_insufficient 中断契约
    见 test_no_shouyedeng_mana_zero_interrupts_at_runtime 与
    tests/test_phase2_instant_cast.py。
    """
    e = _engine(tmp_path)
    e.state.relics.append(Relic(name="守夜灯", effect="", tags=[]))
    p = e.state.player
    p.mana_limit = 4  # 第三批§2同步口径：先设上限再设当前值，避免上限同步抬高当前值
    p.current_mana = 0
    e.state.current_round = 2
    _grant_round_increase(e, p)  # 第2回合授予2；自动反应挑可支付上限 X=2
    prepared, choice = _monster_phase_submit(e, hit_damages=(3, 0))
    res = e.combat.resolve_monster_phase([choice], prepared)
    logs = [lg for lg in _reaction_logs(res)
            if lg.get("spell") == "先发制人" and lg.get("execution")]
    assert logs, "法力不足时应降 X 执行而不是提交失败"
    assert logs[0]["x"] == 2, f"自动反应按可支付上限选 X，实{logs[0]['x']}"
    assert p.current_mana == 0, f"2点法力应被法术花掉，实{p.current_mana}"
    assert not p.has_status("勾魂"), "执行后无副作用"


def test_no_shouyedeng_mana_zero_interrupts_at_runtime(tmp_path):
    """无守夜灯且当前法力=0 → 反应法术执行期中断，怪物阶段照常完成。"""
    e = _engine(tmp_path)
    p = e.state.player
    p.current_mana = 0
    prepared, choice = _monster_phase_submit(e, hit_damages=(3, 0))
    res = e.combat.resolve_monster_phase([choice], prepared)
    logs = [lg for lg in _reaction_logs(res) if lg.get("spell") == "先发制人"]
    assert logs and logs[0].get("interrupted") == "mana_insufficient", logs
    # 中断零副作用：法力不扣、伤害照常落地、怪物阶段完成
    assert p.current_mana == 0
    assert p.current_hp == p.blood_limit - 3


def test_normal_mana_source_works_without_shouyedeng(tmp_path):
    """不影响普通法力来源：无守夜灯、法力充足时反应法术照常触发。"""
    e = _engine(tmp_path)
    p = e.state.player
    p.current_mana = 5  # 普通法力（如回始补满）
    prepared, choice = _monster_phase_submit(e, hit_damages=(3, 0))
    res = e.combat.resolve_monster_phase([choice], prepared)
    logs = [lg for lg in _reaction_logs(res)
            if lg.get("spell") == "先发制人" and lg.get("execution")]
    assert logs, "普通法力下先发制人应触发"
    assert p.current_mana == 0
