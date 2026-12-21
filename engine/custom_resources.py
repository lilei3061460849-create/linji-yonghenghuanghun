"""自定义资源（v1）：用现有词汇声明新资源，不改核心管线。

设计定位
--------
「当场设计」＝把新资源现场装进战场再重打。道纹注册为可发动的计算函数；触发式遗物编译成 `Mechanism`，主动遗物走 use_relic。
声明式资源 → 编译成引擎已有的执行构件，而不是在 combat.py 里加新的 if。

复用的现有机制（不新增结算管线）
--------------------------------
- 效果执行：`engine.mechanisms.verbs.apply_verb` 的全部动词
  （damage/heal/hp_loss/blood_limit/cost/status/speed/shield/mutation/mana/
   attribute_points/depart/execute/direct_damage）。
- 触发时机：`engine.mechanisms.triggers.Phase` 的既有相位（战始/回始/回终/战终…），
  以及 `Trigger(kind="event")` 的事件型触发。
- 被动资源：编译成 `Mechanism` 注册进 `MECHANISMS`，与内建遗物走同一条分发路径
  （`CombatEngine._dispatch_phase`），conditions 复用 `relic_active` 等组合子。
- 代价：数值代价走 `CombatEngine.pay_numeric_cost`（龙心抵扣、共罪拆分、反应链
  全部照常），法力走 `pay_daowen_mana`，属性点走 `attribute_points` 动词。

资源设计标准的机械校验
----------------------
- 总纲：道纹和无耐久遗物必须填 `uniqueness`；有限耐久的物品沿用原豁免。
- 道纹：名称二字；必须选择一个非衍生 `base_daowen` 作为基础；效果设计必须遵循其法则领域；
  名称/基础关系进入运行期衍生索引；必须有 X；X 必须改变至少一处数值；默认局内，局外须 `out_of_combat=True`。
- 遗物：无 X。可选 `uses ≥ 1` 表示耐久；可选 `trigger` 表示被动，否则主动使用。

v2 新增（2026-10-30）
--------------------
- 随机目标 `random_enemy` / `random_ally`：走 `DiceEngine.auto_roll` 的正式随机源，
  日志记录 seed、selected_index 与池大小，可复现；不再用临时 random。
- 失忆代价：声明 `cost.type = "失忆"` 时必须显式提交 `forget_daowen`（要失去的道纹名），
  校验持有后走 `Entity.forget_for_cost` 的真实失忆账本；缺失或非法一律拒绝且不改状态。
- 存档持久化：`export_specs()` / `restore_specs()` 让声明随存档往返，跨会话不必重声明。

明确不做（现行裁定）
--------------------
- `唯一` 代价：已删除，不实现，也不为其设计资源账本。
- 残韵闭环：自定义道纹不进入残韵闭环；它直接作为所选非衍生基础道纹的衍生道纹登记，
  不参与残韵转化。
"""
from __future__ import annotations

import ast
import copy
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from .mechanisms import (
    MECHANISMS, Mechanism, Phase, Trigger,
    apply_verb, relic_active, verb_names,
)
from .enums import normalize_payment_type, RESOURCE_TYPES
from . import derivatives as derivative_rules
from .daowen_contracts import DaoWenContract, validate_settlement_category

CATEGORIES = ("道纹", "遗物")

# 与《规则正文·代价》一致的可数值化代价；法力单独走法力通道。
NUMERIC_COST_TYPES = ("生命", "血限", "枯竭", "法限", "异变")
SUPPORTED_COST_TYPES = ("法力",) + NUMERIC_COST_TYPES + ("属性点", "假属性点", "冷却", "失忆")

TARGET_TOKENS = ("self", "target", "all_enemies", "all_allies",
                 "random_enemy", "random_ally")

# 动词需要的键名（amount 之外的固定键）
_VERB_REQUIRED_KEYS = {
    "cost": ("cost_type",),
    "status": ("name",),
    "depart": (),
    "execute": (),
}
_VERB_NEEDS_AMOUNT = {"damage", "heal", "hp_loss", "blood_limit",
                      "shield", "mutation", "mana", "attribute_points", "direct_damage"}

# 遗物不写 X：这些词一旦出现即视为声明了变量。
_X_TOKENS = ("X", "x")


class CustomResourceError(ValueError):
    """声明不合法：拒绝注册，绝不静默降级成牌子。"""


# ==================== 数值表达式（X 的受控白话） ====================

_ALLOWED_NODES = (
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Num, ast.Constant,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
    ast.USub, ast.UAdd, ast.Name, ast.Load,
)


