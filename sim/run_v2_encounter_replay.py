"""Replay a v2 map encounter ending in death or withdrawal, not a crown playthrough."""
from __future__ import annotations

import argparse
import json
from typing import Any

from engine.world import WorldActorState, WorldClock, WorldMap, WorldState
from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.sheet import Sheet


def make_scene(seed: int) -> tuple[Game, WorldState, Character, Character]:
    world = WorldState(WorldClock(), WorldMap.generate(7, 7, seed=seed, obstacle_rate=0))
    player = Character("walker", "行路者", race_key="race_npc", faction_key="A", blood_limit=60, hp=60,
                       mana_limit=8, mana=4, reincarnator=True)
    rival = Character("rival", "拦路者", race_key="race_npc", faction_key="B", blood_limit=24, hp=22,
                      mana_limit=4, mana=4, reincarnator=True)
    world.add_actor(WorldActorState(player.uid, player.name, "player", 2, 2, faction="player", mode="manual"))
    world.add_actor(WorldActorState(rival.uid, rival.name, "reincarnator", 5, 2, faction="enemy", mode="manual"))
    game = Game([player, rival], book_owner=player, seed=seed)
    for char, key in ((player, "convert_neighbor_terrain"), (player, "random_volley"), (rival, "repeated_strikes")):
        spec = game.registry.abilities[key]
        game.basic.grant_ability(char, key, game.ability_origin(spec), who="回放", what="开局配置")
    return game, world, player, rival


def make_withdrawal_scene(seed: int) -> tuple[Game, WorldState, Character, Character]:
    game, world, player, rival = make_scene(seed)
    source = {"who": "回放", "what": "配置传送门槛及未完成战斗的冷却"}
    game.basic.grant_ability(player, "withdrawal_progress", "innate", **source)
    game.basic.set_panel(rival, "mana_limit", 12, **source)
    game.basic.set_cell(player, "cooldowns", {"random_volley": 2}, **source)
    return game, world, player, rival


def _receipt(sheet: Sheet) -> dict[str, Any]:
    if not sheet.valid or sheet.actor is None or sheet.ability is None:
        raise RuntimeError(f"回放行动未结算：{sheet.title()} · {sheet.forbid_reason}")
    return {"sheet": sheet.sid, "actor": sheet.actor.uid, "ability": sheet.ability.key,
            "paid": [{"resource": c.resource, "actual": c.actual} for c in sheet.costs],
            "hits": [{"target": e.target.uid, "damage": e.actual_damage, "loss": e.actual_life_loss}
                     for e in sheet.effects]}


def _engage(game: Game, world: WorldState, player: Character, seed: int) -> tuple[list[dict[str, Any]], Game]:
    moves = [game.map_actions.move(world, player.uid, cell) for cell in ((3, 2), (4, 2))]
    encounter_id, = moves[-1]["new_encounters"]
    return moves, game.map_actions.start_encounter(world, encounter_id, seed=seed)


def run(seed: int = 1) -> dict[str, Any]:
    map_game, world, player, rival = make_scene(seed)
    map_result = _receipt(map_game.use_map_ability(world, player, "convert_neighbor_terrain", 1,
                                                   params={"terrain_cells": [[2, 3]]}))
    moves, battle = _engage(map_game, world, player, seed)
    started = {"world_turn": world.clock.turn, "player_mana": player.mana, "depletion": player.depletion}
    actions = []
    for first_round in (True, False):
        battle.begin_round()
        for actor in list(battle.order):
            battle.open_turn(actor)
            if actor is player:
                actions.append(_receipt(battle.use_ability(player, "random_volley", 3, [rival],
                                                           params={"hit_damages": [2, 3, 4]})))
            elif first_round:
                actions.append(_receipt(battle.use_ability(rival, "repeated_strikes", 2, [player])))
            else:
                battle.skip_turn(rival)
                continue
            battle.close_turn(actor)
        battle.end_round()
    if not rival.is_zeroed or not rival.alive or battle.battle_over:
        raise RuntimeError("预期逐段归零后仍有反扑窗口")
    battle.begin_round()  # 普通命零在下一回始实际判定，不在地图上直接删单位。
    outcome = map_game.map_actions.commit_encounter(battle)
    committed = {"world_turn": world.clock.turn, "outcome": outcome, "battle_round": battle.round_no,
                 "result": battle.battle_result, "player_hp": player.hp, "player_points": player.points,
                 "rival_alive": world.actors[rival.uid].alive}
    moves.append(map_game.map_actions.move(world, player.uid, (5, 2)))
    return {"engine": "engine_v2", "scope": "map_encounter", "seed": seed,
            "map_ability": map_result, "moves": moves, "battle_start": started, "battle_actions": actions,
            "battle_commit": committed, "battle_log": battle.log, "world": world.to_dict()}


def run_withdrawal(seed: int = 1) -> dict[str, Any]:
    map_game, world, player, rival = make_withdrawal_scene(seed)
    moves, battle = _engage(map_game, world, player, seed)
    actions = []
    for last_round in (False, True):
        battle.begin_round()
        for actor in list(battle.order):
            battle.open_turn(actor)
            if actor is not player:
                battle.skip_turn(actor)
                continue
            receipt = _receipt(battle.use_ability(player, "withdrawal_progress", 2, [player]))
            receipt["remaining_progress"] = player.get("withdrawal_layers")
            actions.append(receipt)
            if battle.battle_over:
                break
            battle.close_turn(player)
        if battle.battle_over != last_round:
            raise RuntimeError("预期两次传送依次累积进度并脱战")
        if not last_round:
            battle.end_round()
    outcome = map_game.map_actions.commit_encounter(battle)
    committed = {"world_turn": world.clock.turn, "outcome": outcome, "battle_round": battle.round_no,
                 "result": battle.battle_result, "player_mana": player.mana, "player_points": player.points,
                 "player_cooldowns": dict(player.cooldowns), "rival_alive": world.actors[rival.uid].alive}
    moves.append(map_game.map_actions.move(world, player.uid, (3, 2)))
    return {"engine": "engine_v2", "scope": "map_encounter", "seed": seed, "moves": moves, "battle_actions": actions,
            "battle_commit": committed, "battle_log": battle.log, "world": world.to_dict()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--scenario", choices=("death", "withdrawal"), default="death")
    args = parser.parse_args()
    replay = run_withdrawal if args.scenario == "withdrawal" else run
    print(json.dumps(replay(args.seed), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
