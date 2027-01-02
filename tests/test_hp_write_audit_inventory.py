# 层级：实现层
"""HP 写入迁移债护栏（含明确登记的规则性血限增长同步）。

计数对象仅为 engine/ 中对 Entity.current_hp 的属性赋值、增量赋值和显式 setter。
Entity(...) 构造参数属于初始化/读档/构造，不计入迁移债；动态 setter 单独按函数
清单审计，回滚路径允许恢复快照，其他动态字段路径须证明排除 current_hp。
"""
from __future__ import annotations

import ast
from collections import Counter, defaultdict
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]

# 只对白名单中的精确写入点放行；改写/新增均不能借“在核心文件里”自动豁免。
# 这些点分别是 Entity 模型原语、集中式伤害/死亡原语、规则明定的血限增长同步、
# 数值代价后的血限钳制，以及通用当前值钳制。其余字面 current_hp 写入都计入待迁移债。
APPROVED_PRIMITIVE_SITES = Counter({
    # 【火行】临时伤害到期还回：不是回复，直接写回并按上限封顶
    ("engine/models.py", "Entity.restore_temporary_damage", "assign",
     "self.current_hp = restored if ceiling == math.inf else min(ceiling, restored)"): 1,
    ("engine/models.py", "Entity.take_damage", "assign",
     "self.current_hp = max(0, self.current_hp - remaining)"): 1,
    ("engine/models.py", "Entity.heal", "assign",
     "self.current_hp = gained if ceiling == math.inf else min(ceiling, gained)"): 1,
    ("engine/combat_parts/damage_death.py", "DamageDeathMixin._check_hp_zero_death_inner", "call",
     "object.__setattr__(entity, 'current_hp', 0)"): 2,  # 第2批§2乙延迟分支新增一处（挂起停0，录制守卫内）
    ("engine/combat_parts/damage_death.py", "DamageDeathMixin._check_hp_zero_death_inner", "assign",
     "entity.current_hp = 0"): 1,
    # 同一原语两向同步：上行（增长抬高，旧）+ 第三批§2新增的降低等额下压写入（同文同签名），故预算 1→2
    ("engine/combat_parts/damage_death.py", "DamageDeathMixin._apply_blood_limit_change", "assign",
     "entity.current_hp = max(0, int(entity.current_hp) + applied)"): 2,
    ("engine/combat_parts/damage_death.py", "DamageDeathMixin._apply_blood_limit_change", "assign",
     "entity.current_hp = min(entity.current_hp, entity.effective_blood_limit())"): 1,
    # 直接失血：先乘失血倍率，再经最终封顶，原语仍只写一次。
    ("engine/combat_parts/damage_death.py", "DamageDeathMixin._raw_hp_loss", "assign",
     "entity.current_hp = max(0, entity.current_hp - apply_final_life_loss_cap(scaled, entity, '直接失血'))"): 1,
    ("engine/combat_parts/cost_payment.py", "CostPaymentMixin._apply_numeric_cost_part", "assign",
     "payer.current_hp = min(payer.current_hp, payer.effective_blood_limit())"): 1,
    # 第三批§2：血限代价支付显式等额下压当前生命（抑制中央同步后由本原语唯一写入）
    ("engine/combat_parts/cost_payment.py", "CostPaymentMixin._apply_numeric_cost_part", "assign",
     "payer.current_hp = max(0, _hp_before + _actual_delta)"): 1,
    ("engine/combat.py", "CombatEngine.clamp_immortal_body", "assign",
     "entity.current_hp = min(entity.current_hp, entity.effective_blood_limit())"): 1,
    # 第三批§6（275c6081）：通用负债致死检查——余额跌破负债上限时还债吞噬离场，
    # 直接死亡非失血、不走伤害管线；与回终 settle_victory_paths/祭坛还债同口径同守卫，
    # 挂支付与面板削减路径即时生效（回终保留兜底）。人工分类登记为规则明定死亡入口。
    ("engine/combat_parts/monster_life.py", "MonsterLifeMixin.check_debt_limit", "call",
     "object.__setattr__(entity, 'current_hp', 0)"): 1,
})
APPROVED_SCOPES = {(path, scope) for path, scope, _kind, _source in APPROVED_PRIMITIVE_SITES}

# 按文件记录待迁移债的起点。新文件默认额度为 0；每个文件只能持平或下降。
PENDING_WRITE_BUDGET = {
    "engine/api.py": 3,
    "engine/combat.py": 3,
    "engine/combat_hooks.py": 1,
    "engine/combat_parts/cost_payment.py": 2,
    "engine/combat_parts/damage_death.py": 3,
    "engine/combat_parts/daowen_effect.py": 8,
    "engine/combat_parts/monster_life.py": 3,
    "engine/events.py": 5,
    "engine/handlers/combat.py": 4,
    "engine/handlers/daowen.py": 1,
    "engine/handlers/duel.py": 1,
    "engine/handlers/endgame.py": 3,
    "engine/handlers/rulings.py": 1,
    "engine/handlers/world.py": 1,
    "engine/models.py": 0,
    "engine/npc_consumables.py": 1,
}