def evaluate(expression: Any, x: int) -> int:
    """计算 `X` 表达式：只允许 X、整数、四则运算与括号；结果按整数规则向上取整。

    拒绝一切函数调用、属性访问与名字（X 除外）——配置是数据，不是代码。
    """
    if isinstance(expression, bool):
        raise CustomResourceError("数值不能是布尔值")
    if isinstance(expression, int):
        return expression
    if not isinstance(expression, str):
        raise CustomResourceError(f"数值必须写成整数或表达式字符串：{expression!r}")
    text = expression.strip()
    if not text:
        raise CustomResourceError("数值表达式为空")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise CustomResourceError(f"数值表达式无法解析：{text}") from exc
    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_NODES):
            raise CustomResourceError(f"数值表达式含不允许的语法：{type(node).__name__}")
        if isinstance(node, ast.Name) and node.id != "X":
            raise CustomResourceError(f"数值表达式只允许变量 X，收到 {node.id}")
    value = eval(compile(tree, "<resource>", "eval"), {"__builtins__": {}}, {"X": x})
    return int(math.ceil(value))


def declares_x(expression: Any) -> bool:
    if not isinstance(expression, str):
        return False
    return any(token in expression for token in _X_TOKENS)


# ==================== 声明校验 ====================

def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CustomResourceError(message)


def _validate_effect(effect: Any, *, category: str, index: int) -> None:
    _require(isinstance(effect, dict), f"effects[{index}] 必须是对象")
    verb = effect.get("verb")
    _require(isinstance(verb, str) and verb, f"effects[{index}] 缺少 verb")
    _require(verb in verb_names(), f"effects[{index}] 的动词未注册：{verb}")
    token = effect.get("target", "target")
    _require(token in TARGET_TOKENS,
             f"effects[{index}] 的 target 只支持 {TARGET_TOKENS}，收到 {token!r}")
    for key in _VERB_REQUIRED_KEYS.get(verb, ()):
        _require(key in effect, f"effects[{index}] 的动词 {verb} 缺少 {key}")
    if verb == "cost":
        _require(effect["cost_type"] in NUMERIC_COST_TYPES + ("法力",),
                 f"effects[{index}] 的 cost_type 不支持：{effect['cost_type']}")
    if verb in _VERB_NEEDS_AMOUNT:
        _require("amount" in effect, f"effects[{index}] 的动词 {verb} 缺少 amount")
        evaluate(effect["amount"], 1)  # 语法校验；X=1 只为解析
    if category == "遗物" and declares_x(effect.get("amount")):
        raise CustomResourceError(
            f"effects[{index}]：遗物不得含 X 变量")


def _validate_trigger(trigger: Any, *, category: str) -> None:
    _require(isinstance(trigger, dict), f"{category} 的 trigger 必须是对象")
    kind = trigger.get("kind")
    _require(kind in ("phase", "event"), "trigger.kind 只支持 phase / event")
    key = trigger.get("key")
    _require(isinstance(key, str) and key, "trigger.key 不能为空")
    if kind == "phase":
        phases = {v for k, v in vars(Phase).items() if not k.startswith("_")}
        _require(key in phases, f"未知相位：{key}；可用：{sorted(phases)}")


