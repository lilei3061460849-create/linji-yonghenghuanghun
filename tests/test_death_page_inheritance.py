# 层级：规则层
"""走马灯：非怪物命零产页、指定合并；书随灵魂扣耐久。"""
from engine.death_pages import carry_soul, restore_soul
from engine.models import Entity
from tests.test_spell_lifecycle import _engine, _start_battle


def _ally(name, kind="朋友"):
    return Entity(name, kind, blood_limit=30, current_hp=30)


def _kill(e, entity):
    e.combat._check_hp_zero_death(entity, bypass_hp_floor=True)


def test_two_sequential_same_faction_deaths_make_five():
    e = _engine("zoumadeng")
    keeper, first, second = _ally("守页人"), _ally("甲"), _ally("乙")
    e.state.friends.extend([keeper, first, second])
    _start_battle(e)
    assert keeper.load_capacity == 3
    for dead in (first, second):
        _kill(e, dead)
        entry = e.state.pending_death_pages[-1]
        done = e.execute_action("designate_death_page", {
            "page_id": entry["page_id"], "receiver_ref": str(keeper.runtime_id)})
        assert done["success"], done
        assert dead.death_page_count == 0
    assert (keeper.load_capacity, keeper.death_book) == (5, False)
    assert not e.state.pending_death_pages


def test_monsters_leave_no_page_and_enemy_cannot_be_designated():
    e = _engine("zoumadeng_side")
    dead = _ally("甲")
    e.state.friends.append(dead)
    _start_battle(e)
    monster = e.state.enemies[0]
    _kill(e, dead)
    page_id = e.state.pending_death_pages[0]["page_id"]
    refused = e.execute_action("designate_death_page", {
        "page_id": page_id, "receiver_ref": str(monster.runtime_id)})
    assert not refused["success"]
    _kill(e, monster)
    assert len(e.state.pending_death_pages) == 1


def test_book_loses_reincarnation_count_until_true_death():
    e = _engine("soul")
    player = e.state.player
    player.add_death_pages(7)
    seen = []
    while True:
        e.state.soul = carry_soul(e.state, player)
        if not e.state.soul:
            break
        player = Entity("次轮", "轮回者", blood_limit=30, current_hp=30)
        restore_soul(e.state, player)
        seen.append(player.death_page_count)
    assert seen == [9, 7, 4, 0]
    assert player.death_book and not player.holds_death_book


def test_page_only_player_carries_nothing_and_soul_survives_save():
    e = _engine("soul_save")
    assert carry_soul(e.state, e.state.player) == {}
    e.state.soul = {"reincarnations": 1, "pages": 9, "page_spells": []}
    assert e.save_game("soul")["success"] and e.load_game("soul")["success"]
    assert e.state.soul["pages"] == 9
