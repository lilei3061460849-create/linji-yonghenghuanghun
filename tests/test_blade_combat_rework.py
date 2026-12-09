"""白刃战分刀、招架（【庇护】衍生道纹·逐击，2026-12-06 裁定）与法术阶级出手成本。"""
from engine.models import DaoWen, DaoWenInstance, Entity
from tests.test_reincarnator_basic_attack import _engine
from tests.attack_support import resolve_attack


def _target(e, hp=200, speed=4):
    m = Entity(name="持刀者", entity_type="怪物", blood_limit=hp, current_hp=hp,
               attack_count=speed, attack_power=1, speed_limit=speed,
               current_speed=speed, mana_limit=1, current_mana=1)
    e.state.enemies[:] = [m]
    return m


def test_attack_damage_can_be_freely_split_with_empty_swings():
    e = _engine("split", blood_points=1, speed_points=16, mana_points=8)  # 8刀，总伤32（2点=1速限）
    m = _target(e)
    r = resolve_attack(e, damages=[0, 2, 10, 20, 0, 0, 0, 0])
    assert r["success"], r
    assert m.current_hp == 168
    assert [x["allocated_damage"] for x in r["result"]["hits"]] == [0, 2, 10, 20, 0, 0, 0, 0]


def test_attack_rejects_damage_over_snapshot_budget():
    e = _engine("over_split", blood_points=1, speed_points=16, mana_points=8)
    _target(e)
    r = resolve_attack(e, damages=[0, 0, 0, 65, 0, 0, 0, 0])
    assert not r["success"] and "超过上限32" in r["error"]


def _grant_parry(entity):
    entity.dao_wen["招架"] = DaoWenInstance(
        DaoWen(name="招架", formula="招架X", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_free=True)


def test_parry_is_paid_per_hit_and_only_a_true_hit_refunds_the_mana():
    """招架＝【庇护】衍生道纹：逐击付 1 点当前法力；真刀免疫并返还，空刀不返还。"""
    e = _engine("parry_hits", blood_points=1, speed_points=8, mana_points=16)
    m = _target(e, speed=4)
    m.mana_limit = m.current_mana = 3
    _grant_parry(m)
    real = e.combat.resolve_attack(e.state.player, m, parry=True, allocated_damage=8)
    assert real.get("parry_success") is True and real["damage_dealt"] == 0, real
    assert m.current_hp == 200 and m.current_mana == 3, "真刀：免疫该击，付 1 返还 1"
    assert m.current_speed == 4, "招架不再支付速度"
    empty = e.combat.resolve_attack(e.state.player, m, parry=True, allocated_damage=0)
    assert empty.get("parry_attempted") is True and not empty.get("parry_success"), empty
    assert m.current_mana == 2, "空刀：付 1 不返还"


def test_dodge_still_cancels_attack_for_a_certain_speed_cost():
    e = _engine("dodge_certain", blood_points=1, speed_points=8, mana_points=16)
    m = _target(e, speed=4)
    r = e.combat.resolve_attack(e.state.player, m, dodge=True, allocated_damage=20)
    assert r["dodge_success"] and m.current_hp == 200 and m.current_speed == 3