def validate_spec(spec: dict) -> dict:
    """校验一份声明；通过则返回深拷贝，不修改调用方对象。"""
    _require(isinstance(spec, dict), "资源声明必须是对象")
    spec = copy.deepcopy(spec)
    # 旧存档/示例只在支付类型字段迁移；状态名、道纹名不经过别名表。
    cost = spec.get("cost")
    if isinstance(cost, dict) and isinstance(cost.get("type"), str):
        cost["type"] = normalize_payment_type(cost["type"])
    for effect in spec.get("effects", []) if isinstance(spec.get("effects"), list) else []:
        if isinstance(effect, dict) and isinstance(effect.get("cost_type"), str):
            effect["cost_type"] = normalize_payment_type(effect["cost_type"])
    name = spec.get("name")
    # 兼容旧声明，仅在读入时认旧名称；注册、导出、发放、激活均用同一种类。
    if spec.get("category") == "消耗品":
        spec.setdefault("uses", 1)
        spec["category"] = "遗物"
    if spec.get("category") == "法器":
        spec["category"] = "遗物"
    category = spec.get("category")
    _require(isinstance(name, str) and name.strip(), "name 不能为空")
    _require(category in CATEGORIES, f"category 只支持 {CATEGORIES}")
    # JSON 的 category 是“道纹/遗物”资源种类；结算类别必须另用
    # settlement_category 显式声明，不能把两种语义混在一个字段里。
    try:
        validate_settlement_category(spec.get("settlement_category"))
    except ValueError as exc:
        raise CustomResourceError(
            f"资源注册必须声明合法的 settlement_category（注册契约 category）：{exc}"
        ) from exc

    if category == "道纹" or "uses" not in spec:
        _require(isinstance(spec.get("uniqueness"), str) and spec["uniqueness"].strip(),
                 f"{category}必须填写 uniqueness：现有任何资源都无法实现的效果，才有资格新增")

    effects = spec.get("effects")
    _require(isinstance(effects, list) and effects, "effects 必须是非空列表")
    for index, effect in enumerate(effects):
        _validate_effect(effect, category=category, index=index)

    if category == "道纹":
        _require(len(name) == 2, f"道纹名称仅二字，收到「{name}」（{len(name)} 字）")
        base_daowen = spec.get("base_daowen")
        _require(isinstance(base_daowen, str) and base_daowen.strip(),
                 "自定义道纹必须指定 base_daowen（非衍生基础道纹）")
        base_daowen = base_daowen.strip()
        from .daowen import DaoWenEngine
        DaoWenEngine.register_all()
        _require(base_daowen in DaoWenEngine._registry,
                 f"基础道纹【{base_daowen}】不存在")
        _require(not derivative_rules.is_derivative(base_daowen),
                 f"基础道纹【{base_daowen}】属于衍生道纹，不能作为自定义道纹母本")
        _require(name not in DaoWenEngine._registry,
                 f"自定义道纹【{name}】与现有道纹重名")
        spec["base_daowen"] = base_daowen
        cost = spec.get("cost")
        _require(isinstance(cost, dict), "道纹必须声明 cost")
        _require(cost.get("type") in SUPPORTED_COST_TYPES,
                 f"道纹 cost.type 只支持 {SUPPORTED_COST_TYPES}")
        cost_amount = cost.get("amount", "X")
        evaluate(cost_amount, 1)
        # 必有 X，且 X 必须真的改变点什么（强度或持续时间）。
        scales = any(
            declares_x(effect.get("amount")) or declares_x(effect.get("duration"))
            for effect in effects
        )
        _require(scales, "道纹必须声明 X，且 X 必须改变效果强度或持续时间")
        _require(isinstance(spec.get("out_of_combat", False), bool),
                 "out_of_combat 必须是布尔值")
        _require(spec.get("target", "target") in TARGET_TOKENS,
                 f"道纹 target 只支持 {TARGET_TOKENS}")

    else:
        _require(not any(declares_x(e.get("duration")) for e in effects), "遗物持续时间不得含 X 变量")
        if "uses" in spec:
            _require(type(spec["uses"]) is int and spec["uses"] >= 1,
                     "遗物 uses 必须是 ≥1 的整数")
        if "trigger" in spec:
            _validate_trigger(spec["trigger"], category=category)
        _require(isinstance(spec.get("costs_action", False), bool), "costs_action 必须是布尔值")

    return spec


# ==================== 运行期：目标与效果 ====================

def resolve_targets(token: str, *, combat, actor, target) -> list:
    """把声明里的目标词翻译成当前场上的实体列表。"""
    return _resolve_targets_with_roll(token, combat=combat, actor=actor,
                                      target=target)[0]


def _resolve_targets_with_roll(token: str, *, combat, actor, target) -> tuple[list, dict | None]:
    """同 `resolve_targets`；随机目标额外返回本次随机结算记录（seed/序号/池大小）。

    随机选择复用机制层的标准选择器与 `DiceEngine` 随机流，不另开一套随机系统；
    一次调用只投一次，调用方拿同一笔记录写战报，不重投。
    """
    from .mechanisms.targets import ALL_ALLIES, ALL_ENEMIES, roll_pick
    from .mechanisms.triggers import TriggerContext

    if token == "self":
        return ([actor] if actor is not None else []), None
    if token == "target":
        return ([target] if target is not None else []), None
    state = getattr(combat, "state", None)
    if state is None:
        return [], None
    ctx = TriggerContext(combat=combat, state=state, target=actor, source=actor)
    if token == "all_allies":
        return ALL_ALLIES(ctx), None
    if token == "all_enemies":
        return ALL_ENEMIES(ctx), None
    if token == "random_enemy":
        picked = roll_pick(ctx, ALL_ENEMIES(ctx), stream="custom_random_enemy",
                           context="自定义资源随机敌人")
        return ([picked["entity"]], _roll_record(picked, token)) if picked else ([], None)
    if token == "random_ally":
        candidates = ALL_ALLIES(ctx)
        if not candidates:
            return [], None
        picked = roll_pick(ctx, candidates, stream="custom_random_ally",
                           context="自定义资源随机友方")
        return ([picked["entity"]], _roll_record(picked, token)) if picked else ([], None)
    return ALL_ENEMIES(ctx), None


