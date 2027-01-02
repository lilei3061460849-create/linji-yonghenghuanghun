"""道纹与法术类行动：发动道纹、施法、定义/废弃法术、残韵、点档道纹、炼心。

2026-11-03 从 `engine/api.py` **原样搬出**（只搬位置，不改逻辑），作为
`GameEngine` 的 mixin 挂回；`@ACTION_REGISTRY.action(...)` 声明归属，
`_dispatch_action` 查表即命中。
"""
from __future__ import annotations

from .. import custom_resources
from .. import derivatives as derivative_rules
from ..action_registry import ACTION_REGISTRY
from ..daowen import DaoWenEngine, ResonanceEngine
from ..enums import CombatSubphase, GamePhase, resolve_race
from ..effect_context import make_context
from ..gamedata import learnability_error, INNATE_LEARNED_CARD_META
from ..models import PARANOIA_EFFECT_TEXT, DaoWen, DaoWenInstance


class DaowenHandlersMixin:
    """道纹/法术行动处理器。宿主类：`GameEngine`。"""

    @ACTION_REGISTRY.action("use_daowen", group="daowen")
    def _action_use_daowen(self, params: dict) -> dict:
        """
        发动道纹。
        params.actor 留空时=玩家自行发动道纹(法力制，行为与此前完全一致)。
        params.actor 指定为已部署[朋友]/[员工]时=听从轮回者指令代其发动：
        1.[朋友]/[员工]**照常支付法力**（裁定；旧版"不持有法力、
          不支付法力"是已废止条文的残留，见 AI_EXPERIENCE.md:278/:1254 微光者持有
          [法限]且为一池制），并额外消耗其出手；
          附带【代价】的道纹仍照常由该实体自身支付代价。
        2.必须指定一个不是其自身的目标(听从指令的道纹/攻击均需面向"其他非自身目标")。
        """
        actor_ref = params.get("actor_ref", "")
        actor_name = params.get("actor", "")  # 旧存档/外部调用仅在名称唯一时兼容
        is_command = False
        refs = self.combat._combat_entity_refs()
        if actor_ref:
            actor = refs.get(actor_ref)
        elif actor_name:
            matches = [entity for entity in refs.values() if entity.name == actor_name]
            actor = matches[0] if len(matches) == 1 else None
        else:
            actor = self.state.player
        # 2026-10-08：被【封印】暂离的实体不在场上，不能发动道纹（含封印自己后
        # 靠默认 actor=player 绕开 refs 的路径——上面 `actor = self.state.player`
        # 是直取单字段，不过 _combat_entity_refs，必须在这里单独挡一道）。
        if self.state.is_sealed_away(actor):
            return {"success": False, "error": f"{actor.name}正处于【封印】暂离，不能发动道纹"}
        if actor is None or not actor.is_alive:
            return {"success": False, "error": "actor_ref不是当前存活行动者"}
        if actor is self.state.player:
            pass
        elif actor in self.state.friends or actor in [e for e in self.state.employees if e.is_deployed]:
            is_command = True
        elif actor in self.state.get_all_enemy_side():
            pass  # 交替出手中，双方角色共用同一主动发动入口
        else:
            return {"success": False, "error": f"{actor.name}不能作为use_daowen的行动者"}

        name = params.get("daowen_name", "")
        x = params.get("x", 1)
        if (blocked := actor.daowen_interference_block()) and not (type(x) is int and x == 0):
            return {"success": False, "error": blocked}
        # 2026-12-21 裁定：【束缚】禁止发动全部 6 个先天道纹（INNATE_DAOWEN），普通后天（含化力/庇护）不禁。
        if actor.has_status("束缚"):
            from ..gamedata import INNATE_DAOWEN
            if name in INNATE_DAOWEN:
                return {"success": False, "error": f"{actor.name}受【束缚】影响，无法发动先天道纹【{name}】"}
        if name == "唤潮":
            return self._action_tidecall(params, actor)
        if name == "蜃景":
            return self._action_shenjing(params, actor)
        target_name = params.get("target", "")
        target_ref = params.get("target_ref", "")

        # 【传送】（原【逃离】，2026-12-21 改名）的不可离场情形在**支付之前**拒绝：
        # 最终死斗与【不离】下发动它不可能达成任何结果，收法力等于设陷阱。
        # 判定实现只有一份（CombatEngine._escape_blocked_reason）。
        if name == "传送":
            blocked = self.combat._escape_blocked_reason()
            if blocked:
                return {"success": False, "error": blocked}

        if name not in actor.dao_wen:
            return {"success": False, "error": f"{actor.name}未持有道纹: {name}"}

        # X=0 = 拒绝发动。
        # 轮到发动却不想发动的道纹，用 X=0 显式放弃：视为无效，不支付代价、
        # 不消耗出手、不进入任何结算，也不报错。与「轮空/让行」同一语义：
        # 是一次合法的"我放弃这次机会"，而不是一次失败的尝试。
        # 位置在 can_use() 之前：正在冷却/被封印的道纹同样有权被拒绝。
        if x == 0 and not isinstance(x, bool):
            return {
                "success": True, "action": "use_daowen", "skipped": True,
                "result": {"daowen": name, "x": 0, "skipped": True, "actor": actor.name,
                           "note": f"X=0：【{name}】视为无效，{actor.name}放弃本次发动"
                                   f"（不消耗出手、不支付代价）"},
            }

        dw_instance = actor.dao_wen[name]

        if name == "真理":
            # 初拥能力迁成道纹身份，但其既有主动入口不消耗出手、不附加数值效果。
            return self._action_use_truth_daowen(params, actor=actor, x=x)

        if not dw_instance.can_use():
            return {"success": False, "error": f"道纹{name}不可用（冷却/封印）"}
        # 【唯一】（2026-11-02 修复1）：规则阻断走明确文案，不再靠计算层抛异常。
        if actor.daowen_locked_by_unique(name):
            return {"success": False,
                    "error": f"【唯一】生效中：{actor.name}已经用过【{name}】，不能再次使用"}

        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            return {"success": False, "error": "X必须≥1且为整数"}
        if is_command and dw_instance.x_value > 0 and x != dw_instance.x_value:
            return {"success": False, "error": f"{actor.name}的【{name}】固定为X={dw_instance.x_value}"}

        # 计算函数在注册时声明 target：缺少显式目标时判定失效，禁止静默改为自身。
        DaoWenEngine.register_all()
        requires_target = DaoWenEngine.requires_target(name)
        explicit_targets = params.get("targets") or []
        target_count = len(explicit_targets) if isinstance(explicit_targets, list) and explicit_targets else None
        count = self.combat.selection_count(
            name, x, requires_target or name in ("波及", "共罪", "变形"),
            target_count=target_count)
        # 公共选择契约：自定义道纹按效果声明展开目标，计划数不得少于实际选中数
        # （非自定义道纹返回 0）。第2..N次选中若绕过计划，会失去【操纵】校验。
        expected_custom = custom_resources.expected_daowen_selection_count(
            name, combat=self.combat, actor=actor,
            target=(self.combat._combat_entity_refs().get(str(params.get("target_ref") or ""))
                    or actor))
        count = max(count, expected_custom)
        try:
            selections = self.combat.plan_selections(actor, count, params)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        if name in ("波及", "共罪", "变形") and not (target_ref or target_name):
            # 多目标道纹：从目标列表取首个引用作为通用目标。
            submitted = list(params.get("targets") or [])
            if submitted and isinstance(submitted[0], dict) and submitted[0].get("target_ref"):
                target_ref = submitted[0]["target_ref"]
        if requires_target and not (target_ref or target_name):
            return {"success": False, "error": f"【{name}】需要显式指定目标target_ref；缺少[目标]时失效"}

        if is_command and name != "招魂" and not (target_ref or target_name):
            return {"success": False, "error": "听从指令发动道纹必须指定一个非自身的目标"}

        # 使用稳定引用定位目标；旧名称仅在唯一匹配时兼容。
        refs = self.combat._combat_entity_refs()
        target = actor
        if target_ref:
            target = refs.get(target_ref)
            if target is None:
                return {"success": False, "error": "target_ref不是当前合法实体"}
        elif target_name:
            matches = [entity for entity in refs.values() if entity.name == target_name]
            if len(matches) != 1:
                return {"success": False, "error": f"目标名称{target_name}不唯一或不存在，请改用target_ref"}
            target = matches[0]
        # 【自愈】这类「自身」衍生：效果写死作用于发动者，指定别人必须明确拒绝，
        # 不能静默改目标（否则「只能治自己」这条限制会被参数绕过）。
        _spec = derivative_rules.BY_NAME.get(name)
        if _spec is not None and _spec.effect_kind == "self_heal" and target is not actor:
            return {"success": False,
                    "error": f"【{name}】只作用于自身，不能指定其他目标"}
        try:
            target, tamper_rule = self.combat.resolve_tampered_target(actor, target, name, params, refs)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        if tamper_rule is not None:
            params = dict(params, target_ref=next(ref for ref, entity in refs.items() if entity is target), target="")
            target_ref = params["target_ref"]
        if is_command and name != "招魂" and target is actor:
            return {"success": False, "error": "听从指令发动道纹必须指定一个非自身目标"}
        # 第三节：目标不足X时降X（统一口径，支付前）。合法目标数 cap<x →
        # 按实际数以X发动、按降后X付代价；cap==0 → 降0不发动、零支付。
        # 已提交的选择列表同步过滤截断；未降X时原校验不变。
        _x_cap = self.combat._daowen_x_cap(name, actor, target, params)
        if _x_cap is not None and _x_cap < x:
            if _x_cap == 0:
                return {"success": True, "action": "use_daowen", "skipped": True,
                        "result": {"daowen": name, "x": 0, "skipped": True,
                                   "note": f"目标不足，{name}X自动降为0；不发动、不支付法力、不消耗出手"}}
            x = _x_cap
            params = self.combat._truncate_daowen_selections(
                dict(params, x=x), name, x, actor, target, refs)
        if name == "共罪":
            # 共罪选 X 个非自身目标（不再固定 2 个）。
            pact_entries = list(params.get("targets") or [])
            if len(pact_entries) != x:
                return {"success": False, "error": f"共罪X={x}必须显式选择恰好{x}个目标"}
            pact_refs = [entry.get("target_ref") for entry in pact_entries
                         if isinstance(entry, dict)]
            if len(pact_refs) != x or len(set(pact_refs)) != x:
                return {"success": False, "error": f"共罪目标必须是{x}个互不重复的target_ref"}
            if any(ref == str(actor.runtime_id) for ref in pact_refs):
                return {"success": False, "error": "共罪目标必须是非自身目标"}
            if any(ref not in refs or not refs[ref].is_alive
                   or not self.combat.is_targetable(actor, refs[ref])
                   for ref in pact_refs):
                return {"success": False, "error": "共罪目标必须为当前可选的存活角色"}
            if any(isinstance(entry, dict) and "dodge" in entry
                   for entry in pact_entries):
                return {"success": False, "error": "【闪避】已废止；共罪targets每项只提交target_ref"}
        bianxing_identities: dict[str, str] = {}
        if name == "变形":
            # 变形X：选X个[目标]（可含自己），逐个指定改成哪个种族。
            # 目标数与X同数、互不重复，且每个目标都必须自带合法种族——
            # 缺一个就不发动的提交契约错误，不替玩家补选。
            entries = list(params.get("targets") or [])
            if len(entries) != x:
                return {"success": False, "error": f"变形X={x}必须显式选择恰好{x}个目标"}
            picked_refs: list[str] = []
            for entry in entries:
                if not isinstance(entry, dict) or not entry.get("target_ref"):
                    return {"success": False, "error": "变形每个目标必须提交target_ref"}
                ref = str(entry["target_ref"])
                entity = refs.get(ref)
                if entity is None or not entity.is_alive:
                    return {"success": False, "error": "变形目标必须为当前可选的存活角色"}
                if entity is not actor and not self.combat.is_targetable(actor, entity):
                    return {"success": False, "error": f"变形目标{entity.name}当前不可被选中"}
                try:
                    # 效果层按运行时id查表（状态挂到谁身上就改谁，与状态转移一致）
                    bianxing_identities[str(entity.runtime_id)] = \
                        resolve_race(entry.get("identity") or "")
                except ValueError as exc:
                    return {"success": False, "error": f"变形目标{entity.name}：{exc}"}
                picked_refs.append(ref)
            if len(set(picked_refs)) != len(picked_refs):
                return {"success": False, "error": "变形目标不得重复"}
        if name == "明灭":
            try:
                x, picked = self.combat.prepare_mingmie(actor, target, x, params.get("relic_names"))
            except ValueError as exc:
                return {"success": False, "error": str(exc)}

        if target is not actor and not self.combat.is_targetable(actor, target):
            locked_by = self.combat.yapo_target_lock_holder(actor, target)
            if locked_by is not None:
                return {"success": False,
                        "error": f"【压迫】生效中：{actor.name}只能以自身为[目标]（豁免目标：{locked_by.name}）"}
            return {"success": False, "error": f"{target.name}处于飞行，无法被选中"}
        duel_error = self._check_turn_side_or_error(actor)
        if duel_error:
            return duel_error
        # 战斗内能否行动在此处先拦（死亡/封印暂离/沉溺等）；
        # 具体消耗几次出手交给下方算出 calc 后的 validate_action_budget 按 calc["action_cost"] 校验，
        # 避免把基础 0 出手（如【召唤】）误按“出手已用完”拦截。
        if self.state.phase == "in_combat" and not self.combat.can_act(actor, action_type="use_daowen"):
            return {"success": False, "error": f"{actor.name}当前无法出手"}

        # 调用道纹引擎计算
        # 保留通用第二参数通道；现行【呼唤】只有X（造物数量），不再读取Y。
        daowen_y = params.get("y")
        if not isinstance(daowen_y, int) or isinstance(daowen_y, bool) or daowen_y < 1:
            daowen_y = 1
        freeze_choices = None
        if name == "冰冻":
            try:
                effective_x, freeze_choices = self.combat.prepare_bingdong(
                    target, x, params.get("freeze_daowen"))
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            if effective_x == 0:
                return {"success": True, "action": "use_daowen", "skipped": True,
                        "result": {"daowen": name, "x": 0, "skipped": True,
                                   "note": "目标没有道纹，冰冻X自动降为0；不支付冷却、不消耗出手"}}
            x = effective_x
            params = dict(params, x=x)
        transfer_prepared = None
        if name in {"流动", "遗忘"}:
            _tmp_calc = {"x": x}
            try:
                self.combat.prepare_liudong_yiwang(
                    name, _tmp_calc, actor, target,
                    {"status_indices": params.get("status_indices"),
                     "flow_target_ref": params.get("flow_target_ref")})
            except ValueError as exc:
                if "自动降为0" in str(exc):
                    return {"success": True, "action": "use_daowen", "skipped": True,
                            "result": {"daowen": name, "x": 0, "skipped": True,
                                       "note": f"目标没有有效持续状态，{name}X自动降为0；不支付法力、不消耗出手"}}
                return {"success": False, "error": str(exc)}
            transfer_prepared = _tmp_calc
            x = int(_tmp_calc.get("x", x))
            params = dict(params, x=x)
        try:
            resolve_kw = {"target": target, "caster": actor}
            if name == "净化":
                resolve_kw["cost_choices"] = params.get("cost_choices")
            resolve_kw["y"] = daowen_y
            # 【聚能】【再生】【连击】都收成单途径，
            # 其余通道改由各自的衍生道纹独立承载；旧参数名（touzhi_cost /
            # lianji_cost / zaisheng_cost）不再接线，提交它们也不改变结算。
            # 2026-10-31：【怜悯】封锁一种支付途径（缺省法力）。
            if name == "怜悯":
                resolve_kw["blocked_type"] = params.get("lianmin_cost", "法力")
            if name == "明灭":
                resolve_kw["relic_names"] = picked
            # 2026-11-08 四副本补齐：带显式选择的道纹把选择透传给计算层。
            if name in ("重铸", "回炉"):
                resolve_kw["item_name"] = str(params.get("item_name") or "")
            if name == "借尸":
                resolve_kw["corpse_name"] = str(params.get("corpse_name") or "")
            if name == "索取":
                resolve_kw["resource_type"] = str(params.get("resource_type") or "法力")
            if name == "感染":
                resolve_kw["daowen_names"] = list(params.get("daowen_names") or [])
            if name == "重演":
                resolve_kw["replay_name"] = str(
                    params.get("replay_daowen") or params.get("replay_name") or "")
            if name == "病变":
                resolve_kw["from_kind"] = str(params.get("from_kind") or "")
                resolve_kw["to_kind"] = str(params.get("to_kind") or "")
            if name == "勾魂":
                resolve_kw["daowen_names"] = list(params.get("daowen_names") or [])
            if DaoWenEngine.accepts_input(name, "hit_damages"):
                resolve_kw["hit_damages"] = params.get("hit_damages")
            if name == "变形":
                resolve_kw["identity"] = params.get("identity") or ""
                if bianxing_identities:
                    resolve_kw["identities"] = bianxing_identities
            if name == "召唤":
                resolve_kw["creation_mana_limit"] = params.get("creation_mana_limit", 0)
            if DaoWenEngine.accepts_input(name, "enemy_top_mana_limit"):
                # 计算结果公开返回：报告当前目标所对的敌方最高法限快照；
                # 效果落地时仍会按当时战斗状态重新计算脱离门槛。
                resolve_kw["enemy_top_mana_limit"] = self.combat.enemy_top_mana_limit(target)
            # 【聚能】属性点由 DaoWenEngine.resolve
            # 从 caster（actor）推导（Entity.attribute_points_total），这里不再透传局外属性点池。
            calc = DaoWenEngine.resolve(name, x, **resolve_kw)
            if name == "冰冻":
                calc["freeze_daowen"] = freeze_choices
            if transfer_prepared is not None:
                calc["status_transfer_selected"] = transfer_prepared.get("status_transfer_selected")
                if "flow_target_ref" in transfer_prepared:
                    calc["flow_target_ref"] = transfer_prepared["flow_target_ref"]
        except Exception as e:
            return {"success": False, "error": f"道纹计算失败: {str(e)}"}
        # 出手预算预检：在选中扣账、法力/代价支付前完成。各道纹按 calc["action_cost"]
        # 校验（缺省 1；【聚能】2X、【召唤】1）；【迟滞】等额外成本由统一校验拦下。
        if self.state.phase == "in_combat":
            budget_cost = int(calc.get("action_cost", 1) or 0)
            budget_error = self.combat.validate_action_budget(
                actor, budget_cost, action_type="use_daowen", allow_zero=(budget_cost == 0))
            if budget_error:
                return budget_error
        if calc.get("cost_type") == "攻击力":
            return {"success": False, "error": "攻击力已退役，不能作为道纹代价支付"}
        if calc.get("cost_type") == "失忆" and calc.get("cost", 0) > len(actor.dao_wen):
            return {"success": False,
                    "error": f"失忆{calc.get('cost', 0)}无法支付：{actor.name}仅持有{len(actor.dao_wen)}种道纹"}
        if int(calc.get("forget_daowen") or 0) > 0:
            # 失忆必须显式选纹，严禁按持有顺序替玩家代选。
            # 校验放在任何支付之前——不合法的选择不扣法力、不扣属性点、不消耗出手。
            try:
                calc["forget_daowen_names"] = self.combat.resolve_forget_daowen(
                    actor, name, int(calc["forget_daowen"]), params.get("forget_daowen"))
            except ValueError as exc:
                return {"success": False, "error": str(exc)}

        if name == "招魂":
            # 招魂X必须在扣费前校验本场死亡角色数量与显式选择。
            corpses = list(getattr(self.state, "dead_monsters", []) or [])
            count = int(calc.get("revive_count", x))
            if len(corpses) < count:
                return {"success": False,
                        "error": f"【招魂】本场只有{len(corpses)}个已死亡角色，无法唤回{count}个，不支付法力"}
            selected_ids = params.get("revive_character_ids")
            if selected_ids is not None:
                if (not isinstance(selected_ids, list) or len(selected_ids) != count
                        or not all(isinstance(item, (str, int)) for item in selected_ids)
                        or len({str(item) for item in selected_ids}) != count):
                    return {"success": False,
                            "error": f"【招魂】必须恰好选择{count}个不同的已死亡角色"}
                by_id = {str(getattr(e, "runtime_id", "")): e for e in corpses}
                missing = [str(item) for item in selected_ids if str(item) not in by_id]
                if missing:
                    return {"success": False,
                            "error": f"【招魂】本场没有这些已死亡角色ID：{missing}"}
                calc["revive_character_ids"] = [str(item) for item in selected_ids]
            else:
                selected_names = params.get("revive_character_names")
                if selected_names is None:
                    legacy_name = str(params.get("revive_monster") or
                                      params.get("revive_monster_name") or "").strip()
                    selected_names = [legacy_name] if legacy_name else []
                if selected_names:
                    if (not isinstance(selected_names, list) or len(selected_names) != count
                            or not all(isinstance(item, str) for item in selected_names)
                            or len(set(selected_names)) != count):
                        return {"success": False,
                                "error": f"【招魂】必须恰好选择{count}个不同的已死亡角色；同名角色请用角色ID选择"}
                    by_name = {e.name: e for e in corpses}
                    missing = [item for item in selected_names if item not in by_name]
                    if missing:
                        return {"success": False,
                                "error": f"【招魂】本场没有这些已死亡角色：{missing}"}
                    calc["revive_character_names"] = list(selected_names)
                elif len(corpses) > count and (actor is self.state.player or is_command):
                    return {"success": False,
                            "error": f"【招魂】本场有{len(corpses)}个已死亡角色，发动X={count}，必须显式选择{count}个角色"}
                elif len(corpses) > count:
                    calc["revive_character_ids"] = [
                        str(e.runtime_id) for e in corpses[-count:]
                    ]

        if name == "豪夺":
            # 无可夺遗物必须在**扣费前**中止，禁止吞掉5X属性点空放；
            # 多件可夺时玩家必须显式提交 relic_name（唯一候选才允许省略）。
            if target is actor:
                return {"success": False,
                        "error": "【豪夺】必须以他人为[目标]：夺取自身的遗物不产生任何转移"}
            pool = self.combat._item_steal_candidates(target)
            names = [n for _k, n in pool]
            if not pool:
                return {"success": False,
                        "error": f"【豪夺】{target.name}没有可夺取的遗物或消耗品"
                                 f"（已封印/已被夺走的不算），本次发动不成立，不支付任何代价"}
            wanted = str(params.get("relic_name") or params.get("haoduo_relic")
                         or params.get("item_name") or "").strip()
            wanted_kind = str(params.get("item_kind") or "").strip()
            if wanted and wanted not in names:
                _t_pool = (self.state.relics if target is self.state.player
                           else (getattr(target, "relics", []) or []))
                _t_c = (self.state.consumables if target is self.state.player
                        else (getattr(target, "consumables", []) or []))
                _is_para = any(getattr(_x, "name", "") == wanted
                               and (getattr(_x, "personality", "") == "偏执"
                                    or getattr(_x, "is_eternal", False))
                               for _x in (list(_t_pool) + list(_t_c)))
                _extra = f"；其中【偏执】遗物{PARANOIA_EFFECT_TEXT}" if _is_para else ""
                return {"success": False,
                        "error": f"【豪夺】目标没有可夺取的遗物或消耗品「{wanted}」，可选 {names}{_extra}"}
            if not wanted:
                if len(pool) > 1:
                    return {"success": False,
                            "error": f"【豪夺】{target.name}有多件可夺遗物或消耗品{names}，"
                                     f"必须用relic_name显式指定要夺哪一件"}
                wanted_kind, wanted = pool[0]
            else:
                kinds = [k for k, n in pool if n == wanted]
                if wanted_kind and wanted_kind in kinds:
                    pass
                elif len(kinds) > 1:
                    return {"success": False,
                            "error": f"【豪夺】目标同时有遗物与消耗品「{wanted}」，"
                                     f"必须用item_kind指定种类（relic/consumable）"}
                else:
                    wanted_kind = kinds[0]
            calc["haoduo_relic_name"] = wanted
            calc["haoduo_item_kind"] = wanted_kind

        if name in ("重铸", "回炉"):
            key = "recast_item_name" if name == "重铸" else "reforge_destroy_item_name"
            try:
                calc[key] = self.combat.prepare_durability_item(actor, target, name, calc.get(key)).name
            except ValueError as exc:
                return {"success": False, "error": str(exc)}

        if name == "借尸":
            corpses = [e for e in getattr(self.state, "dead_monsters", []) or []]
            if not corpses:
                return {"success": False,
                        "error": "【借尸】场上没有尸体，本次发动不成立，不支付代价"}
            corpse_names = [e.name for e in corpses]
            wanted_corpse = str(params.get("corpse_name") or "").strip()
            if wanted_corpse and wanted_corpse not in corpse_names:
                return {"success": False,
                        "error": f"【借尸】场上没有名为「{wanted_corpse}」的尸体，可选 {corpse_names}"}
            calc["borrow_corpse_name"] = wanted_corpse or corpse_names[-1]

        if name == "合体":
            side = (self.state.get_all_player_side()
                    if not self.state.on_enemy_side(actor)
                    else self.state.get_all_enemy_side())
            creations = [e for e in side if e is not actor and e.treated_as_creation()]
            if len(creations) < x:
                return {"success": False,
                        "error": f"【合体】己方只有{len(creations)}个造物，不足{x}个，本次发动不成立，不支付代价"}

        if name == "感染":
            candidates = [n for n in target.dao_wen if n != "感染"]
            if not candidates:
                return {"success": False,
                        "error": f"【感染】{target.name}没有可变为感染的道纹，本次发动不成立，不支付代价"}
            picked = [str(n) for n in (params.get("daowen_names") or []) if n]
            missing = [n for n in picked if n not in candidates]
            if missing:
                return {"success": False,
                        "error": f"【感染】目标未持有可感染的道纹{missing}，持有 {candidates}"}
            if not picked and len(candidates) > x and actor is self.state.player:
                return {"success": False,
                        "error": f"【感染】{target.name}持有{len(candidates)}种道纹{candidates}，必须用daowen_names显式指定"}
            calc["infect_daowen_names"] = (picked or candidates[:x])[:x]

        if name == "勾魂":
            # 2026-11-08 重做：转移[目标]的X种道纹至1个[造物]；无造物/未指定
            # 道纹时在扣费前拒绝（与【豪夺】同口径）。
            calc["gouhun_creation_ref"] = str(params.get("creation_ref") or "")
            candidates = list(target.dao_wen)
            if not candidates:
                return {"success": False,
                        "error": f"【勾魂】{target.name}没有可转移的道纹，本次发动不成立，不支付代价"}
            picked = [str(n) for n in (params.get("daowen_names") or []) if n]
            missing = [n for n in picked if n not in candidates]
            if missing:
                return {"success": False,
                        "error": f"【勾魂】目标未持有道纹{missing}，持有 {candidates}"}
            if not picked and len(candidates) > x and actor is self.state.player:
                return {"success": False,
                        "error": f"【勾魂】{target.name}持有{len(candidates)}种道纹{candidates}，必须用daowen_names显式指定"}
            everyone = self.state.get_all_player_side() + self.state.get_all_enemy_side()
            creation_ref = calc["gouhun_creation_ref"]
            creation = refs.get(creation_ref) if creation_ref else None
            if creation_ref and (creation is None or not creation.treated_as_creation()):
                return {"success": False, "error": "【勾魂】creation_ref不是场上的[造物]"}
            if not any(e is not target and e.treated_as_creation() for e in everyone):
                return {"success": False,
                        "error": "【勾魂】场上没有可接收道纹的[造物]，本次发动不成立，不支付代价"}
            calc["transfer_daowen_names"] = (picked or candidates[:x])[:x]

        if name == "病变":
            from ..daowen import purifiable_cost_layers
            src = str(params.get("from_kind") or "")
            dst = str(params.get("to_kind") or "")
            if not src or not dst:
                return {"success": False, "error": "病变必须显式指定from_kind与to_kind"}
            if purifiable_cost_layers(target, src) <= 0:
                return {"success": False,
                        "error": f"【病变】{target.name}未持有可转化的【{src}】层数，本次发动不成立，不支付代价"}

        if name == "重演":
            from ..daowen import DaoWenEngine as _DWE
            history = sorted(n for n in getattr(target, "daowen_use_history", set())
                             if n in _DWE.list_all() and n != "重演")
            if not history:
                return {"success": False,
                        "error": f"【重演】{target.name}本场尚未发动过任何道纹，本次发动不成立，不支付代价"}
            wanted_replay = str(params.get("replay_daowen") or params.get("replay_name") or "").strip()
            if wanted_replay and wanted_replay not in history:
                return {"success": False,
                        "error": f"【重演】{target.name}本场未发动过【{wanted_replay}】，已发动 {history}"}
            if not wanted_replay and len(history) > 1 and actor is self.state.player:
                return {"success": False,
                        "error": f"【重演】{target.name}本场已发动过{history}，必须用replay_daowen显式指定"}
            calc["replay_daowen_name"] = wanted_replay or history[-1]

        # 共用发动资格预检与法术步骤保持一致；「目标发动道纹前」窗口不在预检中
        # 按名义目标开启，而由下方实际合法选中回调驱动。
        from ..spell_execution import InterruptReason as _IR
        early, trigger_logs = self.combat._daowen_step_preflight(
            daowen=name, x=x, calc=calc, caster=actor, target=target, refs=refs,
            entry_extra={"trigger_spell_choices": params.get("trigger_spell_choices", {}),
                         "status_index": params.get("status_index"),
                         "status_indices": params.get("status_indices", {}),
                         "flow_target_ref": params.get("flow_target_ref"),
                         "catalysis_steps": params.get("catalysis_steps")},
            policy=self.combat.CAST_STEP_POLICY)
        if early is not None:
            if early.reason in (_IR.CASTER_DEAD,_IR.CASTER_UNAVAILABLE):
                return {"success": True, "action": (f"{actor.name}发动道纹前被反应法术命零" if early.reason==_IR.CASTER_DEAD
                                                     else f"{actor.name}发动道纹前被反应法术移出战场"),
                        "result": {"trigger_spell_logs": trigger_logs, "daowen_resolved": False}}
            return {"success": False, "error": early.detail}

        # 道纹前响应只能由实际发生的合法目标选择开启；选择序列贯穿普通/多目标与逐击效果。
        from ..combat_parts.daowen_effect_registry import selection_is_per_hit
        selection_sequence = (self.combat.current_selection_sequence(actor)
                              or self.combat.begin_selection_sequence(
                                  actor, source=f"daowen:{name}"))
        trigger_window_state = {"resolved": False, "early": None, "logs": []}
        trigger_entry_extra = {
            "trigger_spell_choices": params.get("trigger_spell_choices", {}),
            "status_index": params.get("status_index"),
            "status_indices": params.get("status_indices", {}),
            "flow_target_ref": params.get("flow_target_ref"),
            "catalysis_steps": params.get("catalysis_steps"),
        }

        def _after_actual_selection(selected_target, event):
            if not event.get("selection_occurred"):
                return True
            if trigger_window_state["resolved"]:
                return True
            trigger_window_state["resolved"] = True
            early_result, logs = self.combat._resolve_daowen_trigger_window(
                daowen=name, x=x, caster=actor, target=selected_target,
                refs=refs, entry_extra=trigger_entry_extra,
                policy=self.combat.CAST_STEP_POLICY,
                selection_sequence=selection_sequence, selection_result=event)
            trigger_window_state["early"] = early_result
            trigger_window_state["logs"] = logs
            return early_result is None

        if any(key in params for key in ("dodge", "dodge_relic_target_ref", "dodge_targets")):
            return {"success": False, "error": "【闪避】已废止；多目标道纹请提交targets列表"}
        target_entries = params.get("targets", [])
        if not isinstance(target_entries, list):
            return {"success": False, "error": "targets必须为目标列表"}
        try:
            selection_log, aoe_targets_override, _primary_selection = (
                self._resolve_daowen_selections(
                    name, actor, target, target_entries,
                    # 共罪的目标数=X（不借用波及的 mark_targets 字段）。
                    wave_count=(x if name in ("共罪", "变形") else int(calc.get("mark_targets", 0))),
                    activation_x=x, selection_sequence=selection_sequence,
                    on_selection=_after_actual_selection,
                    record_primary_selection=bool(requires_target or target_ref or target_name),
                ))
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        trigger_logs = list(trigger_window_state["logs"])
        if trigger_window_state["early"] is not None:
            early_result = trigger_window_state["early"]
            if early_result.reason == _IR.TRIGGER_CHOICES_INVALID:
                return {"success": False, "error": early_result.detail}
            if early_result.reason in (_IR.CASTER_DEAD, _IR.CASTER_UNAVAILABLE):
                self.combat.commit_actual_selections(
                    actor, selections, sum(bool(r.get("selection_occurred"))
                                           for r in selection_sequence.results))
                return {
                    "success": True,
                    "action": (f"{actor.name}发动道纹前被反应法术命零"
                               if early_result.reason == _IR.CASTER_DEAD
                               else f"{actor.name}发动道纹前被反应法术移出战场"),
                    "result": {"trigger_spell_logs": trigger_logs,
                               "selection_results": [dict(r) for r in selection_sequence.results],
                               "daowen_resolved": False},
                }
            return {"success": False, "error": early_result.detail}
        if not selection_is_per_hit(name):
            actual_selection_count = sum(
                bool(result.get("selection_occurred")) for result in selection_sequence.results)
            if actual_selection_count:
                self.combat.commit_actual_selections(
                    actor, selections, actual_selection_count)

        # 行动预算必须在法力/属性点等资源支付前校验；真正扣账仍在支付后统一提交。
        if self.state.phase == "in_combat":
            action_cost = int(calc.get("action_cost", 1) or 0)
            budget_error = self.combat.validate_action_budget(
                actor, action_cost, action_type="use_daowen", allow_zero=(action_cost == 0))
            if budget_error:
                return budget_error

        # 检查法力是否足够（代价道纹不消耗法力）
        # 裁定：微光者（[朋友]/[员工]）**同样支付法力**。
        # 旧注释称其"不持有法力、发动道纹不支付法力，只消耗出手"，自我论证是
        # 「与怪物规则一致」——而怪物那条已于 废止
        # （见 engine/combat.py 同位置）。正文 AI_EXPERIENCE.md:278 明载
        # 怪物、轮回者与微光者共用血限/法限面板与法力支付规则；
        # :1254 明载微光者「仍是一池制，[回始]不回填」——不支出就无所谓"一池制"。
        # 故三类角色同口径支付【消耗】类法力；微光者仍照常额外消耗其出手。
        #
        # 2026-10-08 结构审查：此处的法力支付原为一份内联副本，口径与法术单步
        # （CombatEngine.pay_daowen_mana）表面相同、实则多一条 `cost_mutation`
        # 兜底，属「同一条规则两处实现」。现统一调用共享实现。
        # 等价性已验证：遍历全部 63 个道纹 × X∈{1,3}，凡 cost_type=="消耗" 的
        # calc 都带 `cost` 键；缺 `cost` 只有 `cost_mutation` 的 6 个道纹
        # （全力/封印/必中/自愈）全部是「异变」类型，不进法力分支，
        # 故该兜底是死代码，删除后数值逐字节不变。
        # 自定义道纹声明式发动条件（spec.condition）：不满足时直接失败，
        # 在法力/自定义代价/出手消耗之前返回，保证零扣费。
        if calc.get("custom_effects") is not None and calc.get("custom_condition_met") is False:
            return {"success": False, "error": f"自定义道纹【{name}】发动条件未满足"}

        _cost_paid, mana_error = self.combat.pay_daowen_mana(actor, calc, target)
        if mana_error:
            return {"success": False, "error": mana_error}

        # 属性点类主动道纹代价预检与支付（第三批§6：不足可逐点指定血限/法限/负债）
        shard_error = self._pay_daowen_attribute_point_cost(
            actor, name, calc, x,
            attribute_point_choices=params.get("attribute_point_choices"))
        if shard_error:
            return {"success": False, "error": shard_error}
        # 第三批§6：支付后跌破负债上限被还债吞噬/绑定——本次发动不再继续结算。
        if calc.get("_debt_result") and (actor.is_departed or not actor.is_alive):
            return {"success": True,
                    "action": f"{actor.name}支付属性点时跌破负债上限被还债吞噬",
                    "result": {"debt_result": calc["_debt_result"], "daowen_resolved": False}}

        # 自定义道纹：法力以外的代价（生命/血限/法限/异变/属性点/冷却…）在占出手前支付，
        # 付不起就当次发动失败、不消耗出手（与内建道纹同一口径）。
        if calc.get("custom_effects") is not None:
            custom_cost_error = custom_resources.pay_custom_cost(
                self, actor, dw_instance, calc,
                forget_daowen=params.get("forget_daowen"))
            if custom_cost_error:
                return {"success": False, "error": custom_cost_error}

        if self.state.phase == "in_combat":
            if name == "召唤":
                # 【召唤】占1次出手（Q05：不得为0）；仍走统一行动资格入口，【迟滞】会增加实际成本。
                budget_error = self._consume_action_or_error(actor, action_type="use_daowen")
                if budget_error:
                    return budget_error
            elif name == "聚能":
                # 【聚能】2026-12-02 用户裁定：支付 2X 次出手。
                budget_error = self._consume_actions_or_error(
                    actor, 2 * x, action_label=f"聚能X={x}", action_type="use_daowen")
                if budget_error:
                    return budget_error
            else:
                budget_error = self._consume_action_or_error(actor, action_type="use_daowen")
                if budget_error:
                    return budget_error

        self.combat.pay_daowen_cooldown(name,calc,actor)
        if name in ("共罪", "变形"):
            # 共罪/变形：把本次实际提交并接受的目标整组交给效果层，不再写死两个字段。
            calc["targets"] = list(aoe_targets_override or [])
        if selection_log.get("fully_sheltered"):
            missed_numeric_cost=self.combat.pay_daowen_numeric_cost(name,calc,actor,
                dragon_heart_use=params.get("dragon_heart_use",0),
                cost_share_target_ref=params.get("cost_share_target_ref",""))
            self.combat.consume_tamper(actor, tamper_rule)
            actor.mark_daowen_used(name)
            return {
                "success": True,
                "action": f"发动道纹【{name}X={x}】" + (f"（{actor.name}听从指令发动）" if is_command else ""),
                "calculation": calc,
                "numeric_cost":missed_numeric_cost,
                "execution": {"daowen": name, "effects": [], "selections": selection_log},
                "selections": selection_log,
                "trigger_spell_logs": trigger_logs,
                "selection_results": [dict(r) for r in selection_sequence.results],
                "state": self.combat._get_combat_state(),
            }

        dragon_heart_use = params.get("dragon_heart_use", 0)
        if calc.get("custom_effects") is not None:
            # 自定义道纹：效果由声明驱动，统一走 verbs 入口；目标由声明决定。
            logs = custom_resources.apply_effects(
                self.combat, calc["custom_effects"], actor=actor, target=target,
                x=x, source=name)
            execution = {"daowen": name, "effects": logs,
                         "custom": True, "x": x}
        else:
            # 【回锋刀】缺省目标的依据之一：本次发动的 [目标]（2026-11-02）。
            previous_spell_target = getattr(self.combat, "_huifeng_spell_target", None)
            self.combat._huifeng_spell_target = target
            try:
                execution = self._execute_daowen_effect(
                    name, calc, actor, target, dragon_heart_use,
                    cost_share_target_ref=params.get("cost_share_target_ref", ""),
                    aoe_targets_override=aoe_targets_override,
                    selection_sequence=selection_sequence,
                    on_selection=(_after_actual_selection
                                  if selection_is_per_hit(name) else None),
                )
            finally:
                self.combat._huifeng_spell_target = previous_spell_target

        if selection_is_per_hit(name):
            actual_selection_count = sum(
                bool(result.get("selection_occurred")) for result in selection_sequence.results)
            if actual_selection_count:
                self.combat.commit_actual_selections(
                    actor, selections, actual_selection_count)
            trigger_logs = list(trigger_window_state["logs"])
            early_result = trigger_window_state["early"]
            if early_result is not None:
                if early_result.reason == _IR.TRIGGER_CHOICES_INVALID:
                    return {"success": False, "error": early_result.detail}
                if early_result.reason in (_IR.CASTER_DEAD, _IR.CASTER_UNAVAILABLE):
                    self.combat.consume_tamper(actor, tamper_rule)
                    return {
                        "success": True,
                        "action": (f"发动道纹【{name}X={x}】，在道纹前响应中断"),
                        "calculation": calc,
                        "execution": execution,
                        "trigger_spell_logs": trigger_logs,
                        "selection_results": [dict(r) for r in selection_sequence.results],
                        "daowen_resolved": False,
                        "state": self.combat._get_combat_state(),
                    }
        self.combat.consume_tamper(actor, tamper_rule)

        return {
            "success": True,
            "action": f"发动道纹【{name}X={x}】" + (f"（{actor.name}听从指令发动）" if is_command else ""),
            "calculation": calc,
            "execution": execution,
            "selections": selection_log,
            "trigger_spell_logs": trigger_logs,
            "selection_results": [dict(r) for r in selection_sequence.results],
            "state": self.combat._get_combat_state()
        }

    @ACTION_REGISTRY.action("cast", group="daowen")
    def _action_cast(self, params: dict) -> dict:
        """施法：发动道纹或执行统一自定义施法。

        params:
            kind: "daowen" 或 "spell"（默认 "daowen"）
            kind=spell 时透传给统一的 define_spell 语义。
        """
        if "flow" in params or "huangfu_spell" in params:
            # Phase 2：cast(flow=...) = 瞬发法术（trigger=瞬发, lifecycle=instant）。
            # 独立入口，不转发给普通道纹发动或自定义施法定义。
            # 2026-10-14 审计F4：【黄符】施法（huangfu_spell）同走瞬发入口，
            # 流程文本取自受授法术本身。
            if params.get("kind") not in (None, "flow", "instant"):
                return {"success": False,
                        "error": "cast(flow=...)不能与kind=daowen/spell同时使用"}
            return self._action_cast_instant(params)
        kind = params.get("kind", "daowen")
        sub = {k: v for k, v in params.items() if k != "kind"}
        if kind == "daowen":
            return self._action_use_daowen(sub)
        if kind == "spell":
            return self._action_define_spell(sub)
        return {"success": False, "error": f"cast.kind 必须是 daowen 或 spell，收到 {kind!r}"}

    @ACTION_REGISTRY.action("define_spell", group="daowen")
    def _action_define_spell(self, params: dict) -> dict:
        """战斗中自定义法术：持有所需道纹即可，消耗 1 次主动出手，立即生效。

        法术不属于学习行动，统一在战斗中自定义。三大法则由 DSL 解析器硬性把关
        （parse_spell_definition + 引用的道纹必须全部列入 required_daowen），
        因此不再额外要求 DM 审核中断，避免战斗中卡在待裁定队列里无法继续。
        """
        player = self.state.player
        if player is None:
            return {"success": False, "error": "没有玩家"}
        if self.state.phase != GamePhase.IN_COMBAT.value:
            return {"success": False,
                    "error": "自定义法术只能在战斗中进行（消耗1次主动出手）；局外入口已取消"}
        if not player.is_alive:
            return {"success": False, "error": "轮回者已死亡，无法自定义法术"}
        definition = params.get("spell")
        predefined_name = params.get("spell_name")
        if definition is None and isinstance(predefined_name, str):
            predefined = self.combat.spell_definition(player, predefined_name)
            if predefined is None:
                return {"success": False, "error": f"法术大全中不存在或当前不可用：{predefined_name}"}
            if any(sp.name == predefined_name for sp in player.spells):
                return {"success": False, "error": f"法术【{predefined_name}】已经定义"}
            definition = predefined.to_dict()
        if not isinstance(definition, dict):
            return {"success": False, "error": "自定义施法必须提交spell对象或spell_name"}
        built = self._build_custom_spell(player, definition, allow_predefined=predefined_name is not None)
        if "error" in built:
            return {"success": False, "error": built["error"]}
        # 定义是一个主动行动，固定1手；效果步骤在实际施法时逐步支付，
        # 自动触发不再额外收费。阶级仍用于定义约束，不再是预付价格。
        tier = built["spell"].rank
        budget_error = self._consume_actions_or_error(
            player, 1, action_type="define_spell")
        if budget_error:
            return budget_error
        self.combat.complete_spell(player, built["spell"])
        parsed = built["parsed"]
        wired = parsed.trigger in self.combat._WIRED_TRIGGERS
        result = {"spell": built["spell"].to_dict(), "wired": wired,
                  "tier": tier, "cost": "定义1次主动出手；触发不额外收费"}
        if not wired:
            result["warning"] = (f"触发时机【{parsed.trigger}】已通过句式校验，"
                                 "但该时机暂未接入战斗结算管线，本法术目前不会实际触发")
        return {"success": True, "action": "自定义法术", "result": result}

    @ACTION_REGISTRY.action("write_page_spell", group="daowen")
    def _action_write_page_spell(self, params: dict) -> dict:
        """局外在【死者之页】/【死者之书】上提前编程一条法术（不花出手）。

        阶数合计不超过当前耐久（与承载是两份预算）；[战始]绑定、自动发动。
        """
        holder, error = self._page_spell_holder(params)
        if error:
            return {"success": False, "error": error}
        definition = params.get("spell")
        name = params.get("spell_name")
        if definition is None and isinstance(name, str):
            predefined = self.combat.spell_definition(holder, name)
            if predefined is None:
                return {"success": False, "error": f"法术大全中不存在或当前不可用：{name}"}
            definition = predefined.to_dict()
        if not isinstance(definition, dict):
            return {"success": False, "error": "必须提交spell对象或spell_name"}
        built = self._build_custom_spell(holder, definition, allow_predefined=isinstance(name, str))
        if "error" in built:
            return {"success": False, "error": built["error"]}
        spell = built["spell"]
        if any(entry["name"] == spell.name for entry in holder.page_spells):
            return {"success": False, "error": f"法术【{spell.name}】已写在页上"}
        used = sum(int(entry["rank"]) for entry in holder.page_spells)
        if used + spell.rank > holder.load_capacity:
            return {"success": False, "error": (
                f"页上法术阶数超出耐久：已用{used}+{spell.rank}>{holder.load_capacity}")}
        entry = spell.to_dict()
        entry["automatic"] = True
        holder.page_spells.append(entry)
        return {"success": True, "action": "提前编程",
                "result": {"holder": holder.name, "spell": dict(entry),
                           "rank_used": used + spell.rank, "rank_budget": holder.load_capacity}}

    @ACTION_REGISTRY.action("erase_page_spell", group="daowen")
    def _action_erase_page_spell(self, params: dict) -> dict:
        """局外从页书上划掉一条法术（超出耐久时由本人自选，代码不代选）。"""
        holder, error = self._page_spell_holder(params)
        if error:
            return {"success": False, "error": error}
        name = params.get("spell_name")
        kept = [entry for entry in holder.page_spells if entry["name"] != name]
        if len(kept) == len(holder.page_spells):
            return {"success": False, "error": f"页上没有法术【{name}】"}
        holder.page_spells = kept
        return {"success": True, "action": f"划掉法术【{name}】",
                "result": {"holder": holder.name,
                           "rank_used": sum(int(entry["rank"]) for entry in kept),
                           "rank_budget": holder.load_capacity}}

    def _page_spell_holder(self, params: dict):
        if self.state.phase == GamePhase.IN_COMBAT.value:
            return None, "页书只能在局外编写（战斗中用define_spell临场编程）"
        ref = params.get("actor_ref", "player:0")
        holder = self.state.player if ref == "player:0" else (
            self.combat._combat_entity_refs().get(ref))
        if holder is None or not holder.is_alive or not self.state.on_player_side(holder):
            return None, f"没有可编写页书的己方角色: {ref}"
        if getattr(holder, "race", "") == "怪物":
            return None, "怪物没有【死者之页】"
        return holder, None

    @ACTION_REGISTRY.action("designate_death_page", group="daowen")
    def _action_designate_death_page(self, params: dict) -> dict:
        """走马灯：死者（由指挥者代为提交）指定同阵营接收者；掉落的书任何非怪物可夺。不花出手。"""
        from ..death_pages import designate, page_holders
        ref = params.get("receiver_ref", "")
        receiver = self.combat._combat_entity_refs().get(ref)
        if receiver is None:
            receiver = next((e for e in page_holders(self.state).values()
                             if str(e.runtime_id) == ref), None)
        error = designate(self.state, str(params.get("page_id", "")), receiver)
        if error:
            return {"success": False, "error": error}
        return {"success": True, "action": "走马灯指定",
                "result": {"receiver": receiver.name, "pages": receiver.death_page_count,
                           "death_book": receiver.death_book}}

    @ACTION_REGISTRY.action("undefine_spell", group="daowen")
    def _action_undefine_spell(self, params: dict) -> dict:
        """移除一个法术定义（不花出手）。

        - 自创法术：从 entity.spells 移除（battle 作用域法术本来就会在战终被
          引擎自动清除；本入口用于战斗中主动放弃）；
        - 自定义法术：移除当前定义；
        - 瞬发法术不产生绑定，因此不在此列。
        """
        player = self.state.player
        if player is None:
            return {"success": False, "error": "没有玩家"}
        spell_name = params.get("spell_name", "")
        if not isinstance(spell_name, str) or not spell_name.strip():
            return {"success": False, "error": "必须提交spell_name"}
        spell_name = spell_name.strip()
        known_custom = any(sp.name == spell_name for sp in player.spells)
        if not known_custom:
            return {"success": False, "error": f"玩家当前没有自定义法术【{spell_name}】的定义"}
        removed = self.combat.undefine_spell(player, spell_name)
        return {"success": True, "action": f"移除法术【{spell_name}】",
                "result": {"spell_name": spell_name, "removed": removed,
                           "cost": "无（移除不花出手）",
                           "remaining_bindings": self.combat.spell_bindings(player)}}

    @ACTION_REGISTRY.action("use_resonance", group="daowen")
    def _action_use_resonance(self, params: dict) -> dict:
        """使用残韵。actor_ref 指定施法者（默认 player:0），使守擂者等轮回者也能用自己
        的残韵转化敌人道纹并让自己获得转化后道纹——与挑战者共用同一套机制。"""
        source = params.get("source_daowen", "")
        rtype = params.get("resonance_type", "")
        actor_ref = params.get("actor_ref", "player:0")
        refs = self.combat._combat_entity_refs()
        actor = refs.get(actor_ref)
        if actor is None:
            return {"success": False, "error": f"找不到actor_ref: {actor_ref}"}
        # 施法者残韵核心耐久：玩家侧经 State.resonance_core，守擂者等非玩家轮回者
        # 严格用自己实体级核心（真实准备量，无则 0）。绝不回落借他人的库存——
        # 「有就有，没有就没有」，不给没准备的对手塞残韵。三种残韵合并后类型只决定
        # 变化方向，统一消耗核心耐久。
        if actor is self.state.player:
            stock = self.state.resonance_core
        else:
            stock = getattr(actor, "resonance_core", None)
            if stock is None:
                # 兼容旧桩/旧调用：类型→数量 dict。
                _legacy = getattr(actor, "resonance", None) or {}
                stock = _legacy.get(rtype, 0) if isinstance(_legacy, dict) else 0
        try:
            stock = int(stock)
        except (TypeError, ValueError):
            stock = 0
        if stock <= 0:
            return {"success": False, "error": f"没有可用的残韵核心耐久（当前：{stock}）"}

        player = self.state.player
        if not player:
            return {"success": False, "error": "没有玩家"}

        holder, holder_err = self._find_resonance_holder(source, params.get("target_ref", "") or "")
        if holder_err:
            return {"success": False, "error": holder_err}

        caster_has = holder is actor

        # 路径双向后，同一（源道纹, 残韵类型）可能通向两个相邻节点
        # （例：【杀伐】的【反转】通向【再生】与【封印】）。歧义时不替发动者挑，
        # 必须显式提交 target_daowen；未指定则原样拒绝并列出候选（残韵不消耗）。
        target_daowen = params.get("target_daowen", "") or ""

        result = ResonanceEngine.apply_resonance(
            source, rtype,
            caster_has_daowen=caster_has,
            target_has_daowen=True,
            resonance_stock=stock,  # 传入施法者残韵库存用于校验
            target_daowen=target_daowen,
        )

        if not result["success"]:
            return {"success": False, "error": result["error"]}

        dest = result["target"]
        self_use = holder is actor
        from ..gamedata import INNATE_DAOWEN as _INNATE_SET, non_page_daowen as _non_page_set
        _non_page = _non_page_set()

        def _page_of(name: str) -> int:
            return 0 if name in _non_page else 1

        def _pages_full(ent) -> bool:
            if getattr(ent, "entity_type", "") == "怪物":
                return False
            _acquired = getattr(ent, "acquired_daowen", None)
            _used = (len(_acquired) if _acquired is not None
                     else len([n for n in getattr(ent, "dao_wen", {}) if n not in _non_page]))
            return _used >= int(getattr(ent, "daowen_capacity", 10) or 10)

        # 同名唯一（规则6）：持有者已持有新道纹时该次未生效，不消耗核心。
        if dest in holder.dao_wen:
            return {"success": False,
                    "error": f"{holder.name}已持有【{dest}】，该次残韵未生效"}

        # 朋友/员工（D4）：自主经残韵获得普通后天道纹拒绝；先天来路（残韵反向）
        # 与他人给予（施法者为他人）照常。
        if getattr(actor, "entity_type", "") in ("朋友", "员工") and dest not in _INNATE_SET:
            return {"success": False,
                    "error": f"{actor.name}不能自主经残韵获得普通后天道纹【{dest}】"}

        capacity_error = self._conversion_capacity_error(holder, source, dest)
        if capacity_error:
            return {"success": False, "error": capacity_error}

        # 持有者页数：自用保留母本（新增占页）、出土保留原纹同理；他人替换页数变化校验。
        _retain = self_use or self._excavation_rule(holder) is not None
        _delta = _page_of(dest) - (0 if _retain else _page_of(source))
        if _delta > 0 and _pages_full(holder):
            return {"success": False,
                    "error": f"{holder.name}满页，该次残韵未生效"}

        # 施法者获得满页（Q09）：施法者二选一——放弃获得，或以 replace_daowen
        # 自选自身一种后天道纹替换腾页；代码不得代选（旧自动以源道纹腾页已删）。
        replaced_daowen = None
        if (not self_use and dest not in actor.dao_wen and _page_of(dest) > 0
                and _pages_full(actor)):
            _cand = str(params.get("replace_daowen") or "")
            if _cand:
                if _cand not in actor.dao_wen:
                    return {"success": False,
                            "error": f"施法者未持有可替换道纹【{_cand}】，该次残韵未生效"}
                if _page_of(_cand) == 0:
                    return {"success": False,
                            "error": f"【{_cand}】是先天道纹，不占页，不能以它腾页，该次残韵未生效"}
                replaced_daowen = _cand
            else:
                return {"success": False,
                        "error": (f"施法者【{actor.name}】满页：二选一——以 replace_daowen 自选自身"
                                  f"一种后天道纹替换腾页后获得【{dest}】，或放弃本次获得；"
                                  f"该次残韵未生效，不消耗残韵核心")}

        # 路径与持有者均已确认，此时才消耗（规则1：未生效不消耗）。
        # 玩家的核心在 State.relics，其它轮回者在实体级 relics——与读取侧同一池。
        if actor is self.state.player:
            self.state.resonance_core = stock - 1
        else:
            actor.resonance_core = stock - 1

        if self_use:
            # 自用分支：保留母本，施法者永久获得新道纹，不改写持有者原道纹。
            # 【出土】余次仍按次消耗（自用保留与出土保留同为一次「变化保留」）。
            holder_changed = False
            granted = self._grant_transformed_daowen(actor, dest)
            _rule = self._excavation_rule(holder)
            if _rule is not None:
                _rule.value -= 1
                if _rule.value == 0:
                    holder.status_effects.remove(_rule)
        else:
            # 他人分支：目标道纹永久替换，施法者同时永久获得新道纹。
            holder_changed = self._permanently_convert_daowen(holder, source, dest)
            if replaced_daowen is not None:
                actor.dao_wen.pop(replaced_daowen, None)
            granted = self._grant_transformed_daowen(actor, dest)
        # 残韵只改变道纹**种类**。条文明确「道纹种类不影响常规救赎判定」，
        # 且救赎只在生命/血限/异变变化后检查（engine/redemption_triggers.py），
        # 因此这里不设救赎检查点——不以"目标是怪物"为由另开一条通路。
        redemption = None

        second = params.get("second_target_ref", "")
        second_source_daowen = params.get("second_source_daowen", "")
        second_log = None
        # 【同魂笔】按**持有者阵营**结算：施法者自己持有即生效（敌方轮回者从
        # opponent_relics 读取），玩家侧朋友/员工施法时也认玩家本局的同魂笔。
        # 旧式/桩状态（只有 state.relics）退回原口径，按玩家遗物池判定。
        relic_active = getattr(self.state, "_relic_active", None)
        if callable(relic_active):
            pen_active = (relic_active(actor, "同魂笔")
                          or (self.state.on_player_side(actor)
                              and relic_active(self.state.player, "同魂笔")))
        else:
            from ..models import relic_passive_works
            pen_active = any(
                getattr(r, "name", "") == "同魂笔" and relic_passive_works(r)
                for r in (getattr(self.state, "relics", ()) or ()))
        if second and pen_active:
            if not second_source_daowen:
                second_log = "同魂笔：必须指定second_source_daowen(第二个目标身上要受影响的道纹)，未生效"
            else:
                second_entity = self.combat._combat_entity_refs().get(second)
                if second_entity is None:
                    second_log = f"同魂笔：找不到目标引用{second}，未生效"
                elif second_source_daowen not in second_entity.dao_wen:
                    second_log = f"同魂笔：{second}未持有{second_source_daowen}，未生效"
                else:
                    r2 = ResonanceEngine.apply_resonance(
                        second_source_daowen, rtype,
                        caster_has_daowen=(second_entity is actor),
                        target_has_daowen=True,
                        target_daowen=params.get("second_target_daowen", "") or "")
                    if r2.get("success") and r2["target"] in second_entity.dao_wen:
                        r2 = {"success": False,
                              "error": f"{second_entity.name}已持有【{r2['target']}】，该次残韵未生效"}
                    if r2.get("success"):
                        capacity_error = self._conversion_capacity_error(
                            second_entity, second_source_daowen, r2["target"])
                        if capacity_error:
                            r2 = {"success": False, "error": capacity_error}
                    if r2.get("success"):
                        new_name = r2["target"]
                        if second_entity is not actor:
                            self._permanently_convert_daowen(second_entity, second_source_daowen, new_name)
                        else:
                            _rule2 = self._excavation_rule(second_entity)
                            if _rule2 is not None:
                                _rule2.value -= 1
                                if _rule2.value == 0:
                                    second_entity.status_effects.remove(_rule2)
                        from ..models import consume_holder_passive_durability
                        _pen_holder = (actor if callable(relic_active) and relic_active(actor, "同魂笔")
                                       else self.state.player)
                        consume_holder_passive_durability(_pen_holder, "同魂笔", state=self.state)
                        if self._grant_transformed_daowen(actor, new_name):
                            second_log = f"同魂笔：{second_entity.name}的{second_source_daowen}永久变为{new_name}，施法者同时永久获得{new_name}"
                        else:
                            second_log = f"同魂笔：{second_entity.name}的{second_source_daowen}永久变为{new_name}；施法者已持有{new_name}"
                        # 同上：只改道纹种类，不新增救赎检查点（道纹已计入阈值公式，
                        # 但判定只在生命/血限/异变变化后触发）。
                    else:
                        second_log = f"同魂笔：{r2.get('error', '未知原因')}，未生效"
        payload = {
            "success": True,
            "action": f"残韵【{rtype}】{source} → {result['target']}",
            "result": result,
            "holder": holder.name,
            "holder_is_player": caster_has,
            "holder_changed": holder_changed,
            "self_use": self_use,
            "replaced_daowen": replaced_daowen,
            "original_preserved": dest != source and source in holder.dao_wen,
            "granted_daowen": dest if granted else None,
            "actor": actor.name,
            "second_target_log": second_log,
            "resonance_remaining": stock - 1
        }
        if redemption:
            payload["redemption"] = redemption
        return payload

    @ACTION_REGISTRY.action("choose_diandang_daowen", group="daowen")
    def _action_choose_diandang_daowen(self, params: dict) -> dict:
        """领取【典当】发现：从当前第一组3选1里选1种获得；不消耗出手。

        领取时重验学习口径（发现之后获得的道纹可能让候选过期）：
        本组全部过期→本组作废；所选不在本组→报错不消耗；承载已满→报错不消耗。
        战斗内/局外均可领取（无阶段门禁，避免待领卡死后续流程）。
        """
        player = self.state.player
        if not player:
            return {"success": False, "error": "没有玩家"}
        queue = self.state.pending_diandang_discoveries
        if not queue:
            return {"success": False, "error": "当前没有待领取的【典当】发现"}
        group = list(queue[0])
        forgotten = player.forgotten_daowen_names()
        valid = [n for n in group if n not in forgotten
                 and learnability_error(n, owned=set(player.dao_wen),
                                       region=self.state.current_region,
                                       known=DaoWenEngine.list_all()) is None]
        if not valid:
            queue.pop(0)
            return {"success": True, "action": "领取典当发现",
                    "result": {"discarded_group": group,
                               "remaining_groups": len(queue),
                               "note": "本组候选已全部过期（发现后已获得），本组作废"}}
        choice = params.get("daowen_name", "")
        if choice not in valid:
            return {"success": False, "error": "只能选择本组发现列出的道纹",
                    "choices": valid}
        cap = player.daowen_capacity
        if len(player.acquired_daowen) >= cap:
            return {"success": False,
                    "error": (f"死者之页承载不足：当前最多允许{cap}种道纹"
                              f"（四类共用{player.load_capacity}张死者之页），已占用页数{len(player.acquired_daowen)}种；"
                              f"本组发现保留，腾出额度后可重试")}
        player.dao_wen[choice] = DaoWenInstance(DaoWen(
            name=choice, formula="", cost_type="消耗",
            cost_formula="X", effect_formula=""))
        queue.pop(0)
        return {"success": True, "action": "领取典当发现",
                "result": {"granted": choice, "from_group": group,
                           "remaining_groups": len(queue),
                           "player_daowen": list(player.dao_wen)}}

    @ACTION_REGISTRY.action("lianxin_in_battle", group="daowen")
    def _action_lianxin_in_battle(self, params: dict) -> dict:
        """炼心（战斗中版）：不消耗出手，标记下一次数值型代价以生成龙心"""
        self.state.pending_lianxin = True
        return {
            "success": True,
            "action": "炼心(战斗中)",
            "result": {
                "pending_lianxin": True,
                "instruction": "不消耗本回合出手；下一次实际支付数值型代价后获得对应类型的龙心",
            }
        }

    # 2026-09-28：_pre_battle_wangyou 已删除（局外【忘忧】被删除，忘忧香效果为溢出回复转格挡）。

    # ==================== 衍生道纹 ====================

    def _derivative_recipient(self, ref: str):
        """接收者＝轮回者本人（默认）或现存朋友/员工/临时朋友；按 runtime_id 稳定查找。"""
        player = self.state.player
        if player is None:
            return None
        if not ref or ref in ("player", player.name, player.runtime_id):
            return player
        for group in (self.state.friends, self.state.employees, self.state.temp_friends):
            for entity in group:
                if entity.is_alive and ref in (entity.name, entity.runtime_id):
                    return entity
        return None

    @staticmethod
    def _pending_derivative(state) -> list[str]:
        return list(getattr(state, "pending_derivative_choices", []) or [])

    def _offer_derivative_choices(self, recipient, parent: str, *, source: str) -> list[str]:
        """从母本衍生池里随机列出至多 3 个未持有选项（不替玩家做选择）。"""
        remaining = [n for n in derivative_rules.pool_of(parent) if n not in recipient.dao_wen]
        choices: list[str] = []
        for slot in range(min(derivative_rules.DISCOVERY_OPTION_COUNT, len(remaining))):
            roll = self.dice.auto_roll(
                f"derivative_discovery_{parent}_{slot + 1}",
                remaining,
                context=f"{source}：母本【{parent}】衍生候选{slot + 1}",
            )
            choices.append(remaining.pop(roll["record"]["selected_index"]))
        return choices

    @ACTION_REGISTRY.action("derive_daowen", group="daowen",
                            allowed_phases=("in_combat",),
                            note="局内0出手衍生行动；代价残韵核心耐久1+属性点2")
    def _action_derive_daowen(self, params: dict) -> dict:
        """局内【衍生】行动（占0次主动出手，不结束回合）。

        母本道纹 → 支付残韵核心耐久1 + 属性点2 → 【发现】一种衍生道纹。
        """
        state = self.state
        if self._pending_derivative(state):
            return {"success": False,
                    "error": "已有待选择的衍生发现；请先领取、刷新或放弃"}
        recipient = self._derivative_recipient(str(params.get("recipient") or ""))
        if recipient is None:
            return {"success": False, "error": "衍生发现的接收者不存在或已离场"}
        parent = str(params.get("source_daowen") or "")
        if derivative_rules.is_derivative(parent):
            return {"success": False, "error": "衍生道纹不能再作为母本衍生"}
        if parent not in recipient.dao_wen:
            return {"success": False, "error": f"接收者【{recipient.name}】未持有母本道纹【{parent}】"}
        pool = derivative_rules.pool_of(parent)
        if not pool:
            return {"success": False, "error": f"母本【{parent}】没有衍生道纹池"}
        unowned = [n for n in pool if n not in recipient.dao_wen]
        if not unowned:
            return {"success": False,
                    "error": f"母本【{parent}】的衍生道纹已全部持有，无需再衍生"}
        if state.resonance_core < derivative_rules.DERIVE_CORE_COST:
            return {"success": False, "error": "衍生发现需要残韵核心耐久1"}
        if state.attribute_points < derivative_rules.DERIVE_ATTRIBUTE_COST:
            return {"success": False, "error": "衍生发现需要属性点2"}
        if len(recipient.acquired_daowen) >= recipient.daowen_capacity:
            return {"success": False,
                    "error": (f"【{recipient.name}】没有空余死者之页承载新的衍生道纹；"
                              "每个衍生道纹独立占用 1 张死者之页")}

        # 全部前置条件通过后才付费（不生效不扣费）。
        state.resonance_core = state.resonance_core - derivative_rules.DERIVE_CORE_COST
        state.attribute_points -= derivative_rules.DERIVE_ATTRIBUTE_COST
        choices = self._offer_derivative_choices(recipient, parent, source="衍生发现")
        state.pending_derivative_choices = choices
        state.pending_derivative_parent = parent
        state.pending_derivative_recipient = recipient.runtime_id
        return {"success": True, "action": "衍生发现",
                "result": {"parent": parent, "recipient": recipient.name,
                           "choices": list(choices),
                           "cost": "残韵核心耐久1、属性点2",
                           "next_actions": ["choose_derivative_daowen",
                                            "refresh_derivative_choices"]}}

    @ACTION_REGISTRY.action("refresh_derivative_choices", group="daowen",
                            allowed_phases=("in_combat",),
                            note="局内0出手；重新支付属性点2刷新衍生选项")
    def _action_refresh_derivative_choices(self, params: dict) -> dict:
        """局内 0 出手：对本次结果不满意，重新支付属性点2，刷新 3 个未持有选项。"""
        state = self.state
        if not self._pending_derivative(state):
            return {"success": False, "error": "当前没有待选择的衍生发现"}
        recipient = self._derivative_recipient(getattr(state, "pending_derivative_recipient", ""))
        if recipient is None:
            return {"success": False, "error": "衍生发现的接收者已离场"}
        if state.attribute_points < derivative_rules.REFRESH_ATTRIBUTE_COST:
            return {"success": False, "error": "属性点不足以支付刷新选项的属性点2"}
        parent = getattr(state, "pending_derivative_parent", "")
        if not derivative_rules.pool_of(parent):
            return {"success": False, "error": f"母本【{parent}】没有衍生道纹池"}
        state.attribute_points -= derivative_rules.REFRESH_ATTRIBUTE_COST
        choices = self._offer_derivative_choices(recipient, parent, source="衍生刷新")
        state.pending_derivative_choices = choices
        return {"success": True, "action": "刷新衍生选项",
                "result": {"parent": parent, "recipient": recipient.name,
                           "choices": list(choices), "cost": "属性点2"}}

    @ACTION_REGISTRY.action("choose_derivative_daowen", group="daowen",
                            allowed_phases=("in_combat",),
                            note="局内0出手；领取或放弃本次衍生发现")
    def _action_choose_derivative_daowen(self, params: dict) -> dict:
        """局内 0 出手：从本次【发现】结果里显式选择一种衍生道纹获取（或放弃）。"""
        state = self.state
        choices = self._pending_derivative(state)
        if not choices:
            return {"success": False, "error": "当前没有待选择的衍生发现"}
        recipient = self._derivative_recipient(getattr(state, "pending_derivative_recipient", ""))
        if recipient is None:
            return {"success": False, "error": "衍生发现的接收者已离场"}
        if params.get("abandon"):
            state.pending_derivative_choices = []
            state.pending_derivative_parent = ""
            state.pending_derivative_recipient = ""
            return {"success": True, "action": "放弃衍生发现",
                    "result": {"abandoned": choices,
                               "note": "已付出的代价不退；可重新支付完整代价再次衍生"}}
        name = str(params.get("daowen_name") or "")
        parent = getattr(state, "pending_derivative_parent", "")
        if name not in choices:
            return {"success": False, "error": "只能选择本次发现列出的衍生道纹",
                    "choices": list(choices)}
        if derivative_rules.parent_of(name) != parent:
            return {"success": False, "error": "该衍生道纹不属于本次母本的衍生池"}
        if name in recipient.dao_wen:
            state.pending_derivative_choices = []
            return {"success": True, "action": "领取衍生道纹",
                    "result": {"granted": None, "note": f"已持有【{name}】，本次发现作废"}}
        if len(recipient.acquired_daowen) >= recipient.daowen_capacity:
            return {"success": False,
                    "error": (f"【{recipient.name}】没有空余死者之页承载【{name}】；"
                              "本次发现保留，腾出空页后可重试")}
        spec = derivative_rules.BY_NAME.get(name)
        recipient.dao_wen[name] = DaoWenInstance(DaoWen(
            name=name, formula=f"{name}X", cost_type=spec.cost_kind if spec else "消耗",
            cost_formula=spec.cost_text if spec else "X", effect_formula=spec.effect_text if spec else ""))
        state.pending_derivative_choices = []
        state.pending_derivative_parent = ""
        state.pending_derivative_recipient = ""
        return {"success": True, "action": "领取衍生道纹",
                "result": {"granted": name, "parent": parent,
                           "recipient": recipient.name,
                           "pages_used": recipient.pages_used,
                           "daowen": list(recipient.dao_wen)}}
