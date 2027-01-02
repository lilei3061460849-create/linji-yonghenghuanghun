# 层级：规则层
"""任务单一：普通地区怪物属性点公式的验收测试。

口径唯一事实源：`engine/monster_points.py`。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.dice import DiceEngine
from engine.models import Entity
from engine.monster_points import (
    allocate_panel,
    build_snapshot,
    daowen_count,
    endless_points,
    entity_attribute_cost,
    monster_points,
    preference_count,
    relic_count,
)
from engine.monsters import generate_monster, parse_monster_pool

DUNGEON_INDEX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "副本索引.md")


def _party(blood_limit, mana_limit):
    return Entity(name="轮回者", entity_type="轮回者",
                  blood_limit=blood_limit, current_hp=blood_limit,
                  mana_limit=mana_limit, current_mana=mana_limit)


def test_acceptance_point_formula():
    assert monster_points(25, 1) == 50
    assert monster_points(50, 2) == 50
    assert monster_points(200, 4) == 100
    assert monster_points(51, 2) == 51
    assert monster_points(0, 0) == 50


def test_acceptance_counts():
    assert (daowen_count(50), preference_count(50), relic_count(50)) == (3, 1, 1)
    assert (daowen_count(101), preference_count(101), relic_count(101)) == (6, 3, 3)


def test_panel_identity_for_every_points_value():
    for points in list(range(1, 120)) + [200, 101, 50, 25]:
        blood, mana = allocate_panel(points, DiceEngine(seed=points), f"p{points}")
        assert blood > 0
        assert -(-blood // 6) + mana * 2 == points


def test_sigma_ignores_fake_panel_increment():
    entity = _party(150, 0)
    assert entity_attribute_cost(entity) == 25
    entity._fake_panel_blood = 60
    entity._fake_panel_mana = 10
    assert entity_attribute_cost(entity) == 25 - 10 + 0  # 假点增量被剔除


def test_endless_points_uses_evacuated_count():
    assert endless_points(50, 3) == 150
    assert endless_points(0, 3) == 75


def test_generate_monster_matches_acceptance_single_player(tmp_path):
    pool = parse_monster_pool(DUNGEON_INDEX)
    definition = pool["扭曲都市"][0]
    dice = DiceEngine(seed=11)
    monster = generate_monster(definition, points=50, region="扭曲都市",
                               dice=dice, roll_key="accept:0")
    assert -(-monster.blood_limit // 6) + monster.mana_limit * 2 == 50
    assert len([name for name in monster.dao_wen if name != "阴阳"]) == 3
    assert len(monster.preferences) == 1
    random_relics = [r for r in monster.relics if "怪物随机遗物" in (r.tags or [])]
    assert len(random_relics) == 1


def test_generate_monster_reproducible_same_seed():
    pool = parse_monster_pool(DUNGEON_INDEX)
    definition = pool["罪孽都市"][0]
    first = generate_monster(dict(definition), points=100, region="罪孽都市",
                             dice=DiceEngine(seed=3), roll_key="k")
    second = generate_monster(dict(definition), points=100, region="罪孽都市",
                              dice=DiceEngine(seed=3), roll_key="k")
    assert (first.blood_limit, first.mana_limit) == (second.blood_limit, second.mana_limit)
    assert list(first.dao_wen) == list(second.dao_wen)
    assert first.preferences == second.preferences


def test_build_snapshot_normal_and_endless():
    class _State:
        pass

    state = _State()
    state.player = _party(150, 0)
    state.friends = []
    state.employees = []
    state.temp_friends = []
    snap = build_snapshot(state, region="扭曲都市", endless=False, evacuated_count=0)
    assert snap["sigma"] == 25 and snap["points"] == 50 and snap["headcount"] == 1
    endless = build_snapshot(state, region="扭曲都市", endless=True, evacuated_count=3)
    assert endless["points"] == 75
