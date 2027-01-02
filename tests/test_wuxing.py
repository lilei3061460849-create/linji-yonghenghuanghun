# 层级：规则层
"""要求 R6：阴阳经转换通向五行。"""
import pytest

from engine.daowen import DaoWenEngine, ResonanceEngine
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.gamedata import daowen_classification, non_page_daowen
from engine.models import Entity, GameState

WUXING = ("金行", "木行", "水行", "火行", "土行")


def _setup(enemies=1):
    state = GameState()
    state.player = Entity(name="甲", entity_type="轮回者", blood_limit=100, mana_limit=20,
                          current_hp=100, current_mana=20)
    state.enemies = [Entity(name=f"乙{i}", entity_type="怪物", blood_limit=100, mana_limit=20,
                             current_hp=100, current_mana=20) for i in range(enemies)]
    return CombatEngine(state, DiceEngine()), state.player, state.enemies


def test_edges_are_bidirectional_and_postnatal():
    targets = {r["target_daowen"] for r in ResonanceEngine.find_transformations("阴阳", "转换")}
    assert set(WUXING) <= targets
    for name in WUXING:
        back = {r["target_daowen"] for r in ResonanceEngine.find_transformations(name, "转换")}
        assert "阴阳" in back
        assert daowen_classification(name) == "后天"
        assert name not in non_page_daowen()


def test_numbers():
    resolve = lambda n, x: DaoWenEngine.resolve(n, x)
    assert resolve("金行", 4)["target_damage"] == 16
    assert resolve("木行", 3)["drain_damage"] == 5
    assert resolve("水行", 3)["hits"] == 9
    assert resolve("火行", 3)["temp_damage"] == 18
    assert resolve("土行", 3)["split_damage"] == 9
    for name in WUXING:
        assert resolve(name, 3)["cost"] == 3
        with pytest.raises(ValueError):
            resolve(name, 0)


def _effect(name, x, target_index=0, enemies=1, prepare=None):
    combat, player, monsters = _setup(enemies)
    if prepare:
        prepare(player, monsters)
    target = player if target_index is None else monsters[target_index]
    calc = DaoWenEngine.resolve(name, x, target=target, caster=player)
    combat._apply_daowen_effect_impl(name, calc, player, target)
    return combat, player, monsters


def test_jinxing_pierces_shield():
    _, _, (m,) = _effect("金行", 4, prepare=lambda p, ms: ms[0].gain_shield(50))
    assert m.current_hp == 84 and m.shield == 50


def test_muxing_drains_actual_damage():
    def prepare(player, monsters):
        player.current_hp = 50
        monsters[0].current_hp = 3
    _, player, _ = _effect("木行", 4, prepare=prepare)
    assert player.current_hp == 53


def test_shuixing_hits_one_by_one():
    _, _, (m,) = _effect("水行", 3)
    assert m.current_hp == 91


def test_huoxing_restores_on_expiry_without_healing():
    _, _, (m,) = _effect("火行", 3)
    assert m.current_hp == 82
    m.tick_status_effects()
    assert m.current_hp == 82
    m.tick_status_effects()
    assert m.current_hp == 100 and m.total_healed == 0


def test_huoxing_zero_hp_is_not_restored():
    _, _, (m,) = _effect("火行", 3, prepare=lambda p, ms: setattr(ms[0], "current_hp", 10))
    m.tick_status_effects()
    m.tick_status_effects()
    assert m.current_hp <= 0


def test_tuxing_splits_among_everyone_but_target():
    _, player, monsters = _effect("土行", 3, enemies=3)
    assert monsters[0].current_hp == 100
    assert [e.current_hp for e in (player, *monsters[1:])] == [97, 97, 97]
    _, player, monsters = _effect("土行", 3, target_index=None, enemies=2)
    assert player.current_hp == 100
    assert [m.current_hp for m in monsters] == [95, 95]
