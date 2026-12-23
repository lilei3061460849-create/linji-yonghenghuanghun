"""自定义资源：纯声明（JSON 可序列化）组合新资源，不改核心管线。

设计定位
--------
「当场设计」＝把新资源现场装进战场再重打。道纹注册为可发动的计算函数；触发式遗物编译成 `Mechanism`，主动遗物走 use_relic。
声明式资源 → 编译成引擎已有的执行构件，而不是在 combat.py 里加新的 if。

复用的现有机制（不新增结算管线）
--------------------------------
- 效果执行：`engine.mechanisms.verbs.apply_verb` 的正式动词
  （damage/heal/hp_loss/blood_limit/cost/status/rounds/shield/mutation/mana/
   attribute_points/depart/execute），另支持自定义资源专属账本动词 `counter`
  （只读写 `state.event_modifiers` 计数，不改生命/法力/伤害账本）。
  内部旁路动词 `direct_damage` / `mapping` / `reset_fields` 不对自定义声明开放。
- 结算五类门禁：四类结算动词（damage→伤害、hp_loss→直接失血、cost→代价、heal→回血）
  必须与声明的 `settlement_category` 完全一致；`settlement_category="无"` 禁止四类动词。
  非四类动词仍走各自正式入口（mana/status/shield/blood_limit 等），不受主类别限制。
- 触发时机：`engine.mechanisms.triggers.Phase` 的相位（由 `_dispatch_phase` 分发），
  以及 `CombatEventType` 中真实由事件流发出的事件（trigger.kind="event"）。
- 被动资源：编译成 `Mechanism` 注册进 `MECHANISMS`，与内建遗物走同一条分发路径。
- 代价：触发代价（`cost: {"type": ..., "amount": ...}`）与 `cost` 动词统一走
  `CombatEngine.pay_numeric_cost`（机制层 `cost` 动词即其薄封装；共罪、法力/生命账本照常）。
  被动与主动均在满足条件、预检可付后才扣一次代价与一次耐久；付不起则零副作用。

资源设计标准的机械校验
----------------------
- 总纲：道纹和无耐久遗物必须填 `uniqueness`；有限耐久的物品沿用原豁免。
- 道纹：名称二字；必须选择一个非衍生 `base_daowen` 作为基础；名称/基础关系进入运行期衍生索引；
  必须有 X 且 X 改变至少一处效果数值；默认局内，局外须 `out_of_combat=True`。
- 遗物：效果与代价均不含 X（可用 self/holder/target/source/event/uses 等上下文表达式）。

v2 新增（2026-10-30）
--------------------
- 随机目标 `random_enemy` / `random_ally`：走 `DiceEngine` 正式随机流（`roll_pick`），
  日志记录 seed、selected_index 与池大小，可复现。
- 存档持久化：`export_specs()` / `restore_specs()` 让声明随存档往返；自定义计数存放在
  `state.event_modifiers`，随 pickle 存档、随 `EngineSnapshot` 事务回滚、随沙盒隔离。

v3 自由组合扩展
---------------
- 数值/条件表达式升级为 AST 白名单递归解释器（不执行任意代码）：
  支持 X、上下文变量/属性、四则/整除/取模（除零安全为 0）、比较、and/or/not、三元分支
  `a if cond else b` 与白名单查询函数（min/max/abs/floor/ceil、counter、round_counter、
  has_status、status_value、has_daowen）。
- `condition`（顶层或 trigger 内）决定本次触发/使用是否成立；效果步骤可选 `"if"` 对
  每个候选目标单独筛选。条件不满足时不付代价、不扣耐久。
- 被动触发支持 `trigger.subject="holder"`：遍历当前持有并启用该遗物的每个存活单位，
  以各自为 `holder` 独立判条件、付自己的代价、结算效果并扣自己那件遗物的耐久。
- 明确不做（现行裁定）：`唯一` 代价；自定义道纹不进入残韵闭环，而是作为所选非衍生基础道纹的衍生道纹登记。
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
    apply_verb, verb_names,
)
from .enums import normalize_payment_type, RESOURCE_TYPES
from .combat_events import CombatEventType
from . import derivatives as derivative_rules
from .daowen_contracts import DaoWenContract, validate_settlement_category

CATEGORIES = ("道纹", "遗物")

# 与《规则正文·代价》一致的可数值化代价；法力单独走法力通道。
NUMERIC_COST_TYPES = ("生命", "血限", "枯竭", "法限", "异变")
SUPPORTED_COST_TYPES = ("法力",) + NUMERIC_COST_TYPES + ("属性点", "假属性点", "冷却", "失忆")

# 遗物触发代价与 effects 中 cost 动词支持的类型：均为 pay_numeric_cost 真实支持
# 的 8 种（失忆/冷却在 pay_numeric_cost 无分支，不放入以免运行期报错）。
RELIC_COST_TYPES = ("法力", "生命", "血限", "法限", "属性点", "假属性点", "枯竭", "异变")
EFFECT_COST_TYPES = RELIC_COST_TYPES

TARGET_TOKENS = ("self", "target", "holder", "source", "player",
                 "all_enemies", "all_allies", "random_enemy", "random_ally", "all")

TRIGGER_SUBJECTS = ("target", "holder")

# 结算五类中四个写入类动词与唯一对应入口的映射（AGENTS.md 结算口径表）。
CATEGORY_VERBS = {
    "damage": "伤害",
    "hp_loss": "直接失血",
    "cost": "代价",
    "heal": "回血",
}

# 只供内建代码做受控数据操作的旁路动词，不对自定义声明开放（防止借它们绕过正式结算管线）。
BANNED_CUSTOM_VERBS = frozenset({"direct_damage", "mapping", "reset_fields"})

# 自定义资源专属记账动词（只读写 state.event_modifiers 计数桶，不碰生命/伤害账本）。
CUSTOM_ONLY_VERBS = frozenset({"counter"})

# 动词需要的键名（amount 之外的固定键）
_VERB_REQUIRED_KEYS = {
    "cost": ("cost_type",),
    "status": ("name",),
    "rounds": ("status_name",),
    "counter": ("key",),
    "depart": (),
    "execute": (),
}
_VERB_NEEDS_AMOUNT = {"damage", "heal", "hp_loss", "blood_limit",
                      "shield", "mutation", "mana", "attribute_points", "cost"}
_NUMERIC_EXPR_KEYS = ("amount", "duration", "value", "rounds", "delta")
# 值随 X 缩放也算数的效果数值键（道纹 scales 校验用）
_X_SCALE_KEYS = _NUMERIC_EXPR_KEYS

_COUNTERS_KEY = "_custom_resource_counters"
# 计数桶归属方在 `state.event_modifiers` 中的根键是固定字符串，不存任何实体对象。


class CustomResourceError(ValueError):
    """声明不合法：拒绝注册，绝不静默降级成牌子。"""


# ==================== 数值与条件表达式（AST 白名单解释器） ====================

_ALLOWED_BINOPS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod)
_ALLOWED_UNARYOPS = (ast.UAdd, ast.USub, ast.Not)
_ALLOWED_BOOLOPS = (ast.BoolOp,)
_ALLOWED_CMPOPS = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Is, ast.IsNot)
_ALLOWED_CONST_TYPES = (int, float, str, bool, type(None))

_ALLOWED_NAMES = frozenset({
    "X", "x", "self", "holder", "target", "source", "actor", "event", "item",
    "uses", "round",
    "hp", "current_hp", "mana", "current_mana", "blood_limit", "mana_limit",
    "shield", "attribute_points", "round_no",
})

_ALLOWED_ATTRS = frozenset({
    # 实体属性
    "current_hp", "hp", "blood_limit", "current_mana", "mana", "mana_limit",
    "shield", "attribute_points", "fake_attribute_points", "mutation_count",
    "is_alive", "name", "current_uses", "max_uses", "enabled",
    # 状态属性
    "value", "remaining_rounds",
    # 事件 data / ctx 常见键（None 安全回退为 0；damage_type 回退 ""）
    "amount", "actual_damage", "raw_damage", "actual_life_loss", "shield_absorbed",
    "hp_after", "hp_before", "heal_amount", "actual_heal", "overheal",
    "delta", "blood_limit_after", "damage_type", "cause", "entity_type",
    "round_no", "battle_no",
})

_MATH_FUNCS = {"min", "max", "abs", "floor", "ceil"}
_QUERY_FUNCS = {"counter", "round_counter", "has_status", "status_value", "has_daowen"}
_ALLOWED_FUNCS = frozenset(_MATH_FUNCS | _QUERY_FUNCS)

_STRING_ATTRS = frozenset({"damage_type", "cause", "entity_type", "name"})

_AST_CACHE: dict[str, Any] = {}
_AST_CACHE_LIMIT = 1024


def _parse_checked(expression: str) -> Any:
    """解析并静态校验表达式 AST；只返回 AST，不做任何执行（带小缓存）。"""
    cached = _AST_CACHE.get(expression)
    if cached is not None:
        return cached
    try:
        tree = ast.parse(expression, mode="eval")
    except (SyntaxError, ValueError) as exc:
        raise CustomResourceError(f"表达式无法解析：{expression}") from exc
    call_func_ids = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, (ast.operator, ast.unaryop, ast.boolop, ast.cmpop, ast.expr_context)):
            continue  # 算子与 Load/Store 上下文节点本身，具体合法性由所属表达式分支校验
        ok = False
        if isinstance(node, ast.Expression):
            ok = True
        elif isinstance(node, ast.BinOp):
            ok = isinstance(node.op, _ALLOWED_BINOPS)
        elif isinstance(node, ast.UnaryOp):
            ok = isinstance(node.op, _ALLOWED_UNARYOPS)
        elif isinstance(node, ast.BoolOp):
            ok = True
        elif isinstance(node, ast.Compare):
            ok = all(isinstance(op, _ALLOWED_CMPOPS) for op in node.ops)
        elif isinstance(node, (ast.IfExp, ast.Load)):
            ok = True
        elif isinstance(node, ast.Constant):
            ok = isinstance(node.value, _ALLOWED_CONST_TYPES)
        elif isinstance(node, ast.Name):
            ok = (node.id in _ALLOWED_NAMES and not node.id.startswith("_")) or (
                node.id in _ALLOWED_FUNCS and id(node) in call_func_ids)
        elif isinstance(node, ast.Attribute):
            # 实体/状态等属性走白名单；event 允许直接读取 event.data 中的业务键（如下划线以外的键）。
            event_key = isinstance(node.value, ast.Name) and node.value.id == "event"
            ok = (not node.attr.startswith("_") and node.attr != "data"
                  and (node.attr in _ALLOWED_ATTRS or event_key))
        elif isinstance(node, ast.Call):
            argc = len(node.args)
            fname = node.func.id if isinstance(node.func, ast.Name) else ""
            if fname in ("abs", "floor", "ceil"):
                arity_ok = argc == 1
            elif fname in ("min", "max"):
                arity_ok = argc >= 1
            else:
                arity_ok = 1 <= argc <= 2
            ok = (isinstance(node.func, ast.Name)
                  and node.func.id in _ALLOWED_FUNCS
                  and arity_ok
                  and not node.keywords
                  and all(isinstance(arg, ast.expr) and not isinstance(arg, ast.Starred)
                          for arg in node.args))
        if not ok:
            raise CustomResourceError(
                f"表达式含不允许的语法或名称：{expression!r}（节点 {type(node).__name__}）")
    if len(_AST_CACHE) >= _AST_CACHE_LIMIT:
        _AST_CACHE.clear()
    _AST_CACHE[expression] = tree
    return tree


def _is_entity(obj: Any) -> bool:
    return hasattr(obj, "current_hp") and hasattr(obj, "blood_limit")


def _is_entity_like(obj: Any) -> bool:
    """区分实体引用与普通标量（用于相等比较时优先身份比较）。"""
    return obj is not None and (_is_entity(obj) or hasattr(obj, "runtime_id") and hasattr(obj, "relics"))


def _to_num(value: Any) -> float | int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return float(value)
    raise ValueError(f"不能作为数值使用：{value!r}")


def _obj_attr(obj: Any, attr: str, state: Any = None) -> Any:
    if obj is None:
        return "" if attr in _STRING_ATTRS else 0
    # 事件对象：优先读 data，再读事件上下文 dict，最后读公开非调用属性。
    if hasattr(obj, "data") and hasattr(obj, "event_type"):
        data = getattr(obj, "data", None) or {}
        if attr in data and data[attr] is not None:
            return data[attr]
        if attr == "amount":
            for k in ("actual_damage", "actual_heal", "delta", "heal_amount"):
                if isinstance(data, dict) and data.get(k) is not None:
                    return data[k]
            return 0
        ectx = getattr(obj, "ctx", None)
        if isinstance(ectx, dict) and attr in ectx and ectx[attr] is not None:
            return ectx[attr]
        val = getattr(obj, attr, None)
        if val is not None and not callable(val):
            return val
        return "" if attr in _STRING_ATTRS else 0
    if isinstance(obj, dict):
        val = obj.get(attr, 0)
        return val
    # 实体的属性点与法力/生命字段规范化（玩家真/假属性点在 state 池上）。
    if attr == "hp":
        attr = "current_hp"
    elif attr == "mana":
        attr = "current_mana"
    if attr in ("attribute_points", "fake_attribute_points") and state is not None \
            and obj is getattr(state, "player", None):
        return getattr(state, attr, 0) or 0
    val = getattr(obj, attr, None)
    if callable(val):
        return "" if attr in _STRING_ATTRS else 0
    if val is None:
        return "" if attr in _STRING_ATTRS else 0
    return val


def _holder_for(env: dict) -> Any:
    h = env.get("holder")
    if h is not None:
        return h
    return env.get("actor")


def _entity_statuses(entity: Any, status_name: str) -> list:
    if entity is None or not hasattr(entity, "status_effects"):
        return []
    return [s for s in getattr(entity, "status_effects", ())
            if getattr(s, "name", "") == status_name and not getattr(s, "is_expired", False)]


def _runtime_round(env: dict) -> int:
    state = env.get("state") or getattr(env.get("combat"), "state", None)
    if state is not None and getattr(state, "current_round", None) is not None:
        return int(state.current_round or 0)
    ev = env.get("event")
    if ev is not None and getattr(ev, "round_no", None) is not None:
        return int(ev.round_no or 0)
    return 0


def _entity_bucket_key(entity: Any) -> str:
    if entity is None:
        return "__none__"
    return str(getattr(entity, "runtime_id", None) or f"name:{getattr(entity, 'name', '')}")


def _read_counter(env: dict, key: str, entity: Any = None, *, per_round: bool = False) -> int:
    state = env.get("state") or getattr(env.get("combat"), "state", None)
    if state is None or not hasattr(state, "event_modifiers"):
        return 0
    owner = entity if entity is not None else _holder_for(env)
    bucket_key = str(key)
    if per_round:
        bucket_key = f"{bucket_key}@r{_runtime_round(env)}"
    root = state.event_modifiers.get(_COUNTERS_KEY, {})
    return int((root.get(_entity_bucket_key(owner)) or {}).get(bucket_key, 0) or 0)


def _write_counter(env: dict, key: str, entity: Any, value: int, *, mode: str = "add",
                   per_round: bool = False) -> int:
    state = env.get("state") or getattr(env.get("combat"), "state", None)
    if state is None or not hasattr(state, "event_modifiers"):
        return 0
    bucket_key = str(key)
    if per_round:
        bucket_key = f"{bucket_key}@r{_runtime_round(env)}"
    root = state.event_modifiers.setdefault(_COUNTERS_KEY, {})
    owner_dict = root.setdefault(_entity_bucket_key(entity), {})
    old = int(owner_dict.get(bucket_key, 0) or 0)
    now = int(value) if mode == "set" else old + int(value)
    owner_dict[bucket_key] = now
    return now


def _eval_ast(node: Any, env: dict) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body, env)
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        name = node.id
        if name in ("X", "x"):
            return env.get("x", 0)
        if name in ("self", "holder"):
            return _holder_for(env)
        if name == "actor":
            return env.get("actor") if env.get("actor") is not None else _holder_for(env)
        if name == "target":
            return env.get("target")
        if name == "source":
            return env.get("source")
        if name == "event":
            return env.get("event")
        if name == "item":
            return env.get("item")
        if name == "uses":
            item = env.get("item")
            cur = getattr(item, "current_uses", None) if item is not None else None
            return int(cur) if cur is not None else 0
        if name == "round":
            return _runtime_round(env)
        if name == "round_no":
            return _runtime_round(env)
        # 裸属性简写：绑定到当前主体（holder 优先）
        return _obj_attr(_holder_for(env), name, env.get("state"))
    if isinstance(node, ast.Attribute):
        return _obj_attr(_eval_ast(node.value, env), node.attr, env.get("state"))
    if isinstance(node, ast.BinOp):
        left = _to_num(_eval_ast(node.left, env))
        right = _to_num(_eval_ast(node.right, env))
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, (ast.Div, ast.FloorDiv)):
            return 0 if right == 0 else (left / right if isinstance(node.op, ast.Div) else left // right)
        if isinstance(node.op, ast.Mod):
            return 0 if right == 0 else left % right
        raise CustomResourceError("不支持的二元运算")
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.Not):
            return not _eval_ast(node.operand, env)
        val = _to_num(_eval_ast(node.operand, env))
        return -val if isinstance(node.op, ast.USub) else val
    if isinstance(node, ast.BoolOp):
        vals = node.values
        if isinstance(node.op, ast.And):
            result: Any = True
            for v in vals:
                result = _eval_ast(v, env)
                if not result:
                    return result
            return result
        result = False
        for v in vals:
            result = _eval_ast(v, env)
            if result:
                return result
        return result
    if isinstance(node, ast.Compare):
        left = _eval_ast(node.left, env)
        for op, comp_node in zip(node.ops, node.comparators):
            right = _eval_ast(comp_node, env)
            if isinstance(op, ast.Is):
                ok = left is right
            elif isinstance(op, ast.IsNot):
                ok = left is not right
            elif isinstance(op, ast.Eq):
                ok = (left is right) if (_is_entity_like(left) or _is_entity_like(right)) else (left == right)
            elif isinstance(op, ast.NotEq):
                ok = (left is not right) if (_is_entity_like(left) or _is_entity_like(right)) else (left != right)
            else:
                lnum, rnum = _to_num(left), _to_num(right)
                if isinstance(op, ast.Lt):
                    ok = lnum < rnum
                elif isinstance(op, ast.LtE):
                    ok = lnum <= rnum
                elif isinstance(op, ast.Gt):
                    ok = lnum > rnum
                elif isinstance(op, ast.GtE):
                    ok = lnum >= rnum
                else:
                    raise CustomResourceError("不支持的比较运算")
            if not ok:
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        branch = _eval_ast(node.test, env)
        return _eval_ast(node.body if branch else node.orelse, env)
    if isinstance(node, ast.Call):
        fname = node.func.id  # 静态校验已保证 func 为白名单 Name
        args = [_eval_ast(a, env) for a in node.args]
        if fname in _MATH_FUNCS:
            nums = [_to_num(a) for a in args]
            if not nums:
                raise ValueError(f"{fname} 至少需要一个数值参数")
            if fname == "min":
                return min(nums)
            if fname == "max":
                return max(nums)
            if fname == "abs":
                return abs(nums[0])
            if fname == "floor":
                return math.floor(nums[0])
            return math.ceil(nums[0])
        if fname in ("counter", "round_counter"):
            if not args or not isinstance(args[0], str) or not args[0]:
                raise ValueError(f"{fname} 的第一个参数必须是非空字符串键名")
            ent = args[1] if len(args) > 1 else None
            return _read_counter(env, args[0], ent, per_round=(fname == "round_counter"))
        if fname == "has_status":
            if not args or not isinstance(args[0], str):
                return False
            ent = args[1] if len(args) > 1 else _holder_for(env)
            return bool(_entity_statuses(ent, args[0]))
        if fname == "status_value":
            if not args or not isinstance(args[0], str):
                return 0
            ent = args[1] if len(args) > 1 else _holder_for(env)
            return sum(int(getattr(s, "value", 0) or 0) for s in _entity_statuses(ent, args[0]))
        if fname == "has_daowen":
            if not args or not isinstance(args[0], str):
                return False
            ent = args[1] if len(args) > 1 else _holder_for(env)
            return bool(ent is not None and args[0] in (getattr(ent, "dao_wen", None) or {}))
    raise CustomResourceError(f"不支持的表达式节点：{type(node).__name__}")


def _run_expression(expression: Any, x: int = 1, **context: Any) -> Any:
    if isinstance(expression, bool):
        return expression
    if isinstance(expression, (int, float)):
        return expression
    if not isinstance(expression, str):
        raise CustomResourceError(f"表达式必须写成数字或字符串：{expression!r}")
    text = expression.strip()
    if not text:
        raise CustomResourceError("表达式为空")
    tree = _parse_checked(text)
    env = {"x": int(x or 0), **context}
    if env.get("state") is None:
        env["state"] = getattr(env.get("combat"), "state", None)
    return _eval_ast(tree, env)


def evaluate(expression: Any, x: int = 1, **context: Any) -> int:
    """计算数值表达式并向上取整为整数。

    支持 X、四则/整除/取模（除零安全得 0）、比较、`a if cond else b` 分支、白名单函数与
    传入 `context`（holder/target/source/event/combat/item 等）属性读取。
    任何语法、未授权函数/属性/变量（如 `__import__`、`open`、`X.real`）一律抛 `CustomResourceError`。
    """
    value = _run_expression(expression, x, **context)
    try:
        num = _to_num(value)
    except ValueError as exc:
        raise CustomResourceError(f"表达式结果不是数值：{expression!r}") from exc
    return int(math.ceil(num))


def eval_condition(condition: Any, *, x: int = 1, **context: Any) -> bool:
    """运行期条件求值：条件为 None 视为成立；数据缺失/类型不合按不成立处理。

    声明期校验由 `_validate_condition` 走同一 `_parse_checked` 严格抛错，
    故此处捕获仅限真实战斗上下文的运行期数值异常，绝不打断战斗主循环。
    """
    if condition is None:
        return True
    if isinstance(condition, bool):
        return condition
    try:
        return bool(_run_expression(condition, x, **context))
    except CustomResourceError:
        return False
    except Exception:
        return False


def _eval_amount_safe(expression: Any, *, x: int = 1, **context: Any) -> int:
    """运行期数值求值：仅在真实上下文中缺数据时安全降级为 0（AST 已在注册期校验）。"""
    try:
        return evaluate(expression, x, **context)
    except CustomResourceError:
        raise
    except Exception:
        return 0


def declares_x(expression: Any) -> bool:
    """按 AST 标识符判断表达式是否引用了变量 X / x（不误判含 x 的英文单词）。"""
    if not isinstance(expression, str):
        return False
    text = expression.strip()
    if not text:
        return False
    try:
        tree = ast.parse(text, mode="eval")
    except (SyntaxError, ValueError):
        return False
    return any(isinstance(n, ast.Name) and n.id in ("X", "x") for n in ast.walk(tree))


# ==================== 声明校验 ====================

def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CustomResourceError(message)


def _validate_numeric_expr(expr: Any, label: str) -> None:
    try:
        evaluate(expr, 1)
    except CustomResourceError as exc:
        raise CustomResourceError(f"{label} 不合法：{exc}") from exc
    except Exception as exc:
        raise CustomResourceError(f"{label} 无法作为数值计算：{exc}") from exc


def _validate_condition(condition: Any, label: str) -> None:
    _require(isinstance(condition, str) and condition.strip(),
             f"{label} 必须是非空字符串表达式")
    try:
        _parse_checked(condition.strip())
    except CustomResourceError as exc:
        raise CustomResourceError(f"{label} 不合法：{exc}") from exc


def _validate_relic_cost(cost: Any) -> dict:
    _require(isinstance(cost, dict), "遗物 cost 必须是对象，如 {\"type\": \"法力\", \"amount\": 3}")
    ctype = normalize_payment_type(cost.get("type", cost.get("cost_type", "")) or "")
    _require(ctype in RELIC_COST_TYPES,
             f"遗物 cost.type 只支持 pay_numeric_cost 可支付的类型 {RELIC_COST_TYPES}，收到 {ctype!r}")
    _require("amount" in cost, "遗物 cost 缺少 amount")
    amount = cost["amount"]
    _require(isinstance(amount, (int, str)) and not isinstance(amount, bool),
             "遗物 cost.amount 必须是整数或表达式字符串")
    _require(not declares_x(amount), "遗物代价 amount 不得含 X 变量（可用 self/event/target 等上下文表达式）")
    _validate_numeric_expr(amount, "遗物 cost.amount")
    result = copy.deepcopy(cost)
    result["type"] = ctype
    return result


def _validate_effect(effect: Any, *, category: str, index: int,
                     settlement_category: Optional[str] = None) -> None:
    _require(isinstance(effect, dict), f"effects[{index}] 必须是对象")
    verb = effect.get("verb")
    _require(isinstance(verb, str) and verb, f"effects[{index}] 缺少 verb")
    _require(verb not in BANNED_CUSTOM_VERBS,
             f"effects[{index}] 的动词 {verb} 是内部数据旁路，不对自定义声明开放："
             f"请使用 damage / hp_loss / cost / heal / status 等正式结算动词")
    _require(verb in verb_names() or verb in CUSTOM_ONLY_VERBS,
             f"effects[{index}] 的动词未注册：{verb}")
    token = effect.get("target", "target")
    _require(token in TARGET_TOKENS,
             f"effects[{index}] 的 target 只支持 {TARGET_TOKENS}，收到 {token!r}")

    # 结算五类门禁（仅在已知 settlement_category 的声明入口强制执行）：
    # 四类动词与主类别完全一致；非四类动词走各自正式入口。
    if settlement_category is not None and verb in CATEGORY_VERBS:
        need = CATEGORY_VERBS[verb]
        _require(settlement_category == need,
                 f"effects[{index}] 的动词 {verb} 属结算类别「{need}」，"
                 f"settlement_category 必须声明为「{need}」，不能用「{settlement_category}」包装或混用")

    for key in _VERB_REQUIRED_KEYS.get(verb, ()):
        _require(key in effect, f"effects[{index}] 的动词 {verb} 缺少 {key}")
    if verb in ("status", "counter"):
        name_key = "name" if verb == "status" else "key"
        _require(isinstance(effect.get(name_key), str) and effect[name_key].strip(),
                 f"effects[{index}] 的 {name_key} 必须是非空字符串")
    if verb == "cost":
        ctype = normalize_payment_type(effect.get("cost_type", "")) \
            if isinstance(effect.get("cost_type"), str) else effect.get("cost_type")
        _require(ctype in EFFECT_COST_TYPES,
                 f"effects[{index}] 的 cost_type 不支持：{effect['cost_type']}（可用 {EFFECT_COST_TYPES}）")
        effect["cost_type"] = ctype
        _require("amount" in effect, f"effects[{index}] 的动词 cost 缺少 amount")
    if verb == "rounds":
        _require("amount" in effect or "delta" in effect,
                 f"effects[{index}] 的动词 rounds 需要 amount 或 delta（剩余回合增减量）")
    if verb == "counter":
        if "mode" in effect:
            _require(effect["mode"] in ("add", "set"), f"effects[{index}] counter.mode 只支持 add / set")
        if "on" in effect:
            _require(effect["on"] in ("holder", "target", "source"),
                     f"effects[{index}] counter.on 只支持 holder / target / source")
    if verb in _VERB_NEEDS_AMOUNT:
        _require("amount" in effect, f"effects[{index}] 的动词 {verb} 缺少 amount")

    # 数值字段统一做 AST 语法与白名单校验（不能含函数调用绕过白名单）。
    for key in _NUMERIC_EXPR_KEYS:
        if key in effect:
            val = effect[key]
            _require(isinstance(val, (int, float)) and not isinstance(val, bool) or isinstance(val, str),
                     f"effects[{index}] 的 {key} 必须是数字或表达式字符串")
            _validate_numeric_expr(val, f"effects[{index}].{key}")
    if "if" in effect:
        _validate_condition(effect["if"], f"effects[{index}].if")
    if category == "遗物":
        _require(not any(declares_x(effect.get(k)) for k in _NUMERIC_EXPR_KEYS),
                 f"effects[{index}]：遗物不得含 X 变量")


def _validate_trigger(trigger: Any, *, category: str) -> None:
    _require(isinstance(trigger, dict), f"{category} 的 trigger 必须是对象")
    kind = trigger.get("kind")
    _require(kind in ("phase", "event"), "trigger.kind 只支持 phase / event（写在 trigger.kind）")
    key = trigger.get("key")
    _require(isinstance(key, str) and key.strip(), "trigger.key 不能为空")
    if kind == "phase":
        phases = {v for k, v in vars(Phase).items()
                  if not k.startswith("_") and isinstance(v, str)}
        _require(key in phases, f"未知相位（trigger.key）：{key}；可用：{sorted(phases)}")
        _require(key not in (Phase.INCOMING_ADJUST, Phase.MULTIPLIER_ADJUST),
                 f"相位 {key} 为伤害数值修正 Hook 专用窗口，不作自定义效果被动触发器；"
                 f"请改用回始/回终等分发相位或事件 trigger（如 damage_applied）")
    else:
        event_values = {e.value for e in CombatEventType}
        _require(key in event_values,
                 f"未知战斗事件（trigger.key）：{key}；可用：{sorted(event_values)}")
    if "subject" in trigger:
        _require(trigger["subject"] in TRIGGER_SUBJECTS,
                 f"trigger.subject 只支持 {TRIGGER_SUBJECTS}（target=上下文目标持有者（默认）；"
                 f"holder=遍历场上每位持有并启用此遗物的单位）")
    if "condition" in trigger:
        _validate_condition(trigger["condition"], "trigger.condition")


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
    settlement_category = spec.get("settlement_category")
    for index, effect in enumerate(effects):
        _validate_effect(effect, category=category, index=index,
                         settlement_category=settlement_category)
    if "condition" in spec and spec["condition"] is not None:
        _validate_condition(spec["condition"], "condition")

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
        _validate_numeric_expr(cost_amount, "道纹 cost.amount")
        # 必有 X，且 X 必须真的改变点什么（强度、状态值或持续时间等数值）。
        scales = any(
            declares_x(effect.get(key))
            for effect in effects for key in _X_SCALE_KEYS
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
        if spec.get("cost") is not None:
            spec["cost"] = _validate_relic_cost(spec["cost"])
        _require(isinstance(spec.get("costs_action", False), bool), "costs_action 必须是布尔值")

    return spec


# ==================== 运行期：目标与效果 ====================

def resolve_targets(token: str, *, combat, actor, target,
                    holder=None, source_entity=None) -> list:
    """把声明里的目标词翻译成当前场上的实体列表。"""
    return _resolve_targets_with_roll(token, combat=combat, actor=actor,
                                      target=target, holder=holder,
                                      source_entity=source_entity)[0]


def _resolve_targets_with_roll(token: str, *, combat, actor, target,
                               holder=None, source_entity=None) -> tuple[list, dict | None]:
    """同 `resolve_targets`；随机目标额外返回本次随机结算记录（seed/序号/池大小）。

    随机选择复用机制层的标准选择器与 `DiceEngine` 随机流，不另开一套随机系统；
    一次调用只投一次，调用方拿同一笔记录写战报，不重投。
    """
    from .mechanisms.targets import ALL_ALLIES, ALL_ENEMIES, roll_pick
    from .mechanisms.triggers import TriggerContext

    if token == "self":
        # 保持既有 apply_effects 约定：self 指 actor（被动里 actor 即本次持有者）。
        return ([actor] if actor is not None else []), None
    if token == "target":
        return ([target] if target is not None else []), None
    if token == "holder":
        h = holder if holder is not None else actor
        return ([h] if h is not None else []), None
    if token == "source":
        return ([source_entity] if source_entity is not None else []), None
    if token == "player":
        state = getattr(combat, "state", None)
        player = getattr(state, "player", None) if state is not None else None
        return ([player] if player is not None else []), None
    if token == "all":
        state = getattr(combat, "state", None)
        if state is None:
            return [], None
        pool = list(state.get_all_player_side()) + list(state.get_all_enemy_side())
        seen, result = set(), []
        for e in pool:
            if e is not None and id(e) not in seen:
                seen.add(id(e))
                result.append(e)
        return result, None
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
    return [], None


def expected_selection_count(effects, *, combat, actor, target) -> int:
    """公共选择契约：估算效果声明将产生的实际选中数上限（不投骰、不落地）。

    与 `apply_effects` 的目标展开同源：单目标令牌各计 1；all_* 按当前阵营规模；
    all 按双方总规模；random_* 至多计 1（超额计划由提交侧按实际选中数裁剪）。
    计划数必须不小于实际选中数，否则绕过【操纵】控制者校验。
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
        if token in ("self", "target", "holder", "source", "player"):
            total += 1
        elif token == "all_allies":
            total += len(ALL_ALLIES(ctx)) if ctx is not None else 0
        elif token == "all":
            if state is not None:
                total += len(list(state.get_all_player_side())) + len(list(state.get_all_enemy_side()))
        elif token in ("random_enemy", "random_ally"):
            total += 1
        elif token == "all_enemies":
            total += len(ALL_ENEMIES(ctx)) if ctx is not None else 0
        else:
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


