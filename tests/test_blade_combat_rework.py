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


def _arm_yinyang(engine):
    """2026-12-09 攻击流程删除：直伤只经【阴阳】；finish_initial_daowen 剥离了
    先天道纹，夹具补上统一伤害载体（与 dragon/final_duel 同口径）。"""
    engine.state.player.dao_wen["阴阳"] = DaoWenInstance(
        DaoWen(name="阴阳", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    return engine


def test_attack_damage_can_be_freely_split_with_empty_swings():
    e = _arm_yinyang(_engine("split", blood_points=1, speed_points=16, mana_points=8))  # X=8刀
    m = _target(e)
    r = resolve_attack(e, damages=[0, 2, 10, 20, 0, 0, 0, 0])
    assert r["success"], r
    assert m.current_hp == 168
    # 逐击分配在 calculation（2026-12-09 阴阳口径；旧 result.hits 已随攻击流程删除）
    assert r["calculation"]["hit_damages"] == [0, 2, 10, 20, 0, 0, 0, 0]


def test_attack_rejects_damage_over_snapshot_budget():
    e = _arm_yinyang(_engine("over_split", blood_points=1, speed_points=16, mana_points=8))
    _target(e)
    # 阴阳逐击契约（2026-12-09 裁定）：X=8 总和上限 X²=64（旧快照预算32已随攻击流程删除）。
    r = resolve_attack(e, damages=[0, 0, 0, 65, 0, 0, 0, 0])
    assert not r["success"] and "超过上限X²=64" in r["error"], r


def _grant_parry(entity):
    entity.dao_wen["招架"] = DaoWenInstance(
        DaoWen(name="招架", formula="招架X", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_free=True)



def test_dodge_still_cancels_attack_for_a_certain_speed_cost():
    e = _engine("dodge_certain", blood_points=1, speed_points=8, mana_points=16)
    m = _target(e, speed=4)
    r = e.combat.resolve_attack(e.state.player, m, dodge=True, allocated_damage=20)
    assert r["dodge_success"] and m.current_hp == 200 and m.current_speed == 3