def expected_selection_count(effects, *, combat, actor, target) -> int:
    """公共选择契约：估算效果声明将产生的实际选中数上限（不投骰、不落地）。

    与 `apply_effects` 的目标展开同源：self/target 各计 1（target 缺省为发动者，
    可能是自身，仍是一次选中）；all_* 按当前阵营规模；random_* 至多计 1
    （池空时实际为 0，超额计划由提交侧按实际选中数裁剪）。计划数必须不小于
    实际选中数，否则第 2..N 次选中会绕过【操纵】控制者校验。
    """
    from .mechanisms.targets import ALL_ALLIES, ALL_ENEMIES
    from .mechanisms.triggers import TriggerContext

    state = getattr(combat, "state", None)
    ctx = None
    if state is not None and actor is not None:
        ctx = TriggerContext(combat=combat, state=state, target=actor, source=actor)
    total = 0
    for effect in effects or []:
        token = str((effect or {}).get("target") or "target")
        if token in ("self", "target"):
            total += 1
        elif token == "all_allies":
            total += len(ALL_ALLIES(ctx)) if ctx is not None else 0
        elif token in ("random_enemy", "random_ally"):
            total += 1
        else:
            # all_enemies 与未识别令牌的兜底，与 _resolve_targets_with_roll 一致。
            total += len(ALL_ENEMIES(ctx)) if ctx is not None else 0
    return total


def expected_daowen_selection_count(name: str, *, combat, actor, target) -> int:
    """自定义道纹的预期选中数；非自定义道纹返回 0（由注册表口径另计）。"""
    resource = _REGISTRY.get(name)
    if resource is None or resource.spec.get("category") != "道纹":
        return 0
    return expected_selection_count(
        resource.spec.get("effects") or [], combat=combat, actor=actor, target=target)


def _roll_record(picked: dict, token: str) -> dict:
    """把机制层的随机选择记录压成可写战报/存档的纯数据（不含实体对象）。"""
    return {
        "token": token,
        "stream": picked.get("stream"),
        "pool_size": picked.get("of"),
        "names": list(picked.get("names") or []),
        "roll": picked.get("roll"),
        "selected_index": picked.get("selected_index"),
        "selected_name": getattr(picked.get("entity"), "name", ""),
        "seed": picked.get("seed"),
    }





def _verb_spec(effect: dict, *, target, actor, amount: int, source: str) -> dict:
    """把声明效果翻译成动词要求的 spec（键名与 verbs.py 的既有约定一致）。

    `source` 一词在不同动词里含义不同：damage 要的是**实体**（用于反伤/龙鳞判定），
    status/blood_limit 要的是**标签字符串**。这里按动词分开给，不混用。
    """
    verb = effect["verb"]
    spec = {"target": target, "actor": actor,
            "source_type": "custom_resource"}
    spec["source"] = actor if verb == "damage" else source
    if verb in _VERB_NEEDS_AMOUNT:
        spec["amount"] = amount
    if verb == "damage":
        spec["damage_type"] = effect.get("damage_type", "普通")
    if verb == "blood_limit":
        spec["delta"] = amount
        spec["polarity"] = effect.get("polarity", "debuff")
    if verb == "mutation":
        spec["layers"] = amount
    if verb == "mana":
        spec["delta"] = amount
    if verb == "attribute_points":
        spec["delta"] = amount
    if verb == "cost":
        spec["payer"] = target
        spec["cost_type"] = effect["cost_type"]
    if verb == "status":
        spec["name"] = effect["name"]
        spec["duration"] = int(evaluate(effect.get("duration", -1), 1))
        spec["value"] = amount
    if verb == "depart":
        spec["reason"] = effect.get("reason", "custom_resource")
    return spec


