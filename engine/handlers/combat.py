"""战斗回合行动：战始/战终、攻击准备与结算、怪物阶段、两阶段提交、回合、重开。

2026-11-03 从 `engine/api.py` **原样搬出**（只搬位置，不改逻辑），作为
`GameEngine` 的 mixin 挂回；`@ACTION_REGISTRY.action(...)` 声明归属，
`_dispatch_action` 查表即命中。
"""
from __future__ import annotations

import copy
import math
import uuid

from ..action_registry import ACTION_REGISTRY
from ..combat_events import register_combat_event_observer
from ..consumables import apply_battle_end_durability_recovery
from ..effect_context import context_only, make_context, normalize_context
from ..gamedata import INNATE_DAOWEN
from ..enums import CombatSubphase, GamePhase, TriggerTiming
from ..models import COST_MARKER_NAMES, Entity, StatusEffect
from ..monster_phase_contract import MONSTER_PHASE_SUBMISSION_INSTRUCTION
from ..npc_consumables import auto_use_consumables
from ..yaoguai import find_owned_yaoguai, owned_yaoguai


class CombatHandlersMixin:
    """战斗回合行动处理器。宿主类：`GameEngine`。"""
    # ---------- 2026-09-28 新回合动作：cast/rest ----------

    # 2026-12-07 用户裁定：旧的独立「逃跑」行动（及其公式价）整体删除——
    # 所有脱离战斗统一走【逃离】道纹的发动流程，
    # 见 DaowenHandlersMixin._action_use_daowen / DaowenEffectMixin._apply_taoli_effect。
    # 【血翼／烬翼·立刻逃跑】的遗物效果仍是内部直接脱战，共用
    # GameEngine._force_disengage（唯一脱战实现）。

    @ACTION_REGISTRY.action("declare_evolution", group="combat")
    def _action_declare_evolution(self, params: dict) -> dict:
        """怪物进化：发动【原初X】支付异变5X，借目标自身未拥有的随机X种道纹（引擎直接结算）"""
        monster_name = params.get("monster", "")
        # 同名重复抽 + 封印尸体仍留在 state.enemies：必须跳过已命零/已移出的，
        # 否则会命中第一具尸体并报「已命零」，活着的同名困境怪永远进化不了。
        monster = next((e for e in self.state.enemies
                        if e.name == monster_name and self.state.enemy_combat_active(e)), None)

        if not monster:
            return {"success": False, "error": f"找不到存活的怪物: {monster_name}"}

        if params.get("daowen"):
            return {"success": False,
                    "error": "原初X不再指定单种道纹：提交 x 与可选 target_ref/target，"
                             "引擎随机借用目标自身未拥有的X种"}
        try:
            x = int(params.get("x", 1))
        except (TypeError, ValueError):
            return {"success": False, "error": "X必须为整数"}
        target = None
        refs = self.combat._combat_entity_refs()
        if params.get("target_ref"):
            target = refs.get(params["target_ref"])
            if target is None:
                return {"success": False, "error": f"找不到目标引用: {params['target_ref']}"}
        elif params.get("target"):
            matches = [e for e in refs.values() if e.name == params["target"]]
            if len(matches) != 1:
                return {"success": False,
                        "error": f"目标名须唯一命中在场角色: {params['target']}"}
            target = matches[0]

        return self.combat.execute_evolution(monster, x, target)

    @ACTION_REGISTRY.action("prepare_monster_phase", group="combat")
    def _action_prepare_monster_phase(self, params: dict) -> dict:
        """第一阶段：只返回合法选项，绝不替AI选择道纹或目标。

        返回当前敌方优先权下所有可行动者的快照；可以逐个actor提交，也可提交完整批次。
        侧回终由中央行动路径在该方确实结束或耗尽本回合行动能力时结算，不在准备阶段提前触发。
        """
        if self.state.pending_monster_phase:
            return {"success": False, "error": "已有待提交的怪物阶段决策"}
        # 空优先权＝尚无优先权记录（手工构造的战斗、旧存档、回始前的中间态）：
        # 既然此刻是在准备敌方行动，就按「敌方持有优先权」记录，避免出现
        # 「当前轮到，」这类无主语拒绝；正常战斗在 battle_start 已写入 turn_side。
        if not self.state.turn_side:
            self.state.turn_side = "opponent_side"
        # 敌方这一侧根本没法出手（没有参战者、已被清场、或本回合余手用尽）：
        # 没有可准备的行动，按【跳过】结束敌方回合即可。若不先判这一步，
        # `_normalize_priority()` 会把优先权归位给玩家，紧接着的闸门就以
        # 「当前轮到player_side」拒绝——而调用方（驱动/夹具）在「场上已无怪」时
        # 准备怪物阶段是完全合法的收尾步骤。
        if self.combat.queue_active() and not self.combat._spell_stack:
            current = self.combat.current_actor()
            if current is None or (not self._turn_side_can_act("opponent_side")):
                if current is None:
                    self.state.combat_subphase = CombatSubphase.AWAIT_ROUND_END.value
                return {"success": True, "action": "敌方无可用出手", "skipped": True,
                        "result": {"token": None, "spell_logs": [], "skipped": [], "actors": []}}
        elif not self._turn_side_can_act("opponent_side"):
            # 优先权确实在敌方这一侧、而敌方拿不出行动：按【跳过】把它的回合收掉，
            # 由 _advance_priority_skip 统一处理子阶段（双方都无余手 → await_round_end）。
            self.state.turn_side = "opponent_side"
            self._advance_priority_skip()
            return {"success": True, "action": "敌方无可用出手，按【跳过】结束其回合",
                    "skipped": True,
                    "result": {"token": None, "spell_logs": [], "skipped": [], "actors": [],
                               "note": "敌方这一侧没有可行动者；无需resolve_monster_phase"},
                    "instruction": "继续当前优先权，或双方余手用尽后进入回终"}
        # 优先权只属于还能出手的一方：对方没有参战者/已用尽出手时自动归位。
        self._normalize_priority()
        # 优先权闸门对所有战斗一致：只有敌方持有优先权时才能准备怪物行动。
        # 观众（`in_combat=False`）不产生出手权，因此它的场景天然不会把优先权
        # 交到玩家侧——不需要按模式开口子。
        if (self.state.combat_subphase == CombatSubphase.AWAIT_ROUND_END.value
                and not self._turn_side_can_act("player_side")
                and not self._turn_side_can_act("opponent_side")):
            return {"success": True, "action": "双方均已无可用出手，进入回终",
                    "skipped": True,
                    "result": {"token": None, "spell_logs": [], "skipped": [], "actors": []}}
        if (self.state.turn_side != "opponent_side"
                or "opponent_side" in self.combat._ended_turn_sides):
            return {"success": False,
                    "error": f"交替出手：当前轮到{self.state.turn_side}，不能准备怪物行动"}
        # 侧回终不在prepare/每次单行动后重复触发，统一由中央行动路径按
        # “该侧确实失去本回合行动能力”结算。
        spell_logs = []
        options = self.combat.prepare_monster_phase()
        if self.combat.queue_active():
            # 单人排队：只准备当前持有出手权的那一名敌方角色。
            current = self.combat.current_actor()
            refs = self.combat._combat_entity_refs()
            options["actors"] = [a for a in options["actors"] if refs.get(a["actor_ref"]) is current]
        if not options["actors"]:
            self._advance_priority_skip()
            return {"success": True, "action": "敌方无合法行动并跳过", "skipped": True,
                    "result": {"token": None, "spell_logs": spell_logs,
                               "skipped": options["skipped"], "actors": [],
                               "note": "没有可支付道纹或合法攻击目标；按【跳过】结束敌方回合"},
                    "instruction": "无需resolve_monster_phase；继续当前优先权或回终"}
        token = uuid.uuid4().hex
        self.state.pending_monster_phase = {"token": token, "round": self.state.current_round,
                                            "options": options}
        self.state.combat_subphase = CombatSubphase.MONSTER_ACTIONS.value
        return {"success": True, "action": "准备怪物阶段",
                "result": {"token": token, "spell_logs": spell_logs, **options},
                "instruction": MONSTER_PHASE_SUBMISSION_INSTRUCTION}

    def _monster_phase_submitter(self, choices, explicit_ref: str) -> str:
        """兼容由玩家客户端代交目标的旧请求；不代交行动选择。"""
        if explicit_ref:
            return explicit_ref
        player = self.state.player
        if player is None or not isinstance(choices, list):
            return ""
        refs = self.combat._combat_entity_refs()
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            entity = refs.get(str(choice.get("actor_ref") or ""))
            if entity is None:
                continue
            controller = self.combat.caozuo_controller_ref(entity)
            if controller and controller == str(player.runtime_id):
                return controller
        return ""

    @ACTION_REGISTRY.action("resolve_monster_phase", group="combat")
    def _action_resolve_monster_phase(self, params: dict) -> dict:
        """第二阶段：验证完整选择与一次性token，通过后统一结算。

        提交失败时战斗状态由事务整体回滚（零副作用），pending保持有效：
        AI用同一token修正后重交即可，失败提交不得把战斗锁死在怪物阶段
        。仅当prepare快照本身失效（回合变化）时
        回滚pending并还原子阶段，让"重新prepare"成为可执行的恢复路径。
        """
        pending = self.state.pending_monster_phase
        if not pending:
            return {"success": False, "error": "请先调用prepare_monster_phase"}
        if params.get("token") != pending.get("token"):
            return {"success": False, "error": "怪物阶段token无效或已过期",
                    "recoverable": True, "token": pending.get("token"),
                    "instruction": "请使用上方当前有效token重新调用resolve_monster_phase"}
        if pending.get("round") != self.state.current_round:
            # 快照已跨回合失效：普通重提无意义，回滚pending让重新prepare可执行
            self._roll_back_monster_phase_pending()
            return {"success": False, "error": "回合已变化，请重新prepare_monster_phase",
                    "recoverable": True,
                    "instruction": "回合已变化，怪物阶段pending已回滚；"
                                   "请重新调用prepare_monster_phase获取最新token与合法选项"}
        try:
            results = self.combat.resolve_monster_phase(
                params.get("choices"), prepared=pending["options"],
                submitter_ref=self._monster_phase_submitter(params.get("choices"),
                                                           str(params.get("controller_ref") or "")),
            )
        except Exception as exc:
            # 状态已回滚、pending保持有效：同token修正后重交即可（不要重新prepare）
            return {"success": False, "error": str(exc), "recoverable": True,
                    "token": pending.get("token"),
                    "instruction": "提交被拒绝且已整体回滚（零副作用），token仍有效；"
                                   "请修正选择后用同一token重新调用resolve_monster_phase"}
        self.state.pending_monster_phase = {}
        # 【敌回终】由中央侧回终结算在该方真正失去行动能力时触发；
        # 单个怪物行动结束不等于整个敌方回合结束。
        enemy_round_end_spells = []
        # resolve 可逐个提交一个actor，也可把prepare快照中的全部actor组成完整批次；
        # 结算后的子阶段只由一条通用规则决定：任一侧还有能出手的参战者，就回到 player_actions
        # 继续交替；双方都没有余手才进入 await_round_end。
        # 死斗、养蛊场、普通战斗共用这一条——不再按模式分支。
        # 【逃离】达标的行动会在结算里直接脱战（phase 已回到 pre_battle）：
        # 那场战斗已经结束，不能再把子阶段写成 await_round_end。
        if self.state.phase != GamePhase.IN_COMBAT.value:
            self.state.combat_subphase = ""
        elif self._turn_side_can_act("player_side") or self._turn_side_can_act("opponent_side"):
            self.state.combat_subphase = CombatSubphase.PLAYER_ACTIONS.value
        else:
            self.state.combat_subphase = CombatSubphase.AWAIT_ROUND_END.value
        player_dead = (self.state.player is None) or (not self.state.player.is_alive)
        return {
            "success": True,
            "action": "结算怪物阶段",
            "result": {"entries": len(results), "player_dead": player_dead,
                       "player_hp": self.state.player.current_hp if self.state.player else 0,
                       "details": results, "spell_logs": enemy_round_end_spells},
        }

    @ACTION_REGISTRY.action("monster_phase", group="combat")
    def _action_monster_phase(self, params: dict) -> dict:
        """拒绝旧版固定策略入口，防止绕过两阶段AI显式决策。"""
        return {"success": False,
                "error": "monster_phase已停用；请依次调用prepare_monster_phase与resolve_monster_phase"}

    @ACTION_REGISTRY.action("resolve_ally_phases", group="combat")
    def _action_resolve_ally_phases(self, params: dict) -> dict:
        """一名无命令友方自主结算一手；不得在单次调用中批量行动。"""
        enemies = [e for e in self.state.enemies if e.is_alive]
        if not enemies:
            return {"success": True, "action": "朋友/员工自主行动",
                    "result": {"acted_count": 0, "allies": []}}
        candidate = None
        for prefix, entities in (("friend", self.state.friends),
                                 ("employee", self.state.employees)):
            for index, ally in enumerate(entities):
                if not ally.is_alive:
                    continue
                if prefix == "employee" and not ally.is_deployed:
                    continue
                if self.combat.chenni_round_blocked(ally) or not self.combat.can_act(ally):
                    continue
                if self.combat.queue_active() and ally is not self.combat.current_actor():
                    continue
                if ally.actions_used_this_round >= self._action_budget_of(ally):
                    continue
                candidate = (prefix, index, ally)
                break
            if candidate is not None:
                break
        if candidate is None:
            return {"success": True, "action": "朋友/员工自主行动",
                    "result": {"acted_count": 0, "allies": []}}

        prefix, index, ally = candidate
        ally_ref = f"{prefix}:{index}"
        target = min(enemies, key=lambda e: e.current_hp)
        entry = {"ally": ally.name, "actions": [],
                 "consumables": auto_use_consumables(self.combat, ally)}
        cast = None
        # 自主顺序（2026-12-09 裁定：攻击＝阴阳，攻击流程与太极已删除）：
        # 后天道纹 → 先天伤害项（阴阳）。聚能／召唤只把出手机会换成资源/造物，自主角色不选。
        innate_damage = {"阴阳"}

        def _try_daowen(names):
            for name in names:
                # 背负：自我伤害类，自主角色不得自行发动。
                if not ally.can_use_daowen(name) or name == "背负":
                    continue
                daowen_x = self._ally_daowen_x(ally, name, target)
                if daowen_x < 1:
                    continue
                extra = {}
                if params.get("target_ref"):
                    extra["controller_ref"] = params.get("controller_ref") or "player:0"
                ally_target_ref = (params.get("target_ref")
                                   or f"enemy:{self.state.enemies.index(target)}")
                if name == "变形":
                    # 变形X：自主施放与玩家同一契约——自己挑 X 个目标、逐个挑种族。
                    # 目标池＝当前可选的敌方角色（不够 X 个就按实际数降 X）；
                    # 种族固定「NPC」（对敌方而言是弱化），不再是旧的「1人·造物」特例。
                    refs_now = self.combat._combat_entity_refs()
                    picks = [ref for ref, entity in refs_now.items()
                             if ref.startswith("enemy:")
                             and entity.is_alive and entity is not ally]
                    picks = picks[:daowen_x]
                    if not picks:
                        continue
                    daowen_x = len(picks)
                    extra["targets"] = [{"target_ref": ref, "identity": "NPC"}
                                        for ref in picks]
                use = self._execute_nested_action("use_daowen", {
                    "actor_ref": ally_ref, "daowen_name": name, "x": daowen_x,
                    "target_ref": ally_target_ref,
                    "trigger_spell_choices": {}, **extra})
                if use.get("success"):
                    return {"kind": "daowen", "name": name, "target": target.name,
                            "x": daowen_x, "detail": use.get("result")}
            return None

        cast = _try_daowen([n for n in ally.dao_wen if n not in INNATE_DAOWEN])
        if cast is None:
            cast = _try_daowen([n for n in ally.dao_wen if n in innate_damage])
        if cast is None:
            if self.combat.queue_active():
                self._advance_priority_skip(ally)
            return {"success": True, "action": "朋友/员工自主行动",
                    "result": {"acted_count": 0, "allies": [entry],
                               "note": f"{ally.name}没有可用道纹，本轮无事可做"}}
        entry["actions"].append(cast)
        return {"success": True, "action": "朋友/员工自主行动",
                "result": {"acted_count": 1, "allies": [entry]}}

    @ACTION_REGISTRY.action("command_ally", group="combat")
    def _action_command_ally(self, params: dict) -> dict:
        """轮回者用语言命令[朋友]/[员工]行动（发动道纹/护卫/黄符施法）。

        指令格式（白名单，非命中即拒绝，不猜测）：
          「发动 <道纹名>」「用 <道纹名> [打/对 <目标名>]」 → 发动道纹
          「发动 <法术名> [打 <目标名>]」+ spell_steps → 施放【黄符】授予的法术
            （2026-10-14 审计F4；法术须经黄符获授且在本场有效）
          「护卫 [X]」「保护我 [X]」「挡伤 [X]」「替我挡 [X]」 → 无消耗强制护卫：
            该[朋友]/[员工]替轮回者承担下X次受到的伤害（X默认1，1~9）。
            机制=对盟友强制施加背负标记（复用护卫标记的伤害重定向），
            不消耗盟友出手、不消耗法力，视为轮回者的指挥能力。
        目标名缺省时取当前存活敌人中当前生命最少者。
        """
        ally_ref = params.get("ally_ref", "")
        instruction = params.get("instruction", "")
        if not isinstance(instruction, str) or not instruction.strip():
            return {"success": False,
                    "error": "指令为空；合法格式：发动 <道纹名> [打 <目标名>] / 护卫 [X]"}
        instruction = instruction.strip()
        refs = self.combat._combat_entity_refs()
        ally = refs.get(ally_ref)
        if ally is None or not ally.is_alive:
            return {"success": False, "error": "ally_ref必须指向一名存活[朋友]/[员工]"}
        if ally.entity_type not in ("朋友", "员工"):
            return {"success": False, "error": "只有[朋友]/[员工]可被语言命令"}

        # ---- 护卫指令：无消耗强制挡伤（对盟友施加背负标记，复用重定向逻辑） ----
        for verb in self._ALLY_GUARD_VERBS:
            if instruction.startswith(verb):
                rest = instruction[len(verb):].strip()
                x = 1
                if rest:
                    try:
                        x = int(rest)
                    except (TypeError, ValueError):
                        return {"success": False,
                                "error": f"护卫次数必须是1~9的整数：{rest!r}"}
                if not (1 <= x <= 9):
                    return {"success": False, "error": "护卫次数必须是1~9的整数"}
                player = self.state.player
                if player is None or not player.is_alive:
                    return {"success": False, "error": "轮回者不在场，无法护卫"}
                # 强制施加背负：盟友下X次替轮回者承担伤害（无消耗，不占盟友出手）
                # 存 runtime_id 而非实体引用
                ally._beifu_left = max(getattr(ally, "_beifu_left", 0) or 0, x)
                ally._beifu_target = player.runtime_id
                ally.add_status(StatusEffect(name="背负", value=x, remaining_rounds=-1,
                                            source=player.name))
                player.add_status(StatusEffect(name="被背负", value=x, remaining_rounds=-1,
                                               source=ally.name))
                return {"success": True, "action": f"命令{ally.name}护卫轮回者",
                        "result": {"ally": ally.name, "guard_times": x,
                                   "note": f"{ally.name}将替轮回者承担下{x}次受到的伤害"
                                           f"（无消耗强制施加，剩余{ally._beifu_left}次）"}}

        enemies = [e for e in self.state.enemies if e.is_alive]
        if not enemies:
            return {"success": False, "error": "场上没有存活敌人"}

        def _resolve_target(name_hint: str = "", allow_allies: bool = False):
            """解析命令目标。allow_allies=False（攻击指令）只允许敌方；
            allow_allies=True（道纹指令）允许全场存活单位（轮回者/朋友/员工/怪物），
            使「发动再生 对 轮回者」这类治疗命令可行。
            「轮回者/我/我自己」是玩家别名（道纹指令保护队友时用）。"""
            if allow_allies and name_hint in ("轮回者", "我", "我自己"):
                pl = self.state.player
                return pl if (pl and pl.is_alive) else None
            if name_hint:
                pool = list(refs.values()) if allow_allies else list(enemies)
                matches = [e for e in pool if e.name == name_hint and e.is_alive]
                return matches[0] if len(matches) == 1 else None
            return min(enemies, key=lambda e: e.current_hp)

        # ---- 道纹指令：必须指令开头就是道纹动词；中间的"打/对"是目标分隔符 ----
        for verb in self._ALLY_DAOWEN_VERBS:
            if instruction.startswith(verb):
                rest = instruction.split(verb, 1)[1].strip()
                daowen = rest.split()[0] if rest else ""
                target_name = ""
                for sep in ("打", "对"):
                    if sep in rest:
                        target_name = rest.split(sep, 1)[1].strip()
                        break
                if daowen not in ally.dao_wen:
                    # 2026-10-14 审计F4：【黄符】施法——「发动 <法术名>」。
                    # 须经黄符获授（授权在本场有效）；steps 由 spell_steps 结构化提交。
                    granted = next((sp for sp in ally.spells if sp.name == daowen), None)
                    if granted is not None and (ally.runtime_id, daowen) in self.state.huangfu_grants():
                        steps = params.get("spell_steps")
                        if not isinstance(steps, list) or not steps:
                            return {"success": False,
                                    "error": f"命令{ally.name}施放「{daowen}」须用spell_steps提交每步决策"}
                        target = _resolve_target(target_name, allow_allies=True)
                        if target is None:
                            return {"success": False,
                                    "error": f"找不到目标「{target_name}」；合法格式：发动 <法术名> 打 <目标名>"}
                        spell_target_ref = next((ref for ref, ent in refs.items() if ent is target), "")
                        cast = self._execute_nested_action("cast", {
                            "actor_ref": ally_ref, "huangfu_spell": daowen,
                            "controller_ref": params.get("controller_ref") or "player:0",
                            "target_ref": spell_target_ref, "steps": steps,
                            "max_iterations": params.get("spell_max_iterations")})
                        if not cast.get("success"):
                            return cast
                        return {"success": True, "action": f"命令{ally.name}施放{daowen}（黄符）",
                                "result": {"ally": ally.name, "instruction": instruction,
                                           "spell": daowen, "target": target.name,
                                           "detail": cast.get("result")}}
                    return {"success": False,
                            "error": f"{ally.name}未持有道纹「{daowen}」；持有：{list(ally.dao_wen)}"}
                # 道纹指令允许指定我方目标（再生/庇护保护队友），按全场解析
                target = _resolve_target(target_name, allow_allies=True)
                if target is None:
                    return {"success": False,
                            "error": f"找不到目标「{target_name}」；合法格式：发动 <道纹名> 打 <目标名>"
                                     "（保护类道纹可指向轮回者/队友）"}
                target_ref = next((ref for ref, ent in refs.items() if ent is target), "")
                daowen_x = self._ally_daowen_x(ally, daowen, target)
                if daowen_x < 1:
                    return {"success": False,
                            "error": f"{ally.name}此刻不宜发动「{daowen}」"
                                     f"（一池制余量不足或代价付不起）"}
                use = self._execute_nested_action("use_daowen", {
                    "actor_ref": ally_ref, "daowen_name": daowen, "x": daowen_x,
                    "controller_ref": params.get("controller_ref") or "player:0",
                    "target_ref": target_ref,
                    "trigger_spell_choices": {}})
                if not use.get("success"):
                    return use
                return {"success": True, "action": f"命令{ally.name}发动{daowen}",
                        "result": {"ally": ally.name, "instruction": instruction,
                                   "daowen": daowen, "target": target.name,
                                   "detail": use.get("result")}}
        return {"success": False,
                "error": "无法解析指令；合法格式：发动 <道纹名> [打 <目标名>]"}

    @ACTION_REGISTRY.action("round_start", group="combat")
    def _action_round_start(self, params: dict) -> dict:
        """回始；完全平局死斗在每个新回合交换该回合首手方。"""
        relic_choices = params.get("relic_choices", {})
        self.combat.validate_round_start_relic_choices(relic_choices)
        result = self.combat.round_start(relic_choices)
        # 时间的偏爱把冷却改为战斗回合计时：每次回始递减，归零后即可发动。
        round_entities = {entity.runtime_id: entity for entity in (
            self.state.get_all_player_side() + self.state.get_all_enemy_side()
            + list(getattr(self.state, "temp_friends", []) or []))}.values()
        for entity in round_entities:
            if self.combat.chenni_round_blocked(entity):
                continue
            for instance in entity.dao_wen.values():
                if getattr(instance, "cooldown_rounds_remaining", 0) > 0:
                    instance.cooldown_rounds_remaining -= 1
        # 全局法术【回始】：双方共用同一个回始，持有者扫描覆盖两类 /
        # _action_prepare_monster_phase/_action_resolve_monster_phase 的敌回始接线。
        result["spell_logs"] = self._resolve_global_trigger_spells_for_action(
            TriggerTiming.ROUND_START.value, params)
        self.state.combat_subphase = CombatSubphase.PLAYER_ACTIONS.value
        return {"success": True, "action": "回始", "result": result}

    @ACTION_REGISTRY.action("round_end", group="combat")
    def _action_round_end(self, params: dict) -> dict:
        """回终"""
        # 全局法术【回终】必须在 combat.round_end() 真正清空法力/格挡之前结算——
        # "回终"是"回合即将结束"的那一刻，法术若挂在这个时点，理应还能花费
        # 本回合剩余的法力（否则「回终」这个时机会因为法力恒为0而变成实质上
        # 的伪接线，等同于没有真正实现）。这与"受到伤害前"必须在伤害落地前
        # 触发是同一个道理：时点名字里的"终/前"表示的是决策窗口的位置，
        # 不是"所有清算都做完之后才轮到法术"。
        spell_logs = self._resolve_global_trigger_spells_for_action(
            TriggerTiming.ROUND_END.value, params)
        result = self.combat.round_end(
            params.get("blood_lineage_cost_share_target_ref", ""),
            changmingxin_targets=params.get("changmingxin_targets") or {},
            changmingxin_target_ref=str(params.get("changmingxin_target_ref") or ""))
        result["spell_logs"] = spell_logs
        self.state.combat_subphase = CombatSubphase.AWAIT_ROUND_START.value

        # 提取多路径胜利结果（已由 combat.round_end 结算）
        alt_paths = [e for e in result.get("effects", [])
                     if isinstance(e, dict) and e.get("type") in
                     ("sculpture", "proliferation", "cancer", "debt_bind", "redemption")]

        # 检查怪物困境
        difficulties = []
        for monster in self.state.enemies:
            if monster.is_alive:
                diff = self.combat.check_monster_difficulty(monster)
                if diff:
                    difficulties.append(diff)

        return {
            "success": True,
            "action": "回终",
            "result": result,
            "victory_paths": alt_paths,
            "monster_difficulties": difficulties,
            "note": "多路径胜利（雕塑/癌变/还债）已结算；消耗品可在后续回合使用"
        }

    @ACTION_REGISTRY.action("restart_battle", group="combat")
    def _action_restart_battle(self, params: dict) -> dict:
        """恢复到本场战始前并按当前规则重新开始；不产生战斗奖励或战终结算。"""
        snapshot = self._battle_restart_snapshot
        if not snapshot:
            return {"success": False, "error": "本场没有可用的战始快照，无法重来"}
        self.state = copy.deepcopy(snapshot["state"])
        self.dice = copy.deepcopy(snapshot["dice"])
        self.combat.state = self.state
        self.combat.dice = self.dice
        self.combat._bind_intercept_hooks()
        register_combat_event_observer(self.state, self.combat)
        self._restore_combat_runtime(copy.deepcopy(snapshot["combat_runtime"]))
        # 重来本场时丢弃旧战斗遗留的中断、pending 和上次结果。
        self._pending_interrupts = []
        self._last_result = None
        start_params = copy.deepcopy(snapshot.get("battle_start_params") or {})
        result = self._action_battle_start(start_params)
        if not result.get("success"):
            return result
        result["action"] = "重来本场战斗"
        result["restart"] = True
        return result

    # ---- 第2批Q17/Q18 战始声明----

    def _map_declaration(self, ref, entity):
        """把声明引用（friend:N / employee:N / runtime_id / 对象）解析到当前参战者。"""
        if ref is None:
            return None
        if hasattr(ref, "runtime_id"):
            return ref
        if isinstance(ref, str):
            for e in self.state.get_all_player_side():
                if getattr(e, "runtime_id", "") == ref:
                    return e
            if ":" in ref:
                kind, _, num = ref.partition(":")
                try:
                    idx = int(num)
                except ValueError:
                    return None
                pool = {"friend": self.state.friends,
                        "employee": self.state.employees}.get(kind)
                if pool is not None and 0 <= idx < len(pool):
                    return pool[idx]
        return None

    def _declare_minghun_contract(self, relic_choices) -> list:
        """冥婚契约（Q18）：声明双方缔结本场配对；每场战始重建配对表（未声明即清空）。
        """
        logs = []
        choices = relic_choices if isinstance(relic_choices, dict) else {}
        decl = choices.get("冥婚契约")
        pairs = {}
        if decl:
            if (isinstance(decl, (list, tuple)) and len(decl) == 2
                    and isinstance(decl[0], (list, tuple))):
                decl = list(decl)
            elif isinstance(decl, dict) and "a" in decl and "b" in decl:
                decl = [[decl["a"], decl["b"]]]
            else:
                decl = [decl]
            used = set()
            for pair in decl:
                if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
                    logs.append({"type": "minghun", "error": f"配对声明非法：{pair!r}"})
                    continue
                a = self._map_declaration(pair[0], None)
                b = self._map_declaration(pair[1], None)
                if a is None or b is None or a is b:
                    logs.append({"type": "minghun", "error": f"配对双方无法定位：{pair!r}"})
                    continue
                if (not a.is_alive or not b.is_alive
                        or getattr(a, "is_departed", False)
                        or getattr(b, "is_departed", False)):
                    logs.append({"type": "minghun", "error": f"配对双方须存活且在场：{pair!r}"})
                    continue
                # 至少一方须持有【冥婚契约】（第2批Q18）。
                if not (self.combat._holds_named_item(a, "冥婚契约")
                        or self.combat._holds_named_item(b, "冥婚契约")):
                    logs.append({"type": "minghun", "error": f"配对至少一方须持有冥婚契约：{pair!r}"})
                    continue
                if (getattr(a, "runtime_id", "") in used
                        or getattr(b, "runtime_id", "") in used):
                    logs.append({"type": "minghun", "error": f"一方不可重复缔婚：{pair!r}"})
                    continue
                used.add(getattr(a, "runtime_id", ""))
                used.add(getattr(b, "runtime_id", ""))
                pairs[getattr(a, "runtime_id", "")] = getattr(b, "runtime_id", "")
                pairs[getattr(b, "runtime_id", "")] = getattr(a, "runtime_id", "")
                logs.append({"type": "minghun",
                             "pair": [getattr(a, "name", ""), getattr(b, "name", "")]})
        self.state.minghun_pairs = pairs
        return logs

    def _join_extra_monster_to_world_encounter(self, world, encounter, monster) -> None:
        """把战始额外怪（悬赏/事件）登记成真实地图单位并加入当前遭遇。

        任务单一（2026-12-29）：悬赏怪与事件怪在地图模式下必须真出现在地图，
        不能只在战斗容器里结算后就消失。
        """
        from ..world import WorldActorState
        actor_id = getattr(monster, "runtime_id", "") or f"extra-monster:{monster.name}"
        monster.runtime_id = actor_id
        position = encounter.location if encounter is not None else (1, 1)
        position = (max(0, min(world.map.width - 1, int(position[0]))),
                    max(0, min(world.map.height - 1, int(position[1]))))
        world.add_actor(WorldActorState(
            actor_id=actor_id, name=monster.name, kind="enemy",
            x=position[0], y=position[1], alive=bool(monster.is_alive),
            faction="monster", mode="autonomous"))
        if encounter is not None and actor_id not in encounter.participants:
            encounter.participants.append(actor_id)
        entities = list(getattr(self.state, "world_encounter_entities", []) or [])
        if all(entity is not monster for entity in entities):
            entities.append(monster)
        self.state.world_encounter_entities = entities
        world.record("extra_monster_spawned", actor_id, name=monster.name,
                     position=list(position))
        world.map.version += 1
        # `_world_from_state` 返回的是拷贝；不同步回 state.world_state，
        # 战终从旧 state 重建世界时这只怪就会凭空消失（探针④实测踩中）。
        self.state.world_state = world.to_dict()

    @ACTION_REGISTRY.action("battle_start", group="combat")
    def _action_battle_start(self, params: dict) -> dict:
        """战始：按进地区快照一次性出齐 N 只怪（无增援波次）→结算战始遗物。

        任务单一（2026-12-29）：
        * 地图遭遇：参战者就是地图上已有单位，不额外抽怪。
        * 非地图开战：也按快照一次性投放 N 只（N＝快照人数，兜底1），打完不刷新。
        * 悬赏额外怪与事件怪（追求者等）是快照之外加怪；地图模式必须真出现在
          地图并加入本场遭遇。
        战斗背景：文档"战斗背景：（名称与影响）"仅为战斗推演格式里的占位提示，
        正文未定义任何具体名称与机制效果，故本引擎不做机制化处理，留给叙事层自由发挥。
        """
        from ..monster_points import snapshot_points
        from ..monsters import generate_monster
        relic_choices = params.get("relic_choices", {})
        # 2026-12-10：启用槽上限/免费配装已删除；遗物状态由明灭负责。
        if params.get("active_relics") is not None:
            return {"success": False, "error": "启用槽上限已删除；遗物启用/停用请用先天道纹【明灭】（含自指）"}
        # 先完成全部静态校验，再抽怪；非法遗物参数不得消耗正式随机源。
        self.combat.validate_battle_start_relic_choices(relic_choices)
        world_encounter_id = params.get("world_encounter_id")
        world_battle = bool(world_encounter_id)
        # 演武场「直接对战」：调用方（webapp/lab.py）已造好对手实体，随战始注入，
        # 跳过随机出怪。只给工具层用，正式对局永远不传这个参数。
        injected_enemies = list(params.get("inject_enemies") or [])
        if injected_enemies and world_battle:
            return {"success": False,
                    "error": "inject_enemies 不能与 world_encounter_id 同时使用"}
        if any(not getattr(entity, "is_alive", False) for entity in injected_enemies):
            return {"success": False, "error": "inject_enemies 含已死亡单位"}
        world_participant_enemies = []
        if world_battle:
            try:
                world = self._world_from_state()
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            encounter = world.encounters.get(world_encounter_id)
            player_id = getattr(self.state.player, "runtime_id", "") if self.state.player else ""
            if encounter is None or not encounter.active or player_id not in encounter.participants:
                return {"success": False, "error": "world_encounter_id必须指向包含当前轮回者的有效地图遭遇"}
            enemy_by_id = {entity.runtime_id: entity for entity in self.state.enemies}
            companion_ids = {
                entity.runtime_id
                for group_name in ("friends", "employees", "temp_friends")
                for entity in (getattr(self.state, group_name, []) or [])
            }
            participant_ids = [actor_id for actor_id in encounter.participants if actor_id != player_id]
            if (not participant_ids
                    or any(actor_id not in enemy_by_id and actor_id not in companion_ids
                           for actor_id in participant_ids)):
                return {"success": False,
                        "error": "地图遭遇含有未映射到轮回者、队友或敌方实体的参与者"}
            # 友方地图单位可被同场遭遇记录，但由现有战斗阵营规则决定是否实际参战；
            # 只有敌方实体从敌方列表中移入本次战斗，避免把队友误当敌人。
            world_participant_enemies = [
                enemy_by_id[actor_id] for actor_id in participant_ids
                if actor_id in enemy_by_id
            ]
            if not world_participant_enemies:
                return {"success": False, "error": "地图遭遇没有可交给战斗引擎的敌方实体"}
            if any(not entity.is_alive for entity in world_participant_enemies):
                return {"success": False, "error": "地图遭遇包含已死亡的敌方单位"}
            self.state.world_enemy_reserve = [
                entity for entity in self.state.enemies
                if entity.runtime_id not in set(participant_ids)
            ]
            self.state.world_encounter_id = world_encounter_id
            self.state.world_encounter_entities = list(world_participant_enemies)
        # 妖怪默认留在地图上，只有战始显式选择召唤且位于五格可通行路径内才参战。
        created_beings = owned_yaoguai(self.state)
        for being in created_beings:
            being.is_summoned = False
        if params.get("summon_created_being", False):
            if not world_battle:
                return {"success": False, "error": "妖怪召唤仅适用于开放世界地图遭遇"}
            if not created_beings:
                return {"success": False, "error": "当前没有可召唤的存活妖怪"}
            if "summon_created_being_target" in params:
                being = find_owned_yaoguai(
                    self.state, params.get("summon_created_being_target"))
            else:
                being = next((entity for entity in created_beings if entity.is_alive), None)
            if being is None:
                return {"success": False, "error": "召唤目标未唯一指定你的妖怪"}
            if not being.is_alive:
                return {"success": False, "error": "目标妖怪已离场或休眠，无法召唤"}
            player_actor = world.actors.get(player_id)
            being_actor = world.actors.get(being.runtime_id)
            if player_actor is None or being_actor is None or not being_actor.alive:
                return {"success": False, "error": "妖怪不在地图上，无法召唤"}
            path = world.map.find_path(player_actor.position, being_actor.position)
            if path is None or len(path) - 1 > 5:
                return {"success": False, "error": "妖怪必须位于五格以内的可通行路径上才能召唤"}
            if any(encounter.active and being.runtime_id in encounter.participants
                   for encounter in world.encounters.values()):
                return {"success": False, "error": "妖怪正在独立遭遇中，暂时无法召唤"}
            being.is_summoned = True
            world.record("created_being_summoned", player_id, created_being=being.name,
                         created_being_id=being.runtime_id, path_distance=len(path) - 1)
            self.state.world_state = world.to_dict()
        # 战始先清理上场前遗留的结转；注入敌方尚未加入 state.enemies，需单独清理。
        # 此后任何战始效果都只读本场预算，不会继承上一场。
        self.combat.clear_action_carry()
        for entity in injected_enemies:
            entity.clear_action_carry()
        # 在战始产生随机怪物前保存快照；重来会恢复随机源并再次按当前代码抽取。
        self._battle_restart_snapshot = {
            "state": copy.deepcopy(self.state),
            "dice": copy.deepcopy(self.dice),
            "combat_runtime": copy.deepcopy(self._snapshot_combat_runtime()),
            "battle_start_params": copy.deepcopy(params),
        }
        self.state.phase = GamePhase.IN_COMBAT.value
        self.state.combat_subphase = CombatSubphase.AWAIT_ROUND_START.value
        self.state.current_battle += 1
        # 协力法术是战斗作用域：开新战斗时清掉上场残留（正常应在发动/取消时移除）。
        self.state.open_spells = []
        # 记录[战始]生命，作为[战终]清除"回复"类增益后的生命下限
        for entity in (([self.state.player] if self.state.player else [])
                       + self.state.friends + self.state.employees + self.state.temp_friends):
            entity.battle_start_hp = entity.current_hp
            entity.healed_this_battle = 0
            entity.total_healed = 0
            entity.last_healed_delta = 0
            entity._cancer_next_doublings = 0
            entity.no_action_rounds = 0
            entity.no_damage_rounds = 0
            entity.no_net_change_rounds = 0
            entity.net_change_this_round = False
            entity.hp_changed_this_round = False
        # 2026-10-14：【增殖】战终待决按场重置（逃跑/重开等未结算路径不得带入下场）。
        # 事件流按场重置：只在本场战斗内可观测，避免长模拟无界增长。
        self.state.combat_events = []
        self.state.current_round = 0
        self.state.reset_sculpture_checks()
        self.combat.reset_monster_activation()
        self.combat._priority_passes = 0
        self.combat._ended_turn_sides.clear()
        self.combat._ended_actors.clear()
        self.state.turn_order = []
        self.state.turn_side = "player_side"
        self.state.shared_dragon_heart_type = ""  # 共心环：每场需重新选定
        self.state.event_modifiers.pop("kill_rewards", None)  # 本场击杀产点账本重开
        self.state.godfather_revolver_uses = 0  # 教父左轮：每场6发，[战始]回满即计数归零

        region = self.state.current_region
        pool = self._monster_pool_for_battle()
        snapshot = self._region_monster_snapshot()
        points = snapshot_points(snapshot)
        self.state.enemies.clear()
        self.state.delayed_monster_reentries = []
        drawn_names = []
        draw_count = 0
        if world_battle:
            self.state.enemies.extend(world_participant_enemies)
            draw_count = len(world_participant_enemies)
            drawn_names = [entity.name for entity in world_participant_enemies]
        elif injected_enemies:
            # 演武场等显式注入：假人面板照旧手填，不走点数公式。
            self.state.enemies.extend(injected_enemies)
            draw_count = len(injected_enemies)
            drawn_names = [entity.name for entity in injected_enemies]
        else:
            # 任务单一（2026-12-29）：非地图开战也按快照一次性出齐 N 只；
            # 无首发/增援区分，打完不刷新。
            spawned = self._spawn_region_monsters(
                roll_key_prefix=f"battle_monsters_{self.state.current_battle}")
            draw_count = len(spawned)
            drawn_names = [entity.name for entity in spawned]

        # 事件登记的下一场修正全部在战始一次性消费。
        modifiers = self.state.event_modifiers
        reveal_full_information = bool(modifiers.pop("next_battle_full_information", False))
        if modifiers.pop("bounty_extra_monster", False) and pool:
            # 悬赏额外怪是快照投放之外加怪；地图模式必须真出现在地图并加入本场遭遇。
            roll = self.dice.auto_roll(
                f"bounty_monster_{self.state.current_battle}", pool,
                context="通缉悬赏榜额外帮派怪物",
            )
            bonus = generate_monster(dict(roll["selected"]), points=points,
                                     region=region or "", dice=self.dice,
                                     roll_key=f"bounty_extra:{self.state.current_battle}")
            self.state.enemies.append(bonus)
            drawn_names.append(bonus.name + "(悬赏额外)")
            if world_battle:
                self._join_extra_monster_to_world_encounter(world, encounter, bonus)
        next_fake = modifiers.pop("next_battle_fake_attribute_points", 0)
        if next_fake:
            self.state.fake_attribute_points += next_fake
        if modifiers.get("loan_active"):
            self.state.attribute_points -= 10
            if self.state.attribute_points < 0 and self.state.player:
                interest = math.ceil(abs(self.state.attribute_points) / 10) * 5
                self.state.player.blood_limit = max(0, self.state.player.blood_limit - interest)
                # 【增殖】无限血限持有者豁免血限压顶（生命可超血限）。
                if not self.state.hp_overflow_exempt(self.state.player):
                    self.state.player.current_hp = min(self.state.player.current_hp, self.state.player.blood_limit)
        red_spring = modifiers.get("red_spring_battle_losses", 0)
        if red_spring > 0 and self.state.player:
            self.combat._raw_hp_loss(self.state.player, 4, ctx={
                "timing": "battle_start", "source": "赤泉囊", "source_type": "consumable",
                "actor": self.state.player, "target": self.state.player, "mechanic": "hp_loss",
                "subtype": "battle_start_loss", "amount": 4, "tags": {"consumable", "battle_start"},
            })
            modifiers["red_spring_battle_losses"] = red_spring - 1

        # 事件登记的"下一场额外出现的怪物"（如龙心谷"追求者·拿走口粮"）
        # 任务单一：不再限制"只在非地图战斗结算"——地图模式下额外怪同样
        # 真实出现在地图上并加入本场遭遇。
        forced = list(self.state.forced_monsters_next_battle)
        self.state.forced_monsters_next_battle = []
        for fm in forced:
            # 返工单 #181-6：事件登记没有写死面板（blood_limit/mana_limit 均缺）
            # 时，与其他怪一致走进地区快照的 P 由公式分配面板；旧事件仍带写死
            # 面板的按登记为准（apply_panel=False）。
            has_fixed_panel = bool(fm.get("blood_limit") or fm.get("mana_limit"))
            if has_fixed_panel:
                from ..monster_points import panel_cost as _panel_cost
                forced_points = _panel_cost(int(fm.get("blood_limit", 0) or 0),
                                            int(fm.get("mana_limit", 0) or 0))
                m = generate_monster(dict(fm), points=forced_points, region=region or "",
                                     dice=self.dice, apply_panel=False,
                                     roll_key=f"forced:{self.state.current_battle}:{fm.get('name', '')}")
            else:
                m = generate_monster(dict(fm), points=points, region=region or "",
                                     dice=self.dice, apply_panel=True,
                                     roll_key=f"forced:{self.state.current_battle}:{fm.get('name', '')}")
            m.spawned_round = 1
            self.state.enemies.append(m)
            drawn_names.append(fm["name"] + "(额外出现)")
            if world_battle:
                self._join_extra_monster_to_world_encounter(world, encounter, m)
        arena_percent = modifiers.pop("arena_health_percent", 0)
        if arena_percent:
            for monster in self.state.enemies:
                gain = math.ceil(monster.blood_limit * arena_percent / 100)
                # 规则性血限增长直写；当前生命由上限中央同步等额抬高（第三批§2）。
                monster.blood_limit += gain

        # 法力不再每[回始]回填，改为一场战斗一池：[战始]补满，[战终]复原到[法限]。
        # 先赋值再结算战始遗物，遗物额外法力因此叠在满池之上，不会被赋值冲掉。
        # 一池制适用于所有参战者，不只轮回者；怪物的【某人的偏爱】仍在后续回始补充。
        for entity in self.state.get_all_player_side() + self.state.active_enemies():
            entity.current_mana = entity.mana_limit
        # 本场实体（含战始抽出的怪物与轮回者）全部重绑失血拦截钩子；
        # 深拷贝快照与读档会剔除弱引用，不重绑则【脆弱】/【庇护】静默失效。
        self.combat._bind_intercept_hooks()
        exhaust_logs = self.combat.settle_battle_start_exhaust()
        relic_logs = self.combat.process_relics(TriggerTiming.BATTLE_START, {"relic_choices": relic_choices})

        artifact_logs = self._apply_terminal_artifacts_on_battle_start()

        # 全局法术【战始】：必须在战始遗物结算之后才检查，
        # 否则法力已被本action开头清零、任何消耗法力的战始法术都会法力不足——
        # 与"战始遗物在0上叠加"的既有顺序一致，法术同样吃得到本场战始的
        # 法力加成。
        spell_logs = self._resolve_global_trigger_spells_for_action(
            TriggerTiming.BATTLE_START.value, params)

        # 冥婚契约（第2批Q18）：战始声明双方缔结本场配对（任意一方触发致死特殊事件改由另一方承受）。
        minghun_logs = self._declare_minghun_contract(relic_choices)
        if minghun_logs:
            spell_logs = list(spell_logs or []) + minghun_logs

        return {
            "success": True, "action": "战始",
            "battle_number": self.state.current_battle,
            "region": region,
            "draw_count": draw_count,                 # 本场怪物总数 N（快照人数口径）
            "monster_points": points,                 # 每只怪的属性点 P（进地区快照）
            "enemies": drawn_names,
            "full_information": ([enemy.to_dict() for enemy in self.state.enemies]
                                 if reveal_full_information else None),
            "relic_logs": relic_logs,
            "spell_logs": spell_logs,
            "artifact_logs": artifact_logs,
            "exhaust_logs": exhaust_logs,
            "instruction": (f"{len(drawn_names)}只怪物已一次性进场（无增援波次）；"
                            "请补充选择本场战斗背景(纯叙事，不影响数值)并结算其余[战始]效果"),
        }

    # ==================== 战终与终局边界 ====================
    # 现行终局是开放地图世界事件【最终的冠冕】（engine/handlers/world.py 按世界回合
    # 排期、刷新、计时与脱离），与战斗场数无关：本战终不自动触发封存。最终死斗已删除。

    @ACTION_REGISTRY.action("battle_end", group="combat")
    def _action_battle_end(self, params: dict) -> dict:
        """战终；仍有未移出的存活敌人时不得跳过战斗直接结算（统一判定见 GameState.battle_won）。"""
        world_battle = bool(getattr(self.state, "world_encounter_id", ""))
        living = [e.name for e in self.state.active_enemies()]
        escaping = self.state.event_modifiers.pop("escape_at_battle_end", False)
        if living and not escaping:
            return {"success": False, "error": f"仍有存活敌人，不能结算战终: {living}"}
        delayed = list(getattr(self.state, "delayed_monster_reentries", []) or [])
        if delayed and not escaping:
            return {"success": False, "error": f"仍有{len(delayed)}个单位处于【封印】暂离，不能结算战终: {[e['monster'].name for e in delayed]}"}
        if escaping:
            for enemy in self.state.enemies:
                if enemy.is_alive:
                    leave_ctx = make_context(
                        timing="battle_end", source="绝息淤泥", source_type="consumable",
                        target=enemy, mechanic="leave", subtype="escape",
                        amount=0, tags={"leave", "no_attribute_points"},
                    )
                    enemy._leave_ctx = leave_ctx.to_dict()
                    enemy.depart_battle("逃跑")
        # 员工经济系统·工资结算门槛：先按"存活+已部署+非还债"员工计算工资写入待决列表；
        # 任何一名待决(值不为None，代表尚未pay/refuse)即阻塞后续战终结算。
        self._compute_pending_wages()
        still_pending = {k: v for k, v in self.state.pending_wage_decisions.items() if v is not None}
        if still_pending:
            return {
                "success": True,
                "action": "战终工资待决",
                "completed": False,
                "instruction": "请先为以下员工逐个调用 pay_employee_wage(name, decision=pay/refuse)，再重新调用battle_end",
                "pending_wage_decisions": still_pending,
            }
        self.state.pending_wage_decisions = {}
        # 死亡员工也必须先参与统一战终清理与作用域回滚，再从名单移除。
        departed_employees = [e for e in self.state.employees
                              if not e.is_alive and not e.is_debt_bound]

        relic_end = self.combat.process_relics(TriggerTiming.BATTLE_END)
        # 【交易】发现的遗物只在本场战斗内有效：战终结算完再移除。
        cleared_battle_relics = self._clear_battle_only_relics()
        # 【猜疑】战末计数：每满 5 场等概率蜕变为偏执/疯狂/恐惧/否认/痴迷之一（否认立即销毁）。
        from ..models import RELIC_PERSONALITIES, settle_suspicion_battles

        def _roll_relic_personality(item, holder):
            roll = self.dice.world_roll(
                "遗物性格蜕变", list(RELIC_PERSONALITIES),
                context=f"{getattr(holder, 'name', '')}的遗物{item.name}满5场蜕变")
            return roll["selected"]

        suspicion_battles_awakened = settle_suspicion_battles(
            self.state, _roll_relic_personality)
        self.state.reset_sculpture_checks()
        # 2026-12-10 裁定：启用槽上限/临时突破/战终收口已删除，遗物状态由明灭负责。
        disabled_relics = []
        # 全局法术【战终】：必须在本函数下方"清除局内状态/法力相关计数"之前
        # 结算，否则法术依赖的道纹/法力/状态在校验时已经被清空，永远无法
        # 满足条件（与遗物战终结算 relic_end 同一时序原则：先结算再清理）。
        spell_logs = self._resolve_global_trigger_spells_for_action(
            TriggerTiming.BATTLE_END.value, params)
        # 击杀产点已在命零瞬间发给击杀者（敌我同规则）；这里只汇总玩家池进账，
        # 并列出本场离场（不视为击杀）的怪物。
        removed = []
        for monster in self.state.enemies:
            if monster.is_departed or monster.is_sculptured or monster.removed_without_kill \
                    or monster.is_proliferated or monster.is_debt_bound:
                way = (monster.departure_reason or
                       ("雕塑" if monster.is_sculptured else
                        "救赎" if getattr(monster, "_redeemed", False) else
                        "癌变" if monster.is_proliferated else
                        "还债" if monster.is_debt_bound else "永久离场"))
                leave_parent = normalize_context(context_only(getattr(monster, "_leave_ctx", None)))
                leave_ctx = make_context(
                    timing="battle_end", source=way, source_type="system",
                    target=monster, mechanic="combat_resolution", subtype="leave_no_attribute_points",
                    amount=0, tags={"leave", "no_attribute_points"},
                    parent_event_id=leave_parent.event_id if leave_parent else None,
                )
                removed.append({"name": monster.name, "way": way, "ctx": leave_ctx.to_dict()})
        attribute_point_reward, death_rewards = self.combat.disengage_kill_rewards()

        # 2026-12-21 用户裁定：命零公式改为「败者 20% 属性点给胜者」（向上取整），
        # 原「⌈战始血限×2%⌉＋后天道纹数×5」废止。任何副本/事件增益都不得乘进或并入
        # 这一笔；事件收益改为下面单独列项的「战终奖金」，名目与来源可逐条核对。
        modifiers = self.state.event_modifiers
        event_bonuses: list[dict] = []
        if modifiers.pop("arena_double_loot", False):
            # 地下角斗场「赢了全拿」：不改命零公式，另发等额奖金。
            event_bonuses.append({"name": "角斗场奖金", "amount": attribute_point_reward,
                                  "source": "地下角斗场"})
        bounty = modifiers.pop("bounty_reward", 0)
        if bounty:
            event_bonuses.append({"name": "悬赏金", "amount": bounty,
                                  "source": "通缉悬赏榜"})
        if modifiers.pop("arena_bet_three_rounds", False) and self.state.current_round <= 3:
            event_bonuses.append({"name": "三回合彩头", "amount": 45,
                                  "source": "地下角斗场"})
        bonus_total = sum(b["amount"] for b in event_bonuses)
        self.state.attribute_points += bonus_total
        modifiers.pop("scarlet_fruit_active", False)  # 旧战终血限+2效果已废止
        # 旧存档兼容：新版【增殖】是战斗内状态，不再有战终待决血限增长。
        modifiers.pop("zengzhi_pending", None)
        zengzhi_settled = []
        modifiers.pop("pale_flower_active", False)   # 2026-10-11：旧战终恢复效果已随重做废弃
        modifiers.pop("brand_nail_target_ref", None)
        modifiers.pop("huifeng_target_ref", None)
        modifiers.pop("huifeng_target_ref_opponent", None)

        # [战终]耐久恢复：只结物品种类声明表里写明的条目（无限肉块 80%已损耐久）。
        zi_yu_logs = apply_battle_end_durability_recovery(self.state.consumables)

        # [战终]对所有角色统一清除局内回复、格挡与状态；不得只清轮回者。
        all_characters = (([self.state.player] if self.state.player else [])
                          + self.state.friends + self.state.employees
                          + self.state.temp_friends + self.state.enemies)
        # 战终保留集 = 代价后果标记（公理·代价不可逆）；其余持续状态标注持续
        # （有限/∞）随战终清除（公理·清除），无作用域枚举（2026-12-24 E）。
        persistent_names = COST_MARKER_NAMES
        runtime_counter_attrs = (
            "_dongcha_pending", "_bizhong_left", "_nilin",
            "_beifu_left", "_beifu_target",   # 2026-10-11：_jiahuo_* 随【嫁祸】删除
            "_death_triggers_emitted", "_shouyedeng_granted", "_huifeng_target_ref",
            "_jisu_dodges",  # 旧版闪避计数只作战终清理，不参与现行结算
            "_chenni_blocked_world_round",
        )
        for entity in all_characters:
            entity.clear_shield()
            # 【再生】：持续∞的临时生命，受伤时最先被消耗；战终只清还剩下的
            # （与普通局内回复“扣回但保底1”不同，可扣到0）。
            _regen_borrowed = max(0, int(getattr(entity, "_regen_borrowed_total", 0) or 0))
            _regen_consumed = max(0, int(getattr(entity, "_regen_consumed_total", 0) or 0))
            entity._regen_borrowed_total = 0
            entity._regen_consumed_total = 0
            # 【慈悲】永久回复部分不参与战终扣回。
            _cibei_perm = max(0, int(getattr(entity, "_cibei_permanent_total", 0) or 0))
            entity._cibei_permanent_total = 0
            if not getattr(entity, "is_dormant", False):
                if entity.healed_this_battle > 0:
                    _generic_heal = max(0, int(entity.healed_this_battle)
                                        - _regen_borrowed - _regen_consumed - _cibei_perm)
                    entity.current_hp = (max(1, entity.current_hp - _generic_heal)
                                         if entity.is_alive else 0)
                if _regen_borrowed > 0 and entity.is_alive:
                    entity.current_hp = max(0, entity.current_hp - _regen_borrowed)
                    if entity.current_hp <= 0:
                        # 战终已无下回合：扣到0当场按命零收口（不用战斗内“延迟到下回始”）。
                        self.combat._check_hp_zero_death(entity, bypass_hp_floor=True)
            # 假属性点加的面板（第三节）：战终撤销台账记下的血限/法限增量，
            # 上限写入由中央同步等额下压当前值；扣到0即命零（账面归零）。
            _fake_pb = max(0, int(getattr(entity, "_fake_panel_blood", 0) or 0))
            _fake_pm = max(0, int(getattr(entity, "_fake_panel_mana", 0) or 0))
            entity._fake_panel_blood = 0
            entity._fake_panel_mana = 0
            if _fake_pb > 0:
                entity.set_limit_before_threshold_check("blood_limit", max(0, int(entity.blood_limit) - _fake_pb))
            if _fake_pm > 0:
                entity.set_limit_before_threshold_check("mana_limit", max(0, int(entity.mana_limit) - _fake_pm))
            if _fake_pb or _fake_pm:
                self.combat.on_threshold_input_changed(entity, "血限" if _fake_pb else "法限",
                                                       recheck_redemption=False)
            if (_fake_pb > 0 and entity.is_alive and entity.current_hp <= 0
                    and not getattr(entity, "is_dormant", False)):
                self.combat._check_hp_zero_death(entity, bypass_hp_floor=True)
            # 休眠妖怪的怪物死亡恢复是跨战斗保留的唤醒进度，不按普通局内回复扣除。
            entity.healed_this_battle = 0
            # 癌变单次判定量与累计，每场归零。
            entity.total_healed = 0
            entity.last_healed_delta = 0
            entity._cancer_next_doublings = 0
            entity._shield_turns_left = None
            self.combat.release_battle_ice(entity)
            entity.restore_temporary_damage(entity.status_effects)
            expired_morphs = [s for s in entity.status_effects if s.name == "变形"]
            entity.status_effects = [s for s in entity.status_effects
                                     if s.name in persistent_names]
            if expired_morphs and entity.is_alive:
                entity.restore_race_after_bianxing(expired_morphs)
                self.combat.on_threshold_input_changed(entity, "种族")
            # 当前法力的复原放在作用域回滚之后，避免先按临时上限补满、
            # 再回滚上限时只被下压、不随恢复后的上限补回。
            entity.is_flying = False
            entity.hp_lost_this_round = 0
            entity.actions_used_this_round = 0
            entity.clear_action_carry()
            entity.heavy_shackles_action_penalty = 0
            entity.hostile_targeters_this_battle.clear()
            entity.mana_inflicted_this_round = 0
            entity.damage_dealt_this_round = 0
            entity.no_action_rounds = 0
            entity.no_damage_rounds = 0
            entity.no_net_change_rounds = 0
            entity.net_change_this_round = False
            entity.hp_changed_this_round = False
            for attr in runtime_counter_attrs:
                if hasattr(entity, attr):
                    delattr(entity, attr)
        # 假属性点战终归零（第三节）：池内未花完的假点不带出本场战斗；
        # 怪物自身假池不在此列（那是敌方资源，不归玩家假池口径）。
        self.state.fake_attribute_points = 0
        for _side_entity in (([self.state.player] if self.state.player else [])
                             + self.state.friends + self.state.employees
                             + self.state.temp_friends):
            _side_entity.fake_attribute_points = 0
        # 包括世界地图reserve/遭遇实体；战终后不能再携带本场结转。
        self.combat.clear_action_carry()
        # 面板变化直写不回滚（2026-12-24 E）；法力战终复原至法限保留（公理·资源池）。
        for entity in all_characters:
            entity.current_mana = entity.mana_limit
        # 生命周期（Part 6）：battle 作用域的法术绑定随战终失效。
        # 必须在【战终】全局法术结算之后执行（上面 spell_logs），
        # 否则战终法术自己要用的 battle 法术会先被清掉。
        spell_bindings_removed = self.combat.clear_battle_scoped_spells()
        self.state.sealed_relics = {}
        self.state.fuyuebei_declared = []
        modifiers.pop("fuyuebei_cost_share_refs", None)

        # 体外心脏：临时翻倍的血限[战终]还原为基准值，当前生命同步封顶。
        if (self.state.player and "体外心脏" in self.state.artifacts_owned
                and self._artifact_base_blood_limit > 0):
            # 体外心脏还原是临时变化账本回滚（明定封顶口径）：抑制中央同步。
            self.state.player._limit_sync_suppressed = True
            try:
                self.state.player.blood_limit = self._artifact_base_blood_limit
            finally:
                self.state.player._limit_sync_suppressed = False
            # 【增殖】无限血限持有者豁免血限压顶（生命可超血限）。
            if not self.state.hp_overflow_exempt(self.state.player):
                self.state.player.current_hp = min(self.state.player.current_hp, self.state.player.blood_limit)
            self.combat.on_threshold_input_changed(self.state.player, "血限", recheck_redemption=False)
            self._artifact_base_blood_limit = 0

        # 初拥【真理】已采用 DaoWenInstance.cooldown_remaining，随下方通用道纹冷却递减；
        # truth_eye_cooldown 仅作为旧 pickle 迁移字段，不再参与新存档结算。

        # 道纹【冷却X】：规则正文「[战终]后已完成战斗场数+1，达到Y时才能再次使用」。
        # 对所有持有道纹的角色统一递减，归零即恢复可用。
        for _ent in ([self.state.player] if self.state.player else []) \
                + self.state.friends + self.state.employees:
            for _inst in _ent.dao_wen.values():
                if _inst.cooldown_remaining > 0:
                    _inst.cooldown_remaining -= 1

        # 员工经济系统·死亡离队：完成统一清理后计入黑名单并移除，避免遗漏回滚或重复计数。
        for emp in departed_employees:
            if emp in self.state.employees:
                self.state.employees.remove(emp)
                self._blacklist_departure("死亡离队")

        # 战终法术仍可能发动【交易】；不能把这一窗口得到的本场物件留到局外。
        cleared_battle_relics.extend(self._clear_battle_only_relics())
        # 造物消失
        self.state.temp_friends.clear()

        # 出战支援：每场战斗单独部署，战终后存活员工回到"待命"状态，下一场需重新派遣
        # （先记录本场参战者供成长判定；若重置后再判 is_deployed，则参战者全被误判为待命而永不成长）
        _battled_ids = {id(emp) for emp in self.state.employees
                        if emp.is_alive and not emp.is_debt_bound and emp.is_deployed}

        # [员工]**出场**并**存活**满 EMPLOYEE_PROMOTION_BATTLES
        # 场战斗后转为[朋友]。口径与 _battled_ids 一致——本场确实参战(is_deployed)
        # 且[战终]仍存活；待命未上场不计，阵亡者已被上面的 departed_employees 移除。
        # 还债员工(is_debt_bound)不晋升：其身份是债务约束而非雇佣关系。
        promoted = []
        for emp in list(self.state.employees):
            if id(emp) not in _battled_ids:
                continue
            emp.survived_battles_as_employee = getattr(
                emp, "survived_battles_as_employee", 0) + 1
            if emp.survived_battles_as_employee < Entity.EMPLOYEE_PROMOTION_BATTLES:
                continue
            self.state.employees.remove(emp)
            emp.entity_type = "朋友"
            emp.is_deployed = True          # [朋友]无待命概念，直接计入战场
            self.state.friends.append(emp)
            promoted.append({"name": emp.name,
                             "battles": emp.survived_battles_as_employee})

        for emp in self.state.employees:
            if emp.is_alive and not emp.is_debt_bound:
                emp.is_deployed = False
                emp.deployed_at_round = 0

        # 旧伙伴成长只修改已退役的攻击面板，不再结算或迁移。
        grown = []

        # 2026-10-11：【苍白之花】重做为「当前法力可超出[法限]」的被动。

        # 普通战斗清空敌人；开放世界遭遇则把存活参与者放回地图，并恢复未参战的敌方单位。
        if world_battle:
            world = self._world_from_state()
            encounter_id = self.state.world_encounter_id
            encounter = world.encounters.get(encounter_id)
            participants = list(getattr(self.state, "world_encounter_entities", []) or [])
            participant_by_id = {entity.runtime_id: entity for entity in participants}
            reserve = list(getattr(self.state, "world_enemy_reserve", []) or [])
            player_id = getattr(self.state.player, "runtime_id", "") if self.state.player else ""
            for actor_id in (encounter.participants if encounter else []):
                actor = world.actors.get(actor_id)
                if actor is None:
                    continue
                if actor_id == player_id and self.state.player is not None:
                    actor.alive = self.state.player.is_alive
                elif actor_id in participant_by_id:
                    entity = participant_by_id[actor_id]
                    actor.alive = bool(entity.is_alive and not entity.is_departed)
                    if entity.world_x is not None and entity.world_y is not None:
                        actor.x, actor.y = int(entity.world_x), int(entity.world_y)
                else:
                    actor.alive = False
            for companion in self.state.friends + self.state.employees + self.state.temp_friends:
                companion_actor = world.actors.get(companion.runtime_id)
                if companion_actor is not None:
                    companion_actor.alive = bool(companion.is_alive and not companion.is_departed)
                    if companion.world_x is not None and companion.world_y is not None:
                        companion_actor.x, companion_actor.y = int(companion.world_x), int(companion.world_y)
                if getattr(companion, "is_created_being", False):
                    companion.is_summoned = False
            if encounter is not None and encounter.active:
                outcome = "player_dead" if not self.state.player or not self.state.player.is_alive else "resolved"
                world.finish_encounter(encounter_id, outcome)
            self.state.enemies = [entity for entity in reserve if entity.is_alive]
            self.state.enemies.extend(
                entity for entity in participants if entity.is_alive and not entity.is_departed)
            self.state.world_enemy_reserve = []
            self.state.world_encounter_entities = []
            self.state.world_encounter_id = ""
            # 战斗结束后立即检查仍与存活单位同格/相邻的敌人；每名单位只进入一场活跃遭遇，
            # 因此多敌围堵会按遭遇顺序继续，不会留下重复活跃的战斗锁。
            world.detect_adjacent_encounters()
            # NPC战斗可能刚好淘汰了倒数第二名轮回者；此时进入自然会合阶段，
            # 但仍保留地图上的怪物，让它们在会合期间继续构成威胁。
            # 死亡参与者已从state.enemies移除，但仍必须写入世界事实账本。
            self._record_world_entity_outcomes(world, extra_entities=participants + reserve)
            self.state.world_state = world.to_dict()
        else:
            self.state.enemies.clear()
        self.state.delayed_monster_reentries = []

        self.state.phase = "pre_battle"

        # 捕获战终结果数值，因【最终的冠冕】可能在下面把self.state整个替换为新轮回者的空白状态
        battle_end_result = {
            "attribute_point_reward": attribute_point_reward,
            # 命零公式产出的属性点（正文口径，不含任何副本/事件增益）
            "event_bonuses": event_bonuses,       # 事件奖金，单独列项，不并入命零公式
            "event_bonus_attribute_points": bonus_total,
            "total_attribute_points": self.state.attribute_points,
            "cleared_temp_friends": True,
            "ally_growth": grown,
            "removed_via_alt_path": removed,
            "death_attribute_point_rewards": death_rewards,
            "relic_end_logs": relic_end,
            "battle_only_relics_cleared": cleared_battle_relics,
            "relic_personality_awakened": suspicion_battles_awakened,
            "relics_disabled_over_limit": disabled_relics,
            "zengzhi_settled": zengzhi_settled,
            "zi_yu_logs": zi_yu_logs,
            "spell_logs": spell_logs,
            "scoped_effects_rolled_back": [],
            "spell_bindings_removed": spell_bindings_removed,
            "employee_promotions": promoted,   # [员工]出场存活满3场 → 转为[朋友]
            "player_dead": (not self.state.player.is_alive) if self.state.player else False,
        }

        # 【最终的冠冕】不再由第7场战终强制触发（删除第8场强制死斗）。
        # 它改为世界事件：由 `_resolve_world_crown` 在世界回合推进时按时间随机刷新，
        # 持有者连续存活满 5 个世界回合即自动脱离副本（见 engine/world.py 常量）。

        return {
            "success": True,
            "action": "战终",
            "result": battle_end_result,
        }

    # ==================== 死者之页 / 死者之书 ====================
