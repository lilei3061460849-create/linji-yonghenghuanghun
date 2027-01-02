# 层级：规则层
"""死者之页已满时，战斗与撤离都必须走得下去。"""
from engine.models import Consumable
from tests.test_final_crown import _engine
from tests.test_mediocrity_and_heal_clear import _engine as _battle_engine, _monster


def _fill_pages(engine):
    player = engine.state.player
    engine.state.consumables.extend(
        Consumable(name=f"占页物{i}", effect="", current_uses=1, max_uses=1)
        for i in range(player.load_capacity))


def test_full_pages_mediocrity_loot_does_not_reject_round_end():
    e = _battle_engine()
    e.state.enemies = [_monster()]
    monster = e.state.enemies[0]
    _fill_pages(e)
    monster.no_net_change_rounds = 4
    e.state.phase = "in_combat"
    e.state.combat_subphase = "await_round_end"
    result = e.execute_action("round_end", {})
    assert result["success"], result
    assert not monster.is_alive
    assert any(c.name == "自由结晶" for c in e.state.consumables), "产物照常到手，超页由持有者自选弃置"


def test_full_pages_still_reject_chosen_gains(tmp_path):
    from engine.death_pages import growth_error, usage
    from engine.models import Relic
    e = _engine(tmp_path)
    _fill_pages(e)
    before = usage(e.state)
    e.state.consumables.append(Consumable(name="无限肉块", effect="", current_uses=1, max_uses=1))
    assert growth_error(e.state, before) is None
    e.state.relics.append(Relic("千荆甲", ""))
    assert "承载不足" in growth_error(e.state, before)


def test_terminal_artifact_can_be_given_up(tmp_path):
    e = _engine(tmp_path)
    _fill_pages(e)
    e.state.pending_terminal_region = "龙心谷"
    rejected = e.execute_action("choose_terminal_artifact", {"choice": 1})
    assert not rejected["success"] and "承载不足" in rejected["error"]
    assert e.execute_action("choose_terminal_artifact", {"choice": 0})["success"]
    assert e.state.pending_terminal_region == ""
    assert "龙心谷" in e.state.evacuated_regions_this_cycle


def test_invalid_artifact_choice_is_rejected(tmp_path):
    e = _engine(tmp_path)
    e.state.pending_terminal_region = "龙心谷"
    assert not e.execute_action("choose_terminal_artifact", {"choice": -1})["success"]
