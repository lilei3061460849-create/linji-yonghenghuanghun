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


def test_parry_pays_mana_per_hit_and_reduces_damage_by_current_mana():
    """招架＝【庇护】衍生道纹（2026-12-09 裁定，parry_hit_adjust）：逐击付 1 点
    当前法力（不返还）；d≥m 承担 d−m 并消耗 1 层，空刀 0 伤也消耗 1 层。
    口径由 test_parry_yinyang_2026_12_09.py（2026-12-09 裁定）锁定；旧的
    「真刀免疫并返还」随攻击流程一并废止。"""
    e = _engine("parry_hits", blood_points=1, speed_points=8, mana_points=16)
    m = _target(e, speed=4)
    m.mana_limit = m.current_mana = 3
    _grant_parry(m)
    real = e.combat.resolve_attack(e.state.player, m, parry=True, allocated_damage=8)
    # 付 1 法力（3→2，不返还）后按当前法力减免：8−2=6，消耗 1 层（层尽移除）
    assert real.get("parry_success") is True and real["damage_dealt"] == 6, real
    assert m.current_hp == 194 and m.current_mana == 2, "真刀：付1不返还，承受 d−m"
    assert m.current_speed == 4, "招架不再支付速度"
    empty = e.combat.resolve_attack(e.state.player, m, parry=True, allocated_damage=0)
    # 空刀：0 伤也计入层数；再次主动发动付 1（2→1，不返还）
    assert empty.get("parry_attempted") is True and empty.get("parry_success"), empty
    assert empty.get("parry_damage_taken") == 0 and m.current_mana == 1, "空刀：付1不返还"


def test_dodge_still_cancels_attack_for_a_certain_speed_cost():
    e = _engine("dodge_certain", blood_points=1, speed_points=8, mana_points=16)
    m = _target(e, speed=4)
    r = e.combat.resolve_attack(e.state.player, m, dodge=True, allocated_damage=20)
    assert r["dodge_success"] and m.current_hp == 200 and m.current_speed == 3
