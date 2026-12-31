"""The shared world projects only committed v2 combat and resumes the original map."""
import json

import pytest

from engine.world import WorldState
from engine_v2.game import Game
from sim.run_v2_encounter_replay import make_scene, run

SOURCE = {"who": "对照", "what": "设置初始战场"}


def engage(game, world, player):
    assert not game.map_actions.move(world, player.uid, (3, 2))["new_encounters"]
    enc_id, = game.map_actions.move(world, player.uid, (4, 2))["new_encounters"]
    return enc_id


def test_seeded_replay_routes_movement_depletion_hits_and_world_commit_through_v2():
    replay = run(seed=1)
    assert replay == run(seed=1)
    assert (replay["engine"], replay["scope"]) == ("engine_v2", "map_encounter")
    assert replay["battle_start"] == {"world_turn": 2, "player_mana": 7, "depletion": 0}
    assert replay["battle_commit"] == {"world_turn": 2, "outcome": "resolved", "battle_round": 3,
                                        "result": "胜方阵营 A", "player_hp": 58, "player_points": 28, "rival_alive": False}
    assert [[hit["damage"] for hit in sheet["hits"]] for sheet in replay["battle_actions"]] == [[2, 3, 4], [1, 1], [2, 3, 4]]
    assert replay["moves"][-1]["to"] == [5, 2] and not replay["moves"][-1]["new_encounters"]
    world = WorldState.from_dict(json.loads(json.dumps(replay["world"])))
    assert world.clock.turn == 3 and world.map.terrain_at((2, 3)) == "water_current"
    assert not world.encounters["encounter-1"].active and not world.crown_exited
    assert [event["world_turn"] for event in world.event_log
            if event["type"] in {"encounter_started", "v2_battle_started", "actor_died", "encounter_finished"}] == [2, 2, 2, 2]


def test_only_this_encounters_completed_battle_can_project_and_cannot_rewind_after_commit():
    game, world, player, rival = make_scene(1)
    game.basic.set_cell(rival, "hp", 6, **SOURCE)
    game.basic.set_cell(player, "actions", 3, **SOURCE)  # 上一场留下的队列格不带入新遭遇。
    enc_id = engage(game, world, player)
    battle = game.map_actions.start_encounter(world, enc_id, seed=1)
    assert battle.book_owner is player and battle.by_uid(rival.uid) is rival
    assert player.actions == 0 and battle.battle_in_progress and world.encounters[enc_id].active
    with pytest.raises(ValueError, match="结清当前地图遭遇"):
        game.map_actions.start_encounter(world, enc_id)
    with pytest.raises(ValueError, match="结清当前地图遭遇"):
        game.map_actions.wait(world, player.uid)
    with pytest.raises(ValueError, match="结清当前地图遭遇"):
        game.rewind_to_round_start()
    with pytest.raises(ValueError, match="对应的战斗"):
        game.map_actions.commit_encounter(Game([player, rival], game.registry))
    with pytest.raises(ValueError, match="到战终"):
        game.map_actions.commit_encounter(battle)
    battle.begin_round()
    for rewind in (True, False):
        hit = battle.use_ability(player, "random_volley", 3, [rival], params={"hit_damages": [2, 2, 5]})
        assert hit.valid and rival.is_zeroed and rival.alive
        assert world.clock.turn == 2 and world.actors[rival.uid].alive and world.encounters[enc_id].active
        with pytest.raises(ValueError, match="到战终"):
            game.map_actions.commit_encounter(battle)
        if rewind:  # 第一次归零尚可倒回，世界记录不动；代价不退。
            visible = world.to_dict()
            battle.rewind_to_round_start()
            assert world.to_dict() == visible and rival.hp == 6 and player.mana == 5
            battle.begin_round()
    battle.begin_round()
    assert not rival.alive and world.actors[rival.uid].alive
    assert game.map_actions.commit_encounter(battle) == "resolved"
    assert not world.actors[rival.uid].alive and not world.encounters[enc_id].active
    with pytest.raises(ValueError, match="战果已提交"):
        battle.rewind_to_round_start()
    with pytest.raises(ValueError, match="对应的战斗"):
        game.map_actions.commit_encounter(battle)
    assert game.map_actions.wait(world, player.uid) == 3


def test_missing_world_participant_and_alive_departure_do_not_mutate_the_map():
    game, world, player, rival = make_scene(1)
    enc_id = engage(game, world, player)
    before = world.to_dict()
    incomplete = Game([player], game.registry, book_owner=player)
    with pytest.raises(ValueError, match="合法的地图单位或 v2 角色"):
        incomplete.map_actions.start_encounter(world, enc_id)
    assert world.to_dict() == before and player.mana == 4
    battle = game.map_actions.start_encounter(world, enc_id, seed=1)
    battle.begin_round()
    battle.leave_battle(rival, reason="测试活着离场")
    assert battle.battle_over and rival.alive and not rival.present
    before = world.to_dict()
    with pytest.raises(ValueError, match="只提交普通命零战果"):
        game.map_actions.commit_encounter(battle)
    assert world.to_dict() == before and world.actors[rival.uid].alive and world.encounters[enc_id].active


def test_player_death_projects_once_and_clears_the_owners_remaining_map_lookalikes():
    game, world, player, rival = make_scene(1)
    game.basic.set_cell(player, "hp", 1, **SOURCE)
    game.basic.grant_ability(player, "create_map_lookalikes", "acquired", **SOURCE)
    assert game.use_map_ability(world, player, "create_map_lookalikes", 1).valid
    enc_id = engage(game, world, player)
    illusions = [unit for unit in world.actors.values() if unit.alive and unit.is_illusion]
    assert illusions and all(unit.actor_id not in world.encounters[enc_id].participants for unit in illusions)
    battle = game.map_actions.start_encounter(world, enc_id, seed=1)
    battle.begin_round()
    assert battle.use_ability(rival, "repeated_strikes", 1, [player]).valid
    battle.begin_round()
    assert not player.alive and world.actors[player.uid].alive
    assert game.map_actions.commit_encounter(battle) == "player_dead"
    assert not world.actors[player.uid].alive and not any(unit.alive for unit in illusions)
    assert sum(event["type"] == "actor_died" for event in world.event_log) == 1
    assert world.clock.turn == 2
