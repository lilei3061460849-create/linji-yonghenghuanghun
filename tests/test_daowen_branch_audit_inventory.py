# 层级：实现层
"""道纹名条件分支只减不增护栏。

“分支”按可复核的 AST 口径计：if/while/条件表达式/推导式过滤器中，或 match
case 中，出现当前运行时登记道纹名常量，且同一条件比较的是道纹身份变量/道纹持有表。
它不是代码质量证明；该候选集合按文件冻结，只能持平或下降，新增需先人工审计。
"""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path
import unittest

from engine.daowen import DaoWenEngine

ROOT = Path(__file__).resolve().parents[1]
DAOWEN_ID_VARIABLES = {
    "name", "daowen", "daowen_name", "effective_name", "wanted", "dw_name",
    "ability", "resolved_name", "chosen_name", "target_daowen",
}
DAOWEN_ID_KEYS = {
    "daowen_name", "daowen", "dw_name", "effective_name", "resolves_as", "ability",
}

# 2026-12-19 Issue #150 P3 选择账本／废止字段拒绝分支人工复核后，更新两处预算。
# 2026-12-27 【变形】改为「X个目标逐个选种族」（对标无为转变）人工复核：
#   monster_phase 新增2处（怪物侧 targets 解析、逐目标生效），复核后 30→32；
#   gamedata 实计1处，预算由2收紧至1，总数保持不变（225→225，上限224→224）。
# 按文件约束，未知文件默认 0。
BRANCH_BUDGET_BY_FILE = {
    "engine/ai_player.py": 3,
    "engine/ai_tactics.py": 10,
    "engine/api.py": 9,
    "engine/combat_parts/cost_payment.py": 0,
    "engine/combat_parts/daowen_effect.py": 92,  # 第三节统一降X表（_daowen_x_cap 按道纹名枚举目标数上限）复核后上调
    "engine/combat_parts/monster_phase.py": 32,  # 变形X＝X个目标逐项选族（见上方复核说明）
    "engine/combat_parts/spells.py": 8,
    "engine/events.py": 1,
    "engine/gamedata.py": 1,
    "engine/handlers/available_actions.py": 26,  # B1 全员透支：_max_legal_daowen_x 探针重构新增「聚能」条件展开1处，复核后上调
    "engine/handlers/combat.py": 1,
    "engine/handlers/daowen.py": 40,
    "engine/handlers/endgame.py": 2,
}


def _string_literals(node: ast.AST) -> set[str]:
    return {child.value for child in ast.walk(node)
            if isinstance(child, ast.Constant) and isinstance(child.value, str)}


def _mentions_daowen_identity(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id in DAOWEN_ID_VARIABLES:
            return True
        if isinstance(child, ast.Subscript) and _string_literals(child.slice) & DAOWEN_ID_KEYS:
            return True
        if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                and child.func.attr == "get" and child.args
                and _string_literals(child.args[0]) & DAOWEN_ID_KEYS):
            return True
        if isinstance(child, ast.Attribute) and child.attr in {"daowen_name", "effective_daowen_name"}:
            return True
    return False


def _mentions_daowen_map(node: ast.AST) -> bool:
    return any(isinstance(child, ast.Attribute) and child.attr == "dao_wen"
               for child in ast.walk(node))


def _is_daowen_name_comparison(node: ast.AST, runtime_names: set[str]) -> bool:
    for child in ast.walk(node):
        if not isinstance(child, ast.Compare):
            continue
        operands = [child.left, *child.comparators]
        if not any(_string_literals(operand) & runtime_names for operand in operands):
            continue
        if any(_mentions_daowen_identity(operand) for operand in operands):
            return True
        if any(_mentions_daowen_map(operand) for operand in operands):
            return True
    return False


def _count_branches() -> Counter:
    DaoWenEngine.register_all()
    runtime_names = set(DaoWenEngine._registry)
    counts = Counter()

    for path in sorted((ROOT / "engine").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)

        class Visitor(ast.NodeVisitor):
            def visit_If(self, node):
                if _is_daowen_name_comparison(node.test, runtime_names):
                    counts[rel] += 1
                self.generic_visit(node)

            def visit_While(self, node):
                if _is_daowen_name_comparison(node.test, runtime_names):
                    counts[rel] += 1
                self.generic_visit(node)

            def visit_IfExp(self, node):
                if _is_daowen_name_comparison(node.test, runtime_names):
                    counts[rel] += 1
                self.generic_visit(node)

            def visit_comprehension(self, node):
                for guard in node.ifs:
                    if _is_daowen_name_comparison(guard, runtime_names):
                        counts[rel] += 1
                self.generic_visit(node)

            def visit_Match(self, node):
                if _mentions_daowen_identity(node.subject):
                    for case in node.cases:
                        if _string_literals(case.pattern) & runtime_names:
                            counts[rel] += 1
                self.generic_visit(node)

        Visitor().visit(tree)
    return counts


class DaoWenBranchAuditInventoryTests(unittest.TestCase):
    def test_registered_daowen_name_branches_do_not_grow_per_file(self):
        counts = _count_branches()
        violations = []
        for path in sorted(set(BRANCH_BUDGET_BY_FILE) | set(counts)):
            current = counts[path]
            budget = BRANCH_BUDGET_BY_FILE.get(path, 0)
            if current > budget:
                violations.append(f"{path}: {current}>{budget}")
        self.assertFalse(violations,
                         "道纹名条件分支只减不增；新增/迁移分支须先人工复核：\n" +
                         "\n".join(violations))
        self.assertLessEqual(sum(counts.values()), sum(BRANCH_BUDGET_BY_FILE.values()))

    def test_scanner_requires_a_runtime_daowen_name_and_identity(self):
        runtime = {"杀伐", "庇护"}
        self.assertTrue(_is_daowen_name_comparison(
            ast.parse("name in {'杀伐', '庇护'}").body[0].value, runtime))
        self.assertTrue(_is_daowen_name_comparison(
            ast.parse("'杀伐' in actor.dao_wen").body[0].value, runtime))
        self.assertFalse(_is_daowen_name_comparison(
            ast.parse("actor.name == '贾凡'").body[0].value, runtime))
        self.assertFalse(_is_daowen_name_comparison(
            ast.parse("value == 3").body[0].value, runtime))
