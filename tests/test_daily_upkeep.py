# 层级：规则层
"""每日消耗：按天扣血限（数值见 data/rules/world_time.toml）；无书微光者支付，持书者与异族怪物造物免疫。"""
from engine.api import GameEngine
from engine.models import Entity
from engine.world_time import COMBAT_ROUND_UNITS, DAILY_BLOOD_LIMIT_COST, UNITS_PER_DAY
from tests.setup_support import finish_initial_daowen


def _engine(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "daily.db"), rng_seed=5)
    engine.execute_action("setup_attributes",
                          {"name": "甲", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine)
    return engine


def test_bookless_glimmer_pays_six_blood_limit_per_day(tmp_path):
    engine = _engine(tmp_path)
    friend = Entity("乙", "朋友", blood_limit=30, current_hp=30)
    monster = Entity("丙", "怪物", blood_limit=30, current_hp=30)
    engine.state.friends.append(friend)
    engine.state.enemies.append(monster)
    player = engine.state.player
    player_limit = player.blood_limit

    assert engine._settle_daily_upkeep(71) == []
    assert friend.blood_limit == 30
    engine._settle_daily_upkeep(1)
    assert (friend.blood_limit, friend.current_hp) == (24, 24)
    engine._settle_daily_upkeep(144)
    assert (friend.blood_limit, friend.current_hp) == (12, 12)
    assert monster.blood_limit == 30
    # 开局只有【死者之页】3/3：轮回者本人无书，同样支付。
    assert player.blood_limit == player_limit - 18

    player.add_death_pages(7)  # 合订为书后免疫
    assert player.holds_death_book
    engine._settle_daily_upkeep(72)
    assert player.blood_limit == player_limit - 18


def test_running_out_of_blood_limit_kills(tmp_path):
    engine = _engine(tmp_path)
    friend = Entity("乙", "员工", blood_limit=6, current_hp=6)
    engine.state.employees.append(friend)
    engine._settle_daily_upkeep(72)
    assert not friend.is_alive


def test_losing_or_taking_innate_relic_keeps_race(tmp_path):
    from engine.models import innate_relic_objects
    engine = _engine(tmp_path)
    thief = Entity("丁", "朋友", blood_limit=30, current_hp=30)
    victim = Entity("戊", "朋友", blood_limit=30, current_hp=30)
    victim.relics = innate_relic_objects("血族")
    engine.state.friends.extend([thief, victim])
    assert victim.race == "血族"

    assert engine.combat._steal_one_relic(thief, victim, 2, "血族血脉") == "血族血脉"

    assert (victim.race, thief.race) == ("血族", "微光者")


def test_each_combat_round_counts_one_time_unit(tmp_path):
    engine = _engine(tmp_path)
    engine.state.phase = "in_combat"
    friend = Entity("乙", "朋友", blood_limit=30, current_hp=30)
    engine.state.friends.append(friend)
    for expected in range(1, 21):
        engine.state.combat_subphase = "await_round_start"
        result = engine.execute_action("round_start", {})
        assert result["success"], result
        assert friend.world_turns_lived == expected * COMBAT_ROUND_UNITS


def test_crossing_a_day_mid_combat_kills_immediately(tmp_path):
    engine = _engine(tmp_path)
    engine.state.phase = "in_combat"
    friend = Entity("乙", "朋友", blood_limit=DAILY_BLOOD_LIMIT_COST,
                    current_hp=DAILY_BLOOD_LIMIT_COST)
    friend.world_turns_lived = UNITS_PER_DAY - COMBAT_ROUND_UNITS
    engine.state.friends.append(friend)
    engine.state.combat_subphase = "await_round_start"
    assert engine.execute_action("round_start", {})["success"]
    assert not friend.is_alive
