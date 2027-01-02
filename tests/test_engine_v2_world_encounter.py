# 层级：实现层
"""The shared world projects only committed v2 combat and resumes the original map."""
import json

import pytest

from engine.world import WorldActorState, WorldState
from engine_v2.game import Game
from engine_v2.model import Character
from sim.run_v2_encounter_replay import make_scene, make_withdrawal_scene, run, run_withdrawal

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
    with pytest.raises(ValueError, match="结清当前地图遭遇"):
        game.ledger.rewind((0, 0))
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
    before = world.to_dict()
    for action in (lambda: battle.map_actions.sync(world), lambda: battle.map_actions.wait(world, player.uid)):
        with pytest.raises(ValueError, match="遭遇战斗不能直接改动地图"):
            action()
    assert world.to_dict() == before
    assert game.map_actions.commit_encounter(battle) == "resolved"
    assert not world.actors[rival.uid].alive and not world.encounters[enc_id].active
    before = world.to_dict()
    with pytest.raises(ValueError, match="战果已提交"):
        battle.rewind_to_round_start()
    with pytest.raises(ValueError, match="战果已提交"):
        battle.ledger.rewind((0, 0))
    with pytest.raises(ValueError, match="对应的战斗"):
        game.map_actions.commit_encounter(battle)
    assert world.to_dict() == before and not rival.alive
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
    with pytest.raises(ValueError, match="尚未衔接单体离场"):
        game.map_actions.commit_encounter(battle)
    assert world.to_dict() == before and world.actors[rival.uid].alive and world.encounters[enc_id].active


def test_two_encounters_reuse_the_survivor_but_do_not_share_battle_rosters():
    game, world, player, rival = make_scene(1)
    game.basic.set_cell(rival, "hp", 6, **SOURCE)
    second = Character("second", "第二位拦路者", race_key="race_npc", faction_key="B", blood_limit=9,
                       hp=9, mana_limit=1, mana=1, reincarnator=True)
    game.basic.add_character(second, **SOURCE)
    world.add_actor(WorldActorState(second.uid, second.name, "reincarnator", 6, 2, faction="enemy", mode="manual"))
    first_id = engage(game, world, player)

    def settle(enc_id, foe, previous=None):
        battle = game.map_actions.start_encounter(world, enc_id, seed=1)
        assert set(battle.characters) == {player, foe} and player.actions == 0
        if previous is not None:
            with pytest.raises(ValueError, match="对应的战斗"):
                game.map_actions.commit_encounter(previous)
            with pytest.raises(ValueError, match="战果已提交"):
                previous.rewind_to_round_start()
        battle.begin_round()
        battle.open_turn(player)
        assert battle.use_ability(player, "random_volley", 3, [foe], params={"hit_damages": [2, 3, 4]}).valid
        battle.close_turn(player)
        battle.end_round()
        assert foe.is_zeroed and foe.alive and world.actors[foe.uid].alive
        battle.begin_round()
        assert game.map_actions.commit_encounter(battle) == "resolved"
        return battle

    first_battle = settle(first_id, rival)
    carried = (player.hp, player.points)
    second_id, = game.map_actions.move(world, player.uid, (5, 2))["new_encounters"]
    assert second_id != first_id and world.clock.turn == 3 and carried[1] > 25
    assert second.hp == 9 and world.actors[second.uid].alive
    assert (player.hp, player.points) == carried
    settle(second_id, second, previous=first_battle)
    assert all(not e.active for e in world.encounters.values())
    assert not world.actors[second.uid].alive and player.hp == carried[0] and player.points > carried[1]
    assert game.map_actions.move(world, player.uid, (6, 2))["world_turn"] == 4


def test_world_changed_outside_the_bridge_rejects_an_outdated_battle_result():
    game, world, player, rival = make_scene(1)
    enc_id = engage(game, world, player)
    battle = game.map_actions.start_encounter(world, enc_id, seed=1)
    battle.die(rival, killer_uid=player.uid)
    assert battle.battle_over and not rival.alive
    world.clock.advance()  # 调用方绕开地图入口推进了世界。
    before = world.to_dict()
    with pytest.raises(ValueError, match="地图遭遇已变化"):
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


def test_withdrawal_replay_keeps_both_sides_on_map_and_skips_victory_cleanup():
    replay = run_withdrawal(seed=1)
    assert replay == run_withdrawal(seed=1)
    assert replay["battle_commit"] == {"world_turn": 2, "outcome": "withdrawn", "battle_round": 2,
                                        "result": "脱战", "player_mana": 4, "player_points": 25,
                                        "player_cooldowns": {"random_volley": 2}, "rival_alive": True}
    assert [s["remaining_progress"] for s in replay["battle_actions"]] == [2, 0]
    assert all(s["paid"] == [{"resource": "mana", "actual": 2}, {"resource": "action", "actual": 1}]
               for s in replay["battle_actions"])
    world = WorldState.from_dict(json.loads(json.dumps(replay["world"])))
    assert world.clock.turn == 3 and not world.crown_exited
    assert world.actors["walker"].alive and world.actors["walker"].position == (3, 2)
    assert world.actors["rival"].alive and world.actors["rival"].position == (5, 2)
    assert not world.encounters["encounter-1"].active and world.encounters["encounter-1"].outcome == "withdrawn"
    events = [(e["type"], e["actor_id"], e["world_turn"]) for e in world.event_log]
    assert ("encounter_withdrawn", "walker", 2) in events
    assert not any(kind in {"actor_died", "actor_departed"} for kind, _, _ in events)


