"""开局与局外行动：初始属性/残韵/地区/初始道纹、赎罪、战前小动作、医生升级、属性点赎回。

2026-11-03 从 `engine/api.py` **原样搬出**（只搬位置，不改逻辑），作为
`GameEngine` 的 mixin 挂回；`@ACTION_REGISTRY.action(...)` 声明归属，
`_dispatch_action` 查表即命中。
"""
from __future__ import annotations

import math

from ..death_pages import restore_soul
from ..effect_context import make_context
from ..models import Entity
from .setup import (handle_setup_attributes, handle_setup_choose_region,
                    handle_setup_choose_resonance)

from ..action_registry import ACTION_REGISTRY


class OpeningHandlersMixin:
    """宿主类：`GameEngine`。"""

    @ACTION_REGISTRY.action("setup_attributes", group="opening")
    def _action_setup_attributes(self, params: dict) -> dict:
        result = handle_setup_attributes(self, params)
        if result.get("success"):
            restore_soul(self.state, self.state.player)
        return result

    @ACTION_REGISTRY.action("setup_choose_region", group="opening")
    def _action_setup_choose_region(self, params: dict) -> dict:
        return handle_setup_choose_region(self, params)

    @ACTION_REGISTRY.action("setup_choose_resonance", group="opening")
    def _action_setup_choose_resonance(self, params: dict) -> dict:
        return handle_setup_choose_resonance(self, params)

    @ACTION_REGISTRY.action("resolve_redemption", group="opening")
    def _action_resolve_redemption(self, params: dict) -> dict:
        """救赎：接纳昏迷微光者为员工（待命，需派遣+战终工资；夺书对他们同样开放），或当场【终结】。

        【终结】：救赎不是免费收获——把昏迷
        的微光者当场终结，效果等同击杀：它被还原为一次正常[命零]，[战终]按与普通击杀
        完全相同的公式（败者 20% 属性点，面板折算向上取整）产出[属性点]，不再落入
        「永久离场不产属性点」的分类。
        """
        pending = self.state.pending_redemption
        if not pending:
            return {"success": False, "error": "当前没有待结算的救赎"}
        monster = self.state.entity_by_runtime_id(pending.get("runtime_id"))
        if (monster is None or monster.current_hp <= 0 or not monster.is_departed
                or monster.departure_reason != "救赎" or not getattr(monster, "_redeemed", False)):
            self.state.pending_redemption = {}
            rechecked = self.combat.recheck_redemption_candidates()
            return {"success": True, "action": "救赎·取消",
                    "result": {"monster": pending.get("name"), "rechecked_events": rechecked}}
        option = params.get("option")
        if option in (1, "1", "接纳"):
            name = params.get("name", "")
            if not isinstance(name, str) or not name.strip():
                return {"success": False, "error": "接纳时必须自定义员工名字"}
            name = name.strip()
            existing = set()
            if self.state.player:
                existing.add(self.state.player.name)
            for group in (self.state.friends, self.state.employees, self.state.temp_friends):
                existing.update(entity.name for entity in group)
            existing.update(entity.name for entity in self.state.enemies if entity.is_alive)
            if name in existing:
                return {"success": False, "error": f"名字【{name}】已被占用，请换一个"}
            # 「面板=原怪物面板/2（满血）」：血限与法限都取一半（向上取整、与血限同口径），
            # 当前值=上限。旧快照可能没有 mana_limit 键，按 0 兜底。
            _mana_half = math.ceil(int(pending.get("mana_limit", 0) or 0) / 2)
            employee = Entity(
                name=name,
                entity_type="员工",
                blood_limit=math.ceil(pending["blood_limit"] / 2),
                current_hp=math.ceil(pending["blood_limit"] / 2),
                mana_limit=_mana_half,
                current_mana=_mana_half,
                is_deployed=False,
            )
            # 救赎回来的是微光者：先天件按微光者换回（失去偏爱、得到残韵核心）。
            from ..models import swap_innate_relics
            from ..rules_source import special_events
            swap_innate_relics(employee, special_events.by_id("jiu_shu")["redeemed_race"])
            self.state.employees.append(employee)
            self.state.pending_redemption = {}
            rechecked = self.combat.recheck_redemption_candidates()
            return {
                "success": True,
                "action": "救赎·接纳",
                "result": {"employee": employee.to_dict(), "from": pending["name"],
                           "rechecked_events": rechecked},
            }
        if option in (2, "2", "终结"):
            self.state.pending_redemption = {}
            # 还原为一次正常命零：清掉【离场】标记，让[战终]走普通击杀的奖励管线
            # （奖励公式与结算时点都由 battle_end 统一负责，引擎内只有一处口径）。
            monster.is_alive = False
            monster.is_departed = False
            monster.departure_reason = ""
            monster.removed_without_kill = False
            monster._redeemed = False
            monster._leave_ctx = None
            monster._death_ctx = make_context(
                timing=self.state.combat_subphase or self.state.phase,
                source="终结", source_type="system", target=monster,
                mechanic="death", subtype="redemption_finish",
                tags={"death", "redemption"},
            ).to_dict()
            # 终结等同击杀：当场给终结者（玩家）产点。
            self.combat._grant_kill_reward(monster, self.state.player)
            rechecked = self.combat.recheck_redemption_candidates()
            return {"success": True, "action": "救赎·终结",
                    "result": {"monster": monster.name, "rechecked_events": rechecked,
                               "note": "昏迷的微光者被当场终结，等同击杀，属性点于[战终]按命零奖励结算",
                               "battle_start_blood_limit": monster.battle_start_blood_limit,
                               "dao_wen_count": len(monster.dao_wen)}}
        return {"success": False, "error": "option必须是1/接纳或2/终结"}

    # ==================== 局外行动 ====================

    @ACTION_REGISTRY.action("pre_battle_action", group="opening")
    def _action_pre_battle(self, params: dict) -> dict:
        """局外行动入口。开放世界中，耗时行动先推进世界，再结算收益。"""
        if getattr(self.state, "world_state", {}):
            return self._action_timed_world_pre_battle(params)
        return self._execute_pre_battle_immediate(params, world_mode=False)

    @ACTION_REGISTRY.action("redeem_attribute_points", group="opening")
    def _action_redeem_attribute_points(self, params: dict) -> dict:
        """自由动作：把存下的属性点兑换为血限或法限（不耗精力、不耗属性点）。

        兑换会按新法限补满当前法力，因此仅限局外进行。
        """
        if self.state.phase != "pre_battle":
            return {"success": False,
                    "error": "属性点只能在局外兑换（兑换法限会连带补满当前法力）"}
        allocations = params.get("allocations")
        if not isinstance(allocations, dict):
            return {"success": False,
                    "error": "请用 allocations 指定兑换："
                             "{'blood_points': 非负整数, 'mana_points': 偶数}",
                    "attribute_points": self.state.attribute_points}
        return self._redeem_attribute_points(allocations, target=params.get("target", "player"))

    @ACTION_REGISTRY.action("redeem_fake_attribute_points", group="opening")
    def _action_redeem_fake_attribute_points(self, params: dict) -> dict:
        """自由动作：把假属性点加到面板（局外/战斗随时，不占出手）。

        阶段门禁在 `_phase_error` 放行 pre_battle/in_combat；这里只校验提交形状。
        加入面板的量记台账，战终撤销并同步下压当前值（见 _redeem_fake_attribute_points）。
        """
        allocations = params.get("allocations")
        if not isinstance(allocations, dict):
            return {"success": False,
                    "error": "请用 allocations 指定兑换："
                             "{'blood_points': 非负整数, 'mana_points': 偶数}",
                    "fake_attribute_points": int(getattr(self.state, "fake_attribute_points", 0) or 0)}
        return self._redeem_fake_attribute_points(allocations, target=params.get("target", "player"))
