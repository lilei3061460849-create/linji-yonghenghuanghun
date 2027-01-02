# 层级：规则层
"""第三批§2：上限增减时当前值同步调整（降低也等额降，不只是封顶）。

裁决口径：血限降10，当前生命也少10；法限同理。提高时等额抬高。
"""
from tests.test_daowen_wiring import _engine


def _player(hp=80, blood=100, mana=40, mana_limit=50):
    e = _engine("limit_sync_third")
    p = e.state.player
    p.blood_limit = blood
    p.current_hp = hp
    p.mana_limit = mana_limit
    p.current_mana = mana
    return e, p


def test_blood_limit_decrease_syncs_current_down():
    e, p = _player()
    e.combat._apply_blood_limit_change(p, -30, "test", "down")
    assert p.blood_limit == 70
    assert p.current_hp == 50


def test_blood_limit_increase_syncs_current_up():
    e, p = _player()
    e.combat._apply_blood_limit_change(p, 20, "test", "up")
    assert p.blood_limit == 120
    assert p.current_hp == 100


def test_blood_limit_decrease_sync_floors_at_zero():
    e, p = _player(hp=10)
    e.combat._apply_blood_limit_change(p, -30, "test", "down")
    assert p.blood_limit == 70
    assert p.current_hp == 0


def test_mana_limit_decrease_syncs_current_down():
    e, p = _player()
    p.mana_limit = 40
    assert p.mana_limit == 40
    assert p.current_mana == 30


def test_mana_limit_increase_syncs_current_up():
    e, p = _player()
    p.mana_limit = 60
    assert p.mana_limit == 60
    assert p.current_mana == 50
