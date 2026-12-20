"""属性分配与兑换的现行血限/法限契约。

速度/速限已从开局和属性兑换中删除；攻击不再作为开局独立面板返回。
本文件只验证属性入口的两维契约，不测试已废止的普攻公式。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402


def _new_engine(suffix):
    """只创建空引擎；属性契约测试在各自用例中显式提交开局分配。"""
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    return GameEngine(db_path=f"/tmp/linji_tests/test_attributes_{suffix}.db", rng_seed=7,
                      sealed_candidate_path=f"/tmp/linji_tests/test_attributes_s_{suffix}.json")


def _engine(suffix, *, blood_points=1, mana_points=8):
    """提供旧测试所需的、已完成两维属性开局的战斗夹具。"""
    engine = _new_engine(suffix)
    setup = engine.execute_action("setup_attributes", {
        "name": "白某", "blood_points": blood_points, "mana_points": mana_points,
    })
    assert setup["success"], setup
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "曲解"})
    region = engine.execute_action("setup_choose_region", {"region": "乱葬岗"})
    assert region["success"], region
    engine.state.phase = "in_combat"
    engine.state.current_round = 2
    return engine


def _ready_pre_battle(engine, **attributes):
    setup = engine.execute_action("setup_attributes", {"name": "白某", **attributes})
    assert setup["success"], setup
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "曲解"})
    region = engine.execute_action("setup_choose_region", {"region": "乱葬岗"})
    assert region["success"], region
    return setup


def test_setup_allocates_blood_and_mana_only_and_banks_unspent_points():
    engine = _new_engine("setup_two_stats")
    result = engine.execute_action("setup_attributes", {
        "name": "白某", "blood_points": 1, "mana_points": 4,
        # 旧客户端字段仅为兼容读取；不再购买或设置速度/速限。
        "speed_points": 16,
    })

    assert result["success"], result
    player = engine.state.player
    assert (player.blood_limit, player.mana_limit) == (6, 2)
    assert not hasattr(player, "speed_limit")
    assert not hasattr(player, "current_speed")
    assert not hasattr(player, "attack_count")
    assert not hasattr(player, "attack_power")
    assert engine.state.attribute_points == 20
    assert result["result"]["blood_limit"] == 6
    assert result["result"]["mana_limit"] == 2
    assert not {"speed_limit", "attack_count", "attack_power"} & result["result"].keys()


def test_setup_budget_and_mana_granularity_apply_to_remaining_dimensions():
    engine = _new_engine("setup_validation")
    over = engine.execute_action("setup_attributes", {
        "name": "白某", "blood_points": 24, "mana_points": 2,
    })
    assert not over["success"] and "25" in over["error"] and "26" in over["error"]

    odd_mana = engine.execute_action("setup_attributes", {
        "name": "白某", "blood_points": 8, "mana_points": 7,
    })
    assert not odd_mana["success"] and "偶数" in odd_mana["error"]

    valid = engine.execute_action("setup_attributes", {
        "name": "白某", "blood_points": 8, "mana_points": 6,
    })
    assert valid["success"], valid
    assert engine.state.attribute_points == 11


def test_attribute_redemption_changes_only_blood_and_mana():
    engine = _new_engine("redeem_two_stats")
    setup = _ready_pre_battle(engine, blood_points=11, mana_points=6)
    player = engine.state.player
    before = (player.blood_limit, player.current_hp,
              player.mana_limit, player.current_mana, engine.state.attribute_points)

    redeemed = engine.execute_action("redeem_attribute_points", {
        "allocations": {"blood_points": 1, "mana_points": 2},
    })

    assert redeemed["success"], redeemed
    assert redeemed["result"]["gained"] == {"blood": 6, "mana": 1}
    assert (player.blood_limit, player.current_hp,
            player.mana_limit, player.current_mana) == (
                before[0] + 6, before[1] + 6, before[2] + 1, before[3] + 1)
    assert not hasattr(player, "speed_limit")
    assert not hasattr(player, "current_speed")
    assert engine.state.attribute_points == before[4] - 3
    assert not {"speed", "speed_limit"} & redeemed["result"].keys()


def test_speed_redemption_is_rejected_without_changing_the_pool_or_panel():
    engine = _new_engine("redeem_no_speed")
    setup = _ready_pre_battle(engine, blood_points=10, mana_points=6)
    engine.state.attribute_points = 9
    player = engine.state.player
    before = engine.state.attribute_points

    rejected = engine.execute_action("redeem_attribute_points", {
        "allocations": {"speed_points": 2},
    })

    assert not rejected["success"] and "已删除" in rejected["error"]
    assert engine.state.attribute_points == before
    assert not hasattr(player, "speed_limit")
    assert not hasattr(player, "current_speed")


def test_training_rejects_speed_allocation_before_charging_or_banking():
    engine = _new_engine("training_no_speed")
    setup = _ready_pre_battle(engine, blood_points=10, mana_points=6)
    engine.state.shards = 200
    before = (engine.state.shards, engine.state.attribute_points)

    rejected = engine.execute_action("pre_battle_action", {
        "sub_action": "修行", "tier": 4,
        "allocations": {"speed_points": 4, "mana_points": 0},
    })

    assert not rejected["success"] and "已删除" in rejected["error"]
    assert (engine.state.shards, engine.state.attribute_points) == before
    assert not hasattr(engine.state.player, "speed_limit")
    assert not hasattr(engine.state.player, "current_speed")
