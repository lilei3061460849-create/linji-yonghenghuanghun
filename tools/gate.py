#!/usr/bin/env python3
"""验收闸门：全量 pytest + ruff + 三生成器一致性 + 残词检查。

用法：python tools/gate.py [--skip-pytest]
退出码：0 = 全部通过；1 = 有失败项（逐项打印）。
残词检查范围：engine/、tests/ 与根目录规则文档（排除 内部/ 历史档案与任务清单）。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (标签, 检索路径, 子串) —— 命中即失败。子串须在交付时归零。
RESIDUAL_CHECKS: list[tuple[str, list[str], str]] = [
    # 第一批残词（PR #175 闸门同款口径）
    ("四面体", ["engine", "tests", "规则正文.md", "全道纹索引.md", "副本"], "四面体"),
    ("declare_escape", ["engine", "tests", "webapp"], "declare_escape"),
    ("保留到被打掉", ["engine", "规则正文.md"], "保留到被打掉"),
    # 第二批残词
    ("resolve_attack 管线", ["engine/combat.py", "engine/combat_parts", "tests"], "resolve_attack"),
    ("化力额度分配", ["engine/daowen.py", "engine/combat_parts/daowen_effect.py"], "huali_allocation"),
    ("震岳龙躯15点旧代码", ["engine"], "side_body_shield"),
    ("燃魂灯", ["engine", "物品索引.md", "副本/乱葬岗.md", "副本索引.md"], "燃魂"),
    ("???（名称待定）", ["物品索引.md"], "名称待定"),
    ("拾取后不占死者之页", ["物品索引.md", "规则正文.md"], "拾取后不占死者之页"),
    ("增生药剂自残", ["物品索引.md"], "自残"),
    ("黄符已学法术", ["物品索引.md", "engine/events.py"], "已学法术"),
]


def run(cmd: list[str], label: str) -> bool:
    print(f"\n=== {label}: {' '.join(cmd)} ===", flush=True)
    proc = subprocess.run(cmd, cwd=ROOT)
    ok = proc.returncode == 0
    print(f"--- {label}: {'PASS' if ok else 'FAIL'} (exit {proc.returncode})")
    return ok


def residual_scan() -> bool:
    all_ok = True
    for label, paths, needle in RESIDUAL_CHECKS:
        hits: list[str] = []
        for path in paths:
            target = ROOT / path
            files = [target] if target.is_file() else sorted(
                p for p in target.rglob("*")
                if p.is_file() and p.suffix in (".py", ".md", ".toml", ".html", ".js", ".ts"))
            for f in files:
                try:
                    text = f.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                for lineno, line in enumerate(text.splitlines(), 1):
                    if needle in line:
                        hits.append(f"{f.relative_to(ROOT)}:{lineno}:{line.strip()[:120]}")
        if hits:
            all_ok = False
            print(f"\n=== 残词[{label}] FAIL ({len(hits)} 处) ===")
            for h in hits[:30]:
                print(" ", h)
        else:
            print(f"残词[{label}] PASS")
    return all_ok


def main() -> int:
    results: list[bool] = []
    if "--skip-pytest" not in sys.argv:
        results.append(run([sys.executable, "-m", "pytest", "-q"], "pytest 全量"))
    results.append(run([sys.executable, "-m", "ruff", "check", "."], "ruff"))
    for gen in ("sim/gen_rules.py", "sim/gen_ai_context.py", "sim/gen_daowen_index.py"):
        results.append(run([sys.executable, gen, "--check"], f"{gen} --check"))
    print("\n=== 残词检查 ===")
    results.append(residual_scan())
    ok = all(results)
    print(f"\n结论：{'可以合并' if ok else '未通过，见上方 FAIL 项'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
