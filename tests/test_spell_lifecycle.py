# 层级：规则层
"""法术生命周期：instant（施完即弃）/ battle（[战终]清除）。

跨战斗保留只走页书提前编程（见 tests/test_page_spells.py）。
"""
import os
import sys

from tests.setup_support import (advance_to_player_turn, begin_battle, begin_round,
                                 finish_initial_daowen)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity, Spell
from engine.spell_execution import Lifecycle


def _engine(suffix: str) -> GameEngine:
    e = GameEngine(db_path=f"/tmp/test_spell_lifecycle_{suffix}.db", rng_seed=1,
                   sealed_candidate_path=f"/tmp/test_spell_lifecycle_{suffix}.json")
    e.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11,  "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = e.execute_action("setup_choose_region", {"region": "龙心谷"})
    e.execute_action("choose_discovered_relic", {"relic_name": setup["result"]["relic_choices"][0]})
    # 本文件验证法术生命周期，清空随机遗物以隔离无关被动效果。
    e.state.relics = []
    return e


def _start_battle(e: GameEngine) -> None:
    e.state.enemies.clear()
    e.state.enemies.append(Entity("靶怪", "怪物", blood_limit=999, current_hp=999,
                                  ))
    started = begin_battle(e)
    assert started["success"], started
    assert begin_round(e)["success"]
    # 夹具只需要这一场「进行中的战斗」：清掉待进场增援，否则战终被判阻塞。


def _give_daowen(e: GameEngine, *names: str) -> None:
    for name in names:
        e.state.player.dao_wen[name] = DaoWenInstance(
            DaoWen(name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


def _define(e: GameEngine, name: str, **extra):
    definition = {"name": name, "required_daowen": ["再生"],
                  "trigger_condition": "失去生命后", "effect_flow": "发动再生X于自身"}
    definition.update(extra)
    # 交替出手：定义法术是一次真实出手，连续定义要先把出手权按规则交回轮回者
    # （敌方【休整】/回终/回始），不再靠手改 actions_used_this_round 绕过账本。
    advanced = advance_to_player_turn(e)
    assert advanced["success"], advanced
    return e.execute_action("define_spell", {"spell": definition})


def _end_battle(e: GameEngine):
    for m in list(e.state.enemies):
        m.is_alive = False
    return e.execute_action("battle_end", {})


def test_define_spell_in_combat_is_battle_scoped_by_default():
    e = _engine("default_battle")
    _start_battle(e)
    _give_daowen(e, "再生")
    result = _define(e, "急救")
    assert result["success"], result
    spell = next(s for s in e.state.player.spells if s.name == "急救")
    assert spell.lifecycle == Lifecycle.BATTLE.value
    bindings = e.combat.spell_bindings(e.state.player)
    assert any(b["name"] == "急救" and b["lifecycle"] == "battle" for b in bindings)


def test_defined_spells_are_always_battle_scoped():
    e = _engine("explicit")
    _start_battle(e)
    _give_daowen(e, "再生")
    ok = _define(e, "常驻", lifecycle="permanent")  # 标志已删除，传了也无效
    assert ok["success"], ok
    assert next(s for s in e.state.player.spells if s.name == "常驻").lifecycle == "battle"
    ended = _end_battle(e)
    assert ended["success"], ended
    assert {"holder": e.state.player.name, "spell": "常驻", "lifecycle": "battle"} \
        in ended["result"]["spell_bindings_removed"]
    assert not e.state.player.spells


def test_undefine_spell_removes_custom_definition_without_action_cost():
    e = _engine("undefine")
    _start_battle(e)
    _give_daowen(e, "再生")
    assert _define(e, "急救").get("success")
    advanced = advance_to_player_turn(e)
    assert advanced["success"], advanced
    result = e.execute_action("undefine_spell", {"spell_name": "急救"})
    assert result["success"], result
    assert result["result"]["removed"]["custom"] is True
    assert not e.state.player.spells
    assert e.state.player.actions_used_this_round == 0


def test_battle_spell_is_battle_local_and_never_survives_battle_end_via_save(tmp_path):
    e = _engine("save_roundtrip")
    _start_battle(e)
    _give_daowen(e, "再生")
    assert _define(e, "急救").get("success")

    saved = e.save_game("midbattle")
    assert saved["success"], saved
    loaded = e.load_game("midbattle")
    assert loaded["success"], loaded
    # 同一场战斗内的存档往返：battle 法术仍在（战斗还没结束）
    assert "急救" in [s.name for s in e.state.player.spells]

    ended = _end_battle(e)
    assert ended["success"], ended
    assert "急救" not in [s.name for s in e.state.player.spells]

    saved2 = e.save_game("afterbattle")
    assert saved2["success"], saved2
    assert e.load_game("afterbattle")["success"]
    assert "急救" not in [s.name for s in e.state.player.spells]
    assert e.state.phase == "pre_battle"
