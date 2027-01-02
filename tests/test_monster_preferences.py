# 层级：规则层
"""怪物固有偏爱按点数 P 生成的回归测试（任务单一 2026-12-29）。

偏爱数＝随机遗物数＝⌈P÷50⌉（不超池：偏爱5、遗物16，单只不重复）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.dice import DiceEngine
from engine.models import Entity, MONSTER_MANA_RELIC
from engine.monster_points import preference_count, relic_count
from engine.monsters import (MONSTER_PREFERENCE_POOL, MONSTER_RELIC_POOL,
                             assign_monster_preferences)


def test_preference_and_relic_counts_follow_points():
    assert (preference_count(50), relic_count(50)) == (1, 1)
    assert (preference_count(101), relic_count(101)) == (3, 3)
    assert (preference_count(250), relic_count(250)) == (5, 5)
    assert (preference_count(20), relic_count(20)) == (1, 1)


def test_monster_gets_exactly_expected_distinct_preferences_per_points():
    for points in (50, 100, 150, 200, 250):
        entity = Entity(name=f"测试怪物{points}", entity_type="怪物")
        preferences = assign_monster_preferences(
            entity, points, DiceEngine(seed=points), roll_key=f"p{points}")
        expected = preference_count(points)
        assert len(preferences) == expected
        assert len(set(preferences)) == expected
        assert set(preferences).issubset(set(MONSTER_PREFERENCE_POOL))
        assert entity.to_dict()["preferences"] == preferences
        # 痛苦的偏爱保留旧的[回始]效果，但不再默认人人固定拥有。
        assert any(r.name == MONSTER_MANA_RELIC for r in entity.relics) == (
            "痛苦的偏爱" in preferences
        )


def test_random_relics_are_distinct_and_from_pool():
    entity = Entity(name="遗物怪", entity_type="怪物")
    assign_monster_preferences(entity, 500, DiceEngine(seed=5), roll_key="relics")
    random_relics = [r.name for r in entity.relics if "怪物随机遗物" in (r.tags or [])]
    assert len(random_relics) == relic_count(500)
    assert len(set(random_relics)) == len(random_relics), "单只怪物随机遗物不重复"
    assert set(random_relics) <= set(MONSTER_RELIC_POOL)


def test_preference_assignment_is_reproducible_and_never_duplicates():
    first = Entity(name="同名怪物", entity_type="怪物")
    second = Entity(name="同名怪物", entity_type="怪物")
    one = assign_monster_preferences(first, 200, DiceEngine(seed=123), roll_key="k")
    two = assign_monster_preferences(second, 200, DiceEngine(seed=123), roll_key="k")
    assert one == two
    assert len(set(one)) == 4

def test_greed_preference_halves_mana_cost_with_rounding_up():
    entity = Entity(name="贪婪者", entity_type="怪物", mana_limit=10, current_mana=10)
    entity.preferences = ["贪婪的偏爱"]
    assert entity.spend_mana(3)
    assert entity.current_mana == 8


def test_time_preference_round_cooldown_blocks_until_countdown_finishes():
    from engine.models import DaoWen

    instance = __import__("engine.models", fromlist=["DaoWenInstance"]).DaoWenInstance(
        DaoWen(name="测试", formula="", cost_type="消耗",
               cost_formula="X", effect_formula=""),
        cooldown_rounds_remaining=2,
    )
    assert not instance.can_use()
    instance.cooldown_rounds_remaining -= 1
    assert not instance.can_use()
    instance.cooldown_rounds_remaining -= 1
    assert instance.can_use()

def test_famine_preference_reduces_target_mana_limit_by_actual_damage(tmp_path):
    from engine.api import GameEngine

    engine = GameEngine(
        db_path=str(tmp_path / "rulings.db"),
        save_dir=str(tmp_path / "saves"),
        autosave=False,
        rng_seed=17,
        sealed_candidate_path=str(tmp_path / "sealed.json"),
        death_book_path=str(tmp_path / "death_book.md"),
    )
    target = Entity(name="目标", entity_type="轮回者",
                    blood_limit=30, current_hp=30, mana_limit=8, current_mana=8)
    attacker = Entity(name="饥荒怪", entity_type="怪物",
                      blood_limit=30, current_hp=30, mana_limit=5, current_mana=5)
    attacker.preferences = ["饥荒的偏爱"]
    engine.state.player = target
    engine.state.enemies = [attacker]
    detail = engine.combat._apply_hostile_damage(
        target, 3, source=attacker,
        ctx={"timing": "test", "source": attacker.name, "source_type": "monster",
             "actor": attacker, "target": target, "mechanic": "damage",
             "subtype": "test", "amount": 3, "tags": {"test"}},
    )
    assert target.mana_limit == 5
    assert target.current_mana == 5
    assert detail["famine_preference"]["mana_limit_reduced"] == 3


def test_eternal_preference_makes_new_dao_wen_duration_permanent(tmp_path):
    from engine.api import GameEngine
    from engine.daowen import DaoWenEngine
    from engine.models import DaoWen, DaoWenInstance

    engine = GameEngine(
        db_path=str(tmp_path / "eternal-preference.db"),
        save_dir=str(tmp_path / "saves"), autosave=False, rng_seed=19,
    )
    caster = Entity(name="永恒者", entity_type="轮回者",
                    blood_limit=30, current_hp=30, mana_limit=10, current_mana=10)
    target = Entity(name="目标", entity_type="轮回者",
                    blood_limit=30, current_hp=30, mana_limit=10, current_mana=10)
    caster.preferences = ["永恒的偏爱"]
    caster.dao_wen["束缚"] = DaoWenInstance(DaoWen(
        name="束缚", formula="束缚X", cost_type="冷却",
        cost_formula="2X", effect_formula="只能施法（瞬发或自定义法术），其余主动行动不可用，持续X"))
    engine.state.player = caster
    engine.state.enemies = [target]

    calc = DaoWenEngine.resolve("束缚", 2, target=target, caster=caster)
    result = engine.combat.apply_daowen_effect("束缚", calc, caster, target)

    status = next(s for s in target.status_effects if s.name == "束缚")
    assert status.remaining_rounds == -1
    assert any(effect.get("type") == "eternal_preference"
               for effect in result["effects"])


def test_time_preference_converts_dao_wen_cooldown_to_rounds(tmp_path):
    from engine.api import GameEngine
    from engine.daowen import DaoWenEngine
    from engine.models import DaoWen, DaoWenInstance

    engine = GameEngine(
        db_path=str(tmp_path / "time-preference.db"),
        save_dir=str(tmp_path / "saves"), autosave=False, rng_seed=23,
    )
    caster = Entity(name="时间行者", entity_type="轮回者",
                    blood_limit=30, current_hp=30, mana_limit=10, current_mana=10)
    target = Entity(name="目标", entity_type="轮回者",
                    blood_limit=30, current_hp=30, mana_limit=10, current_mana=10)
    caster.preferences = ["时间的偏爱"]
    instance = DaoWenInstance(DaoWen(
        name="束缚", formula="束缚X", cost_type="冷却",
        cost_formula="2X", effect_formula="只能施法（瞬发或自定义法术），其余主动行动不可用，持续X"))
    caster.dao_wen["束缚"] = instance
    engine.state.player = caster
    engine.state.enemies = [target]

    calc = DaoWenEngine.resolve("束缚", 2, target=target, caster=caster)
    result = engine.combat.apply_daowen_effect("束缚", calc, caster, target)

    assert result["cooldown_rounds_set"] == 4
    assert instance.cooldown_rounds_remaining == 4
    assert instance.cooldown_remaining == 0
    assert not instance.can_use()


def test_removed_trigger_traits_stay_out_of_dao_wen_pool():
    from engine.daowen import DaoWenEngine, RELICIZED_DAOWEN_SLOTS

    DaoWenEngine.register_all()
    active = set(DaoWenEngine.list_all())
    # 飞行仍是现行原始道纹（全道纹索引「飞行」行 + 正文飞行X），不属于已退役名单。
    removed = set(RELICIZED_DAOWEN_SLOTS) | {"坠落", "眩晕"}

    assert not (active & removed)
    assert "飞行" in active
