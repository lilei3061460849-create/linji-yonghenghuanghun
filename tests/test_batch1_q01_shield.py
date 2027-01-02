# 层级：规则层
"""第一批Q01+D01+D02：格挡分批计时。

执行单验收原样：20→过1回合+1→再1回合，只剩1。
每批独立持续2个目标回合，先扣最早到期的一批；统一入口 gain_shield。
"""
from engine.models import Entity


def _e():
    return Entity(name="测", entity_type="怪物", blood_limit=100, current_hp=100)


def test_shield_batches_expire_independently_acceptance():
    e = _e()
    e.gain_shield(20)
    assert e.shield == 20
    e.tick_status_effects()          # 过1回合（第一批剩余1）
    e.gain_shield(1)                 # +1（新一批剩余2）
    assert e.shield == 21
    e.tick_status_effects()          # 再1回合：第一批到期，只剩1
    assert e.shield == 1


def test_shield_absorb_earliest_expiring_first():
    e = _e()
    e.gain_shield(20)
    e.tick_status_effects()          # 第一批剩余1
    e.gain_shield(5)                 # 第二批剩余2
    detail = e.take_damage(3, "普通")
    assert detail["shield_absorbed"] == 3
    assert e.shield == 22
    e.tick_status_effects()          # 第一批（原20-3=17）到期，第二批剩5
    assert e.shield == 5


def test_shield_batch_zero_damage_no_deduct():
    e = _e()
    e.gain_shield(10)
    detail = e.take_damage(0, "普通")
    assert detail.get("shield_absorbed", 0) == 0
    assert e.shield == 10


def test_shield_legacy_amount_seeded_as_batch():
    e = _e()
    e.shield = 7                     # 旧档/直写：无批次时惰性种一批
    e.tick_status_effects()          # 剩余1
    assert e.shield == 7
    e.tick_status_effects()          # 到期清零
    assert e.shield == 0