def test_withdrawal_can_rewind_before_commit_and_meet_the_same_rival_again():
    game, world, player, rival = make_withdrawal_scene(1)
    enc_id = engage(game, world, player)
    battle = game.map_actions.start_encounter(world, enc_id, seed=1)
    before = world.to_dict()
    battle.begin_round()
    assert battle.use_ability(player, "传送", 4, [player]).valid
    assert battle.battle_over and battle.mobility.completed_withdrawal_uid == player.uid
    assert player.mana == 4 and world.to_dict() == before
    battle.rewind_to_round_start()
    assert not battle.battle_over and battle.mobility.completed_withdrawal_uid is None
    assert player.mana == 4 and player.get("withdrawal_layers") == 0  # 倒回不退款。
    with pytest.raises(ValueError, match="到战终"):
        game.map_actions.commit_encounter(battle)
    assert world.to_dict() == before
    battle.end_round()
    battle.begin_round()
    assert battle.use_ability(player, "传送", 4, [player]).valid
    assert game.map_actions.commit_encounter(battle) == "withdrawn" and player.mana == 0
    assert world.clock.turn == 2 and world.actors[player.uid].position == (4, 2)
    with pytest.raises(ValueError, match="战果已提交"):
        battle.rewind_to_round_start()
    with pytest.raises(ValueError, match="对应的战斗"):
        game.map_actions.commit_encounter(battle)

    assert not game.map_actions.move(world, player.uid, (3, 2))["new_encounters"]
    next_id, = game.map_actions.move(world, player.uid, (4, 2))["new_encounters"]
    assert next_id != enc_id and world.clock.turn == 4
    again = game.map_actions.start_encounter(world, next_id, seed=1)
    assert again.by_uid(rival.uid) is rival and rival.hp == 22
    assert player.mana == 8 and player.actions == 0 and player.get("withdrawal_layers") == 0
    assert player.cooldowns == {"random_volley": 2}


def test_withdrawal_needs_a_qualified_effect_and_anchor_rejects_before_payment():
    game, world, player, rival = make_withdrawal_scene(1)
    game.basic.grant_relic(player, "anchor_field", **SOURCE)
    enc_id = engage(game, world, player)
    battle = game.map_actions.start_encounter(world, enc_id, seed=1)
    battle.begin_round()
    before = world.to_dict()
    rejected = battle.use_ability(player, "传送", 4, [player])
    assert not rejected.valid and "不离" in rejected.forbid_reason and not rejected.costs
    assert (player.mana, player.actions, player.get("withdrawal_layers")) == (8, 1, 0)
    assert not battle.battle_over and world.to_dict() == before and rival.alive

    battle.end_by_withdrawal()  # 底层收尾标签本身不是合法行动的回执。
    assert battle.battle_result == "脱战" and battle.mobility.completed_withdrawal_uid is None
    with pytest.raises(ValueError, match="实际达标的脱战"):
        game.map_actions.commit_encounter(battle)
    assert world.to_dict() == before


def test_withdrawal_projects_death_already_settled_but_no_reward_for_the_living_rival():
    game, world, player, rival = make_withdrawal_scene(1)
    game.basic.set_cell(player, "cooldowns", {}, **SOURCE)
    weak = Character("third", "另一名对手", race_key="race_npc", faction_key="B", blood_limit=9,
                     hp=9, mana_limit=1, mana=1, reincarnator=True)
    game.basic.add_character(weak, **SOURCE)
    world.add_actor(WorldActorState(weak.uid, weak.name, "reincarnator", 5, 2, faction="enemy", mode="manual"))
    world.actors[player.uid].x = 4  # 开局相邻，移动进入同格后两个敌人才并入同一场。
    enc_id, = game.map_actions.move(world, player.uid, (5, 2))["new_encounters"]
    battle = game.map_actions.start_encounter(world, enc_id, seed=1)
    assert set(battle.characters) == {player, rival, weak}
    battle.begin_round()
    assert battle.use_ability(player, "阴阳", 3, [weak], params={"hit_damages": [2, 3, 4]}).valid
    assert weak.is_zeroed and weak.alive
    battle.end_round()
    battle.begin_round()
    assert not weak.alive and world.actors[weak.uid].alive and player.points == 26
    assert battle.use_ability(player, "传送", 4, [player]).valid
    assert game.map_actions.commit_encounter(battle) == "withdrawn"
    assert world.actors[rival.uid].alive and not world.actors[weak.uid].alive and player.points == 26
    assert player.mana == 1 and world.clock.turn == 1
    assert [(event["type"], event["actor_id"]) for event in world.event_log
            if event["type"] in {"actor_died", "encounter_withdrawn"}] == [("actor_died", weak.uid),
                                                                         ("encounter_withdrawn", player.uid)]
