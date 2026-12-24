"""遗物与消耗品行动：使用消耗品、启用/切换遗物、发现与放弃发现。

2026-11-03 从 `engine/api.py` **原样搬出**（只搬位置，不改逻辑），作为
`GameEngine` 的 mixin 挂回；`@ACTION_REGISTRY.action(...)` 声明归属，
`_dispatch_action` 查表即命中。
"""
from __future__ import annotations

import uuid

from .. import custom_resources
from ..events import TWISTED_TOOL_LIBRARY
from ..models import (Consumable, DaoWen, DaoWenInstance, Entity, Relic,
                      RESONANCE_CORE_NAME, RESONANCE_CORE_MAX_USES, can_operate_relic,
                      is_pure_passive_relic, held_relic_entries_for)

from ..action_registry import ACTION_REGISTRY
from ..consumables import WING_MODE_FLEE
from ..enums import GamePhase


class ItemHandlersMixin:
    """宿主类：`GameEngine`。"""

    @ACTION_REGISTRY.action("use_relic", group="items")
    def _action_use_relic(self, params: dict) -> dict:
        """使用遗物（原消耗品/可使用遗物；战斗中主动使用占 1 次出手，
        血翼/烬翼「立刻传送」例外不占出手、只耗耐久）。

        E3：消耗品/法器并入遗物后，主动使用统一走 use_relic。
        兼容旧存档/旧调用：consume_item 仍可分发到此处理器。

        持有者限定（B3）：使用者由 ``actor_ref`` 决定，不再硬编码玩家，
        但只能由**持有者本人**发动自己携带的遗物——他人持有同名遗物时
        不能代为使用。
        """
        item_user = self.state.player
        actor_ref = str(params.get("actor_ref") or "")
        if actor_ref and actor_ref != "player:0":
            found = self.combat._combat_entity_refs().get(actor_ref)
            if found is None:
                return {"success": False, "error": f"actor_ref不是当前参战单位：{actor_ref}"}
            item_user = found
        return self._use_held_relic(params, item_user)

    def _use_held_relic(self, params, item_user):
        item_name = params.get("name", "")
        if item_name == RESONANCE_CORE_NAME:
            # 残韵核心只经【使用残韵】行动消费，不是可手动使用的遗物。
            return {"success": False,
                    "error": "残韵核心请通过【使用残韵】行动使用，不能作为普通遗物使用"}
        custom = custom_resources.get_relic(item_name)
        matches = [(it, h) for it, h in held_relic_entries_for(self.state, item_user)
                   if it.name == item_name]
        item = next((entry for entry in self.state.held_relics(item_user, durable=custom is None)
                     if entry.name == item_name and not entry.is_depleted and entry.enabled
                     and can_operate_relic(entry, item_user, item_user)), None)
        if item is None or (item_user is self.state.player and self.state.sealed_relics.get(item_name, 0) > 0):
            for _it, _h in matches:
                if not can_operate_relic(_it, item_user, _h):
                    return {"success": False, "error": self._manual_relic_block_reason(_it, item_user, _h)}
            for _it, _h in matches:
                if getattr(_it, "personality", "") == "恐惧":
                    return {"success": False, "error": self._manual_relic_block_reason(_it, item_user, _h)}
            for _it, _h in matches:
                if is_pure_passive_relic(_it):
                    return {"success": False, "error": self._manual_relic_block_reason(_it, item_user, _h)}
            # 持有者限定：同名遗物在他人栏中时明确拒绝，不报“不存在”。
            try:
                _refs = self.combat._combat_entity_refs()
                _others = {id(e): e for e in _refs.values()}
            except Exception:
                _others = {}
            for _other in _others.values():
                if _other is item_user:
                    continue
                if any(_it.name == item_name
                       for _it, _h in held_relic_entries_for(self.state, _other)):
                    return {"success": False,
                            "error": f"遗物【{item_name}】只能由持有者发动，{item_user.name}并未持有它"}
            return {"success": False, "error": f"找不到可用遗物: {item_name}"}
        _holder = next((h for it, h in matches if it is item), item_user)
        if _holder is not item_user:
            return {"success": False,
                    "error": f"遗物【{item.name}】只能由持有者{_holder.name}发动"}
        _reason = self._manual_relic_block_reason(item, item_user, _holder)
        if _reason:
            return {"success": False, "error": _reason}

        # B3：战斗中主动使用遗物占 1 次出手（先校验后扣账；结算失败退还）。
        # 例外：血翼/烬翼「立刻传送」不消耗出手（只耗耐久）。战外使用不占出手。
        # 自定义遗物按其声明的 costs_action 自行扣账（use_active_relic 内），
        # handler 不重复扣账。
        _in_combat = getattr(self.state, "phase", "") == GamePhase.IN_COMBAT.value
        _free_action = (item.name in ("血翼", "烬翼")
                        and str(params.get("mode") or "") == WING_MODE_FLEE)
        _spend_action = bool(_in_combat and not _free_action and custom is None)
        _charged = 0
        if _spend_action:
            _err = self.combat.validate_action_budget(
                item_user, 1, action_label=f"使用遗物【{item.name}】",
                action_type="relic")
            if _err:
                return _err
            _err = self.combat.consume_action_budget(
                item_user, 1, action_label=f"使用遗物【{item.name}】",
                action_type="relic")
            if _err:
                return _err
            _charged = 1 + max(0, int(getattr(item_user, "action_cost_penalty", 0) or 0))

        try:
            target_count = 0
            if item.name not in {"破障晶", "定命丸"}:
                targets = params.get("targets")
                if isinstance(targets, list) and targets:
                    target_count = len(targets)
                elif params.get("target_ref"):
                    target_count = 1
                if custom is not None:
                    # 公共选择契约：自定义遗物按效果声明展开目标（self 缺省、
                    # all_*/random_* 扩张），计划数必须不小于实际选中数。
                    target_count = max(
                        target_count,
                        self._custom_relic_expected_selections(custom, item, params, item_user))
            selections = self.combat.plan_selections(item_user, target_count, params)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        selection_sequence = (self.combat.current_selection_sequence(item_user)
                              or self.combat.begin_selection_sequence(
                                  item_user, source=f"relic:{item.name}"))
        selection_start = len(selection_sequence.results)
        with self.combat.selection_scope(selection_sequence):
            result = self._resolve_active_relic(item, params, item_user)
        if _charged and not result.get("success"):
            # 结算未成交（参数/目标非法等在扣耐久前拒绝）→ 退还出手。
            item_user.actions_used_this_round = max(
                0, item_user.actions_used_this_round - _charged)
        elif _charged:
            if isinstance(result.get("result"), dict):
                result["result"].setdefault("action_cost", _charged)
            result.setdefault("action_cost", _charged)
        action_results = selection_sequence.results[selection_start:]
        actual_selection_count = sum(
            bool(event.get("selection_occurred")) for event in action_results)
        if result.get("success") and actual_selection_count:
            self.combat.commit_actual_selections(
                item_user, selections, actual_selection_count)
        if action_results:
            payload = [dict(event) for event in action_results]
            if isinstance(result.get("result"), dict):
                result["result"].setdefault("selection_results", payload)
            else:
                result.setdefault("selection_results", payload)
        return result

    @ACTION_REGISTRY.action("discard_relic", group="items")
    def _action_discard_relic(self, params: dict) -> dict:
        """丢弃自己持有的一件遗物（B3）：移出持有栏即不再占死者之页页数。

        不消耗出手（栏位管理）；只能由持有者本人丢弃自己栏中的遗物，
        【偏执】遗物仍只有绑定主人可操作。残韵核心不可丢弃（经【使用残韵】消费）。
        """
        item_name = params.get("name", "")
        if item_name == RESONANCE_CORE_NAME:
            return {"success": False,
                    "error": "残韵核心不可丢弃，只能经【使用残韵】行动消费"}
        item_user = self.state.player
        actor_ref = str(params.get("actor_ref") or "")
        if actor_ref and actor_ref != "player:0":
            found = self.combat._combat_entity_refs().get(actor_ref)
            if found is None:
                return {"success": False, "error": f"actor_ref不是当前参战单位：{actor_ref}"}
            item_user = found
        matches = [(it, h) for it, h in held_relic_entries_for(self.state, item_user)
                   if it.name == item_name]
        if not matches:
            return {"success": False,
                    "error": f"{item_user.name}并未持有遗物【{item_name}】，无法丢弃"}
        item, holder = matches[0]
        if holder is not item_user:
            return {"success": False,
                    "error": f"遗物【{item_name}】只能由持有者{holder.name}丢弃"}
        if not can_operate_relic(item, item_user, holder):
            return {"success": False,
                    "error": f"【偏执】遗物「{item_name}」无论何处只有绑定主人可以控制，不能丢弃它"}
        self.state.discard_held_relic(item_user, item)
        # M2：丢弃的遗物落地为世界遗物地点，可被拾取（无世界时仅移出持有栏）。
        landed_pos = self._land_discarded_relic(item_user, item)
        result = {"name": item_name, "holder": holder.name,
                  "note": "已移出持有栏，不再占用死者之页页数"}
        if landed_pos is not None:
            result["landed_position"] = list(landed_pos)
            result["note"] += "；遗物已落地于世界地图，可被拾取"
        return {"success": True,
                "action": f"丢弃遗物【{item_name}】",
                "result": result}

    def _land_discarded_relic(self, owner, item):
        """把丢弃（discard_relic 行动）的遗物写为世界地图上的真实遗物地点。

        落点为持有者的世界角色所在格；该格已有特殊地点时向外搜索最近的
        可通行空格（add_location 保证一格一个特殊地点）。无世界/无角色
        位置时返回 None（遗物仅移出持有栏）。携带性格/偏执绑定/耐久，
        拾取时由 _resolve_world_relic_pickups 恢复——偏执遗物落地后
        仍只认原主（can_operate_relic 门禁不变）。
        """
        if not getattr(self.state, "world_state", None):
            return None
        try:
            world = self._world_from_state()
        except Exception:
            return None
        actor = world.actors.get(getattr(owner, "runtime_id", "") or "")
        if actor is None or not actor.alive:
            return None
        origin = actor.position
        target = None
        # 按曼哈顿距离由近到远搜索空格（半径上限 8 足以覆盖拥挤城区）。
        for radius in range(0, 9):
            ring = [(origin[0] + dx, origin[1] + dy)
                    for dx in range(-radius, radius + 1)
                    for dy in range(-radius, radius + 1)
                    if max(abs(dx), abs(dy)) == radius]
            for pos in ring:
                if (world.map.is_passable(pos)
                        and world.map.location_at(pos) is None):
                    target = pos
                    break
            if target is not None:
                break
        if target is None:
            return None
        location = {
            "kind": "relic",
            "relic_name": item.name,
            "relic_effect": item.effect or "",
            "relic_tags": list(getattr(item, "tags", None) or []),
            "relic_personality": getattr(item, "personality", "") or "",
            "relic_paranoia_owner_id": getattr(item, "paranoia_owner_id", None),
            "relic_personality_battles": int(getattr(item, "personality_battles", 0) or 0),
            "relic_current_uses": getattr(item, "current_uses", None),
            "relic_max_uses": getattr(item, "max_uses", None),
            "discarded_by": getattr(owner, "runtime_id", ""),
        }
        location_id = f"discard:{getattr(owner, 'runtime_id', 'x')}:{uuid.uuid4().hex[:8]}"
        try:
            world.map.add_location(location_id, {"x": target[0], "y": target[1], **location})
        except ValueError:
            return None
        self.state.world_state = world.to_dict()
        return target

    def _custom_relic_expected_selections(self, custom, item, params, item_user) -> int:
        """自定义遗物的预期选中数（见 custom_resources.expected_selection_count）。

        声明构建失败时返回 0，保持原按参数计数；执行层会以同样原因拒绝，
        不在这里改变错误时机。
        """
        try:
            refs = self.combat._combat_entity_refs()
            target_ref = params.get("target_ref", "")
            target = refs.get(target_ref) if target_ref else item_user
            if target_ref and target is None:
                return 0
            effects = custom_resources.relic_effects(
                custom, combat=self.combat, item=item, params=params,
                actor=item_user, target=target)
            return custom_resources.expected_selection_count(
                effects, combat=self.combat, actor=item_user, target=target)
        except Exception:
            return 0

    @staticmethod
    def _manual_relic_block_reason(item, item_user, holder=None) -> str:
        if item is None:
            return ""
        holder = item_user if holder is None else holder
        if not can_operate_relic(item, item_user, holder):
            return f"【偏执】遗物「{item.name}」无论何处只有绑定主人可以控制，不能操作它"
        if getattr(item, "personality", "") == "恐惧":
            return f"遗物「{item.name}」性格为【恐惧】，恐惧性格遗物不可手动使用"
        if is_pure_passive_relic(item):
            if item.name == "万钧印":
                return "万钧印在受到攻击时自动触发，不可主动使用"
            return f"遗物「{item.name}」是被动触发型纯被动遗物，满足条件时会自动触发，不可手动使用"
        return ""

    def _resolve_active_relic(self, item, params, item_user):
        _reason = self._manual_relic_block_reason(item, item_user, item_user)
        if _reason:
            return {"success": False, "error": _reason}
        if item.name == "万钧印":
            return {"success": False, "error": "万钧印在受到攻击时自动触发，不可主动使用"}

        # 【锈蚀】（2026-11-08）：生效中无法使用消耗品；拒绝在扣耐久之前。
        if item.affected_by_status(item_user, "锈蚀"):
            return {"success": False, "error": "【锈蚀】生效中：无法使用遗物"}

        # 【百炼】（2026-11-08）：本次使用消耗品的效果数值翻倍——在真实
        # 结算窗口内挂倍率标记，回复/伤害的统一入口据此放大（窗口同步执行，
        # 不会串到道纹等其他结算）。
        if item.affected_by_status(item_user, "百炼"):
            self.state._consumable_effect_multiplier = 2
            try:
                if item.merged_sources:
                    return self._use_merged_relic(item, params, actor=item_user)
                return self._use_relic_effect(item, params, actor=item_user)
            finally:
                self.state._consumable_effect_multiplier = 1

        # 【改造】合成的条目：逐条结算被并入的原始效果，最后只扣它自己的1点耐久。
        if item.merged_sources:
            return self._use_merged_relic(item, params, actor=item_user)

        return self._use_relic_effect(item, params, actor=item_user)

    @ACTION_REGISTRY.action("choose_discovered_relic", group="items")
    def _action_choose_discovered_relic(self, params: dict) -> dict:
        choice = params.get("relic_name", "")
        choices = self.state.pending_relic_choices
        if not choices:
            return {"success": False, "error": "当前没有待选择的遗物发现"}
        if choice not in choices:
            return {"success": False, "error": "只能选择本次发现列出的遗物", "choices": list(choices)}
        relic = next((r for r in self.state.relics_pool if r.name == choice), None)
        if relic is None:
            return {"success": False, "error": f"遗物池中不存在【{choice}】"}
        # 2026-10-27：四类资源共用死者之页；替换保留，获得由事务层统一校验。
        player = self.state.player
        replace_name = (params.get("replace") or "").strip()
        replaced = None
        if replace_name:
            replaced = next((r for r in self.state.relics if r.name == replace_name), None)
            if replaced is None:
                return {"success": False,
                        "error": f"未持有【{replace_name}】，无法用它替换",
                        "owned": sorted({r.name for r in self.state.relics})}
        if replaced is not None:
            self.state.relics.remove(replaced)
        self.state.relics_pool.remove(relic)
        self.state.relics.append(relic)
        source = self.state.pending_relic_source
        self.state.note_relic_gained(relic, initial=(source == "开局发现"), holder=player)
        self.state.pending_relic_choices = []
        self.state.pending_relic_source = ""
        next_round: dict = {}
        if source == "交易":
            # 【交易】发现的遗物只在本场战斗内有效：打标，战终统一移除。
            if "本场" not in relic.tags:
                relic.tags.append("本场")
            rounds_left = int(getattr(self.state, "pending_relic_discovery_rounds", 0) or 0)
            if rounds_left > 0:
                self.state.pending_relic_discovery_rounds = rounds_left - 1
                offer = self._offer_relic_discovery("交易")
                if offer.get("success"):
                    next_round = {"choices": offer["choices"],
                                  "remaining": self.state.pending_relic_discovery_rounds}
        result: dict = {
            "success": True,
            "action": "选择发现遗物",
            "result": {"relic": choice, "source": source, "enabled": relic.enabled,
                       **({"replaced": replaced.name} if replaced is not None else {})},
        }
        if next_round:
            result["result"].update(next_round)
            result["note"] = "交易仍在发现中：继续从当前候选里选择。"
        # 2026-12-21 用户裁定：开局取消后天初始道纹 3 选 1，出生只自带【阴阳】，
        # 选完开局遗物后照常获得 1 件 3/3 耐久的【残韵核心】（存于 state.relics）。
        if source == "开局发现" and self.state.player is not None:
            if self.state.resonance_core <= 0:
                self.state.resonance_core = RESONANCE_CORE_MAX_USES
            result["result"]["resonance_core"] = self.state.resonance_core
            result["next_actions"] = ["setup_choose_region"]
            result["note"] = "开局遗物已选择，残韵核心（3/3）已发放；角色道纹为出生自带的【阴阳】，可选择副本。"
        return result

    @ACTION_REGISTRY.action("discard_discovered_relic", group="items")
    def _action_discard_discovered_relic(self, params: dict) -> dict:
        """放弃本次遗物发现（③）。

        【承载上限】之后，「必须先选1件」的强制发现可能撞上额度已满：选择被拒、
        其他动作又被门禁拦住，形成无法推进的死局。本动作清空待选列表、不取任何遗物，
        是那条门禁下唯一的脱困出口（另一条是选择时带 replace 换掉一件）。
        """
        choices = list(self.state.pending_relic_choices)
        if not choices:
            return {"success": False, "error": "当前没有待选择的遗物发现"}
        source = self.state.pending_relic_source
        self.state.pending_relic_choices = []
        self.state.pending_relic_source = ""
        next_round: dict = {}
        # 旧档没有该字段：一律按 0 读。
        rounds_left = int(getattr(self.state, "pending_relic_discovery_rounds", 0) or 0)
        if rounds_left > 0:
            # 【交易】放弃本次候选也占一轮：剩余轮数照常推进。
            self.state.pending_relic_discovery_rounds = rounds_left - 1
            offer = self._offer_relic_discovery(source or "交易")
            if offer.get("success"):
                next_round = {"choices": offer["choices"],
                              "remaining": self.state.pending_relic_discovery_rounds}
        return {"success": True, "action": "放弃发现遗物",
                "result": {"discarded_choices": choices, "source": source,
                           "note": "本次发现不取任何遗物，待选列表已清空"}}

    @ACTION_REGISTRY.action("choose_discovered_item", group="items")
    def _action_choose_discovered_item(self, params: dict) -> dict:
        """E3 兼容：原“消耗品发现”统一为可用遗物发现；动作名保留为旧存档/旧调用别名。"""
        choice = params.get("item_name", "")
        if not self.state.pending_item_choices:
            return {"success": False, "error": "当前没有待选择的遗物发现"}
        if choice not in self.state.pending_item_choices:
            return {"success": False, "error": "只能选择本次发现列出的遗物",
                    "choices": list(self.state.pending_item_choices)}
        # 2026-11-02【锻造】实装：候选池扩到全部固定规格消耗品
        # （扭曲都市工具库 + 事件消耗品），两者规格都是既有登记，不接受自定义物品。
        from ..events import EVENT_CONSUMABLES
        spec_pool = {**TWISTED_TOOL_LIBRARY, **EVENT_CONSUMABLES}
        if choice not in spec_pool:
            return {"success": False, "error": f"未知工具: {choice}"}
        durability, effect = spec_pool[choice]
        # 【锻造】发现：耐久按本次 X 覆盖（上限取 max(基准上限, X)），其余发现走原规格。
        forge_uses = int(getattr(self.state, "pending_item_bonus_uses", 0) or 0)
        if forge_uses:
            current_uses = forge_uses
            max_uses = max(int(durability), forge_uses)
        else:
            current_uses = max_uses = int(durability)
        self.state.consumables.append(Consumable(
            name=choice, effect=effect, current_uses=current_uses, max_uses=max_uses,
        ))
        source = self.state.pending_item_source
        self.state.pending_item_choices = []
        self.state.pending_item_source = ""
        self.state.pending_item_bonus_uses = 0
        return {"success": True, "action": "选择发现遗物",
                "result": {"item": choice, "durability": current_uses,
                           "max_durability": max_uses, "source": source}}

    @ACTION_REGISTRY.action("discard_discovered_item", group="items")
    def _action_discard_discovered_item(self, params: dict) -> dict:
        """放弃本次可用遗物发现（与 discard_discovered_relic 对称的出口；E3 兼容动作名）。

        死者之页承载不足时「选择」会被事务拒掉，而「必须先选 1 件」的门禁又拦住
        其他一切动作——没有这个出口就是死局。发现不等于必须拿走。
        """
        choices = list(self.state.pending_item_choices)
        if not choices:
            return {"success": False, "error": "当前没有待选择的遗物发现"}
        source = self.state.pending_item_source
        self.state.pending_item_choices = []
        self.state.pending_item_source = ""
        self.state.pending_item_bonus_uses = 0
        return {"success": True, "action": "放弃发现遗物",
                "result": {"discarded_choices": choices, "source": source,
                           "note": "本次发现不取任何遗物，待选列表已清空"}}
