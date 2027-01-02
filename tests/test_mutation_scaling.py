# 层级：规则层
"""2026-12-30 总清单 §二，旧引擎实跑锚点。"""
import pytest

from engine.combat import CombatEngine
from engine.combat_events import CombatEventType
from engine.daowen import DaoWenEngine
from engine.dice import DiceEngine
from engine.models import Entity, GameState, StatusEffect
from engine.monster_points import entity_attribute_cost
from engine.monsters import generate_monster


def battle(player, *monsters, friends=()):
    state = GameState(player=player, friends=list(friends), enemies=list(monsters), phase="in_combat")
    return state, CombatEngine(state, DiceEngine(seed=17))


def player(bl=61, ml=7, race="轮回者"):
    return Entity("试者", race, blood_limit=bl, current_hp=bl, mana_limit=ml, current_mana=ml)


@pytest.mark.parametrize("blood,mana,points,line", [(61, 7, 25, 50), (300, 25, 100, 200)])
def test_lost_at_own_panel_line_with_a_living_ally(blood, mana, points, line):
    hero = player(blood, mana)
    friend = Entity("同伴", "朋友", blood_limit=36, current_hp=36)
    state, combat = battle(hero, friends=[friend])
    assert entity_attribute_cost(hero) == points and hero.mutation_lost_threshold() == line
    combat.change_mutation(hero, line - 1)
    assert hero.is_alive
    combat.change_mutation(hero, 1)
    assert not hero.is_alive and hero.race == "怪物" and hero.current_hp == 0
    deaths = [ev for ev in combat.event_stream if ev.event_type == CombatEventType.ENTITY_DIED]
    assert len(deaths) == 1 and deaths[0].data["cause"] == "collapse"
    assert friend.is_alive and hero in state.dead_monsters and not state.enemies
    print(f"旧引擎 P={points}：{line - 1} 层存活，{line} 层迷失；尸体变怪物、同伴仍存活")


@pytest.mark.parametrize("points,layers,immunity_count", [(50, 25, 0), (100, 50, 1), (300, 150, 3), (51, 26, 0)])
def test_monster_birth_on_generation_budget(points, layers, immunity_count, monkeypatch):
    from engine import monsters

    def alter_panel_after_birth(monster, *_):
        assert monster.mutation_count == layers  # 到抽遗物时已发完出生层和免疫
        monster.blood_limit += 300
        return []

    monkeypatch.setattr(monsters, "assign_monster_preferences", alter_panel_after_birth)
    dice = DiceEngine(seed=17)
    dice.set_rerolls(1)
    generated = generate_monster({"name": "试生成"}, points=points, region="罪孽都市", dice=dice)
    assert generated.mana_limit >= 1
    assert generated.mutation_count == layers
    assert len(set(generated.mutation_immunities)) == immunity_count
    assert entity_attribute_cost(generated) == points + 50
    birth_draws = [row for row in dice.get_history() if row["pool_name"].startswith("mutation_immunity_")]
    assert len(birth_draws) == immunity_count and all(row["channel"] == "world" for row in birth_draws)
    _, combat = battle(player(), generated)
    combat.change_mutation(generated, -layers)
    assert len(generated.mutation_immunities) == immunity_count
    print(f"旧引擎 P={points}：出生 {layers} 层／{immunity_count} 项免疫；削层不撤免疫")


def test_generated_monster_can_redeem_at_99_but_not_100_layers():
    monster = generate_monster({"name": "试救赎"}, points=50, region="罪孽都市", dice=DiceEngine(seed=17))
    state, combat = battle(player(), monster)
    assert monster.mutation_count == 25 and monster.mutation_lost_threshold() == 100
    combat.change_mutation(monster, 75)
    low_hp = combat.redemption_hp_threshold(monster)
    combat._raw_hp_loss(monster, monster.current_hp - low_hp)
    assert monster.is_alive and not state.pending_redemption
    result = combat.change_mutation(monster, -1)
    assert result["redemption"]["type"] == "redemption"
    assert state.pending_redemption["mutation"] == 99
    print("旧引擎 P=50 怪：同样低血，100 层不救赎，减到 99 层立即救赎")


