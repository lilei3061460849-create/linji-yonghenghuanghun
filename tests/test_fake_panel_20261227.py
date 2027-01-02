# 层级：规则层
"""2026-12-27 第三节守护：假属性点随时加面板（不占出手）、战终撤销同步下压、归零判命零。

对应条文：假属性点随时加面板不占出手；移除时当前值同步扣减；战终假池归零、
扣到0即命零。价格与真属性点同口径：1点=6血限、2点=1法限。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from tests.setup_support import begin_battle, begin_round, finish_initial_daowen  # noqa: E402

DB_DIR = "/tmp/linji_tests"
os.makedirs(DB_DIR, exist_ok=True)


def _engine(seed=12):
    e = GameEngine(db_path=f"{DB_DIR}/fake_panel.db", rng_seed=seed)
    e.execute_action("setup_attributes",
                     {"name": "贾凡", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e, prefer="杀伐")
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    e.execute_action("setup_choose_region", {"region": "罪孽都市"})
    return e


def test_fake_redeem_adds_panel_and_deducts_only_fake_pool():
    e = _engine()
    p = e.state.player
    e.state.fake_attribute_points = 10
    e.state.attribute_points = 25
    blood0, hp0 = p.blood_limit, p.current_hp
    mana0 = p.mana_limit
    p.current_mana = 3  # 不应被补满：假兑换只同步增量
    r = e.execute_action("redeem_fake_attribute_points",
                         {"allocations": {"blood_points": 2, "mana_points": 4}})
    assert r["success"], r
    assert p.blood_limit == blood0 + 12
    assert p.current_hp == hp0 + 12  # 上限同步抬高当前生命
    assert p.mana_limit == mana0 + 2
    assert p.current_mana == 5  # 只同步+2，不补满
    assert e.state.fake_attribute_points == 4
    assert e.state.attribute_points == 25  # 真池不动
    assert int(getattr(p, "_fake_panel_blood", 0)) == 12
    assert int(getattr(p, "_fake_panel_mana", 0)) == 2


def test_fake_redeem_insufficient_and_odd_and_wrong_pool_are_atomic():
    e = _engine()
    p = e.state.player
    e.state.fake_attribute_points = 3
    e.state.attribute_points = 99
    blood0 = p.blood_limit
    r = e.execute_action("redeem_fake_attribute_points",
                         {"allocations": {"blood_points": 4}})
    assert not r["success"] and "假属性点不足" in r["error"], r
    r = e.execute_action("redeem_fake_attribute_points",
                         {"allocations": {"mana_points": 3}})
    assert not r["success"] and "偶数" in r["error"], r
    assert p.blood_limit == blood0
    assert e.state.fake_attribute_points == 3
    assert e.state.attribute_points == 99


def test_fake_redeem_listed_in_available_actions_pre_and_in_combat():
    e = _engine()
    e.state.fake_attribute_points = 6
    pre = [a for a in e.get_available_actions()["actions"]
           if a.get("action_type") == "redeem_fake_attribute_points"]
    assert pre and pre[0]["fake_attribute_points"]["贾凡"] == 6, pre

    assert begin_battle(e)["success"]
    assert begin_round(e)["success"]
    combat = [a for a in e.get_available_actions()["actions"]
              if a.get("action_type") == "redeem_fake_attribute_points"]
    assert combat, "战斗中可用行动应含假属性点加面板"

    # 仅限战前兑换、不占出手（本回合已用出手不变）。
    p = e.state.player
    used0 = p.actions_used_this_round
    r = e.execute_action("redeem_fake_attribute_points",
                         {"allocations": {"blood_points": 1}})
    assert r["success"], r
    assert p.actions_used_this_round == used0
    assert e.state.fake_attribute_points == 5


def test_battle_end_revokes_fake_panel_syncs_current_and_zeroes_pool():
    e = _engine()
    p = e.state.player
    e.state.fake_attribute_points = 10
    blood0, mana0 = p.blood_limit, p.mana_limit
    hp0 = p.current_hp
    r = e.execute_action("redeem_fake_attribute_points",
                         {"allocations": {"blood_points": 2, "mana_points": 4}})
    assert r["success"], r
    p.healed_this_battle = 0
    e._action_battle_end({})
    assert p.blood_limit == blood0
    assert p.mana_limit == mana0
    assert p.current_hp == hp0, "移除当前同步扣：生命回到加面板前"
    assert e.state.fake_attribute_points == 0, "未花完的假池战终归零"
    assert int(getattr(p, "_fake_panel_blood", 0)) == 0
    assert p.is_alive


def test_battle_end_fake_panel_deduction_to_zero_is_death():
    e = _engine()
    p = e.state.player
    e.state.fake_attribute_points = 10
    r = e.execute_action("redeem_fake_attribute_points",
                         {"allocations": {"blood_points": 2}})  # +12 血限/生命
    assert r["success"], r
    p.healed_this_battle = 0
    p.current_hp = 12  # 恰好等于假面板量
    e._action_battle_end({})
    assert p.current_hp == 0
    assert not p.is_alive, "战终归零即命零"