def _eval_for_entity(expr: Any, x: int, *, holder, entity, actor, source_entity,
                     event, combat, item) -> int:
    return _eval_amount_safe(expr, x=x, holder=holder, actor=actor, target=entity,
                             source=source_entity, event=event, combat=combat, item=item)


def _verb_spec(effect: dict, *, target, actor, amount: int, source: str, x: int = 1,
               holder=None, source_entity=None, event=None, combat=None, item=None) -> dict:
    """把声明效果翻译成动词要求的 spec（键名与 verbs.py 的既有约定一致）。

    `source` 一词在不同动词里含义不同：damage 要的是**实体**（用于反伤/龙鳞判定），
    status/blood_limit 要的是**标签字符串**。这里按动词分开给，不混用。
    数值参数（amount/value/duration/delta）均支持表达式，按当前实体上下文计算。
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
        delta = amount
        if "delta" in effect:
            delta = _eval_for_entity(effect["delta"], x, holder=holder, entity=target,
                                     actor=actor, source_entity=source_entity,
                                     event=event, combat=combat, item=item)
        spec["delta"] = delta
        spec["polarity"] = effect.get("polarity", "debuff")
    if verb == "mutation":
        spec["layers"] = amount
    if verb == "mana":
        spec["delta"] = amount
    if verb == "attribute_points":
        spec["delta"] = amount
    if verb == "cost":
        # 修复点：cost 动词必须传 amount 给 pay_numeric_cost（此前漏传导致 KeyError）。
        spec["payer"] = target
        spec["cost_type"] = normalize_payment_type(effect["cost_type"])
        spec["amount"] = amount
        spec["forced"] = bool(effect.get("forced", False))
    if verb == "status":
        spec["name"] = effect["name"]
        if "rounds" in effect:
            duration = _eval_for_entity(effect["rounds"], x, holder=holder, entity=target,
                                        actor=actor, source_entity=source_entity,
                                        event=event, combat=combat, item=item)
        elif "duration" in effect:
            duration = _eval_for_entity(effect["duration"], x, holder=holder, entity=target,
                                        actor=actor, source_entity=source_entity,
                                        event=event, combat=combat, item=item)
        else:
            duration = -1
        if "value" in effect:
            value = _eval_for_entity(effect["value"], x, holder=holder, entity=target,
                                     actor=actor, source_entity=source_entity,
                                     event=event, combat=combat, item=item)
        elif "amount" in effect:
            value = amount
        else:
            value = 0
        spec["duration"] = duration
        spec["rounds"] = duration
        spec["value"] = value
    if verb == "rounds":
        spec["status_name"] = effect["status_name"]
        if "delta" in effect:
            delta = _eval_for_entity(effect["delta"], x, holder=holder, entity=target,
                                     actor=actor, source_entity=source_entity,
                                     event=event, combat=combat, item=item)
        else:
            delta = amount
        spec["delta"] = delta
    if verb == "depart":
        spec["reason"] = effect.get("reason", "custom_resource")
    return spec


def _apply_counter_step(effect: dict, env: dict, entity) -> dict:
    """自定义计数动词：写入 state.event_modifiers（随存档/事务回滚/沙盒隔离）。"""
    x = env.get("x", 1)
    holder = env.get("holder")
    source_entity = env.get("source")
    on = effect.get("on", "holder")
    if on == "holder":
        owner = holder
    elif on == "source":
        owner = source_entity
    else:
        owner = entity
    if owner is None:
        owner = holder if holder is not None else entity
    if "delta" in effect:
        delta = _eval_amount_safe(effect["delta"], x=x, **{**env, "target": entity})
    elif "amount" in effect:
        delta = _eval_amount_safe(effect["amount"], x=x, **{**env, "target": entity})
    else:
        delta = 1
    mode = "set" if effect.get("mode") == "set" else "add"
    per_round = bool(effect.get("per_round", False))
    val = _write_counter(env, effect["key"], owner, delta, mode=mode, per_round=per_round)
    return {"key": effect["key"], "counter_value": val, "per_round": per_round,
            "target": getattr(owner, "name", "")}


def apply_effects(combat, effects: Iterable[dict], *, actor, target, x: int = 1,
                  source: str = "", holder=None, source_entity=None,
                  event=None, item=None) -> list[dict]:
    """按声明顺序执行效果；每一步都走正式入口（verbs 或 counter 账本）。

    - 可选步骤条件 `"if"`：对每个候选目标单独求值（此处的 `target` 变量指当前候选目标），
      不满足则跳过该目标，不做选中判定、不执行动词。
    - `amount` / `value` / `rounds`（或 `duration`）/ `delta` 支持表达式，可读取 `self`/`holder`（持有者）、
      `target`（当前候选目标）、`source`（事件来源/上下文来源）、`event.*`（事件数据）、`uses`（当前遗物耐久）。
    - 随机目标的一次随机结算记录（seed/序号/池大小）写进对应日志，可复现。
    """
    holder = actor if holder is None else holder
    source_entity = actor if source_entity is None else source_entity
    logs: list[dict] = []
    has_sel_api = actor is not None and hasattr(combat, "current_selection_sequence")
    selection_sequence = combat.current_selection_sequence(actor) if has_sel_api else None
    if (actor is not None and selection_sequence is None
            and hasattr(combat, "begin_selection_sequence")):
        selection_sequence = combat.begin_selection_sequence(
            actor, source=f"custom-resource:{source}")
    env_base = {"holder": holder, "actor": actor, "source": source_entity,
                "event": event, "combat": combat, "item": item,
                }
    for effect in effects:
        verb = effect["verb"]
        token = effect.get("target", "target")
        targets, roll = _resolve_targets_with_roll(
            token, combat=combat, actor=actor, target=target,
            holder=holder, source_entity=source_entity)
        if not targets:
            logs.append({"verb": verb, "target": token, "skipped": "没有合法目标",
                         **({"random_roll": roll} if roll else {})})
            continue
        for entity in targets:
            # 一个候选只能在当前原子效果结束后进入待决；后续效果不能继续
            # 作用于该目标，其他目标仍按原顺序处理。
            pending = combat.is_redemption_pending(entity)
            if not entity.is_alive or entity.is_departed or pending:
                logs.append({"verb": verb, "target": entity.name,
                             "skipped": "目标已离场或待决救赎"})
                continue
            env = {**env_base, "target": entity}
            if "if" in effect and not eval_condition(effect["if"], x=x, **env):
                logs.append({"verb": verb, "target": entity.name,
                             "amount": 0, "skipped": "效果条件未满足"})
                continue
            amount = _eval_amount_safe(effect.get("amount", 0), x=x, **env)
            if verb == "cost" and not effect.get("forced"):
                cost_type = normalize_payment_type(effect["cost_type"])
                if amount < 0:
                    amount = 0
                can_pay, reason = _can_pay_cost(combat, entity, cost_type, amount)
                if not can_pay:
                    logs.append({"verb": verb, "target": entity.name,
                                 "amount": amount,
                                 "skipped": f"无法承担代价：{reason}"})
                    continue
            if verb == "counter":
                entry = {"verb": verb, "target": getattr(entity, "name", ""),
                         "amount": amount, "result": _apply_counter_step(effect, env, entity)}
                logs.append(entry)
                continue
            selection = None
            if selection_sequence is not None:
                selection = combat.resolve_selection(
                    actor, entity, selection_sequence=selection_sequence,
                    source=f"custom-resource:{source}")
                if not selection["selected"]:
                    logs.append({"verb": verb, "target": entity.name,
                                 "amount": amount,
                                 "skipped": selection.get("reason") or "未选中",
                                 "shelter": selection.get("shelter"),
                                 "selection_result": dict(selection),
                                 **({"random_roll": roll} if roll else {})})
                    continue
            spec = _verb_spec(effect, target=entity, actor=actor, amount=amount,
                              source=source, x=x, holder=holder,
                              source_entity=source_entity, event=event,
                              combat=combat, item=item)
            try:
                result = apply_verb(combat, verb, spec,
                                    ctx={"timing": "custom_resource", "source": source,
                                         "actor": actor, "target": entity})
            finally:
                if selection is not None:
                    combat.end_hostile_selection(entity, selection)
            entry = {"verb": verb, "target": getattr(entity, "name", ""),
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


# ---- 触发代价：预检与正式支付（pay_numeric_cost 通道） ----

def _can_pay_cost(combat, payer, cost_type: str, amount: int) -> tuple[bool, str]:
    """纯只读预检能否足额支付代价（不修改任何状态、不触发副作用）。"""
    if payer is None:
        return False, "没有代价支付者"
    cost_type = normalize_payment_type(cost_type)
    amount = int(amount)
    if amount <= 0:
        return True, ""
    blocked = getattr(combat, "payment_blocked", None)
    if callable(blocked) and blocked(payer, cost_type):
        return False, f"{payer.name}当前无法使用{cost_type}支付"
    validator = getattr(combat, "validate_numeric_cost", None)
    if callable(validator):
        try:
            validator(payer, cost_type, amount)
        except ValueError as exc:
            return False, str(exc)
    return True, ""


def _pay_cost(combat, payer, cost_type: str, amount: int, *, source_name: str, target=None) -> dict:
    """通过正式 `cost` 动词（`pay_numeric_cost`）支付一次代价。"""
    cost_type = normalize_payment_type(cost_type)
    amount = int(amount)
    if amount <= 0:
        return {"payer": payer.name, "cost_type": cost_type, "paid": 0}
    state = getattr(combat, "state", None)
    timing = (getattr(state, "combat_subphase", None)
              or getattr(state, "phase", None) or "in_combat")
    cost_context = {
        "timing": timing, "source": source_name, "source_type": "custom_resource",
        "actor": payer, "target": target if target is not None else payer,
        "tags": {"active_payment"},
    }
    return apply_verb(combat, "cost", {
        "target": payer, "payer": payer, "cost_type": cost_type,
        "amount": amount, "cost_context": cost_context,
    }, ctx=cost_context)


# ---- 触发式遗物 → Mechanism ----

def _find_holder_item(state, owner, name: str):
    if state is None or owner is None or not hasattr(state, "held_relics"):
        return None
    return next((it for it in state.held_relics(owner, durable=False)
                 if it.name == name), None)


def _item_usable(item) -> bool:
    return bool(item is not None and getattr(item, "enabled", True)
                and not getattr(item, "is_depleted", False))


def _passive_holders(combat, spec: dict, context_target) -> list:
    """本次被动窗口中可能触发这件遗物的持有者候选列表（保持固定顺序，可复现）。"""
    name = spec["name"]
    if combat is None:
        return []
    checker = getattr(combat, "_relic_active", None)
    state = getattr(combat, "state", None)
    trigger = spec.get("trigger") or {}
    subject = trigger.get("subject", "target")
    pool = []
    if subject == "holder":
        holders_fn = getattr(combat, "_relic_holders", None)
        if callable(holders_fn):
            pool = list(holders_fn(name))
        elif state is not None:
            raw = list(state.get_all_player_side()) + list(state.get_all_enemy_side())
            seen, pool = set(), []
            for e in raw:
                if e is not None and id(e) not in seen:
                    seen.add(id(e))
                    if checker is None or checker(e, name):
                        pool.append(e)
    else:
        pool = [context_target] if context_target is not None else []

    result = []
    for e in pool:
        if e is None or not getattr(e, "is_alive", True):
            continue
        if getattr(e, "is_departed", False) or getattr(e, "has_retreated", False):
            continue
        if checker is not None and not checker(e, name):
            continue
        # 若遗物实例本身带有启用/耐久槽，按实例状态二次确认；找不到实例但 _relic_active 生效时仍允许
        # （兼容只登记在特殊槽位的旧式持有）。
        items = [it for it in (state.held_relics(e, durable=False) if state is not None and hasattr(state, "held_relics") else [])
                 if it.name == name]
        if items and not any(_item_usable(it) for it in items):
            continue
        result.append(e)
    return result


def _make_mechanism(spec: dict) -> Mechanism:
    name = spec["name"]
    category = spec["category"]
    trigger = spec["trigger"]
    cond_list = [c for c in (spec.get("condition"), trigger.get("condition")) if c]
    cost_decl = spec.get("cost")

    def condition(ctx) -> bool:
        combat = getattr(ctx, "combat", None)
        if combat is None:
            return False
        return bool(_passive_holders(combat, spec, ctx.target))

    def effect(ctx, targets):
        combat = ctx.combat
        state = ctx.state or getattr(combat, "state", None) if combat is not None else None
        if combat is None or state is None:
            return None
        holders = _passive_holders(combat, spec, ctx.target)
        if not holders:
            return None
        out: list[str] = []
        for holder in holders:
            items = [it for it in state.held_relics(holder, durable=False) if it.name == name]
            item = next((it for it in items if _item_usable(it)), (items[0] if items else None))
            # 条件上下文中：self/holder=当前持有者，target=触发上下文目标（事件承受者），source=事件来源。
            ctx_env = dict(x=1, combat=combat, holder=holder, actor=holder,
                           target=ctx.target, source=ctx.source, event=ctx.event, item=item)
            if not all(eval_condition(c, **ctx_env) for c in cond_list):
                continue
            # 顶层代价：条件满足后先预检（不足则本次触发完全跳过，不动状态、不扣耐久）。
            ctype, c_amount = None, 0
            if cost_decl is not None:
                ctype = normalize_payment_type(cost_decl["type"])
                c_amount = _eval_amount_safe(
                    cost_decl.get("amount", 0), x=1, combat=combat, holder=holder,
                    actor=holder, target=ctx.target, source=ctx.source,
                    event=ctx.event, item=item)
                if c_amount < 0:
                    c_amount = 0
                can_pay, _err = _can_pay_cost(combat, holder, ctype, c_amount)
                if not can_pay:
                    continue
            if ctype is not None and c_amount > 0:
                try:
                    _pay_cost(combat, holder, ctype, c_amount,
                              source_name=name, target=ctx.target)
                except ValueError:
                    continue

            effects = relic_effects(spec, combat=combat, item=item, params={},
                                    actor=holder, target=ctx.target)
            # 目标 token 语义（向后兼容 + 显式区分）：
            # - "self" 指 actor（被动里 actor 即本次持有者本人，兼容伤记鳞）；
            # - "target" 指 ctx.target（触发上下文/事件目标；默认 subject="target" 时它正是持有者本人，
            #   与旧版伤记鳞一致）；
            # - "holder" 始终指当前正在结算的佩戴者，"source" 始终指事件来源者（ctx.source）。
            effect_target = ctx.target if ctx.target is not None else holder
            logs = apply_effects(
                combat, effects, actor=holder, target=effect_target,
                x=1, source=name, holder=holder,
                source_entity=ctx.source, event=ctx.event, item=item)
            # 成功后扣一次持有者自己那件遗物的耐久（无 uses/current_uses 为 None 则不限次）。
            if item is not None and item.current_uses is not None and item in items:
                item.use()
            for log in logs:
                detail = log.get("amount") if log.get("amount") else log.get("skipped", "")
                out.append(f"{name}：{log.get('verb', '')}→{log.get('target', '')}（{detail}）")
        return out

    return Mechanism(
        name=f"自定义{category}·{name}",
        when=Trigger(kind=trigger["kind"], key=trigger["key"]),
        effect=effect,
        target=None,
        condition=condition,
        priority=int(spec.get("priority", 60)),
    )


def use_active_relic(engine, resource: CustomResource, item, actor, params: dict) -> dict:
    """主动自定义遗物的统一结算入口（供 use_relic 与 activate_resource 共用）。

    顺序严格为：使用条件 → 代价可付性预检 → costs_action 出手消耗 → 支付代价 →
    结算 effects（含逐步 if 条件） → 成功后才扣 1 点耐久。
    条件不满足或付不起代价时在任何状态写入前返回 `success=False`，血量/法力/状态/耐久零变化。
    """
    spec = resource.spec
    name = item.name
    combat = engine.combat
    state = engine.state
    actor = state.player if actor is None else actor
    params = params or {}
    target_ref = params.get("target_ref", "")
    refs = combat._combat_entity_refs()
    target = refs.get(target_ref) if target_ref else actor
    if target_ref and target is None:
        return {"success": False, "error": "target_ref不是当前合法目标"}

    # 被动型（含只写 trigger 的）不可手动使用——由本调用方或此处兜底拒绝。
    if spec.get("trigger") is not None:
        return {"success": False,
                "error": f"遗物【{name}】是被动触发型，不能手动使用"}

    # 条件上下文：使用者即持有者（holder/self），target 为指定目标或使用者自己。
    base_env = dict(x=1, combat=combat, holder=actor, actor=actor,
                    target=target, source=actor, event=None, item=item)
    if spec.get("condition") is not None and not eval_condition(spec["condition"], **base_env):
        return {"success": False,
                "error": f"遗物【{name}】当前不满足使用条件（condition 未通过）"}

    ctype, c_amount = None, 0
    if spec.get("cost") is not None:
        cost_decl = spec["cost"]
        ctype = normalize_payment_type(cost_decl["type"])
        c_amount = max(0, _eval_amount_safe(
            cost_decl.get("amount", 0), x=1, combat=combat, holder=actor,
            actor=actor, target=target, source=actor, item=item))
        can_pay, err = _can_pay_cost(combat, actor, ctype, c_amount)
        if not can_pay:
            return {"success": False,
                    "error": f"遗物【{name}】代价无法支付：{err}"}

    # costs_action 在扣代价和耐久之前走既有行动预算入口（该入口自身失败即未扣）。
    if spec.get("costs_action") and state.phase == "in_combat":
        consume_error = engine._consume_action_or_error(actor)
        if consume_error:
            return consume_error

    if ctype is not None and c_amount > 0:
        try:
            _pay_cost(combat, actor, ctype, c_amount, source_name=name, target=target)
        except ValueError as exc:
            return {"success": False,
                    "error": f"遗物【{name}】代价支付失败：{exc}"}

    effects = relic_effects(resource, combat=combat, item=item, params=params,
                            actor=actor, target=target)
    logs = apply_effects(
        combat, effects, actor=actor, target=target, x=1, source=name,
        holder=actor, source_entity=actor, event=None, item=item)
    # 所有效果结算成功后才扣一次耐久。
    remaining = item.use() if item.current_uses is not None else None
    return {"success": True, "action": f"使用遗物【{name}】",
            "result": {"uses_remaining": remaining, "effects": logs},
            "state": combat._get_combat_state()}


# ---- 道纹 → DaoWenEngine 注册表 ----

_CUSTOM_DAOWEN: dict[str, Callable[..., dict]] = {}
_BRIDGED = {"installed": False}


def _daowen_calculator(spec: dict) -> Callable[..., dict]:
    name = spec["name"]
    cost = spec["cost"]
    effects = spec["effects"]
    target_token = spec.get("target", "target")

    condition_expr = spec.get("condition")

    def calculate(x: int, target=None, caster=None, **_: Any) -> dict:
        cost_amount = evaluate(cost.get("amount", "X"), x,
                               holder=caster, actor=caster, target=target, source=caster)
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
        if condition_expr is not None:
            calc["custom_condition_met"] = eval_condition(
                condition_expr, x=x, holder=caster, actor=caster,
                target=target, source=caster)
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
