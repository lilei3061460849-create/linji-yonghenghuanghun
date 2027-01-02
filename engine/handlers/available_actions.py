"""AI 可见行动清单（`get_available_actions` 及其分组构建器）。

2026-11-03 从 `engine/api.py` **原样搬出**（只搬位置，不改逻辑），作为
`GameEngine` 的 mixin 挂回。这一组方法只读状态、拼行动清单，不写任何状态，
放在 api.py 里占了近千行，把主入口淹了。

与 `engine/handlers/*.py` 的区别：这里不注册 action（清单里的 action 由
各自的处理器模块注册），只负责"现在有哪些行动可选、参数范围是什么"。
"""
from __future__ import annotations

from typing import Any, Optional

from .. import custom_resources
from ..action_registry import ACTION_REGISTRY
from .. import derivatives as derivative_rules
from ..consumables import WING_MODES
from ..daowen import DaoWenEngine, PURIFIABLE_COST_KINDS, purifiable_cost_layers
from ..enums import CombatSubphase, GamePhase, RESOURCE_TYPES, TriggerTiming
from ..gamedata import INNATE_DAOWEN
from ..models import (Consumable, Entity, RESONANCE_CORE_NAME, RESONANCE_TYPES,
                      can_operate_relic, is_pure_passive_relic)
from ..monster_phase_contract import MONSTER_PHASE_SUBMISSION_INSTRUCTION
from ..npc_consumables import aid_status_candidates
from ..world import ALLY_SUGGESTIONS, WorldState
from ..yaoguai import has_banner as has_yaoguai_banner, owned_yaoguai


