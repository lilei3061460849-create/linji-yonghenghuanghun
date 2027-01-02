"""CombatEngine 分片：怪物困境/进化/多路径胜利（癌变·赎罪·雕塑·还债）/谈判；
含类级阈值常量（PROLIFERATION/CANCER/SCULPTURE/REDEMPTION）

方法体自 engine/combat.py 原样搬来（逐字节），行为与对外契约不变；
CombatEngine 仍是唯一入口（门面类继承本 Mixin）。
"""
from __future__ import annotations
import math
import weakref
from typing import Optional, Any
from ..models import Entity, StatusEffect, GameState, DaoWenInstance, DaoWen, Spell, Consumable, debt_limit_of
from ..daowen import DaoWenEngine, ResonanceEngine
from ..dice import DiceEngine
from ..enums import (ActionPhase, TriggerTiming, DamageType,
                     EffectPolarity, CostType)
from ..combat_events import CombatEvent, CombatEventType, register_combat_event_observer
from ..combat_hooks import CombatHookManager
from ..effect_context import EffectContext, make_context, normalize_context
from ..mechanisms import MECHANISMS, Phase, TriggerBus, TriggerContext
from ..resolution import KIND_EFFECT, KIND_EVOLVE, resolution_frame
from ..personality import remove_personality
from ..models import MONSTER_MANA_RELIC, swap_innate_relics
from ..rules_source import special_events
from ..redemption_triggers import REDEMPTION_TRIGGERS  # noqa: F401  (登记表：见模块 docstring)


