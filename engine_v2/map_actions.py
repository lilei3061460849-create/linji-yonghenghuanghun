"""Map-only sheets use the shared world grid, outside combat selections and turn costs."""
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from engine_v2.sheet import Sheet

if TYPE_CHECKING:
    from engine.world import Coord, WorldState
    from engine_v2.game import Game
    from engine_v2.model import Character


class MapActions:
    def __init__(self, game: Game) -> None:
        self.game = game

    def terrain_permissions(self, holder: Character) -> frozenset[str]:
        return frozenset(terrain for relic in holder.relics if self.game.relic_passive(holder, relic)
                         for terrain in self.game.registry.relic(relic.key).terrain_permissions)

    def sync(self, world: WorldState) -> None:
        """The map's permissions are a projection, never a second source of identity."""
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
        elif (game.battle_in_progress or game.special.pending_redemption is not None or world.crown_exited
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
