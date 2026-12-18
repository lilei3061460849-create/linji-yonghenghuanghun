"""必中（2026-12-13 裁定）：持续X，目标回合外无法发动道纹；不按选中次数消耗；不穿透庇护；不阻止闪避。

旧口径（次数型“下X次选中无法闪避/被动行动”）已被用户裁定替换；本文件按新裁定改写。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect  # noqa: E402
from tests.monster_phase_support import resolve_monster_phase  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402


def _engine(suffix, region="乱葬岗"):
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    e = GameEngine(db_path=f"/tmp/linji_tests/test_bizhong_{suffix}.db", rng_seed=7,
                   sealed_candidate_path=f"/tmp/linji_tests/test_bizhong_s_{suffix}.json")
    e.execute_action("setup_attributes", {"name": "白某", "blood_points": 11, "speed_points": 8, "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "曲解"})
    e.execute_action("setup_choose_region", {"region": region})
    e.state.phase = "in_combat"
    e.state.current_round = 2
    return e


def _monster(daowen, name="寄骨蝇", hp=200, atk=20, hits=1):
    m = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
               attack_count=hits, attack_power=atk)
    for dw, x in daowen.items():
        m.dao_wen[dw] = DaoWenInstance(
            DaoWen(name=dw, formula="", cost_type="消耗", cost_formula="X",
                   effect_formula=""), x_value=x)
    return m


def _enemy_creation(e):
    c = Entity(name="尸傀", entity_type="造物", blood_limit=50, current_hp=50)
    e.state.enemies.append(c)
    return c


def test_bizhong_applies_duration_status_to_target_not_count_to_caster():
    """新口径：必中施加给目标，持续X；不再给施法者记录次数。"""
    e = _engine("duration_target")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    m = _monster({}, name="靶怪")
    e.state.enemies.append(m)
    p.dao_wen["必中"] = DaoWenInstance(
        DaoWen(name="必中", formula="", cost_type="消耗", cost_formula="X", effect_formula=""), x_value=2)

    r = e.execute_action("use_daowen", {"daowen_name": "必中", "x": 2, "target_ref": "enemy:0"})
    assert r.get("success") is True, r.get("error")

    st = [s for s in m.status_effects if s.name == "必中"]
    assert st and st[0].remaining_rounds == 2
    assert not any(s.name == "必中" for s in p.status_effects)
    assert not hasattr(p, "_bizhong_left") or int(getattr(p, "_bizhong_left", 0) or 0) == 0


def test_bizhong_duration_does_not_block_dodge():
    """新口径：必中只封锁回合外发动道纹，不封锁闪避。"""
    e = _engine("dodge_not_blocked")
    p = e.state.player
    m = _monster({}, name="靶怪")
    m.speed_limit = m.current_speed = 5
    e.state.enemies.append(m)
    m.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source=p.name))
    hp0 = m.current_hp

    hit = e.combat.resolve_attack(p, m, allocated_damage=9, dodge=True)

    assert hit["dodge_success"] is True, hit
    assert m.current_hp == hp0
    assert m.current_speed == 4


def test_bizhong_duration_does_not_consume_on_selection():
    """新口径：必中是持续状态，选中不消耗其持续时间。"""
    e = _engine("no_consume")
    p = e.state.player
    p.current_mana = p.mana_limit = 99
    p.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""), x_value=0)
    m = _monster({}, name="靶怪")
    e.state.enemies.append(m)
    m.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source="test"))

    r = e.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 1, "target_ref": "enemy:0"})
    assert r.get("success") is True, r.get("error")

    st = [s for s in m.status_effects if s.name == "必中"]
    assert st and st[0].remaining_rounds == 2


def test_bizhong_blocks_out_of_turn_daowen_only():
    """新口径：目标被必中后，回合外无法发动道纹；该限制通过窄检查暴露。"""
    e = _engine("oot_daowen_block")
    p = e.state.player
    m = _monster({}, name="靶怪")
    e.state.enemies.append(m)
    assert e.combat.out_of_turn_daowen_blocked(m) is False
    m.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source=p.name))
    assert e.combat.out_of_turn_daowen_blocked(m) is True


def test_bizhong_does_not_penetrate_shelter_on_attack():
    """必中不穿透庇护（裁定保持）。"""
    e = _engine("no_penetrate_shelter")
    p = e.state.player
    m = _monster({}, name="靶怪")
    e.state.enemies.append(m)
    m.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="test"))
    p.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source="test"))
    hp0 = m.current_hp

    hit = e.combat.resolve_attack(p, m, allocated_damage=9, dodge=False)

    assert m.current_hp == hp0, hit
    assert not any(s.name == "庇护" for s in m.status_effects)


def test_monster_applies_bizhong_to_target_as_duration_status():
    """怪物发动必中时，对目标施加持续X状态（不再是怪物自身次数）。"""
    e = _engine("monster_cast_duration")
    p = e.state.player
    p.blood_limit = p.current_hp = 1000
    m = _monster({"必中": 3}, name="勾魂使者")
    m.mana_limit = m.current_mana = 100
    e.state.enemies.append(m)
    e.combat.reset_monster_activation()

    out1 = resolve_monster_phase(e.combat, {"enemy:0": "必中"},
                                 target_refs={"enemy:0": "player:0"})
    assert any(isinstance(d, dict) and d.get("daowen_activated") == "必中" for d in out1), out1

    st = [s for s in p.status_effects if s.name == "必中"]
    assert st and st[0].remaining_rounds == 3
    assert not any(s.name == "必中" for s in m.status_effects)