def apply_effects(combat, effects: Iterable[dict], *, actor, target, x: int = 1,
                  source: str = "") -> list[dict]:
    """按声明顺序执行效果；每一步都走 verbs 的统一入口。

    随机目标的一次随机结算记录（seed/序号/池大小）写进对应日志，可复现。
    """
    logs: list[dict] = []
    selection_sequence = (combat.current_selection_sequence(actor)
                          if actor is not None else None)
    if actor is not None and selection_sequence is None:
        selection_sequence = combat.begin_selection_sequence(
            actor, source=f"custom-resource:{source}")
    for effect in effects:
        amount = evaluate(effect.get("amount", 0), x)
        token = effect.get("target", "target")
        targets, roll = _resolve_targets_with_roll(token, combat=combat, actor=actor,
                                                   target=target)
        if not targets:
            logs.append({"verb": effect["verb"], "target": token, "skipped": "没有合法目标",
                         **({"random_roll": roll} if roll else {})})
            continue
        for entity in targets:
            # 一个候选只能在当前原子效果结束后进入待决；后续效果不能继续
            # 作用于该目标，其他目标仍按原顺序处理。
            pending = combat.is_redemption_pending(entity)
            if not entity.is_alive or entity.is_departed or pending:
                logs.append({"verb": effect["verb"], "target": entity.name,
                             "skipped": "目标已离场或待决救赎"})
                continue
            selection = None
            if selection_sequence is not None:
                selection = combat.resolve_selection(
                    actor, entity, selection_sequence=selection_sequence,
                    source=f"custom-resource:{source}")
                if not selection["selected"]:
                    logs.append({"verb": effect["verb"], "target": entity.name,
                                 "skipped": selection.get("reason") or "未选中",
                                 "shelter": selection.get("shelter"),
                                 "selection_result": dict(selection),
                                 **({"random_roll": roll} if roll else {})})
                    continue
            spec = _verb_spec(effect, target=entity, actor=actor, amount=amount,
                              source=source)
            if effect["verb"] == "status" and "duration" in effect:
                spec["duration"] = int(evaluate(effect["duration"], x))
            try:
                result = apply_verb(combat, effect["verb"], spec,
                                    ctx={"timing": "custom_resource", "source": source,
                                         "actor": actor, "target": entity})
            finally:
                if selection is not None:
                    combat.end_hostile_selection(entity, selection)
            entry = {"verb": effect["verb"], "target": getattr(entity, "name", ""),
                     "amount": amount, "result": _compact(result)}
            if selection is not None:
                entry["selection_result"] = dict(selection)
            if roll:
                entry["random_roll"] = roll
            logs.append(entry)
    return logs


def _compact(result: Any) -> Any:
    """日志只留可复核的数值，避免整份 state 进战报。"""
    if isinstance(result, dict):
        return {k: v for k, v in result.items()
                if isinstance(v, (int, float, str, bool)) or v is None}
    if isinstance(result, (int, float, str, bool)):
        return result
    return None


# ==================== 注册表 ====================

@dataclass
class CustomResource:
    spec: dict
    mechanism: Optional[Mechanism] = None
    registered_at: str = ""

    @property
    def name(self) -> str:
        return self.spec["name"]

    @property
    def category(self) -> str:
        """资源种类（道纹/遗物），不是结算类别。"""
        return self.spec["category"]

    @property
    def settlement_category(self) -> str:
        """注册契约中的必填结算类别。"""
        return self.spec["settlement_category"]


@dataclass(frozen=True)
class RelicEffectContext:
    """函数式遗物效果的固定输入，不接受任意临时 ctx 键。"""

    combat: Any
    item: Any
    params: dict
    actor: Any
    target: Any
    source: str


_REGISTRY: dict[str, CustomResource] = {}
_FUNCTION_RELICS: set[str] = set()


def get(name: str) -> Optional[CustomResource]:
    return _REGISTRY.get(name)


def all_resources() -> list[CustomResource]:
    return [_REGISTRY[name] for name in sorted(_REGISTRY)]


def clear() -> None:
    """仅供测试与显式回滚：注销自定义机制与注册表项。"""
    for resource in list(_REGISTRY.values()):
        if resource.mechanism is not None:
            MECHANISMS.unregister(resource.mechanism.name)
        if resource.category == "道纹":
            derivative_rules.unregister_custom_derivative(resource.name)
    _REGISTRY.clear()
    _FUNCTION_RELICS.clear()
    _CUSTOM_DAOWEN.clear()
    if _BRIDGED["installed"]:
        from .daowen import DaoWenEngine
        DaoWenEngine.register_all()