class AvailableActionsMixin:
    """行动清单构建器。宿主类：`GameEngine`。"""

    def get_available_actions(self) -> dict:
        """
        获取当前可用行动
        根据游戏阶段返回不同的行动列表
        """
        if self.state.pending_redemption:
            return {
                "phase": "救赎待选",
                "actions": [{"action_type": "resolve_redemption",
                             "params_schema": {
                                 "option": [1, 2, "接纳", "终结"],
                                 "name": "接纳时必填且不得与场上重名"}}],
                "pending": dict(self.state.pending_redemption),
            }
        if self.state.pending_relic_choices:
            return {
                "phase": "遗物发现待选",
                "actions": [{"type": "choose_discovered_relic",
                             "relic_name": name} for name in self.state.pending_relic_choices],
                "source": self.state.pending_relic_source,
            }
        if getattr(self.state, "pending_derivative_choices", []):
            in_combat = self.state.phase == GamePhase.IN_COMBAT.value
            return {
                "phase": "衍生发现待选（局内·0出手）" if in_combat else "衍生发现待选",
                "actions": [
                    {"action_type": "choose_derivative_daowen",
                     "params_schema": {"daowen_name": list(self.state.pending_derivative_choices),
                                       "abandon": "True＝放弃本次结果（已付代价不退）"},
                     "note": "领取／放弃均占0次主动出手，不结束回合"},
                    {"action_type": "refresh_derivative_choices",
                     "params_schema": {"cost": "血限2（重新随机列出未持有选项）"},
                     "note": "刷新只付血限2，同样占0次主动出手"},
                ],
                "parent": getattr(self.state, "pending_derivative_parent", ""),
                "choices": list(self.state.pending_derivative_choices),
                "combat_subphase": self.state.combat_subphase if in_combat else None,
                "note": ("局内衍生：本次结果须显式领取／刷新／放弃；三者都是0出手行动，"
                         "领取后可继续本回合其它行动"),
            }
        if self.state.pending_item_choices:
            return {
                "phase": "遗物发现待选",
                "actions": [{"type": "choose_discovered_item",
                             "item_name": name} for name in self.state.pending_item_choices],
                "source": self.state.pending_item_source,
            }
        if self.state.pending_daowen_choices:
            return {
                "phase": "员工转化道纹待选",
                "actions": [{"action_type": "choose_hired_daowen",
                             "params_schema": {"name": employee_name, "daowen": choices}}
                            for employee_name, choices in self.state.pending_daowen_choices.items()],
            }
        if self.event_pool.current is not None:
            event = self.event_pool.events[self.event_pool.current]
            has_wusuoqiu = self.state._relic_active(self.state.player, "无所求")
            actions = []
            for option in event["options"]:
                schema: dict = {"event": self.event_pool.current, "option_id": option["id"]}
                if has_wusuoqiu and self._is_reject_option_text(option["text"]):
                    schema["note"] = "持【无所求】：本选项另获1点属性点（入属性点池，按正文2点一档兑法限、1点一档兑血限）"
                if self.event_pool.current == "祭坛" and option["text"].startswith("投资"):
                    schema["x"] = "投入的正整数本金，不超过当前真实属性点余额"
                    schema["multiplier"] = "自选正整数倍率，范围1至(10+本金//100)；每100本金提高1点上限"
                    schema["note"] = "随机整数直接决定盈亏倍数，范围为-倍率至+倍率；本金100、倍率3、结果-2即净亏200，结果0不赚不亏。亏损可形成负属性点余额，并沿用动态债务线"
                actions.append({"action_type": "resolve_event",
                                "params_schema": schema,
                                "option": option["text"],
                                "parameter_note": "按选项正文中的X/目标/分配要求补充真实参数"})
            return {
                "phase": "事件待结算",
                "event": self.event_pool.current,
                "desc": event["desc"],
                "actions": actions,
                "queued_events_remaining": len(self.state.pending_event_queue),
            }
        if self.state.pending_monster_phase:
            pending = self.state.pending_monster_phase
            # 2026-11-10 统一形状：这里原来返回顶层 action_type/params_schema 的旧形状
            # （没有 actions 数组），网页统一行动菜单读 S.actions.actions 会拿到空——
            # 表现为「B 方准备行动后：引擎当前没有可选战斗行动」。改回标准形状；
            # pending["options"]（actors/token 等）仍摊平在顶层供界面展示。
            # 2026-12-01：补回顶层 action_type/params_schema——与各待决阶段
            # 同一形状；占位 AI（PlaceholderBackend）按顶层 action_type 识别待提交阶段，
            # 2026-11-10 只留 actions 数组后它拿不到 action_type，怪物阶段只能 noop。
            return {
                "phase": "怪物阶段待提交",
                "action_type": "resolve_monster_phase",
                "token": pending["token"],                      # 顶层同形（后端直读 token）
                "params_schema": {"token": pending["token"],
                                  "choices": MONSTER_PHASE_SUBMISSION_INSTRUCTION},
                "actions": [
                    {"action_type": "resolve_monster_phase",
                     "params_schema": {"token": pending["token"],
                                       "choices": MONSTER_PHASE_SUBMISSION_INSTRUCTION},
                     "note": MONSTER_PHASE_SUBMISSION_INSTRUCTION},
                    {"action_type": "skip",
                     "params_schema": {"actor_ref": [
                         {"ref": entry["actor_ref"], "name": entry.get("monster", entry["actor_ref"])}
                         for entry in (pending["options"].get("actors") or [])]},
                     "note": "结束敌方回合，不消耗出手；保留并跨回合累积未消耗的出手"},
                ],
                **pending["options"],
            }

        phase = self.state.phase

        if phase == "setup":
            return self._get_setup_actions()
        elif phase == "pre_battle":
            return self._get_pre_battle_actions()
        elif phase == "battle_start":
            return self._get_battle_start_actions()
        elif phase == "in_combat":
            available = self._get_combat_actions()
            player = self.state.player
            if player and self.combat.chenni_round_blocked(player):
                allowed_by_subphase = {
                    CombatSubphase.PLAYER_ACTIONS.value: {
                        "resolve_ally_phases", "prepare_monster_phase"},
                    CombatSubphase.AWAIT_ROUND_START.value: {"round_start"},
                    CombatSubphase.AWAIT_ROUND_END.value: {"round_end"},
                }
                allowed = allowed_by_subphase.get(self.state.combat_subphase, set())
                available["actions"] = [
                    action for action in available.get("actions", [])
                    if action.get("action_type") in allowed
                ]
                available["chenni_restriction"] = (
                    "【沉溺】已中断你的本次回合；只能推进其他角色的自主阶段与战斗流程。")
                available["note"] = "；".join(part for part in (
                    available.get("note", ""), available["chenni_restriction"]) if part)
            return available
        elif phase == "battle_end":
            return self._get_battle_end_actions()
        elif phase == "dead_duel":
            return self._get_dead_duel_actions()
        else:
            return {"actions": [], "note": "游戏已结束"}

    def _get_setup_actions(self) -> dict:
        actions = []
        if self.state.player is None:
            actions.append({"action_type": "setup_attributes", "params_schema": {
                "name": "string", "blood_points": "integer", "mana_points": "integer",
                "constraint": "blood_points + mana_points <= 25; 1 point = 6 blood_limit; 2 points = 1 mana_limit"}})
        else:
            # 2026-12-21 用户裁定：出生自带【阴阳】，取消后天初始道纹 3 选 1。
            if self.state.pending_relic_choices:
                actions.append({"action_type": "choose_discovered_relic",
                                "params_schema": {
                                    "relic_name": list(self.state.pending_relic_choices)}})
                return {"phase": GamePhase.SETUP.value, "actions": actions}
            if self.state.resonance_core <= 0:
                actions.append({"action_type": "setup_choose_resonance",
                                "params_schema": {"resonance_type": list(RESONANCE_TYPES)}})
            if self.state.relics and not self.state.current_region:
                # 可选地区=全部实装地区（任务单一：阶级门禁废除）；
                # 无尽是选地区时的开关：本轮回已撤离地区数≥3 才可开启。
                evacuated = list(getattr(self.state, "evacuated_regions_this_cycle", []) or [])
                actions.append({"action_type": "setup_choose_region",
                                "params_schema": {"region": self.unlocked_regions(),
                                                  "endless": "boolean；本轮回已撤离地区数≥3 才可开启"},
                                "evacuated_regions_this_cycle": evacuated})
            # 玩家主动结束本次轮回（撤离不封存，只有这一步封存并开新轮回者）；
            # 注册表 allowed_phases 含 setup，这里公布出来网页才有按钮（返工单 #181-1）。
            actions.append({"action_type": "end_current_cycle", "params_schema": {},
                            "note": "结束本次轮回：连同队伍封存进最后撤离地区的封存格，然后开新轮回者（不可撤销）"})
        return {"phase": GamePhase.SETUP.value, "actions": actions}

    def _fake_redeem_action(self):
        """假属性点加面板的可用行动条目（第三节）：池非空时才公布。

        随时可为、不占出手；公布当前各池余额与目标名单，提交形状与
        真属性点兑换同一口径（allocations={blood_points, mana_points偶数}）。
        """
        pools = {}
        state_pool = int(getattr(self.state, "fake_attribute_points", 0) or 0)
        if self.state.player is not None:
            pools[self.state.player.name] = state_pool
        for group in (self.state.friends, self.state.employees, self.state.temp_friends):
            for entity in group:
                if entity.is_alive:
                    pools[entity.name] = int(getattr(entity, "fake_attribute_points", 0) or 0)
        if not any(pools.values()):
            return None
        return {"action_type": "redeem_fake_attribute_points", "available": True,
                "params_schema": {
                    "allocations": {"blood_points": "非负整数（1点=6血限）",
                                    "mana_points": "偶数非负整数（2点=1法限）"},
                    "target": "可选；缺省轮回者本人，可为存活的朋友/员工/临时朋友名"},
                "fake_attribute_points": pools,
                "note": "假属性点随时加面板，不占出手；加上的血限/法限战终撤销，"
                        "未花完的假属性点池战终归零"}

    def _get_pre_battle_actions(self) -> dict:
        heal_targets = ([{"ref": "player:0", "name": self.state.player.name}]
                        if self.state.player and self.state.player.is_alive else [])
        heal_targets += [{"ref": f"friend:{index}", "name": entity.name}
                         for index, entity in enumerate(self.state.friends) if entity.is_alive]
        heal_targets += [{"ref": f"employee:{index}", "name": entity.name}
                         for index, entity in enumerate(self.state.employees) if entity.is_alive]
        actions = [
            {"action_type": "pre_battle_action", "params_schema": {
                "sub_action": "休整", "tier": [1, 2, 3],
                "heal_allocations": {"target_options": heal_targets,
                                     "constraint": ("amount总和=档位基础恢复量；若当前位于沉沦海潮下基地3×3区域，"
                                                    "则总恢复量额外增加12")}}},
            {"action_type": "pre_battle_action", "params_schema": {
                "sub_action": "共鸣",
                "tier": {1: "随机列3件候选并显式选择1件", 2: "支付15属性点自选"},
                "name": "2档必填，当前遗物池名称"}},
            # 2026-12-10：set_active_relics / toggle_relic 已删除（启用槽上限/免费配装删除）。
            # 遗物启用/停用由先天道纹【明灭】负责（含自指）。
        ]
        fake_entry = self._fake_redeem_action()
        if fake_entry is not None:
            actions.append(fake_entry)
        for region_action in self._get_region_actions():
            actions.append({
                "action_type": "pre_battle_action",
                "params_schema": {"sub_action": region_action["id"],
                                  **region_action["params_schema"]},
            })
        if (has_yaoguai_banner(self.state)
                and not any(action.get("params_schema", {}).get("sub_action") == "造生"
                            for action in actions)):
            actions.append({"action_type": "pre_battle_action",
                            "params_schema": {
                                "sub_action": "造生",
                                "name": "可选：新妖怪名称；省略时自动生成唯一名称"},
                            "note": "持有煌妖幡可在乱葬岗外创造妖怪；幡内最多6只。"
                                    "造生不提供培养，成长收益通过通用行动分配"})
        dormant_targets = [{"ref": entity.runtime_id, "name": entity.name,
                            "current_hp": entity.current_hp, "blood_limit": entity.blood_limit}
                           for entity in owned_yaoguai(self.state)
                           if getattr(entity, "is_dormant", False)]
        if dormant_targets:
            actions.append({"action_type": "pre_battle_action",
                            "params_schema": {"sub_action": "唤醒",
                                              "target": dormant_targets},
                            "note": "主动唤醒一只当前生命大于0的休眠妖怪；恢复本身不会自动唤醒"})
        # 删除局外【忘忧】行动；忘忧香效果为溢出回复转格挡。
        player = self.state.player
        blood_pact_cost_targets = ([
            {"ref": ref, "name": entity.name}
            for ref, entity in self.combat.blood_pact_targets().items()
        ] if player and self.combat._has_active_blood_pact(player) else [])
        if self.state.pending_diandang_discoveries:
            actions.append({"action_type": "choose_diandang_daowen",
                            "params_schema": {"daowen_name": list(self.state.pending_diandang_discoveries[0])},
                            "remaining_groups": len(self.state.pending_diandang_discoveries),
                            "note": "领取【典当】发现：从当前组3选1里选1种获得，不消耗出手"})
        if "真龙之心" in self.state.artifacts_owned:
            # 龙性货币废除。数值型代价自动入账，
            # 满 12 点可直接换 1 件龙族遗物；不再有「换取龙性」这一步。
            actions.append(
                {"action_type": "unlock_dragon_trait",
                 "params_schema": {"trait": [name for name in
                                                self.DRAGON_TRAITS + list(self.DRAGON_CONSUMABLE_TRAITS)
                                                if name not in self.state.dragon_traits
                                                and not any(c.name == name for c in self.state.consumables)]},
                 "dragon_cost_points": self.state.dragon_cost_points,
                 "note": "每累计支付12点数值型代价可换1件；不足12点时会被拒绝"})
        for employee in self.state.employees:
            if employee.is_debt_bound and employee.attribute_points < 0:
                actions.append({"action_type": "repay_debt_employee",
                                "params_schema": {"name": employee.name, "amount": -employee.attribute_points}})
        for employee_name, choices in self.state.pending_daowen_choices.items():
            actions.append({"action_type": "choose_hired_daowen",
                            "params_schema": {"name": employee_name, "daowen": choices}})
        if self.state.pending_terminal_region:
            actions.append({"action_type": "choose_terminal_artifact",
                            "params_schema": {"choice": "listed terminal artifact index"}})
        if self.state.pending_first_embrace:
            actions.append({"action_type": "choose_first_embrace",
                            "params_schema": {"choice": "1..9"}})
        if getattr(self.state, "world_state", {}):
            # 开放世界事件由地图地点触发；旧附煞已由造生取代。
            actions = [action for action in actions
                       if action.get("params_schema", {}).get("sub_action") not in {"附煞"}]
        if not getattr(self.state, "world_state", {}):
            actions.insert(0, {"action_type": "world_initialize",
                               "params_schema": {"width": "integer (default 21)", "height": "integer (default 21)"},
                               "note": "默认地区入口：初始化开放世界地图（21×21）；地图种子由引擎骰子产生并记录。"
                                       "只有用户明确要求旧线性流程时才跳过此项，继续旧线性局外行动并使用battle_start。"})
        else:
            if player is not None and "唤潮" in player.dao_wen:
                actions.append({"action_type": "use_daowen", "available": True,
                                "params_schema": {"daowen_name": "唤潮", "x": "1..8",
                                                  "terrain_cells": "恰好X个周围坐标，每项{x,y}或[x,y]"},
                                "note": "仅在开放地图发动；支付X法力，将自身周围X个可用格改为水流地形，只有鲛族可通行"})
            if player is not None and "蜃景" in player.dao_wen:
                actions.append({"action_type": "use_daowen", "available": True,
                                "params_schema": {"daowen_name": "蜃景",
                                                  "x": "1..8；幻象自动在施术者当前格生成"},
                                "note": "仅在开放地图发动；支付10X法力，在自身所在格创造X个外观相同的地图幻象；幻象自主分流，被其他角色接触或施术者死亡时消散"})
            actions.extend([
                {"action_type": "world_status", "params_schema": {}},
                {"action_type": "world_vision", "params_schema": {"actor_id": "optional; defaults to player"}},
                {"action_type": "world_move", "params_schema": {"x": "integer", "y": "integer",
                                                                  "actor_id": "optional; defaults to player"}},
                {"action_type": "world_wait", "params_schema": {"turns": "positive integer (default 1)",
                                                                  "actor_id": "optional; defaults to player"}},
                {"action_type": "world_command_created_being", "params_schema": {
                    "behavior": ["explore", "follow", "guard"],
                    "target": "可选：妖怪名称或runtime_id；省略时保持原默认第一只存活妖怪",
                    "x": "guard模式可选整数坐标", "y": "guard模式可选整数坐标"}},
                {"action_type": "world_suggest_ally", "params_schema": {
                    "target_actor_id": "相邻/近处友方单位的 actor_id（来自 world_status.allies）",
                    "suggestion": sorted(ALLY_SUGGESTIONS),
                    "x": "suggestion=guard 时可选：守卫坐标x",
                    "y": "suggestion=guard 时可选：守卫坐标y"},
                 "note": "只能建议，不能命令：朋友/员工/造物会按自己的处境决定是否照做"},
                {"action_type": "world_interact", "params_schema": {
                    "target_actor_id": "actor_id from visible_actors",
                    "choice": ["talk", "trade", "cooperate", "intimidate", "attack"],
                    "offer_attribute_points": "trade时可选：你支付的属性点",
                    "request_attribute_points": "trade时可选：你索取的属性点",
                    "trade_rule": "只交换属性点（道纹与遗物不可转赠）；NPC只接受对其价值不亏的报价"}},
            ])
        if getattr(self.state, "world_state", {}):
            world = WorldState.from_dict(self.state.world_state)
            player_id = next((key for key, actor in world.actors.items()
                              if actor.kind == "player" and actor.alive), None)
            encounter = next((item for item in world.encounters.values()
                              if item.active and player_id in item.participants), None)
            if encounter is not None:
                schema: dict[str, Any] = {
                    "world_encounter_id": encounter.encounter_id,
                    "relic_choices": "逐件显式提交可选战始遗物",
                    "summon_created_being": "可选布尔值；true时召唤五格可通行路径内的妖怪助战，默认false",
                    "summon_created_being_target": "可选：要召唤的妖怪名称或runtime_id；省略保持原默认",
                }
                global_spells = self.combat.prepare_global_trigger_spells(TriggerTiming.BATTLE_START.value)
                if global_spells:
                    schema["spell_choices"] = {
                        "_instruction": "存在战始全局法术候选，按现有战斗协议提交",
                        "candidates": global_spells,
                    }
                actions = [{"action_type": "battle_start", "params_schema": schema,
                            "note": "地图遭遇已发生；使用遭遇参与者进入现有战斗引擎"}]
            else:
                # 开放世界不允许脱离地图遭遇随机开启旧式战斗。
                actions = [action for action in actions
                           if action.get("action_type") != "battle_start"]
        player = self.state.player
        if player and player.is_alive and player.load_capacity > 0:
            actions.append({"action_type": "write_page_spell", "params_schema": {
                "actor_ref": heal_targets, "spell_name": "法术大全中的法术名",
                "spell": "或提交自定义法术对象（二选一）"},
                "note": (f"页书提前编程：不花出手；阶数合计不超过当前耐久{player.load_capacity}；"
                         "[战始]绑定、自动发动")})
            if player.page_spells:
                actions.append({"action_type": "erase_page_spell", "params_schema": {
                    "actor_ref": heal_targets,
                    "spell_name": [entry["name"] for entry in player.page_spells]},
                    "note": "从页书上划掉一条法术"})
        return {"phase": GamePhase.PRE_BATTLE.value, "actions": actions}

    def _get_region_actions(self) -> list[dict]:
        if self.state.current_region == "扭曲都市":
            mergeable = []
            for index, item in enumerate(getattr(self.state, "consumables", []) or []):
                mergeable.append({
                    "item_ref": f"relic_item:{index}", "name": item.name,
                    "effect": item.effect,
                    "current_uses": getattr(item, "current_uses", None),
                    "max_uses": getattr(item, "max_uses", None),
                    "passive_sources": [source["name"] for source in item.effect_sources()
                                        if item.source_is_passive(source)],
                    "sources": [source["name"] for source in item.effect_sources()]})
            return [{"id": "改造", "params_schema": {
                "tier": {2: "合并2件不同名可用遗物（0属性点）",
                         3: "合并3件不同名可用遗物（5属性点）",
                         4: "合并4件不同名可用遗物（12属性点）"},
                "names": mergeable,
                "target": "接收全部效果的遗物名，必须是names之一",
                "constraint": ("names数量必须等于tier且互不同名；"
                               "被并入的条目从持有中移除，其当前耐久与耐久上限一并叠加到目标条目；"
                               "效果叠加为目标条目的效果文本；使用目标条目时逐条结算全部来源效果。"
                               "被动型效果（龙心、万钧印）随条目携带、不参与手动结算；"
                               "翼类／雕塑等需要选择的效果用source_params按来源名分别提交"),
            }}]
        if self.state.current_region == "罪孽都市":
            return [{"id": "雇佣", "params_schema": {"name": "string", "blood_alloc": "integer",
                                                       "atk_bundles": "integer"}}]
        if self.state.current_region == "龙心谷":
            return [{"id": "炼心", "params_schema": {}}]
        if self.state.current_region == "乱葬岗":
            return [{"id": "造生", "params_schema": {
                "name": "可选：新妖怪名称；须与其他角色不同，省略时自动生成唯一名称"},
                "note": "仅创造：消耗10属性点并获得固定专属道纹、初始偏爱；不提供培养，"
                        "成长收益通过通用行动分配。未入幡妖怪每只占5张死者之页"}]
        return []

    def _get_battle_start_actions(self) -> dict:
        relic_choices_schema: dict[str, Any] = {"_instruction": "按当前回始遗物逐件显式提交"}
        player = self.state.player
        round_start_schema: dict[str, Any] = {"relic_choices": relic_choices_schema}
        global_spells = self.combat.prepare_global_trigger_spells(TriggerTiming.ROUND_START.value)
        if global_spells:
            round_start_schema["spell_choices"] = {
                "_instruction": "存在【回始】全局法术候选，须逐一显式提交use/steps（循环法术可另附 max_iterations）",
                "candidates": global_spells,
            }
        actions = [{"action_type": "round_start", "params_schema": round_start_schema}]
        if "黑金名片" in self.state.artifacts_owned:
            actions.insert(0, {"action_type": "use_black_card", "params_schema": {}})
        if (not self.state.shared_dragon_heart_type
                and self.state._relic_active(self.state.player, "共心环")):
            actions.insert(0, {"action_type": "select_shared_dragon_heart",
                               "params_schema": {"dragon_heart_type": [
                                   cost for cost in sorted(self.combat.DRAGON_HEART_COSTS)
                                   if self.combat.available_dragon_heart(self.state.player, cost)]}})
        if "罪业金库" in self.state.artifacts_owned:
            actions.insert(0, {"action_type": "use_crime_vault", "params_schema": {"x": "integer"}})
        fake_entry = self._fake_redeem_action()
        if fake_entry is not None:
            actions.append(fake_entry)
        return {"phase": CombatSubphase.AWAIT_ROUND_START.value,
                "current_battle": self.state.current_battle, "actions": actions}

    def _get_combat_actions(self) -> dict:
        """返回可直接交给 execute_action 的战斗 action schema。"""
        subphase = self.state.combat_subphase
        if subphase == CombatSubphase.AWAIT_ROUND_START.value:
            return self._get_battle_start_actions()
        if subphase == CombatSubphase.MONSTER_ACTIONS.value:
            pending = self.state.pending_monster_phase or {}
            monster_phase_schema = {"token": pending.get("token", "string"),
                                    "choices": MONSTER_PHASE_SUBMISSION_INSTRUCTION}
            return {"phase": subphase,
                    "action_type": "resolve_monster_phase",       # 顶层同形，见上方说明
                    "token": pending.get("token"),
                    "params_schema": monster_phase_schema,
                    "actions": [
                        {"action_type": "resolve_monster_phase", "params_schema": monster_phase_schema}
                    ], "note": MONSTER_PHASE_SUBMISSION_INSTRUCTION,
                    "spell_window": self._spell_window_payload()}
        if subphase == CombatSubphase.AWAIT_ROUND_END.value:
            return self._get_battle_end_actions()

        player = self.state.player
        if self.state.turn_side == "opponent_side":
            refs = self.combat._combat_entity_refs()
            enemy_actors = [{"ref": ref, "name": entity.name}
                            for ref, entity in refs.items()
                            if self.state.on_enemy_side(entity)]
            if self.combat.queue_active() and not self.combat._spell_stack:
                current = self.combat.current_actor()
                enemy_actors = [a for a in enemy_actors if refs[a["ref"]] is current]
            actions = [{"action_type": "restart_battle", "params_schema": {}}]
            if enemy_actors and "opponent_side" not in self.combat._ended_turn_sides:
                actions.append({"action_type": "prepare_monster_phase", "params_schema": {},
                                "note": MONSTER_PHASE_SUBMISSION_INSTRUCTION})
            if enemy_actors:
                actions.append({"action_type": "skip", "params_schema": {
                    "actor_ref": enemy_actors},
                    "note": "结束敌方回合，不消耗出手；保留并跨回合累积未消耗的出手"})
            # 协力施法：B 方回合里同样可以往协力法术空位填道纹
            # 或（作为施法者的 B 方法术）发动/取消。口径与 A 方回合完全一致。
            refs_now = self.combat._combat_entity_refs()
            coop_now = [spell for spell in getattr(self.state, "open_spells", [])
                        if spell.get("status") == "open"]
            coop_refs = [{"ref": ref, "name": entity.name}
                         for ref, entity in refs_now.items() if entity.is_alive]
            if not coop_now:
                actions.append({"action_type": "declare_spell", "params_schema": {
                    "actor_ref": coop_refs, "name": "可选",
                    "slots": "正整数＝N个道纹空位；或槽位模板列表",
                    "cast_target_ref": coop_refs},
                    "note": "协力施法·发起：不花出手；每格由填入者花1次出手；发动时空位＝空白跳过"})
            for spell in coop_now:
                from ..handlers.coop_spell import _coop_flat_slots
                flat = _coop_flat_slots(spell.get("slots") or [])
                empty = [i for i in range(len(flat)) if str(i) not in (spell.get("fills") or {})]
                actions.append({"action_type": "fill_spell", "params_schema": {
                    "spell_id": spell["id"], "slot": empty, "actor_ref": coop_refs,
                    "daowen_name": "填入者持有的道纹名", "x": "integer≥1",
                    "target_mode": ["target", "self", "caster", "any"],
                    "target_ref": coop_refs},
                    "available": bool(empty),
                    "note": f"协力法术【{spell['name']}】：填入者花1次出手；剩余空位 {len(empty)}/{len(flat)}"})
                actions.append({"action_type": "release_spell",
                                "params_schema": {"spell_id": spell["id"]},
                                "available": bool(spell.get("fills")),
                                "note": "协力法术【%s】·发动（仅施法者%s）：空白格跳过，不另花出手"
                                        % (spell.get("name", ""), spell.get("caster_name", ""))})
                actions.append({"action_type": "cancel_spell",
                                "params_schema": {"spell_id": spell["id"]},
                                "available": True,
                                "note": "协力法术【%s】·取消（仅施法者%s）：已填的出手不退"
                                        % (spell.get("name", ""), spell.get("caster_name", ""))})
            return {"phase": subphase, "round": self.state.current_round,
                    "turn_side": self.state.turn_side, "actions": actions,
                    "ended_turn_sides": sorted(self.combat._ended_turn_sides),
                    "spell_window": self._spell_window_payload()}
        if not player or not player.is_alive:
            return {"phase": subphase, "actions": [], "note": "轮回者已死亡",
                    "spell_window": self._spell_window_payload()}
        refs = self.combat._combat_entity_refs()
        target_options = [{"ref": ref, "name": entity.name} for ref, entity in refs.items()]
        actions: list[dict] = [{
            "action_type": "restart_battle",
            "params_schema": {},
            "note": "结束本场战斗，恢复到战始前状态，并按当前规则重新开始本场战斗；不保留本场战斗结果",
        }]
        fake_entry = self._fake_redeem_action()
        if fake_entry is not None:
            actions.append(fake_entry)
        for name, instance in player.dao_wen.items():
            # 【唤潮】【蜃景】是开放地图道纹，不在战斗行动列表里显示。
            if name in {"唤潮", "蜃景"}:
                continue
            # 已定义【镇魔印】后，【穿梭】（原【封印】）由法术流程自动发动，
            # 不再作为主动道纹候选；仅持有【穿梭】时仍照常显示。
            if (name == "穿梭" and player.entity_type == "轮回者"
                    and any(sp.name == "镇魔印" for sp in (getattr(player, "spells", None) or []))):
                continue
            if not player.can_use_daowen(name):
                actions.append({"action_type": "use_daowen", "available": False,
                                "params_schema": {"daowen_name": name},
                                "reason": player.daowen_interference_block() or "冷却中/被封印/【唯一】锁死"})
                continue
            max_x = self._max_legal_daowen_x(player, name)
            # 【真理】X=陈述句数；只需目标与待裁定陈述，
            # 发动仍沿用初拥旧口径，不消耗主动出手。
            if name == "真理":
                params_schema = {
                    "daowen_name": name,
                    "x": "int≥1（陈述句数）",
                    "target_ref": target_options,
                    "statement": "string（须正好X句）",
                }
            else:
                # 波及 X≥2 下限 repealed，X 下限恒为 1（X_MIN 已拔除）。
                min_x = 1
                params_schema = {
                    "daowen_name": name,
                    "x": {"type": "integer", "minimum": min_x, "maximum": max_x},
                    "target_ref": target_options,
                    "spell_choices": "若触发法术，按法术选项完整提交",
                    **({"lianmin_cost": list(DaoWenEngine.PAYABLE_TYPES)}
                       if name == "怜悯" else {}),
                    **({"relic_name": "目标可夺取的遗物名；目标有多件时必须显式指定，无可夺对象则本次发动被拒绝且不支付代价"}
                       if name == "豪夺" else {}),
                    **({"item_name": "目标要重铸/销毁的那件遗物名；目标有多件时必须显式指定，无可用遗物则本次发动被拒绝且不支付代价"}
                       if name in ("重铸", "回炉") else {}),
                    **({"corpse_name": "场上尸体名；多具时可显式指定，缺省取最近一具；无尸体则本次发动被拒绝且不支付代价"}
                       if name == "借尸" else {}),
                    **({"resource_type": sorted(RESOURCE_TYPES),
                        "note_suoqu": "索取：目标被迫支付X点该资源，实际支付量由你获得"}
                       if name == "索取" else {}),
                    **({"daowen_names": "要变为感染的道纹名列表（恰好X种）；目标道纹多于X种时必须显式指定"}
                       if name == "感染" else {}),
                    **({"daowen_names": "要转移的道纹名列表（恰好X种）；目标道纹多于X种时必须显式指定",
                        "creation_ref": "接收道纹的那个[造物]的引用；缺省取己方第一个造物；场上无造物则本次发动被拒绝且不支付代价"}
                       if name == "勾魂" else {}),
                    **({"replay_daowen": "目标本场已发动过的道纹名；有多种时必须显式指定，重演以本次X发动且不再另付其代价"}
                       if name == "重演" else {}),
                    **({"from_kind": ["血限", "枯竭", "法限", "异变"],
                        "to_kind": ["血限", "枯竭", "法限", "异变"],
                        "note_bingbian": "病变：将目标至多X层from_kind数值类代价转化为to_kind"}
                       if name == "病变" else {}),
                    **({"cost_choices": "净化：支付法力20X；显式选择目标拥有的数值类代价及层数，格式为[{type: 血限/枯竭/法限/异变, layers: 正整数}]；可混选多种，所有layers之和不得超过X；单选项省略layers时默认吃满X；不能选择失忆或冷却"} if name == "净化" else {}),
                    "cost_share_target_ref": (
                        [{"ref": ref, "name": entity.name}
                         for ref, entity in self.combat.blood_pact_targets().items()]
                        if (self.combat._has_active_blood_pact(player)
                            and not self.combat._blood_pact_group(player)) else []
                    ),
                }
                if name in ("波及", "共罪"):
                    selectable = [{"ref": ref, "name": entity.name}
                                  for ref, entity in refs.items()
                                  if entity.is_alive and entity is not player]
                    params_schema["targets"] = {
                        # 2026-10-31：共罪目标数随 X（X 个非自身目标），与波及同口径。
                        "exact_count": "X", "options": selectable,
                        "entry": {"target_ref": "存活非自身目标引用"},
                    }
            if name in ("点金", "典当"):
                # 失忆代价必须显式选纹：把候选直接公布，
                # 缺失/数量不符会被 use_daowen 在扣费前拒绝。
                params_schema["forget_daowen"] = {
                    "count": f"{'X' if name == '点金' else '2X'}（随发动X）",
                    "per_x": 1 if name == "点金" else 2,
                    "choices": custom_resources.amnesia_candidates(player),
                    "note": "道纹名数组；未提交或数量不符将被拒绝且不扣任何代价",
                }
            _custom = custom_resources.get(name)
            if (_custom is not None and _custom.category == "道纹"
                    and _custom.spec.get("cost", {}).get("type") == "失忆"):
                # 失忆代价必须显式选择要失去的道纹（缺失即拒绝，不替玩家选）。
                params_schema["forget_daowen"] = custom_resources.amnesia_candidates(player)
            params_schema.update(self.combat.daowen_extra_choice_schema(player,name,refs))
            actions.append({
                "action_type": "use_daowen", "available": max_x >= 1,
                "params_schema": params_schema,
            })
        # 2026-12-10：免费配装/启用槽上限已删除；遗物状态由明灭负责。
        for actor_ref, actor in refs.items():
            if actor is player or not self.state.on_player_side(actor):
                continue
            actions.extend(self._non_player_actor_actions(actor_ref, actor, refs, target_options))
        # 法术大全中的预定义法术也通过统一的自定义施法入口定义；没有额外状态。
        known = {sp.name: sp for sp in player.spells}
        available_builtin = set(self.combat.buildable_spells(player))
        for spell_name in sorted(available_builtin | set(known)):
            spell = known.get(spell_name) or self.combat.spell_definition(player, spell_name)
            if spell is None:
                continue
            usable = all(player.can_use_daowen(n) for n in spell.required_daowen)
            actions.append({"action_type": "define_spell",
                            "params_schema": {"spell_name": spell_name},
                            "available": usable,
                            "note": "通过自定义施法定义法术；定义后立即生效，消耗1次主动出手"})
        from ..death_pages import reachable
        # 走马灯：待指定的页与掉落的书。
        pending_pages = reachable(self.state)
        if pending_pages:
            actions.append({
                "action_type": "designate_death_page",
                "params_schema": {
                    "page_id": [item["page_id"] for item in pending_pages],
                    "receiver_ref": "接收者ref或runtime_id"},
                "available": True,
                "note": "死者指定同阵营在场持页书者（掉落的书任何非怪物可夺）；不指定则页留原地"})
        # 显式移除当前法术定义（不花出手）。
        removable = [b["name"] for b in self.combat.spell_bindings(player)]
        if removable:
            actions.append({
                "action_type": "undefine_spell",
                "params_schema": {"spell_name": removable},
                "available": True,
                "note": "移除一个当前法术定义，不花出手；"
                        "battle 作用域的自创法术本来会在战终自动清除"})
        # 战斗中自定义法术：持有所需道纹即可，消耗 1 次主动出手，立即生效。
        if self.state.phase == GamePhase.IN_COMBAT.value:
            actions.append({
                "action_type": "define_spell",
                "params_schema": {"spell": {"name": "str", "required_daowen": ["自身已持有道纹"],
                                            "trigger_condition": "str", "effect_flow": "str"}},
                "available": bool(player.dao_wen) and player.is_alive,
                "note": "持有所需道纹即可自定义法术并立即生效，消耗1次主动出手；"
                        "本场有效，战终自动清除；跨战斗保留请在局外用 write_page_spell 写进页书。"
                        "三大法则由句式解析器硬性校验"})
            # 瞬发法术：每个效果步骤支付1手，步骤间留敌方行动空档。
            actions.append({
                "action_type": "cast",
                "params_schema": {
                    "flow": "效果流程，如“发动杀伐X于目标→发动再生X于自身”；"
                            "含“循环”时由执行器逐轮结算（可选 max_iterations 限制轮数）",
                    "target_ref": target_options,
                    "steps": [{"x": "该步自己的正整数X", "target_ref": "仅“于任意目标”步骤填写",
                               "trigger_spell_choices": "该步的目标发动道纹前反应提交，结构同use_daowen"}],
                    "steps_note": "每条决策对应 flow 按深度优先顺序展开的一个决策槽位"
                                  "（if 的两个分支与循环体各计一条，即使本次不一定走到）；"
                                  "实际只消费走到的槽位，数量不符会被拒绝并报出应有步数",
                    "name": "可选，仅用于日志",
                    "max_iterations": "可选正整数：循环法术最多跑几轮（省略=按规则循环到不能继续）",
                },
                "available": bool(player.dao_wen) and player.is_alive,
                "note": "瞬发法术的每个实际效果步骤各扣1次出手，步骤间及最后一步后留敌方行动空档；"
                        "触发时机与最后空档不额外扣手，下一步付不起即中断，已结算步骤保留；"
                        "不写入角色法术列表。kind=daowen 为单道纹发动，kind=spell 为统一自定义施法"})
        # 协力施法：发起开空位；任意存活角色（双方）逐格填道纹，
        # 每格由填入者花1手；发动时空位＝空白跳过。条件分支用瞬发法术 DSL 句式。
        coop_open = [spell for spell in getattr(self.state, "open_spells", [])
                     if spell.get("status") == "open"]
        coop_actors = [{"ref": ref, "name": entity.name}
                       for ref, entity in refs.items() if entity.is_alive]
        if not coop_open:
            actions.append({
                "action_type": "declare_spell",
                "params_schema": {
                    "actor_ref": coop_actors,
                    "name": "可选，仅用于识别这条协力法术",
                    "slots": "正整数＝N个道纹空位；或槽位模板列表 "
                             "[{kind:'daowen'} 或 {kind:'if', cond:'条件(主语限自身/施法者)', "
                             "then:[槽位…], else:[槽位…]}]",
                    "cast_target_ref": target_options,
                },
                "available": player.is_alive,
                "note": "协力施法·发起：不花出手；每格由填入者花1次出手；"
                        "发动（release_spell）时空位＝空白直接跳过；一名施法者同时只能挂一条"})
        for spell in coop_open:
            from ..handlers.coop_spell import _coop_flat_slots
            flat = _coop_flat_slots(spell.get("slots") or [])
            empty = [index for index in range(len(flat)) if str(index) not in (spell.get("fills") or {})]
            filled_desc = [
                f"槽{i}【{fill['daowen_name']}X={fill['x']}】{fill.get('filled_by_name', '?')}"
                for i, fill in sorted(((int(k), v) for k, v in (spell.get("fills") or {}).items()))
            ]
            actions.append({
                "action_type": "fill_spell",
                "params_schema": {
                    "spell_id": spell["id"], "slot": empty, "actor_ref": coop_actors,
                    "daowen_name": "填入者自己持有的道纹名", "x": "integer≥1",
                    "target_mode": ["target", "self", "caster", "any"],
                    "target_ref": target_options,
                    "extra": "可选对象：该步附加决策（结构同瞬发法术 steps 条目）",
                },
                "available": bool(empty),
                "caster": spell.get("caster_name"),
                "cast_target": spell.get("cast_target_name") or None,
                "filled": filled_desc,
                "note": f"协力法术【{spell['name']}】：往空位填入道纹，填入者花1次出手；"
                        f"剩余空位 {len(empty)}/{len(flat)}；发动前不结算任何效果"})
            actions.append({
                "action_type": "release_spell",
                "params_schema": {"spell_id": spell["id"]},
                "available": bool(spell.get("fills")),
                "caster": spell.get("caster_name"),
                "filled": filled_desc,
                "note": "协力法术【{name}】·发动（仅施法者）：空白格直接跳过；"
                        "发动本身不花出手；步骤间照常留敌方行动空档".format(name=spell.get("name", ""))})
            actions.append({
                "action_type": "cancel_spell",
                "params_schema": {"spell_id": spell["id"]},
                "available": True,
                "caster": spell.get("caster_name"),
                "note": "协力法术【%s】·取消（仅施法者）：已填入的出手不退" % spell.get("name", "")})
        if self.state.resonance_core > 0:
            actions.append({"action_type": "use_resonance", "params_schema": {
                "resonance_type": list(RESONANCE_TYPES),
                "source_daowen": "道纹名", "target_ref": target_options,
            }})
        # E3：可用遗物统一通过 use_relic 暴露（含原消耗品与有耐久遗物）。
        seen_names = set()
        for item in self.state.held_relics(player):
            if (is_pure_passive_relic(item) or getattr(item, "personality", "") == "恐惧"
                    or not can_operate_relic(item, player, player)):
                continue
            if item.name == RESONANCE_CORE_NAME:
                # 残韵核心只经【使用残韵】行动消费，不进 use_relic 清单。
                continue
            custom = custom_resources.get_relic(item.name)
            if custom is not None and custom.spec.get("trigger"):
                continue
            if (custom is None and item.current_uses is None) or self.state.sealed_relics.get(item.name, 0) > 0:
                continue
            if item.is_depleted or not item.enabled or item.affected_by_status(player, "锈蚀"):
                continue
            if item.name in seen_names:
                continue
            seen_names.add(item.name)
            schema: dict[str, Any] = {"name": item.name, "target_ref": target_options}
            entry: dict[str, Any] = {"action_type": "use_relic",
                                     "params_schema": schema,
                                     "uses_remaining": item.current_uses}
            if item.name == "急救箱" and (candidates := aid_status_candidates(player)):
                schema["remove_status"] = list(candidates)
            if item.name == "镇魂铁钉" and item.current_uses >= 2:
                schema["zero_mana"] = "可选布尔值，仅轮回者目标，额外消耗1点耐久使其法力归零"
            if item.name in WING_MODES:
                schema["mode"] = dict(WING_MODES[item.name])
                entry["note"] = "翼类遗物：每次使用选一个 mode，耗 1 点耐久"
            if item.current_uses is not None:
                schema["hit_damages"] = "可选：阴阳逐击分配（非负整数列表，长度X、总和≤X²，X²为离原固定伤害最近的平方数）"
            entry["note"] = "战斗中主动使用占1次出手（翼类立刻传送除外）；只能由持有者发动"
            actions.append(entry)
            # 丢弃遗物：移出持有栏即不再占死者之页页数（不占出手）。
            actions.append({"action_type": "discard_relic",
                            "params_schema": {"name": item.name}})
        plight_options = self.combat.get_plight_evolution_options()
        actions.append({"action_type": "declare_evolution", "available": bool(plight_options),
                        "params_schema": {"monster": "string", "x": "integer", "target_ref": "string(可选，缺省轮回者)"},
                        "plight_monsters": plight_options})
        actor_options = [{"ref": ref, "name": entity.name} for ref, entity in refs.items()
                         if self.state.on_player_side(entity) and entity.is_alive]
        for employee_index, employee in enumerate(self.state.employees):
            if employee.is_alive and not employee.is_deployed and not employee.is_debt_bound:
                actions.append({"action_type": "deploy_employee",
                                "params_schema": {"employee_ref": f"employee:{employee_index}",
                                                  "name": employee.name},
                                "note": "派遣不消耗轮回者出手"})
        blood_pact_cost_targets = [
            {"ref": ref, "name": entity.name}
            for ref, entity in self.combat.blood_pact_targets().items()
        ] if self.combat._has_active_blood_pact(player) else []
        artifact_actions = {
            "教父左轮": ("fire_godfather_revolver", {"target_ref": target_options}),
            "负岳碑": ("declare_fuyuebei_toll", {
                "target_ref": target_options,
                "cost_share_target_ref": blood_pact_cost_targets,
            }),
        }
        for artifact in self.state.artifacts_owned:
            if artifact in artifact_actions:
                action_type, schema = artifact_actions[artifact]
                actions.append({"action_type": action_type, "params_schema": schema})
        trait_actions = {
            "吞骸龙胃": ("devour_monster", {"monster_ref": "enemy:index", "dragon_heart": "name"}),
            "断尾求生": ("declare_tail_sacrifice", {"trait": "owned dragon relic"}),
            "血族尖牙": ("enslave_as_chizu", {
                "target_ref": target_options,
                "cost_share_target_ref": blood_pact_cost_targets}),
            "血食": ("blood_feast", {"target_ref": target_options}),
        }
        for trait in self.state.dragon_traits + self.state.first_embrace_traits:
            if trait in trait_actions:
                action_type, schema = trait_actions[trait]
                actions.append({"action_type": action_type, "params_schema": schema})
        ally_options = [{"ref": ref, "name": entity.name}
                        for ref, entity in refs.items()
                        if self.state.on_player_side(entity) and entity.is_alive
                        and entity is not player and entity.entity_type in ("朋友", "员工")]
        idle_allies = [a for a in ally_options
                       if refs[a["ref"]].actions_used_this_round
                       < self.combat.single_round_action_count(refs[a["ref"]])]
        # 【跳过】不消耗出手，但会结束当前方回合。
        actions.extend([
            {"action_type": "skip",
             "params_schema": {"actor_ref": actor_options},
             "available": bool(player is not None and player.is_alive),
             "note": "跳过：结束你的回合，不消耗出手；保留并跨回合累积未消耗的出手"},
        ])
        actions.extend([
            {"action_type": "choose_diandang_daowen",
             "params_schema": {"daowen_name": list(self.state.pending_diandang_discoveries[0])
                               if self.state.pending_diandang_discoveries else "string"},
             "available": bool(self.state.pending_diandang_discoveries),
             "remaining_groups": len(self.state.pending_diandang_discoveries),
             "note": "领取【典当】发现：从当前组3选1里选1种获得，不消耗出手"},
            {"action_type": "command_ally", "params_schema": {
                "ally_ref": ally_options, "instruction": "语言命令，如：攻击 余烬侍者 / 发动 再生 / 护卫 3",
                "available": bool(ally_options)}},
            {"action_type": "resolve_ally_phases", "params_schema": {
                "actor_ref": ally_options,
                "action": "发动道纹（含【阴阳】）用 use_daowen；"
                          "施法用 cast；用可用遗物用 use_relic；结束该友方回合用 skip",
                "note": "无指令时直接为该友方提交它自己的一个行动（规则正文·战斗行动「友方自主行动」）"},
             "available": bool(idle_allies),
             "note": "驱动一名未出手的[朋友]/[员工]进行它的行动（一次一个，各占该友方自己的出手）"},
        ])
        # 衍生是**局内**的独立 0 出手行动；代价不变。
        # 它不占主动出手、不结束回合，也不因本回合出手用尽而不可用。
        derivative_parents = [name for name in derivative_rules.known_parents()
                              if name in player.dao_wen]
        actions.append({
            "action_type": "derive_daowen",
            "params_schema": {
                "source_daowen": derivative_parents or "需先持有母本道纹（杀伐／聚能／再生／召唤）",
                "recipient": "player（默认）或现存朋友/员工/临时朋友名称或runtime_id",
                "cost": "残韵核心耐久1 + 属性点2",
                "note": "从该母本衍生池随机列出至多3个未持有选项，随后用 "
                        "choose_derivative_daowen 领取、refresh_derivative_choices 刷新；"
                        "每个衍生道纹独立占1张死者之页",
            },
            "available": bool(derivative_parents)
                         and self.state.resonance_core
                         >= derivative_rules.DERIVE_CORE_COST
                         and self.state.attribute_points
                         >= derivative_rules.DERIVE_ATTRIBUTE_COST
                         and len(player.acquired_daowen) < player.daowen_capacity
                         and not getattr(self.state, "pending_derivative_choices", []),
            "note": "局内【衍生】：占0次主动出手、不结束回合；代价残韵核心耐久1＋属性点2。"
                    "刷新选项另付属性点2；领取／刷新／放弃也都不占出手",
        })
        return {"phase": subphase, "round": self.state.current_round,
                "turn_side": self.state.turn_side,
                "ended_turn_sides": sorted(self.combat._ended_turn_sides),
                "spell_window": self._spell_window_payload(), "actions": actions}

    def _non_player_actor_actions(self, actor_ref: str, actor, refs: dict,
                                  target_options: list[dict]) -> list[dict]:
        """非玩家角色（朋友/员工/造物；同样适用于敌方参战者）的可用行动。

        Issue #150 A 项：行动菜单不能按身份写死。这里的规则只有一条——
        **按该实体实际持有的能力生成行动**，与玩家侧同一套资格规则；
        【操纵】只改变选中目标的提交者，不隐藏本人行动菜单。

        保留的领域差异：只有领域规则授权的那部分（例如怪物阶段快照）才另立协议，
        不复写一遍"哪些道纹能发、目标怎么选"。
        """
        actions: list[dict] = []
        for name, instance in actor.dao_wen.items():
                if not actor.can_use_daowen(name):
                    continue
                fixed_x = instance.x_value if instance.x_value > 0 else 1
                # 波及X（固定X）：合法目标不足X时该指令永远无法发动——
                # 与玩家侧同一规则。
                if name in ("波及", "共罪"):
                    wave_candidates = [e for e in refs.values()
                                       if e.is_alive and e is not actor]
                    required_targets = fixed_x
                    if len(wave_candidates) < required_targets:
                        actions.append({"action_type": "use_daowen", "available": False,
                                        "params_schema": {"actor_ref": actor_ref,
                                                          "daowen_name": name, "x": fixed_x},
                                        "reason": f"{name}{fixed_x}需要{required_targets}个目标，"
                                                  f"当前仅{len(wave_candidates)}个存活非自身角色"})
                        continue
                actions.append({"action_type": "use_daowen", "available": True,
                                "params_schema": {"actor_ref": actor_ref, "daowen_name": name,
                                                  "x": fixed_x, "target_ref": target_options,
                                                  "trigger_spell_choices": "complete object",
                                                  **self.combat.daowen_extra_choice_schema(actor,name,refs)}})
        return actions

    def _max_legal_daowen_x(self, actor: Entity, name: str, y: int = 1) -> int:
        """按真实代价口径枚举当前可提交的最大X，不把当前法力直接冒充上限。

        y 为预留双参数第二参数；现行【呼唤】只有X（造物数量），不读取Y。
        【真理】的X=陈述句数：只受实际写出的句子上限约束，
        这里给出一个宽松上限，最终以提交的陈述句数为准。
        """
        if name == "真理":
            return 10
        upper = max(1, actor.current_mana, actor.current_hp, actor.blood_limit,
                    self.state.attribute_points, self.state.fake_attribute_points, 50)
        probe_kwargs={"target":actor}
        if name=="净化":
            # 可混选：以「所有可净化对象中可净化的总层数最多者」为准给出合法上限，
            # 真正的目标与层数分配仍由提交时的 cost_choices 逐项校验。
            best = None
            for target in self.combat._combat_entity_refs().values():
                if not target.is_alive or not self.combat.is_targetable(actor, target):
                    continue
                chosen = [{"type": kind, "layers": 1}
                          for kind in PURIFIABLE_COST_KINDS
                          if purifiable_cost_layers(target, kind) > 0]
                if chosen and (best is None or len(chosen) > len(best[1])):
                    best = (target, chosen)
            if best is None:
                return 0
            probe_kwargs={"target":best[0],"cost_choices":best[1]}
        legal = 0
        for x in range(1, upper + 1):
            try:
                calc = DaoWenEngine.resolve(name, x, y=y, caster=actor,
                                            **({"_state": self.state} if name == "聚能" else {}),
                                            **probe_kwargs)
            except Exception:
                continue
            ctype = calc.get("cost_type")
            # 【聚能】以X次出手为代价；候选上限不能超过当前剩余出手。
            action_cost = int(calc.get("action_cost", 0) or 0)
            if action_cost > max(0, self._action_budget_of(actor)
                                 - actor.actions_used_this_round):
                continue
            if ctype == "消耗" and calc.get("cost", 0) > actor.current_mana:
                continue
            # 2026-10-13：失忆类代价按持有道纹种数封顶（use_daowen 预检同口径）。
            # 此前 schema 对【点金】X 不设上限、会对【典当】给出永远付不起的X。
            if ctype == "失忆" and calc.get("cost", 0) > len(actor.dao_wen):
                continue
            if ctype in set(self.combat.SHAREABLE_RESOURCE_TYPES) | {"枯竭", "异变"}:
                amount = {
                    "生命": calc.get("cost_hp", calc.get("cost", 0)),
                    "血限": calc.get("cost_blood_limit", calc.get("cost", 0)),
                    "枯竭": calc.get("cost_mana_limit", calc.get("cost", 0)),
                    "法限": calc.get("cost_mana_cap", calc.get("cost", 0)),
                    "异变": calc.get("cost_mutation", calc.get("cost", 0)),
                    "属性点": calc.get("cost_attribute_points", calc.get("cost", 0) or 0),
                    "假属性点": calc.get("cost_fake_attribute_points", calc.get("cost", 0) or 0),
                    "法力": calc.get("cost", 0) or 0,
                }[ctype]
                candidate_refs = [""]
                if self.combat._has_active_blood_pact(actor):
                    candidate_refs.extend(self.combat.blood_pact_targets(actor))
                payable = False
                for share_ref in candidate_refs:
                    try:
                        self.combat.validate_numeric_cost(actor, ctype, amount, share_ref)
                    except ValueError:
                        continue
                    payable = True
                    break
                if not payable:
                    continue
            # 强化是法力＋生命的复合支付；只看法力会给出实际付不起的X。
            if calc.get("cost_hp", 0) and ctype != "生命":
                try:
                    self.combat.validate_numeric_cost(actor, "生命", int(calc["cost_hp"]))
                except ValueError:
                    continue
            legal = x
        # 波及X：X还不得超过合法目标数（全部存活非自身角色）——否则schema会给出
        # 永远无法发动的X。
        if name in ("波及", "共罪"):
            candidates = [e for e in self.combat._combat_entity_refs().values()
                          if e.is_alive and e is not actor]
            legal = min(legal, len(candidates)) if name == "波及" else (legal if len(candidates) >= 2 else 0)
        if legal == 0:
            # 全员透支（B1）：属性点池不足以付最小 X 时仍列出 X=1，执行时须以
            # attribute_point_choices 逐点选扣面板/记负债；列出的上限仍按池口径，
            # 不因透支放宽（避免 schema 给出永远付不起的巨大 X）。
            try:
                probe = DaoWenEngine.resolve(name, 1, y=y, caster=actor,
                                             **({"_state": self.state} if name == "聚能" else {}),
                                             **probe_kwargs)
                if probe.get("cost_type") == "属性点":
                    legal = 1
            except Exception:
                pass
        return legal

    def _get_battle_end_actions(self) -> dict:
        round_end_schema = {}
        player = self.state.player
        if (player and self.state._relic_active(player, "血族血脉")
                and self.combat._has_active_blood_pact(player)
                and not self.combat._blood_pact_group(player)
                and player.damage_dealt_this_round <= 0):
            round_end_schema["blood_lineage_cost_share_target_ref"] = [
                {"ref": ref, "name": entity.name}
                for ref, entity in self.combat.blood_pact_targets().items()
            ]
        global_spells_end = self.combat.prepare_global_trigger_spells(TriggerTiming.ROUND_END.value)
        if (global_spells_end
                and self.combat.has_manual_global_trigger_spells(TriggerTiming.ROUND_END.value)):
            round_end_schema["spell_choices"] = {
                "_instruction": "存在【回终】全局法术候选，须逐一显式提交use/steps（循环法术可另附 max_iterations）",
                "candidates": global_spells_end,
            }
        # §6【长明芯】：场上有生效中的长明芯持有者时，允许指挥者指定[回终]自动阴阳的目标。
        cmx_holders = [e for e in self.combat._relic_holders("长明芯")
                       if getattr(e, "is_alive", False)]
        if cmx_holders:
            round_end_schema["changmingxin_targets"] = {
                "_instruction": "长明芯[回终]自动发动【阴阳X】（X＝法限，受当前法力封顶）；"
                                "缺省随机敌方。需要指定时按持有者提交 {持有者ref: 目标ref}",
                "holders": [{"ref": str(e.runtime_id), "name": e.name,
                             "x": min(int(e.mana_limit), int(e.current_mana))}
                            for e in cmx_holders],
                "targets": [{"ref": str(t.runtime_id), "name": t.name}
                            for t in self.combat._combat_entity_refs().values()
                            if getattr(t, "is_alive", False)],
            }
        actions = [{"action_type": "round_end", "params_schema": round_end_schema}]
        if self.state.battle_won():
            battle_end_schema: dict[str, Any] = {}
            global_spells_battle_end = self.combat.prepare_global_trigger_spells(TriggerTiming.BATTLE_END.value)
            if global_spells_battle_end:
                battle_end_schema["spell_choices"] = {
                    "_instruction": "存在【战终】全局法术候选，须逐一显式提交use/steps（循环法术可另附 max_iterations）",
                    "candidates": global_spells_battle_end,
                }
            actions.append({"action_type": "battle_end", "params_schema": battle_end_schema})
        return {"phase": CombatSubphase.AWAIT_ROUND_END.value, "actions": actions}

    def _get_dead_duel_actions(self) -> dict:
        return {"phase": "最终死斗", "actions": self._get_combat_actions().get("actions", []),
                "note": "必须遵守turn_side和战斗子阶段"}

    # ==================== 核心行动接口 ====================

    _COMBAT_ONLY_ACTIONS = {
        "cast", "rest", "skip",
        "deploy_employee", "lianxin_in_battle", "declare_evolution",
        "prepare_monster_phase", "resolve_monster_phase", "monster_phase",
        "round_start", "round_end",
        "use_black_card", "use_crime_vault",
        "fire_godfather_revolver", "select_shared_dragon_heart", "declare_fuyuebei_toll",
        "devour_monster", "declare_tail_sacrifice",
        "enslave_as_chizu", "blood_feast",
        "command_ally", "resolve_ally_phases",
    }

    _PRIORITY_GATED_ACTIONS = {
        "use_daowen", "cast", "use_relic", "use_resonance", "activate_resource",
        "rest", "skip", "deploy_employee", "define_spell",
        "command_ally", "resolve_ally_phases",
    }

    def _bound_action_actor(self, action_type: str, params: dict) -> Optional[Entity]:
        """定位一次主动行动的执行者。"""
        refs = self.combat._combat_entity_refs()
        actor_ref = params.get("actor_ref")
        if actor_ref:
            return refs.get(actor_ref)
        if self.combat.queue_active():
            # 单人排队：朋友／员工的出手轮到本人才能用；护卫指令无消耗，仍算轮回者的。
            if action_type == "resolve_ally_phases":
                return None          # 处理器只让当前队首的友方行动
            if action_type == "command_ally" and not str(
                    params.get("instruction", "")).strip().startswith(self._ALLY_GUARD_VERBS):
                return refs.get(str(params.get("ally_ref") or ""))
        if action_type == "activate_resource":
            recipient_ref = (params.get("owner_ref") or params.get("recipient_ref")
                             or params.get("actor_ref") or "")
            return self._resolve_custom_resource_recipient(str(recipient_ref))
        if action_type in {"use_daowen", "cast"} and params.get("actor"):
            matches = [entity for entity in refs.values()
                       if entity.name == params.get("actor")]
            if len(matches) == 1:
                return matches[0]
        return self.state.player
