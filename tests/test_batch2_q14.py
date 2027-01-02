# 层级：规则层
"""第2批 Q14 证明：龙族血脉=对怪物造成伤害后直接死亡（【不死】下限挡不住）；
对非怪物不斩杀、不翻倍；龙族利爪=造成的伤害翻倍（不存在「法力×2」）。"""
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect
from tests.attack_support import deal_damage
from tests.setup_support import begin_round, finish_initial_daowen
from tests.test_dragon_traits import _new_engine, _with_heart


def test_dragon_bloodline_direct_death_bypasses_immortal_floor():
    engine = _new_engine(dbsuffix="q14_bloodline")
    player = engine.state.player
    _with_heart(engine)
    assert engine.execute_action("unlock_dragon_trait", {"trait": "龙族血脉"})["success"]
    engine.execute_action("battle_start", {})
    engine.state.enemies.clear()
    monster = Entity(name="怪物", entity_type="怪物", blood_limit=999, current_hp=999)
    monster.add_status(StatusEffect(name="不死", value=1, remaining_rounds=2, source="test"))
    engine.state.enemies.append(monster)
    assert begin_round(engine)["success"]
    player.current_mana = 5
    player.dao_wen["阴阳"] = DaoWenInstance(
        DaoWen(name="阴阳", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    deal_damage(engine.combat, player, monster, 1)
    assert monster.is_alive is False, "造成伤害后直接死亡，【不死】下限不拦直接死亡"


def test_dragon_bloodline_no_execute_no_double_on_non_monster():
    engine = _new_engine(dbsuffix="q14_bloodline_nonmonster")
    player = engine.state.player
    _with_heart(engine)
    assert engine.execute_action("unlock_dragon_trait", {"trait": "龙族血脉"})["success"]
    engine.execute_action("battle_start", {})
    non_monster = Entity(name="敌方轮回者", entity_type="轮回者", blood_limit=100, current_hp=100)
    engine.state.enemies.clear()
    engine.state.enemies.append(non_monster)
    dmg = deal_damage(engine.combat, player, non_monster, 5)
    assert dmg["damage_dealt"] == 5, "非怪物：原伤害，不因血脉翻倍"
    assert non_monster.is_alive and non_monster.current_hp == 95


def test_dragon_claw_doubles_damage_not_mana():
    engine = _new_engine(dbsuffix="q14_claw")
    player = engine.state.player
    _with_heart(engine)
    assert engine.execute_action("unlock_dragon_trait", {"trait": "龙族利爪"})["success"]
    engine.execute_action("battle_start", {})
    engine.state.enemies.clear()
    monster = Entity(name="怪物", entity_type="怪物", blood_limit=50, current_hp=50)
    engine.state.enemies.append(monster)
    mana_before = player.current_mana
    dmg = deal_damage(engine.combat, player, monster, 6)
    assert dmg["damage_dealt"] == 12, "利爪：本次造成的伤害翻倍"
    assert player.current_mana == mana_before, "不存在法力×2：法力不因利爪变化"