def relic_effects(resource: CustomResource | dict, *, combat, item, params: dict,
                  actor, target) -> list[dict]:
    """取得遗物效果声明；函数式注册与 JSON 声明共用同一执行器。

    函数可以返回一个效果字典或效果字典列表，并只能使用已注册动词。这样新增
    遗物不需要在 `api.py` 或 Mechanism 分发里另写一条名字分支。
    """
    spec = resource.spec if isinstance(resource, CustomResource) else resource
    effect_fn = spec.get("effect_fn")
    if effect_fn is None:
        return spec["effects"]
    ctx = RelicEffectContext(
        combat=combat, item=item, params=dict(params or {}), actor=actor,
        target=target, source=spec["name"],
    )
    produced = effect_fn(ctx)
    if produced is None:
        return []
    if isinstance(produced, dict):
        produced = [produced]
    if isinstance(produced, (str, bytes)):
        raise CustomResourceError("函数式遗物效果必须返回效果字典或效果字典列表")
    try:
        effects = list(produced)
    except TypeError as exc:
        raise CustomResourceError("函数式遗物效果必须返回可迭代的效果字典") from exc
    for index, effect in enumerate(effects):
        _validate_effect(effect, category="遗物", index=index)
        if declares_x(effect.get("duration")):
            raise CustomResourceError("遗物持续时间不得含 X 变量")
    return effects


# ---- 触发式遗物 → Mechanism ----

def _make_mechanism(spec: dict) -> Mechanism:
    name = spec["name"]
    category = spec["category"]

    def effect(ctx, targets):
        combat = ctx.combat
        actor = ctx.target
        if combat is None or actor is None:
            return None
        item = None
        if "uses" in spec:
            item = next((item for item in combat.state.held_relics(actor, durable=True)
                         if item.name == name and item.enabled and not item.is_depleted), None)
            if item is None:
                return None
            item.use()
        effects = relic_effects(spec, combat=combat, item=item, params={},
                                actor=actor, target=actor)
        logs = apply_effects(combat, effects, actor=actor, target=actor,
                             x=1, source=name)
        return [f"{name}：{log['verb']}→{log['target']}（{log['amount']}）"
                for log in logs]

    condition = relic_active(name)
    trigger = spec["trigger"]
    return Mechanism(
        name=f"自定义{category}·{name}",
        when=Trigger(kind=trigger["kind"], key=trigger["key"]),
        effect=effect,
        target=None,
        condition=condition,
        priority=int(spec.get("priority", 60)),
    )


# ---- 道纹 → DaoWenEngine 注册表 ----

_CUSTOM_DAOWEN: dict[str, Callable[..., dict]] = {}
_BRIDGED = {"installed": False}


def _daowen_calculator(spec: dict) -> Callable[..., dict]:
    name = spec["name"]
    cost = spec["cost"]
    effects = spec["effects"]
    target_token = spec.get("target", "target")

    def calculate(x: int, target=None, caster=None, **_: Any) -> dict:
        cost_amount = evaluate(cost.get("amount", "X"), x)
        calc = {
            "dao_wen": name,
            "derivative_of": spec["base_daowen"],
            "custom_derivative": True,
            "x": x,
            "cost_type": "消耗" if cost["type"] == "法力" else cost["type"],
            "cost": cost_amount,
            "custom_effects": effects,
            "custom_target": target_token,
            "custom_cost_type": cost["type"],
            "custom_cost_amount": cost_amount,
            "summary": f"{cost['type']}{cost_amount}：{spec.get('summary', name)}",
        }
        return calc

    calculate.__daowen_contract__ = DaoWenContract(
        category=spec["settlement_category"],
        requires_target=True, inputs=("target", "caster"),
        selection=spec.get("selection", "per_cast"),
    )
    return calculate


def install_daowen_bridge() -> None:
    """把自定义道纹挂到 `register_all` 之后（该函数每次都会重建注册表）。"""
    if _BRIDGED["installed"]:
        return
    from .daowen import DaoWenEngine

    original = DaoWenEngine.register_all.__func__

    def register_all_patched(cls):
        original(cls)
        for name, calculator in _CUSTOM_DAOWEN.items():
            contract = getattr(calculator, "__daowen_contract__", None)
            if not isinstance(contract, DaoWenContract):
                raise ValueError(
                    f"自定义道纹 {name} 缺少含 category 的显式注册契约"
                )
            # 不再静默构造空契约；沿用注册时已经校验过的声明。
            cls._store_registered(name, calculator, contract)

    DaoWenEngine.register_all = classmethod(register_all_patched)
    _BRIDGED["installed"] = True