# 动态 setter 无法靠字符串扫描判断实际字段。清单冻结可写点；非回滚路径须由函数内
# 不变式排除 current_hp。快照/账本回滚可触及 HP，但必须区分“精确恢复”（绕过失血钩子）
# 与“上限压顶”（保留真实失血语义）。
DYNAMIC_SETTER_BUDGET = {
    ("engine/ai_preview.py", "_restore_runtime_value"): 1,
    ("engine/ai_preview.py", "ActionPreview._restore_group"): 1,
    ("engine/ai_preview.py", "ActionPreview.restore"): 1,
    ("engine/api.py", "GameEngine._restore_state_in_place.restore_object"): 3,
    ("engine/api.py", "GameEngine._migrate_legacy_daowen_status_order"): 1,
    ("engine/combat.py", "CombatEngine._battle_delta"): 1,
    ("engine/combat.py", "CombatEngine.advance_target_rounds"): 1,
    ("engine/combat_parts/cost_payment.py", "CostPaymentMixin._apply_numeric_cost_part"): 1,
    ("engine/mechanisms/verbs.py", "_verb_reset_fields"): 1,
    ("engine/models.py", "Entity._clamp_current"): 1,
    # 1=脆弱拦截改写；+1=第三批§2上限增减中央同步的动态 setattr（_cur_name=current_hp/mana 同一调用点）
    ("engine/models.py", "Entity.__setattr__"): 2,
    ("engine/models.py", "GameState.__setattr__"): 1,
    ("engine/rule_engine.py", "DamageResolutionContext.__post_init__"): 2,
    ("engine/sandbox.py", "restore_engine_side"): 1,
}


def _scope_names(stack: list[str]) -> str:
    return ".".join(stack)


def _is_current_hp_target(node: ast.AST) -> bool:
    return any(isinstance(child, ast.Attribute) and child.attr == "current_hp"
               for child in ast.walk(node))


def _literal_string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _engine_python_files():
    return sorted((ROOT / "engine").rglob("*.py"))


def _scan_literal_hp_writes():
    writes = []
    constructor_keywords = []
    dynamic_setters = Counter()
    for path in _engine_python_files():
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)

        class Visitor(ast.NodeVisitor):
            def __init__(self):
                self.stack: list[str] = []

            def visit_ClassDef(self, node):
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            def visit_FunctionDef(self, node):
                self.stack.append(node.name)
                self.generic_visit(node)
                self.stack.pop()

            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Assign(self, node):
                if any(_is_current_hp_target(target) for target in node.targets):
                    writes.append((rel, _scope_names(self.stack), "assign", ast.unparse(node), node.lineno))
                self.generic_visit(node)

            def visit_AnnAssign(self, node):
                if _is_current_hp_target(node.target):
                    writes.append((rel, _scope_names(self.stack), "assign", ast.unparse(node), node.lineno))
                self.generic_visit(node)

            def visit_AugAssign(self, node):
                if _is_current_hp_target(node.target):
                    writes.append((rel, _scope_names(self.stack), "assign", ast.unparse(node), node.lineno))
                self.generic_visit(node)

            def visit_Call(self, node):
                func = node.func
                setter_index = None
                if isinstance(func, ast.Name) and func.id == "setattr":
                    setter_index = 1
                elif isinstance(func, ast.Attribute) and func.attr == "__setattr__":
                    setter_index = (1 if isinstance(func.value, ast.Name) and func.value.id == "object"
                                    else 0)
                if setter_index is not None and len(node.args) > setter_index:
                    field_name = _literal_string(node.args[setter_index])
                    if field_name == "current_hp":
                        writes.append((rel, _scope_names(self.stack), "call", ast.unparse(node), node.lineno))
                    elif field_name is None:
                        dynamic_setters[(rel, _scope_names(self.stack))] += 1
                for keyword in node.keywords:
                    if keyword.arg == "current_hp":
                        constructor_keywords.append((rel, _scope_names(self.stack),
                                                     ast.unparse(func), node.lineno))
                self.generic_visit(node)

        Visitor().visit(tree)
    return writes, constructor_keywords, dynamic_setters


def _function_node(path: str, qualified_name: str):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"), filename=path)
    stack: list[str] = []
    found = None

    class Visitor(ast.NodeVisitor):
        def visit_ClassDef(self, node):
            stack.append(node.name)
            self.generic_visit(node)
            stack.pop()

        def visit_FunctionDef(self, node):
            nonlocal found
            stack.append(node.name)
            if _scope_names(stack) == qualified_name:
                found = node
            self.generic_visit(node)
            stack.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

    Visitor().visit(tree)
    if found is None:
        raise AssertionError(f"缺少动态写入审计函数：{path}:{qualified_name}")
    return found


def _literal_strings(node: ast.AST) -> set[str]:
    return {child.value for child in ast.walk(node)
            if isinstance(child, ast.Constant) and isinstance(child.value, str)}


