"""每日消耗：1天＝72世界回合；无书微光者每天失去6血限，持书者与异族怪物造物免疫。"""
from engine.api import GameEngine
from engine.models import Entity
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
    assert player.blood_limit == player_limit


def test_running_out_of_blood_limit_kills(tmp_path):
    engine = _engine(tmp_path)
    friend = Entity("乙", "员工", blood_limit=6, current_hp=6)
    engine.state.employees.append(friend)
    engine._settle_daily_upkeep(72)
    assert not friend.is_alive