def register(spec: dict) -> CustomResource:
    """校验并注册一份资源声明；种类内名称唯一，冲突即拒绝。"""
    spec = validate_spec(spec)
    name = spec["name"]
    if name in _REGISTRY:
        raise CustomResourceError(f"自定义资源【{name}】已存在")

    resource = CustomResource(spec=spec)
    if spec["category"] == "道纹":
        derivative_rules.register_custom_derivative(name, spec["base_daowen"])
        install_daowen_bridge()
        _CUSTOM_DAOWEN[name] = _daowen_calculator(spec)
        from .daowen import DaoWenEngine
        DaoWenEngine.register_all()  # 立即生效，不必等下一次重建
    elif "trigger" in spec:
        mechanism = _make_mechanism(spec)
        MECHANISMS.register(mechanism)
        resource.mechanism = mechanism

    _REGISTRY[name] = resource
    return resource


def register_relic_effect(name: str, effect_fn: Callable[[RelicEffectContext], Iterable[dict]],
                          *, category: str, uses: int | None = None,
                          trigger: dict | None = None, costs_action: bool = False,
                          summary: str = "", uniqueness: str = "") -> CustomResource:
    """用一个效果函数和一行注册声明遗物，复用 verbs/unified结算入口。

    ``effect_fn`` 接收固定的 ``RelicEffectContext``，返回效果字典列表。
    代码注册的遗物属于代码事实源，不把可执行函数写进存档 JSON； declarative
    声明仍走原 ``register(spec)`` 路径。
    """
    try:
        validate_settlement_category(category)
    except ValueError as exc:
        raise CustomResourceError(f"遗物注册必须声明合法 category：{exc}") from exc
    if not isinstance(name, str) or not name.strip():
        raise CustomResourceError("遗物名称不能为空")
    if name in _REGISTRY:
        raise CustomResourceError(f"自定义资源【{name}】已存在")
    if not callable(effect_fn):
        raise CustomResourceError("遗物效果必须是可调用函数")
    if uses is not None and (type(uses) is not int or uses < 1):
        raise CustomResourceError("遗物 uses 必须是 ≥1 的整数")
    if uses is None and not uniqueness.strip():
        raise CustomResourceError("无耐久遗物必须填写 uniqueness")
    if not isinstance(costs_action, bool):
        raise CustomResourceError("costs_action 必须是布尔值")
    if trigger is not None:
        _validate_trigger(trigger, category="遗物")
    spec = {
        "name": name,
        "category": "遗物",
        # 资源种类继续使用 category；结算类别单独保存，避免字段语义冲突。
        "settlement_category": category,
        "summary": summary or name,
        "uniqueness": uniqueness,
        "costs_action": costs_action,
        "effects": [],
        "effect_fn": effect_fn,
    }
    if uses is not None:
        spec["uses"] = uses
    if trigger is not None:
        spec["trigger"] = trigger
    resource = CustomResource(spec=spec)
    if trigger is not None:
        resource.mechanism = _make_mechanism(spec)
        MECHANISMS.register(resource.mechanism)
    _REGISTRY[name] = resource
    _FUNCTION_RELICS.add(name)
    return resource


# ---- 代价支付（道纹） ----

def amnesia_candidates(actor) -> list[str]:
    """失忆代价的合法候选：角色当前持有的道纹名（不能失去未持有的东西）。"""
    return sorted(getattr(actor, "dao_wen", {}) or {})


def _pay_amnesia_cost(actor, amount: int, forget_daowen: Optional[str]) -> Optional[str]:
    """失忆代价：按显式选择移除道纹，并登记到可逆/可追述的失忆账本。"""
    if amount <= 0:
        return "失忆代价的层数必须为正整数"
    candidates = amnesia_candidates(actor)
    if not candidates:
        return f"失忆{amount}无法支付：{getattr(actor, 'name', '角色')}没有道纹"
    if len(candidates) < amount:
        return f"失忆{amount}无法支付：仅持有{len(candidates)}种道纹"
    if forget_daowen is None:
        return (f"失忆{amount}必须先显式选择要失去的道纹："
                f"提交 forget_daowen，可选 {candidates}")
    if not isinstance(forget_daowen, str) or forget_daowen not in candidates:
        return (f"失忆目标「{forget_daowen}」不在当前持有道纹中：可选 {candidates}")
    actor.forget_for_cost(forget_daowen)
    return None