class MonsterLifeMixin:
    # ========== 困境检查 ==========
    
    def check_monster_difficulty(self, monster: Entity) -> Optional[dict]:
        """检查规则正文列明的怪物困境条件。

        困境只是行为倾向（规则正文·怪物准则：怪物在困境中倾向于发动进化），
        不是强制行动：返回None表示未陷入困境，返回dict仅标注困境信号供
        决策方参考；引擎只挂【进化】入口（每场限一次）。
        """
        if not monster.is_alive:
            return None
        
        hp_ratio = monster.hp_ratio
        
        # 检查是否陷入困境
        difficulty_signals = []
        
        # 1. 生命低于30%
        if hp_ratio <= 0.3:
            difficulty_signals.append("生命低于30%")
        
        # 2. 被束缚/主动行动受限（仍可施放允许的法术）
        if monster.has_status("束缚"):
            difficulty_signals.append("被控制")
        
        # 4. 退化效果叠加
        if monster.has_status("退化"):
            difficulty_signals.append("道纹数值被退化")
        
        # 6. 坏死无法回复
        if monster.has_status("坏死"):
            difficulty_signals.append("无法获得回复")
        
        # 困境探针（裁定⑦ 2026-08-10）：≥1个劣势信号即判定困境
        # （原口径≥2，导致进化在模拟策略下结构性不可达：4574场埋点15314次检查，信号分布{0:14267,1:1047,≥2:0}）
        if len(difficulty_signals) >= 1:
            return {
                "monster": monster.name,
                "hp_ratio": round(hp_ratio, 2),
                "signals": difficulty_signals,
                "tendency": "怪物在困境中倾向于发动进化（每场限一次；引擎只挂进化，不强制）",
                "note": "困境信号（生命低于30%/被控制/道纹数值被退化/无法获得回复）任一成立即判定困境"
            }
        
        return None
    
    # 脱战现在只有一条玩家路径：【逃离】道纹（2026-12-07 用户裁定）。
    # 旧的独立「逃跑」行动与其公式价已整体删除；
    # 实现见 engine/combat.py 的 _escape_blocked_reason / _escape_disengage。
    # ========== 进化（原初X，引擎直接结算，无需DM中断） ==========
    
    def execute_evolution(self, monster: Entity, x: int, target: Entity = None) -> dict:
        """【进化】的公开入口（开帧后转实现体 `_execute_evolution_impl`）。"""
        with resolution_frame(self, KIND_EVOLVE,
                              getattr(monster, "name", "?"),
                              getattr(target, "name", "?") if target else "?"):
            return self._execute_evolution_impl(monster, x, target)

    def _execute_evolution_impl(self, monster: Entity, x: int, target: Entity = None) -> dict:
        """
        【进化】：怪物发动【原初X】。支付异变5X，借用[目标]身上自身未拥有的
        随机X种道纹，持续∞（借用期间真正持有，X值抄目标当前值，可正常发动，
        发动时照常支付其自身代价）。设计意图：借用对象是目标的道纹集合，
        玩家的构筑本身成为风险来源。同时保持怪物与轮回者的身份区隔
        （怪物仍不持有法力/速度/残韵/局外阶段，只是临时借用道纹）。
        前置（规则正文·怪物准则·困境）：须处于困境；困境只挂进化，每场限一次
        （传送不在本入口范围，引擎不强制任何行动）。目标缺省为轮回者。
        """
        if not monster.is_alive:
            return {"success": False, "error": f"{monster.name}已命零"}
        if id(monster) in self._monster_evolved:
            return {"success": False, "error": f"{monster.name}本场已选择过逃跑/进化（每场战斗限一次）"}
        difficulty = self.check_monster_difficulty(monster)
        if not difficulty:
            return {"success": False, "error": f"{monster.name}未陷入困境，不能进化"}
        if not isinstance(x, int) or isinstance(x, bool) or x < 1:
            return {"success": False, "error": "X必须为≥1的整数"}
        if target is None:
            target = self.state.player
        if target is None:
            return {"success": False, "error": "没有可借用的目标"}
        candidates = [n for n in target.dao_wen if n not in monster.dao_wen]
        if len(candidates) < x:
            return {"success": False,
                    "error": f"{target.name}身上自身未持有的道纹不足{x}种"
                             f"（可选：{'、'.join(candidates) if candidates else '无'}），原初X不能发动"}
        
        # 支付代价：异变5X（代价从做出选择开始生效，优先于效果结算）
        cost = self.YUANCHU_COST_RATE * x
        pay = self.change_mutation(monster, cost, recheck_redemption=False)
        self._monster_evolved.add(id(monster))
        log = [f"{monster.name}发动【原初{x}】：异变+{cost}（当前{pay['mutation_total']}层）"]

        immunity = pay.get("mutation_immunity")
        if immunity and immunity.get("granted"):
            log.append(immunity["note"])

        # 代价与选择账本完成后再判定，已离场或待决的怪物不再借纹。
        redemption = self.check_redemption(monster)
        if redemption:
            return {"success": True, "action": "进化·原初X", "collapsed": False,
                    "interrupted_by_redemption": True, "redemption": redemption,
                    "difficulty_signals": difficulty.get("signals", []),
                    "log": log, "mutation": pay, "state": self._get_combat_state()}

        # 借用：随机X种目标未持有的道纹，X值抄目标当前值（[战终]前持有）
        picked = self.dice._rng.sample(candidates, x)
        borrowed_list = []
        for name in picked:
            inst = DaoWen(
                name=name,
                formula=f"{name}X",
                cost_type="代价",
                cost_formula="异变5X",
                effect_formula="",
                is_monster_original=True,
                tags=["原初借用"],
            )
            taken_x = target.dao_wen[name].x_value
            monster.dao_wen[name] = DaoWenInstance(dao_wen=inst, x_value=taken_x)
            borrowed_list.append({"name": name, "x": taken_x})
            log.append(f"{monster.name}[战终]前视为持有【{name}{taken_x}】，发动时照常支付其自身代价")
        return {"success": True, "action": "进化·原初X",
                "borrowed": borrowed_list,
                "difficulty_signals": difficulty.get("signals", []),
                "log": log, "mutation": pay,
                "state": self._get_combat_state()}
    
    def get_plight_evolution_options(self) -> list[dict]:
        """
        供AI决策（事实源计算）：当前存活、处于困境、且本场未进化过的怪物，
        及其【原初X】可用参数。规则正文·怪物准则·困境：怪物在困境中倾向于
        发动进化，每场限一次——引擎不强制，AI 自行决定
        是否调用 declare_evolution 及参数。
        """
        options = []
        for m in self.state.enemies:
            if not m.is_alive or id(m) in self._monster_evolved:
                continue
            difficulty = self.check_monster_difficulty(m)
            if not difficulty:
                continue
            # 给 AI 的提示：若想保留救赎资格，最多还能支付多少异变。
            # 怪物豁免迷失，这个提示不是可发动性限制。
            max_x = max(0, (m.mutation_lost_threshold() - 1 - m.mutation_count)
                        // self.YUANCHU_COST_RATE)
            options.append({
                "monster": m.name,
                "difficulty_signals": difficulty.get("signals", []),
                "mutation_layers": m.mutation_count,
                "max_x_by_mutation": max_x,
                "mutation_lost_exempt": not m.can_trigger_mutation_lost(),
                # 借用池 = 轮回者当前持有、且该怪物尚未持有的道纹（随机X种从中抽取）
                "borrowable_daowen": [d for d in (self.state.player.dao_wen if self.state.player else {})
                                      if d not in m.dao_wen],
                "borrowable_count": len([d for d in (self.state.player.dao_wen if self.state.player else {})
                                         if d not in m.dao_wen]),
            })
        return options
    
    # ========== 多路径胜利系统 ==========
    # 所有阈值数值均为占位初值，需经测试调整（见 AI_EXPERIENCE.md）

    PROLIFERATION_THRESHOLD = Entity.CANCER_THRESHOLD_RATIO  # 癌变：单次实际生命增加量 ≥ ⌈血限×该比例⌉（事实源 lethal_events.toml）
    CANCER_THRESHOLD = PROLIFERATION_THRESHOLD  # 别名：增生旧名已统一为癌变，二者同阈值
    # 还债阈值已自第2批§6改为公式上限 ⌈血限÷6+法限×2⌉（models.debt_limit_of），不再是类级常量。
    # 雕塑数值唯一事实源在 data/rules/special_events.toml（与 Entity 阈值同口径接线）
    SCULPTURE_DAMAGE = special_events.damage_per_durability("diaosu")    # 每点耐久可造成的伤害
    SCULPTURE_SHIELD = special_events.shield_per_durability("diaosu")    # 每点耐久可获得的格挡

    def cancer_threshold_of(self, entity: Entity) -> int:
        """⌈血限×80%⌉；【增殖】期间阈值视为无限，不会由有限增加量触发。"""
        if self.state.hp_overflow_exempt(entity) or entity.blood_limit <= 0:
            return 0
        return math.ceil(entity.blood_limit * self.PROLIFERATION_THRESHOLD)

    def check_cancer(self, entity: Entity) -> Optional[dict]:
        """单次实际生命增加量达阈值即癌变。任一角色均产无限肉块；怪物吸收进书（不产属性点），非怪物命零。判定后消费本次增加量。"""
        if entity is None or not entity.is_alive or entity.is_proliferated:
            return None
        _delta = int(getattr(entity, "last_healed_delta", 0) or 0)
        entity.last_healed_delta = 0
        # 【烬翼·熄事】：本回合不触发特殊事件（癌变在此拦下，进度照常累计）。
        if self.state.suppresses_special_events(entity):
            return None
        # 怪物异变叠层获得的免疫：整条特殊事件被挡下，进度照常累计。
        if entity.has_mutation_immunity("癌变"):
            return None
        # 2026-09-23：【第一杯】重做，旧「持有者免疫癌变」条款废止（原为钱袋并入的效果）。
        # 现在持有者照样癌变——而且因为「受到的回复翻倍」，单次实际生命增加量更快达到 ⌈血限×80%⌉。
        # 新条文只有「受到的[回复]与失去的生命翻倍」，两条倍率的唯一事实源在
        # GameState.heal_multiplier / life_loss_multiplier。
        threshold = self.cancer_threshold_of(entity)
        if threshold <= 0 or _delta < threshold:
            return None
        parent_heal = None
        heal_events = getattr(entity, "_heal_events", []) or []
        if heal_events:
            parent_heal = normalize_context(heal_events[-1])
        cancer_ctx = make_context(
            timing=parent_heal.timing if parent_heal else self._current_context_timing(),
            source="癌变", source_type="system", actor=None, target=entity, owner=None,
            mechanic="cancer", subtype="heal_threshold", amount=_delta,
            tags={"threshold", "heal_listener"},
            parent_event_id=parent_heal.event_id if parent_heal else None,
        )
        if entity.entity_type == "怪物":
            return self._proliferate_monster(entity, ctx=cancer_ctx)
        return self._cancer_character(entity, ctx=cancer_ctx)

    def redemption_hp_threshold(self, monster: Entity) -> int:
        if monster is None or monster.blood_limit <= 0:
            return 0
        from ..monster_points import scale_panel_points
        return scale_panel_points(monster.blood_limit, special_events.by_id("jiu_shu")["hp_threshold_ratio"])

    def is_redemption_pending(self, entity: Entity) -> bool:
        """候选尚待选择时，禁止新的不兼容目标效果继续作用。"""
        return bool(entity and any(item["runtime_id"] == entity.runtime_id
                                   for item in self.state.pending_redemption_candidates))

    def check_redemption(self, monster: Entity, *, force: bool = False) -> Optional[dict]:
        """救赎判定的**唯一入口**：生命≤20%血限且异变＜自身迷失阈值；自由结晶保留强制例外。

        触发时机不由本函数决定，而由 `engine/redemption_triggers.py` 的登记表决定
        （条文：每次生命、血限、法限或异变变化后立即检查）。调用点必须落在登记表的四条
        通路之一，不得按身份/阶段/代价类型另开检查点。
        """
        if (monster is None or monster.entity_type != "怪物" or not monster.is_alive
                or monster.current_hp <= 0 or monster.blood_limit <= 0):
            return None
        if monster.is_departed or monster.runtime_id in getattr(self, "_redemption_deferred", ()):
            return None
        # 熄事也抑制自由结晶强制救赎。
        if self.state.suppresses_special_events(monster):
            return None
        if monster.is_sculptured or monster.is_proliferated or monster.is_debt_bound:
            return None
        if getattr(monster, "removed_without_kill", False):
            return None
        if not force and (monster.current_hp > self.redemption_hp_threshold(monster)
                          or monster.mutation_count >= monster.mutation_lost_threshold()):
            return None
        if self.state.pending_redemption:
            candidates = self.state.pending_redemption_candidates
            existing = next((item for item in candidates if item["runtime_id"] == monster.runtime_id), None)
            if existing is None:
                candidates.append({"runtime_id": monster.runtime_id, "force": force})
            elif force:
                existing["force"] = True
            # 告知复合效果中止针对该目标的后续部分；该目标轮到时仍须重新校验。
            return {"type": "redemption_pending", "monster": monster.name,
                    "runtime_id": monster.runtime_id, "cause": "free_crystal" if force else "low_hp_low_mutation"}
        return self._queue_redemption(monster, "free_crystal" if force else "low_hp_low_mutation")

    def recheck_redemption_candidates(self) -> list[dict]:
        """待决消除后重检仍在场的怪；最多新增一个救赎，不额外推进回终计数。"""
        if self.state.pending_redemption or self.state.phase != "in_combat":
            return []
        effects = []
        # 已记录的候选优先，以入队顺序依次重检；死亡、离场、熄事或资格失效即丢弃。
        while self.state.pending_redemption_candidates:
            candidate = self.state.pending_redemption_candidates.pop(0)
            monster = self.state.entity_by_runtime_id(candidate["runtime_id"])
            if (monster is None or not monster.is_alive or monster.is_departed
                    or monster.removed_without_kill or not getattr(monster, "in_combat", True)
                    or self.state.suppresses_special_events(monster)
                    or monster.current_hp <= 0 or monster.blood_limit <= 0):
                continue
            if not candidate["force"] and (monster.current_hp > self.redemption_hp_threshold(monster)
                    or monster.mutation_count >= monster.mutation_lost_threshold()):
                continue
            redemption = self.check_redemption(monster, force=candidate["force"])
            if redemption:
                effects.append(redemption)
                return effects
        for monster in list(self.state.enemies):
            if (monster.entity_type != "怪物" or not monster.is_alive
                    or not getattr(monster, "in_combat", True)
                    or monster.is_departed or monster.removed_without_kill
                    or self.state.suppresses_special_events(monster)
                    or monster.current_hp <= 0 or monster.blood_limit <= 0
                    or monster.current_hp > self.redemption_hp_threshold(monster)
                    or monster.mutation_count >= monster.mutation_lost_threshold()):
                continue
            redemption = self.check_redemption(monster)
            if redemption:
                effects.append(redemption)
                break
        return effects

    def _queue_redemption(self, monster: Entity, cause: str) -> dict:
        """怪物融化离场，等待【接纳】或【终结】（，终结取代旧「无视」）。

        离场当时不产属性点；若玩家选【终结】，该怪物会被还原为一次正常[命零]，
        [战终]按普通击杀公式产出[属性点]；选【接纳】则成为待命员工，不产属性点。
        """
        snapshot = {
            "name": monster.name,
            "runtime_id": monster.runtime_id,
            "blood_limit": monster.blood_limit,
            "mana_limit": monster.mana_limit,
            "dao_wen": {name: inst.x_value for name, inst in monster.dao_wen.items()},
            "cause": cause,
            "mutation": monster.mutation_count,
        }
        self._remove_from_combat(monster, "救赎", ctx={
            "timing": self._current_context_timing(), "source": "救赎", "source_type": "system",
            "target": monster, "mechanic": "leave", "subtype": "redemption",
            "tags": {"leave", "no_attribute_points"},
        })
        monster._redeemed = True
        self.state.pending_redemption = snapshot
        return {
            "type": "redemption",
            "monster": monster.name,
            "cause": cause,
            "note": (
                f"随着最后一缕恶意消散，{monster.name}的身躯开始融化，"
                "原地只剩下一个昏迷的微光者"
            ),
        }
    def _settle_sculptures(self, suppressed: set[str]) -> list[dict]:
        """在回终结算一次，先拍下双方的法力，再执行离场，避免离场连锁改变同拍判定。"""
        state = self.state
        turn = state.current_round
        if turn <= 0 or state.sculpture_check_round == turn:
            return []
        previous = getattr(state, "zero_mana_rounds", {}) if state.sculpture_check_round == turn - 1 else {}
        threshold = special_events.threshold("diaosu")
        min_mana_limit = special_events.by_id("diaosu")["min_mana_limit"]
        zero = {e.runtime_id: e for e in state.get_all_enemy_side() + state.get_all_player_side()
                if e.current_mana == 0 and e.effective_mana_limit() >= min_mana_limit
                and not e.is_sculptured and not state.is_sealed_away(e)}
        state.sculpture_check_round = turn
        state.zero_mana_rounds = {key: previous.get(key, 0) + 1 for key in zero}
        results = []
        for key, entity in zero.items():
            if (state.zero_mana_rounds[key] >= threshold and key not in suppressed
                    and not state.suppresses_special_events(entity) and entity.is_alive
                    and not entity.has_mutation_immunity("雕塑")):
                results.append(self._sculpture_monster(entity))
                del state.zero_mana_rounds[key]
        return results

    def settle_victory_paths(self, *, suppressed_sculptures: set[str] | None = None) -> list[dict]:
        """回终：先检查双方雕塑，再处理救赎、癌变和还债。"""
        results = self._settle_sculptures(suppressed_sculptures or set())
        for monster in list(self.state.enemies):
            if not monster.is_alive or monster.is_sculptured \
                    or monster.is_proliferated or monster.is_debt_bound:
                continue
            # 【烬翼·熄事】：本回合不触发任何特殊事件（还债/救赎/癌变/雕塑一并跳过）。
            if self.state.suppresses_special_events(monster):
                continue

            # 2. 救赎：生命≤血限20%且异变＜自身迷失阈值
            redemption = self.check_redemption(monster)
            if redemption:
                results.append(redemption)
                continue

            # 3. 癌变：累计受到恢复量达阈值
            cancer = self.check_cancer(monster)
            if cancer:
                results.append(cancer)
                continue

            # 3. 还债（第2批§6）：全角色同口径上限 ⌈血限÷6+法限×2⌉；余额 < -上限触发。
            debt_balance = monster.attribute_points
            debt_limit = debt_limit_of(monster)
            if debt_balance < -debt_limit:
                if monster.entity_type == "怪物":
                    results.append(self._debt_bind_monster(monster))
                else:
                    # 还债是直接吞噬/离场，不是一笔失血，也不触发失血反应。
                    object.__setattr__(monster, "current_hp", 0)
                    monster.depart_battle("还债")
                    results.append({"type": "debt_death", "entity": monster.name,
                                    "debt": -debt_balance,
                                    "threshold": debt_limit,
                                    "note": f"{monster.name}属性点余额{debt_balance}跌破负债上限-{debt_limit}，已被吞噬并死亡"})
                continue

        seen = {id(e) for e in self.state.enemies}
        for ally in list(self.state.get_all_player_side()):
            if id(ally) in seen:
                continue
            if not ally.is_alive or ally.is_sculptured or ally.is_proliferated or ally.is_debt_bound:
                continue
            # 【烬翼·熄事】：本回合不触发任何特殊事件（含还债吞噬）。
            if self.state.suppresses_special_events(ally):
                continue
            debt_balance = self.state.attribute_points if ally is self.state.player else ally.attribute_points
            debt_limit = debt_limit_of(ally)
            if debt_balance < -debt_limit:
                # 还债是直接吞噬/离场，不是一笔失血，也不触发失血反应。
                object.__setattr__(ally, "current_hp", 0)
                ally.depart_battle("还债")
                results.append({"type": "debt_death", "entity": ally.name,
                                "debt": -debt_balance,
                                "threshold": debt_limit,
                                "note": f"{ally.name}属性点余额{debt_balance}跌破负债上限-{debt_limit}，被祭坛嚼碎并死亡"})
                continue
            cancer = self.check_cancer(ally)
            if cancer:
                results.append(cancer)
        return results

    def _remove_from_combat(
        self, monster: Entity, reason: str = "离场",
        ctx: Optional[EffectContext | dict] = None,
    ):
        """将怪物移出战斗（不视为击杀）——统一走【离场】。"""
        parent = normalize_context(ctx)
        leave_ctx = make_context(
            timing=parent.timing if parent else self._current_context_timing(),
            source=reason, source_type="system", actor=parent.actor if parent else None,
            target=monster, owner=parent.owner if parent else None,
            mechanic="leave", subtype=reason, amount=0,
            tags=(set(parent.tags) if parent else set()) | {"leave", "no_attribute_points"},
            parent_event_id=parent.event_id if parent else None,
        )
        monster._leave_ctx = leave_ctx.to_dict()
        monster.depart_battle(reason)

    def _delay_monster_reentry(self, monster: Entity, delay_rounds: int) -> dict:
        """【封印X】让一个仍存活的目标暂离，按当前回合+X在[回始]原样回场。

        这不是命零，也不是 Entity.depart_battle() 意义上的永久离场：对象从场上
        暂时移入专门队列，回场后仍沿用原生命、状态、法力和属性点，并可正常被击杀。

        目标不再限于怪物——[朋友]/[员工]/造物/敌对轮回者、
        乃至施法者自己都可以被封印。脱场/回场因此统一走 `GameState.detach_from_field`
        与 `GameState.reattach_to_field` 这对接口，由 home/index 记住原址：
        不能一律塞回 enemies，否则封印自己的[朋友]会把它变成敌人、封印自己会把
        玩家变成敌人。玩家（state.player 是单字段）摘不走，用 `_delayed_by_seal`
        标记表达"不在场上"，回场时清标记。
        """
        delay_rounds = max(1, int(delay_rounds))
        return_round = self.state.current_round + delay_rounds
        home, index = self.state.detach_from_field(monster)
        # 暂离单位仍然是活的；只是暂时不在场上（enemies/friends/… 列表或玩家位）。
        monster.is_alive = True
        monster.is_departed = False
        monster.departure_reason = ""
        monster.removed_without_kill = False
        monster._delayed_by_seal = True
        entry = {"monster": monster, "return_round": return_round,
                 "delay_rounds": delay_rounds, "home": home, "index": index}
        self.state.delayed_monster_reentries.append(entry)
        return {"monster": monster.name, "return_round": return_round,
                "delay_rounds": delay_rounds, "home": home, "index": index}

    # 2026-10-08 起的正式名字：封印的目标已不限于怪物。旧名保留为别名，
    # 既有调用方与测试（test_effect_composition / test_resolution_fuzz）仍在用。
    _delay_entity_reentry = _delay_monster_reentry


    def _grant_infinite_meat(self) -> Consumable:
        """癌变产出【无限肉块】（1/1）：任一角色同口径；同名合并，耐久与上限各自相加。"""
        meat = next((c for c in self.state.consumables
                     if c.name == "无限肉块" and c.kind == "infinite_meat"), None)
        if meat is None:
            meat = Consumable(
                name="无限肉块",
                effect="使用消耗全部当前耐久，生命+10×消耗耐久；不计入癌变判定；[战终]恢复80%已损耐久",
                current_uses=1, max_uses=1, kind="infinite_meat")
            self.state.consumables.append(meat)
        else:
            meat.current_uses += 1
            meat.max_uses += 1
        return meat

    def _cancer_character(self, entity: Entity, ctx: Optional[EffectContext | dict] = None) -> dict:
        """非怪物癌变：直接命零，同样产出【无限肉块】。"""
        cancer_ctx = normalize_context(ctx)
        entity.is_proliferated = True
        entity.is_cancer = True
        self._hp_loss_recording += 1  # 癌变直接命零=特殊死因，不触发「失去生命后」
        try:
            entity.current_hp = 0
        finally:
            self._hp_loss_recording -= 1
        if entity is self.state.player:
            self.state.last_death_cause = "cancer"
        self._check_hp_zero_death(entity, bypass_hp_floor=True, ctx=cancer_ctx)
        meat = self._grant_infinite_meat()
        return {
            "type": "cancer",
            "consumable": meat.name,
            "type_alias": "proliferation",
            "entity": entity.name,
            "entity_type": entity.entity_type,
            "absorbed_heal": entity.total_healed,
            "threshold": self.cancer_threshold_of(entity),
            "ctx": cancer_ctx.to_dict() if cancer_ctx else None,
            "note": f"{entity.name}累计承受{entity.total_healed}点恢复，触发【癌变】：直接死亡，产出【无限肉块】",
        }

    def _sculpture_monster(self, monster: Entity) -> dict:
        """将符合雕塑条件的角色化为遗物（耐久＝初始血限5%）。"""
        if self.state.suppresses_special_events(monster):
            # 【烬翼·熄事】：本回合不触发特殊事件；雕塑不成立，角色留在场上。
            return {"type": "sculpture", "monster": monster.name, "suppressed": True,
                    "note": f"{monster.name}受到【熄事】保护，本次不触发【雕塑】"}
        # 耐久 = ceil(初始[血限] × durability_ratio)，至少 durability_min（事实源见 toml）。
        # 初始血限取[战始]快照 battle_start_blood_limit（与属性点奖励同一口径）：
        # 中途血限变化等不追溯改耐久；【增殖】的∞只是状态标记、账本仍是有限原值，
        # 同样按快照算，不会出现无限耐久（2026-11-07 用户确认）。
        base = monster.battle_start_blood_limit or monster.blood_limit
        durability = max(special_events.durability_min("diaosu"),
                         math.ceil(base * special_events.durability_ratio("diaosu")))
        reason = f"连续{special_events.threshold('diaosu')}个回终法力为0"
        monster.is_sculptured = True
        self._remove_from_combat(monster, "雕塑", ctx={
            "timing": self._current_context_timing(), "source": "雕塑", "source_type": "system",
            "target": monster, "mechanic": "leave", "subtype": "sculpture", "tags": {"leave", "no_attribute_points"},
        })
        # 死者之页承载（2026-12-02）：雕塑是自动落入轮回者消耗品的资源，不是一次"选择"。
        # 页满时若照常加入，事务层 growth_error 会把承载它的那次行动（通常是 [回终]）整体
        # 拒掉并回滚，而重试仍会撞上——回合永远结束不了、整局被判无效。沿用世界拾取的先例
        # （world_consumables：can_accept 不过就不拾取）：角色照常离场，雕塑不保留。
        from ..death_pages import bind_resources, can_accept
        sculpture_name = f"{monster.name}雕塑"
        player = self.state.player
        if player is not None:
            bind_resources(self.state)
            if not can_accept(player, "消耗品", sculpture_name):
                return {
                    "type": "sculpture", "monster": monster.name, "reason": reason,
                    "kept": False, "consumable": None, "durability": durability,
                    "note": (f"{monster.name}{reason}，但死者之页已满（{player.load_capacity}页），"
                             f"雕塑【{sculpture_name}】未保留"),
                }
        consumable = Consumable(
            name=sculpture_name,
            effect=(f"每消耗1点耐久，对1个目标以阴阳4造成伤害，"
                    f"或使自身获得{self.SCULPTURE_SHIELD}点格挡"),
            current_uses=durability,
            max_uses=durability,
            kind="sculpture",
        )
        self.state.consumables.append(consumable)
        return {
            "type": "sculpture",
            "monster": monster.name,
            "reason": reason,
            "consumable": consumable.name,
            "durability": durability,
            "note": (f"{monster.name}{reason}，化为雕塑【{consumable.name}】（{durability}/{durability}）"),
        }

    def _proliferate_monster(self, monster: Entity, ctx: Optional[EffectContext | dict] = None) -> dict:
        """癌变：累计受到恢复量达阈值→吸收进死者之书，获得【无限肉块】（旧名 增生）。

        癌变不再为【休整】提供永久恢复量加成（原每只+8），
        奖励仅保留【无限肉块】（1/1，同名合并）；使用消耗全部耐久，每点回复10。
        """
        cancer_ctx = normalize_context(ctx)
        monster.is_proliferated = True
        # 兼容：同时写入癌变别名，便于外部以新名读取
        monster.is_cancer = True  # type: ignore[attr-defined]
        self._remove_from_combat(monster, "癌变", ctx=cancer_ctx)
        absorbed = monster.total_healed
        meat = self._grant_infinite_meat()
        return {
            "type": "proliferation",  # 保留旧 key 兼容；新 key 见下一行
            "type_alias": "cancer",
            "monster": monster.name,
            "absorbed_heal": absorbed,
            "consumable": meat.name,
            "consumable_uses": f"{meat.current_uses}/{meat.max_uses}",
            "ctx": cancer_ctx.to_dict() if cancer_ctx else None,
            "note": (f"{monster.name}累计承受{absorbed}点恢复被癌变吸收进《死者之书》，"
                     "轮回者获得【无限肉块】（1/1）")
        }

    def check_debt_limit(self, entity: Entity) -> Optional[dict]:
        """第三批§6 通用负债检查：余额 < -负债上限时当场按还债口径结算。

        与回终 settle_victory_paths 同口径同守卫（雕塑/增殖/已还债绑定/
        【烬翼·熄事】压制者跳过；恰等于 -上限不触发），但挂到支付与面板
        削减路径上即时生效，不必等回终——回终检查保留为兜底（直写余额
        的路径仍由它捕获）。怪物转还债绑定（员工债务轨道）；轮回者/
        [朋友]/[员工] 被吞噬离场（直接离场，不是一笔失血）。
        """
        if (entity is None or not entity.is_alive or entity.is_sculptured
                or entity.is_proliferated or entity.is_debt_bound):
            return None
        if self.state.suppresses_special_events(entity):
            return None
        balance = (self.state.attribute_points if entity is self.state.player
                   else int(getattr(entity, "attribute_points", 0) or 0))
        limit = debt_limit_of(entity)
        if balance >= -limit:
            return None
        if entity.entity_type == "怪物" and entity in self.state.enemies:
            return self._debt_bind_monster(entity)
        # 还债是直接吞噬/离场，不是一笔失血，也不触发失血反应。
        object.__setattr__(entity, "current_hp", 0)
        entity.depart_battle("还债")
        return {"type": "debt_death", "entity": entity.name,
                "debt": -balance, "threshold": limit,
                "note": f"{entity.name}属性点余额{balance}跌破负债上限-{limit}，被吞噬并死亡"}

    def _debt_bind_monster(self, monster: Entity) -> dict:
        """还债：负债达阈值→视为员工；负债还清后离开（走独立的负债经济轨道，不受出战支援/工资/黑名单约束）"""
        monster.is_debt_bound = True
        monster.is_departed = True
        monster.departure_reason = "还债"
        # 转为员工（保留当前面板），其待还负债记录于 attribute_points（负值）。
        # 注意：还债者以员工身份继续参战，不置 is_alive=False，故不走 depart_battle，
        # 仅记录 is_departed/departure_reason 供战报分类；其已从 enemies 列表移除。
        monster.entity_type = "员工"
        # 转成员工＝微光者亚种：先天件按微光者换回（失去偏爱，得到残韵核心）。
        swap_innate_relics(monster, "微光者")
        monster.is_deployed = True  # "视为其参战"：立即出战，不需要玩家消耗出手派遣
        self.state.employees.append(monster)
        self.state.enemies.remove(monster)
        self.on_threshold_input_changed(monster, "种族")
        return {
            "type": "debt_bind",
            "monster": monster.name,
            "debt": -monster.attribute_points,
            "note": (f"{monster.name}负债达{-monster.attribute_points}，触发还债，视为[员工]参战；"
                     f"还清负债（支付{-monster.attribute_points}属性点）后该员工离队"),
        }

    def use_sculpture(self, consumable: Consumable, target: Entity = None,
                      mode: str = "damage", actor: Entity = None,
                      hit_damages=None) -> dict:
        """
        使用雕塑（石块）：消耗1点耐久，阴阳4造成伤害（默认[4,4,4,4]，可自选分配，总和≤16）
        或获得20格挡。mode: "damage"(对target造伤) / "shield"(自身格挡)
        """
        actor = actor if actor is not None else self.state.player
        if consumable.kind != "sculpture":
            return {"success": False, "error": "非雕塑消耗品"}
        if consumable.is_depleted:
            return {"success": False, "error": "雕塑已耗尽"}
        if mode not in ("damage", "shield"):
            return {"success": False, "error": "雕塑mode必须是damage或shield"}
        if mode == "damage" and target is None:
            return {"success": False, "error": "伤害模式需指定目标"}
        if mode == "shield" and actor is None:
            return {"success": False, "error": "没有玩家，无法获得格挡"}
        if mode == "damage" and hit_damages is not None:
            try:
                self._relic_yinyang_hits(self.SCULPTURE_DAMAGE, hit_damages)
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
        selection = None
        if mode == "damage":
            selection = self.begin_hostile_selection(actor, target)
            if not selection["selected"]:
                consumable.use()
                self.end_hostile_selection(target, selection)
                if selection.get("reason") == "shelter":
                    return {
                        "success": True,
                        "type": "sculpture_damage",
                        "target": target.name,
                        "shelter": selection.get("shelter"),
                        "remaining": consumable.current_uses,
                        "note": f"雕塑赋能：{target.name}被庇护免疫本次选中",
                    }
                return {"success": False, "error": f"{target.name}当前不可被选中"}
        consumable.use()
        if mode == "shield":
            player = actor
            player.gain_shield(self.SCULPTURE_SHIELD)
            return {
                "success": True,
                "type": "sculpture_shield",
                "shield": self.SCULPTURE_SHIELD,
                "remaining": consumable.current_uses,
                "note": f"雕塑赋能：获得{self.SCULPTURE_SHIELD}点格挡",
            }
        else:
            try:
                dmg = self._apply_relic_yinyang_damage(
                    actor, target, self.SCULPTURE_DAMAGE, source_name="雕塑",
                    hit_damages=hit_damages, use_selection=False,
                    source_type="consumable", subtype="sculpture",
                    tags=("relic", "consumable", "sculpture"))
            except ValueError as exc:
                return {"success": False, "error": str(exc)}
            finally:
                if selection is not None:
                    self.end_hostile_selection(target, selection)
            return {
                "success": True,
                "type": "sculpture_damage",
                "target": target.name,
                "damage": self.SCULPTURE_DAMAGE,
                "yinyang": dmg,
                "target_hp_after": dmg["hp_after"],
                "target_died": dmg["died"],
                "remaining": consumable.current_uses,
                "note": f"雕塑赋能：阴阳{len(dmg['hits'])}造成伤害，对{target.name}造成{self.SCULPTURE_DAMAGE}点伤害",
            }

    # 兼容旧接口名（降服已删，改为指代多路径胜利结算）
    def init_monster_attribute_points(self, monster: Entity) -> int:
        """
        罪孽都市怪物[战始]自带属性点=其全部专属道纹数值之和×2
        其他副本怪物属性点默认0。返回初始化后的属性点数。
        """
        if self.state.current_region != "罪孽都市":
            return monster.attribute_points
        exclusive = self.REGION_EXCLUSIVE_DAOWEN.get("罪孽都市", set())
        total = 0
        for name, inst in monster.dao_wen.items():
            if name in exclusive:
                total += getattr(inst, "x_value", 0) or 0
        monster.attribute_points = total * 2
        return monster.attribute_points
    # 任务单一（2026-12-29）：按场递增的出怪配方（monster_spawn_count）废止——
    # 怪物在进地区时按快照人数一次性投放，战斗场次不再决定出怪数量。
