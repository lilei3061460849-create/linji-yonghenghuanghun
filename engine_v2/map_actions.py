"""Map-only sheets use the shared world grid, outside combat selections and turn costs."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from engine_v2.sheet import Sheet

if TYPE_CHECKING:
    from engine.world import Coord, EncounterState, WorldState
    from engine_v2.game import Game
    from engine_v2.model import Character


@dataclass(frozen=True)
class EncounterBattle:
    world: WorldState
    encounter: EncounterState
    participants: tuple[Character, ...]
    battle: Game
    world_turn: int


class MapActions:
    def __init__(self, game: Game) -> None:
        self.game = game
        self._encounter_battle: EncounterBattle | None = None
        self._is_encounter_battle = False

    @property
    def encounter_active(self) -> bool:
        return self._encounter_battle is not None

    def _require_map_context(self) -> None:
        self.game.require_changes_allowed()
        if self._is_encounter_battle:
            raise ValueError("遭遇战斗不能直接改动地图，请通过地图上下文提交战果")

    def terrain_permissions(self, holder: Character) -> frozenset[str]:
        return frozenset(terrain for relic in holder.relics if self.game.relic_passive(holder, relic)
                         for terrain in self.game.registry.relic(relic.key).terrain_permissions)

    def sync(self, world: WorldState) -> None:
        """The map's permissions are a projection, never a second source of identity."""
        self._require_map_context()  # 不提前公开仍可倒回的战场生死。
        for holder in self.game.characters:
            unit = world.actors.get(holder.uid)
            if unit is None or unit.is_illusion:
                continue
            unit.terrain_permissions = self.terrain_permissions(holder)
            if not holder.alive:
                unit.alive = False
        world.clear_dead_owners_illusions()

    def move(self, world: WorldState, actor_uid: str, destination: Coord) -> dict[str, Any]:
        self.game.discoveries.require_clear()
        self.sync(world)
        return world.move_actor(actor_uid, destination)

    def wait(self, world: WorldState, actor_uid: str, turns: int = 1) -> int:
        self.game.discoveries.require_clear()
        self.sync(world)
        return world.wait(actor_uid, turns)

    def start_encounter(self, world: WorldState, encounter_id: str, *, seed: int | None = None) -> Game:
        """Use the world encounter's real members as a fresh v2 battle roster."""
        from engine_v2.game import Game

        self._require_map_context()
        game = self.game
        game.discoveries.require_clear()
        game.declarations.require_clear()
        owner = game.book_owner
        encounter = world.encounters.get(encounter_id)
        if (game.battle_in_progress or game.declarations.depth or game.special.pending_redemption is not None or world.crown_exited
                or owner is None or encounter is None or not encounter.active or owner.uid not in encounter.participants):
            raise ValueError("没有可启动的死者之书持有者遭遇")
        ids = set(encounter.participants)
        if world.crown_holder_id in ids or len(ids) != len(encounter.participants) or any(
                other is not encounter and other.active and ids.intersection(other.participants)
                for other in world.encounters.values()):
            raise ValueError("遭遇成员重复、跨场，或涉及尚未接通的持冠结算")
        roster: list[Character] = []
        for uid in encounter.participants:
            unit = world.actors.get(uid)
            char = game.by_uid(uid)
            if unit is None or not unit.alive or unit.is_illusion or char is None or not char.alive or char.is_zeroed:
                raise ValueError("遭遇成员缺少合法的地图单位或 v2 角色")
            roster.append(char)
        if len({char.faction_key for char in roster}) != 2:
            raise ValueError("目前只衔接两个在场阵营的地图遭遇")

        battle = Game(roster, game.registry, seed=seed, book_owner=owner, region=game.region)
        battle.map_actions._is_encounter_battle = True
        for char in roster:
            for key, value in {"present": True, "actions": 0, "used_abilities": {}, "no_net_change_rounds": 0,
                               "withdrawal_layers": 0, "blocked_cycle_round": 0}.items():
                battle.basic.set_cell(char, key, value, who="世界", what="初始化地图遭遇的战斗状态")
        battle.start_battle()
        self._encounter_battle = EncounterBattle(world, encounter, tuple(roster), battle, world.clock.turn)
        world.record("v2_battle_started", owner.uid, encounter_id=encounter_id, seed=battle.seed,
                     participants=list(encounter.participants))
        return battle

    def commit_encounter(self, battle: Game) -> str:
        """Publish lethal outcomes or a qualified player-side withdrawal once."""
        link = self._encounter_battle
        if link is None or link.battle is not battle:
            raise ValueError("只能提交当前地图遭遇对应的战斗")
        if (not battle.battle_over or not battle.battle_result or battle.declarations.depth
                or battle.declarations.pending or battle.special.pending_redemption is not None):
            raise ValueError("须到战终且无待判声明或救赎后才能提交战果")
        world, encounter = link.world, link.encounter
        ids = [char.uid for char in link.participants]
        if (world.encounters.get(encounter.encounter_id) is not encounter or not encounter.active
                or encounter.participants != ids or world.clock.turn != link.world_turn or world.crown_exited
                or world.crown_holder_id in ids
                or any(uid not in world.actors or not world.actors[uid].alive or world.actors[uid].is_illusion for uid in ids)):
            raise ValueError("地图遭遇已变化，不能提交过期战果")
        if (any(char.alive and not char.present for char in link.participants)
                or any(char.alive and char not in link.participants and (char.present or char.creation_controller is None)
                       for char in battle.characters)):
            raise ValueError("尚未衔接单体离场、雕塑或战中招募的地图去留")
        fallen = [char for char in link.participants if not char.alive]
        owner = battle.book_owner
        withdrawer = None
        if battle.battle_result == "脱战":
            withdrawer = battle.by_uid(battle.mobility.completed_withdrawal_uid)
            if (owner is None or not owner.alive or withdrawer is None or not withdrawer.alive
                    or withdrawer not in link.participants):
                raise ValueError("只能提交玩家侧实际达标的脱战")
            outcome = "withdrawn"
        elif fallen:
            outcome = "player_dead" if owner is not None and not owner.alive else "resolved"
        else:
            raise ValueError("没有可提交的死亡或脱战战果")

        for char in fallen:
            unit = world.actors[char.uid]
            unit.alive = False
            world.record("actor_died", char.uid, position=list(unit.position), encounter_id=encounter.encounter_id)
        world.clear_dead_owners_illusions()
        if withdrawer is not None:
            # 脱战不等于地图移动或终局撤离；仍在地图的双方可再次遭遇。
            world.record("encounter_withdrawn", withdrawer.uid, encounter_id=encounter.encounter_id,
                         position=list(world.actors[withdrawer.uid].position))
        world.finish_encounter(encounter.encounter_id, outcome)
        battle._committed_to_world = True
        self._encounter_battle = None
        return outcome

    def _use(self, world: WorldState, holder: Character, key_or_name: str, x: int, *,
            params: dict[str, Any] | None = None) -> Sheet:
        game = self.game
        spec = game.registry.abilities.get(key_or_name) or game.registry.spec_for_name(key_or_name)
        sheet = Sheet(game.next_sheet_id(), holder, spec, x, [], params=dict(params or {}), kind="map")
        game.sheets.append(sheet)
        action = spec.map_action
        unit = world.actors.get(holder.uid)
        card = holder.ability(spec.key)
        if action is None:
            sheet.forbid("没有地图发动规格")
        elif (self._is_encounter_battle or game.battle_in_progress
              or game.special.pending_redemption is not None or world.crown_exited
              or any(e.active and holder.uid in e.participants for e in world.encounters.values())):
            sheet.forbid("当前不在可行动的开放地图阶段")
        elif (holder is not game.book_owner or not holder.alive or unit is None or not unit.alive
              or unit.is_illusion or unit.kind != "player"):
            sheet.forbid("地图发动须由仍存活的轮回者在其所在格提交")
        elif card is None or card.disabled or holder.cooldowns.get(spec.key, 0) > 0:
            sheet.forbid("未持有可发动的能力实例")
        elif type(x) is not int or not 1 <= x <= action.max_x:
            sheet.forbid(f"X 须为 1 至 {action.max_x} 的整数")
        if not sheet.valid or action is None or unit is None:
            return game._void(sheet)

        cost, = spec.costs
        amount = cost.amount(x)
        terrain = action.terrain
        points: list[Coord] = []
        try:
            if terrain is not None:
                points = world.terrain_conversion_cells(unit.position, sheet.params.get("terrain_cells"), x, terrain)
            elif not world.map.is_passable(unit.position, replace(unit, terrain_permissions=self.terrain_permissions(holder))):
                raise ValueError("当前位置不能生成地图幻象")
            if ("depletion" in holder.value_links or game._cost_block(holder, spec, x)
                    or amount > max(0, holder.mana_limit - holder.depletion)):
                raise ValueError("当前不能足额登记该枯竭代价")
        except ValueError as exc:
            sheet.forbid(str(exc))
            return game._void(sheet)

        item = game.spawn_cost(sheet, payer=holder, resource=cost.resource, amount=amount)
        game._pay_item(sheet, item)  # 地图通道不经过战斗内的插手、选中与同担。
        self.sync(world)
        if terrain is not None:
            world.convert_terrain(points, terrain)
            world.record("terrain_converted", holder.uid, terrain=terrain, cells=[list(p) for p in points], sheet=sheet.sid)
        else:
            created = world.add_lookalikes(unit, x)
            world.record("lookalikes_created", holder.uid, illusions=[actor.actor_id for actor in created], sheet=sheet.sid)
        sheet.phase = "记账"
        return sheet