def pay_custom_cost(engine, actor, instance, calc: dict,
                    forget_daowen: Optional[str] = None) -> Optional[str]:
    """支付自定义道纹中「法力以外」的代价；返回错误文案（None=成功）。

    法力代价已在 `_action_use_daowen` 的既有 `pay_daowen_mana` 里支付，
    这里只处理其余通道，全部走既有统一入口。

    失忆：必须由调用方显式提交要失去的道纹名 `forget_daowen`；缺失、未持有或
    重复提交一律拒绝，且不修改任何状态（不走忘忧香/净化等旁路）。
    """
    amount = int(calc.get("custom_cost_amount", 0))
    cost_type = normalize_payment_type(calc.get("custom_cost_type", "法力"))
    if cost_type == "失忆":
        return _pay_amnesia_cost(actor, amount, forget_daowen)
    if amount <= 0 or cost_type == "法力":
        # 法力已由引擎既有的 pay_daowen_mana 扣过，这里不重复收取。
        return None
    combat = engine.combat
    state = engine.state
    if cost_type in RESOURCE_TYPES:
        try:
            combat.pay_resource(
                actor, cost_type, amount,
                cost_context={"timing": state.combat_subphase or state.phase,
                              "source": calc["dao_wen"], "source_type": "custom_daowen",
                              "actor": actor, "target": actor,
                              "tags": {"active_payment"}})
        except ValueError as exc:
            return str(exc)
        return None
    if cost_type in {"枯竭", "异变"}:
        try:
            combat.pay_numeric_cost(
                actor, cost_type, amount,
                cost_context={"timing": state.combat_subphase or state.phase,
                              "source": calc["dao_wen"], "source_type": "custom_daowen",
                              "actor": actor, "target": actor,
                              "tags": {"active_payment"}})
        except ValueError as exc:
            return str(exc)
        return None
    if cost_type == "属性点":
        if state.on_player_side(actor):
            if state.attribute_points < amount:
                return f"属性点{amount}无法支付：当前{state.attribute_points}"
            state.attribute_points -= amount
        else:
            if actor.attribute_points < amount:
                return f"属性点{amount}无法支付：当前{actor.attribute_points}"
            actor.attribute_points -= amount
        return None
    if cost_type == "假属性点":
        pool = state if state.on_player_side(actor) else actor
        if getattr(pool, "fake_attribute_points", 0) < amount:
            return f"假属性点{amount}无法支付：当前{getattr(pool, 'fake_attribute_points', 0)}"
        pool.fake_attribute_points -= amount
        return None
    if cost_type == "冷却":
        instance.cooldown_remaining = max(instance.cooldown_remaining, amount)
        return None
    return f"暂不支代价类型：{cost_type}"


# ---- 资源查询 ----

def allows_out_of_combat(name: str) -> bool:
    """道纹声明里的局外许可（默认 False：只有明写 out_of_combat=True 才允许）。"""
    resource = _REGISTRY.get(name)
    return bool(resource is not None
                and resource.category == "道纹"
                and resource.spec.get("out_of_combat", False))


def get_relic(name: str) -> Optional[CustomResource]:
    resource = _REGISTRY.get(name)
    return resource if resource is not None and resource.category == "遗物" else None


# ---- 文件加载 ----

def export_specs() -> list[dict]:
    """导出可跨会话恢复的声明式资源（深拷贝）。

    代码注册的 ``effect_fn`` 不是 JSON 事实源，必须由代码在启动时重新注册；
    不能把函数对象混入存档，也不能在读档后留下一个没有执行体的空遗物。
    """
    return [copy.deepcopy(resource.spec) for resource in all_resources()
            if resource.name not in _FUNCTION_RELICS]


def restore_specs(specs: Iterable[dict] | None) -> dict:
    """读档时恢复声明：已注册的跳过，新声明走同一套校验/注册流程。

    单条声明失败不回滚整份存档，只在返回里登记错误，避免旧档里的一条坏声明
    让整局无法读取。
    """
    restored, skipped, errors = [], [], []
    for spec in specs or []:
        name = spec.get("name") if isinstance(spec, dict) else None
        if not isinstance(name, str) or not name:
            errors.append({"spec": str(spec)[:80], "error": "声明缺少 name"})
            continue
        if name in _REGISTRY:
            skipped.append(name)
            continue
        try:
            register(spec)
            restored.append(name)
        except CustomResourceError as exc:
            errors.append({"name": name, "error": str(exc)})
    return {"restored": restored, "skipped": skipped, "errors": errors}


def load_specs(path: str | Path) -> list[CustomResource]:
    """从 JSON（单个对象或数组）或目录（*.json，按文件名排序）加载声明。"""
    path = Path(path)
    if path.is_dir():
        registered: list[CustomResource] = []
        for file in sorted(path.glob("*.json")):
            registered.extend(load_specs(file))
        return registered
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload if isinstance(payload, list) else [payload]
    return [register(item) for item in items]
