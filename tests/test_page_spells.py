# 层级：规则层
"""【死者之页】/【死者之书】：承载=耐久、页书提前编程、同名合并合订。"""
from engine.models import DaoWen, DaoWenInstance, Entity
from tests.test_spell_lifecycle import _end_battle, _engine, _give_daowen, _start_battle

_ARMOR = {"name": "先手化力", "required_daowen": ["化力"],
          "trigger_condition": "受到伤害前", "effect_flow": "发动化力X于自身"}


def test_pages_start_at_three_and_merge_into_book():
    e = Entity("甲", "微光者", blood_limit=30, current_hp=30)
    assert (e.load_capacity, e.death_book) == (3, False)
    assert e.add_death_pages(1) and e.add_death_pages(1)
    assert (e.load_capacity, e.holds_death_book) == (5, False)
    assert e.add_death_pages(9)
    assert (e.load_capacity, e.holds_death_book) == (10, True)
    assert not e.add_death_pages(1)  # 满10书不接收


def test_page_spell_budget_is_separate_and_not_chosen_by_code():
    e = _engine("page_budget")
    _give_daowen(e, "化力")
    first = e.execute_action("write_page_spell", {"spell": _ARMOR})
    assert first["success"], first
    assert first["result"]["rank_used"] == 2 and first["result"]["rank_budget"] == 3
    over = e.execute_action("write_page_spell", {"spell": dict(_ARMOR, name="第二条")})
    assert not over["success"] and "超出耐久" in over["error"]
    erased = e.execute_action("erase_page_spell", {"spell_name": "先手化力"})
    assert erased["success"] and not e.state.player.page_spells


def test_page_spell_binds_each_battle_and_fires_before_damage_without_actions():
    e = _engine("page_fire")
    _give_daowen(e, "化力")
    assert e.execute_action("write_page_spell", {"spell": _ARMOR})["success"]
    _start_battle(e)
    player = e.state.player
    assert [s.name for s in player.spells] == ["先手化力"]
    assert player.spells[0].automatic
    player.current_mana = max(player.current_mana, 3)
    mana, actions = player.current_mana, player.actions_used_this_round
    fired = e.combat._fire_auto_reaction(player, "受到伤害前", None)
    assert fired
    assert player.current_mana < mana
    assert player.actions_used_this_round == actions
    assert _end_battle(e)["success"]
    assert not player.spells and [s["name"] for s in player.page_spells] == ["先手化力"]


def test_page_spells_survive_save_roundtrip():
    e = _engine("page_save")
    _give_daowen(e, "化力")
    assert e.execute_action("write_page_spell", {"spell": _ARMOR})["success"]
    assert e.save_game("pages")["success"] and e.load_game("pages")["success"]
    assert [s["name"] for s in e.state.player.page_spells] == ["先手化力"]


def test_page_spell_actions_are_listed_before_battle(tmp_path):
    from engine.api import GameEngine
    engine = GameEngine(db_path=str(tmp_path / "a.db"), save_dir=str(tmp_path / "s"),
                        sealed_candidate_path=str(tmp_path / "c.json"),
                        death_book_path=str(tmp_path / "d.md"), rng_seed=1)
    assert engine.execute_action("setup_attributes", {
        "name": "甲", "blood_points": 11, "mana_points": 6})["success"]
    names = {a["action_type"] for a in engine._get_pre_battle_actions()["actions"]}
    assert "write_page_spell" in names