class CurrentHpWriteAuditTests(unittest.TestCase):
    def test_non_primitive_current_hp_writes_are_classified_and_budgeted(self):
        writes, _constructors, _dynamic = _scan_literal_hp_writes()
        allowed_seen = Counter()
        pending_by_file = Counter()
        pending_sites = defaultdict(list)
        unexpected_core_sites = []

        for path, scope, kind, source, line in writes:
            signature = (path, scope, kind, source)
            if signature in APPROVED_PRIMITIVE_SITES:
                allowed_seen[signature] += 1
            else:
                pending_by_file[path] += 1
                pending_sites[path].append(f"{line}: {scope}: {source}")
                if (path, scope) in APPROVED_SCOPES:
                    unexpected_core_sites.append(f"{path}:{line}: {scope}: {source}")

        # 每个被认可的原语位置最多保留原数量；改动需重新人工分类，不能扩大白名单。
        for signature, budget in APPROVED_PRIMITIVE_SITES.items():
            self.assertLessEqual(allowed_seen[signature], budget, f"原语白名单写入增加：{signature}")
        self.assertFalse(unexpected_core_sites,
                         "原语函数中出现未登记写法；先复核语义再更新白名单：\n" +
                         "\n".join(unexpected_core_sites))

        violations = []
        for path in sorted(set(PENDING_WRITE_BUDGET) | set(pending_by_file)):
            current = pending_by_file[path]
            allowed = PENDING_WRITE_BUDGET.get(path, 0)
            if current > allowed:
                violations.append(
                    f"{path}: {current}>{allowed}\n  " +
                    "\n  ".join(pending_sites[path]))
        self.assertFalse(violations,
                         "待迁移 current_hp 直接写入不得按文件增加：\n" + "\n".join(violations))

    def test_constructor_and_snapshot_keywords_are_not_miscounted_as_mutations(self):
        _writes, constructor_keywords, _dynamic = _scan_literal_hp_writes()
        invalid = [item for item in constructor_keywords
                   if item[2] not in {"Entity", "DamageResolutionContext", "RuleEntityView"}]
        self.assertFalse(invalid,
                         "current_hp 关键字只允许 Entity 构造/读档或规则视图/结算快照：\n" +
                         "\n".join(map(str, invalid)))
        self.assertTrue(any(item[2] == "Entity" for item in constructor_keywords))

    def test_dynamic_setters_do_not_expand_without_auditing(self):
        _writes, _constructors, dynamic = _scan_literal_hp_writes()
        violations = []
        for scope, current in sorted(dynamic.items()):
            budget = DYNAMIC_SETTER_BUDGET.get(scope, 0)
            if current > budget:
                violations.append(f"{scope}: {current}>{budget}")
        self.assertFalse(violations,
                         "动态 setattr 路径新增，须先分类为原语、构造/读档或回滚：\n" +
                         "\n".join(violations))

        # 明确排除几条“字段名动态、但不是 HP 写入”的路径；快照回滚本身允许恢复 HP。
        combat = _function_node("engine/combat.py", "CombatEngine.advance_target_rounds")
        cycle_fields = next(
            value for node in ast.walk(combat) if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "cycle_fields" for target in node.targets)
            for value in [node.value]
        )
        self.assertNotIn("current_hp", _literal_strings(cycle_fields))

        payment = _function_node("engine/combat_parts/cost_payment.py",
                                 "CostPaymentMixin._apply_numeric_cost_part")
        dynamic_cost_setters = [node for node in ast.walk(payment)
                                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                                and node.func.id == "setattr" and len(node.args) >= 2
                                and isinstance(node.args[1], ast.Name) and node.args[1].id == "field"]
        self.assertEqual(len(dynamic_cost_setters), 1)
        field_constants = [node.value.value for node in ast.walk(payment)
                           if isinstance(node, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id == "field"
                                   for target in node.targets)
                           and isinstance(node.value, ast.Constant)
                           and isinstance(node.value.value, str)]
        self.assertEqual(field_constants, ["fake_attribute_points"])

        reset_fields_callers = []
        for path in _engine_python_files():
            rel = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == "apply_verb" and len(node.args) >= 3
                        and _literal_string(node.args[1]) == "reset_fields"):
                    continue
                spec = node.args[2]
                fields = next((value for key, value in zip(spec.keys, spec.values)
                               if _literal_string(key) == "fields"), None) if isinstance(spec, ast.Dict) else None
                self.assertIsInstance(fields, ast.Dict,
                                      f"{rel}:{node.lineno}: reset_fields 字段必须静态可审计")
                reset_fields_callers.extend(_literal_string(key) for key in fields.keys)
        self.assertTrue(reset_fields_callers)
        self.assertNotIn("current_hp", reset_fields_callers)

        # 这些动态 setter 是快照/账本回滚；该恢复类白名单有明确路径，不允许挪作新玩法写入。
        rollback_scopes = {
            ("engine/ai_preview.py", "_restore_runtime_value"),
            ("engine/ai_preview.py", "ActionPreview._restore_group"),
            ("engine/ai_preview.py", "ActionPreview.restore"),
            ("engine/api.py", "GameEngine._restore_state_in_place.restore_object"),
            ("engine/sandbox.py", "restore_engine_side"),
        }
        self.assertTrue(rollback_scopes.issubset(DYNAMIC_SETTER_BUDGET))