@pytest.mark.parametrize("field,new,expected", [("mana_limit", 6, 46), ("blood_limit", 60, 48)])
def test_panel_pressure_checks_loss_at_once(field, new, expected):
    hero = player()
    _, combat = battle(hero)
    combat.change_mutation(hero, 49)
    assert hero.is_alive and hero.mutation_lost_threshold() == 50
    setattr(hero, field, new)
    assert hero.mutation_lost_threshold() == expected
    assert not hero.is_alive and hero._death_ctx["source"] == "迷失"
    print(f"旧引擎 {field}→{new}：异变仍 49，阈值 50→{expected}，当场迷失")


def test_mana_limit_cost_and_limit_gain_recheck_events():
    hero = player()
    ghost = Entity("怪", "怪物", blood_limit=120, current_hp=24, mana_limit=2, mutation_count=49)
    state, combat = battle(hero, ghost)
    assert ghost.mutation_lost_threshold() == 48 and not state.pending_redemption
    ghost.mana_limit += 1
    assert state.pending_redemption["runtime_id"] == ghost.runtime_id
    combat.change_mutation(hero, 49)
    result = combat.pay_numeric_cost(hero, "法限", 1)
    assert result["owner"]["lost_resolution"]["lost"] == "death"
    assert not hero.is_alive


def test_base_panel_ignores_fake_points_and_infinite_caps():
    hero = player()
    hero.blood_limit += 30
    hero.mana_limit += 2
    hero._fake_panel_blood, hero._fake_panel_mana = 30, 2
    hero.add_status(StatusEffect("无限血限", -1))
    hero.add_status(StatusEffect("无限法限", -1))
    _, combat = battle(hero)
    assert hero.mutation_lost_threshold() == 50
    combat.change_mutation(hero, 50)
    assert not hero.is_alive
    print("旧引擎：假血限＋30、假法限＋2、双无限上限在场，P25 迷失线仍 50")


def test_morph_never_grants_birth_mutation_and_expiry_rechecks_loss():
    hero, caster = player(), Entity("施法者", "朋友", blood_limit=150, current_hp=150, mana_limit=10)
    state, combat = battle(hero, friends=[caster])
    combat.change_mutation(hero, 49)
    combat.apply_daowen_effect("变形", {"x": 1, "duration": 1, "identity": "怪物"}, caster, hero)
    assert hero.race == "怪物" and hero.mutation_count == 49 and hero in state.get_all_player_side()
    combat.change_mutation(hero, 1)
    assert hero.is_alive and hero.mutation_count == 50
    assert "变形" in hero.tick_status_effects()
    assert hero.mutation_count == 50 and not hero.is_alive and hero._death_ctx["source"] == "迷失"
    print("旧引擎：微光者49层→变怪物仍49→叠至50存活→变形到期保留50并立即迷失")


def test_mutation_x_has_no_absolute_fifty_cap():
    hero = player(300, 25)
    value = DaoWenEngine.resolve("全力", 51, caster=hero, target=hero)
    assert value["cost_type"] == "异变" and value["x"] == 51


def test_formula_monster_requires_positive_blood_and_mana_without_inventing_points():
    dice = DiceEngine(seed=17)
    with pytest.raises(ValueError, match="至少3点"):
        generate_monster({"name": "低预算"}, points=2, region="罪孽都市", dice=dice)
    assert not dice.get_history()
    m = generate_monster({"name": "最小面板"}, points=3, region="罪孽都市", dice=dice)
    assert (m.blood_limit, m.mana_limit, m.mutation_count) == (6, 1, 2)


def test_repeated_morph_still_reverts_to_original_race_after_stacked_duration():
    hero, caster = player(), Entity("施法者", "朋友", blood_limit=150, current_hp=150, mana_limit=10)
    _, combat = battle(hero, friends=[caster])
    combat.change_mutation(hero, 49)
    for duration in (1, 2):
        combat.apply_daowen_effect("变形", {"x": 1, "duration": duration, "identity": "怪物"}, caster, hero)
    combat.change_mutation(hero, 1)
    for _ in range(2):
        hero.tick_status_effects()
        assert hero.race == "怪物" and hero.is_alive and hero.mutation_count == 50
    hero.tick_status_effects()
    assert not hero.is_alive and hero._death_ctx["source"] == "迷失"
