# 层级：规则层
"""第三批§2：持续0 = 立即结束（不强制至少持续1回合/层）。"""
from engine.models import Entity, StatusEffect


def _entity():
    return Entity("测试", "怪物", blood_limit=50, current_hp=50,
                  mana_limit=10, current_mana=10)


def test_shield_with_zero_duration_grants_nothing():
    e = _entity()
    assert e.gain_shield(10, duration=0) == 0
    assert int(e.shield or 0) == 0


def test_shield_zero_duration_does_not_disturb_existing_shield():
    e = _entity()
    assert e.gain_shield(10, duration=2) == 10
    assert e.gain_shield(5, duration=0) == 10
    assert int(e.shield or 0) == 10


def test_status_with_zero_duration_never_applies():
    e = _entity()
    e.add_status(StatusEffect("洞察", 0, value=1))
    assert not e.has_status("洞察")


def test_status_with_zero_duration_does_not_refresh_existing():
    e = _entity()
    e.add_status(StatusEffect("洞察", 2, value=1))
    e.add_status(StatusEffect("洞察", 0, value=1))
    status = next(s for s in e.status_effects if s.name == "洞察")
    assert status.remaining_rounds == 2
    assert status.value == 1
