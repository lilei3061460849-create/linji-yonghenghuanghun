#!/usr/bin/env python3
"""副本怪物池模板审计（只读）。

任务单一（2026-12-29）后，文档面板不再是"预算合规"对象：
* 实战怪物面板/道纹数/偏爱/遗物由**进地区快照的点数公式**决定，
  唯一事实源＝`engine/monster_points.py`（P=⌈2×Σ÷人数⌉；⌈血限/6⌉+2×法限=P）。
* 文档里的血限/法限/道纹只是**种族模板**：本审计只复核模板可解析、
  道纹条目可读；打印模板成本仅作参照，不再有"≤100/道纹≤5"判定。
乱葬岗（已实装二阶地区）与沉沦海（草案）都走同一模板审计；
永夜庭为血族特殊机制地区，仍豁免。
用法: python sim/audits/audit_dungeons.py
"""

# --- 2026-11-04：脚本放进子目录后，不再靠"往上数几层"猜仓库根 ---
# 向上找到同时含 engine/ 与 sim/ 的目录就是仓库根；再附带 sim/ 让老式裸模块名
# import（如 `import balance_sim`）继续可用。搬动本文件不需要再改这几行。
import os as _os
import sys as _sys

_ROOT = _os.path.dirname(_os.path.abspath(__file__))
while _ROOT != _os.path.dirname(_ROOT) and not _os.path.isdir(_os.path.join(_ROOT, "engine")):
    _ROOT = _os.path.dirname(_ROOT)
for _p in (_ROOT, _os.path.join(_ROOT, "sim"), _os.path.join(_ROOT, "tests")):
    if _p not in _sys.path:
        _sys.path.insert(0, _p)

import re
import sys

from engine.monster_points import panel_cost

# 模板审计对象；永夜庭（特殊属性点机制）豁免。
TARGETS = ("乱葬岗", "沉沦海")
EXEMPT_TARGETS = {"永夜庭"}
# 非普通池怪：事件boss/员工面板等，不走地区池公式
SPECIAL_MONSTERS = {"疫巢", "潜水员"}


def parse_monsters(path: str) -> list[dict]:
    text = open(path, encoding="utf-8").read()
    out = []
    for line in text.splitlines():
        # 当前格式「名字（[血限]/[法限]，道纹…）」；旧草案第三个速限数值会被忽略。
        m = re.match(r"^([\u4e00-\u9fff]+)（(\d+)/(\d+)(?:/(\d+))?(?:，(.*))?）", line)
        if not m:
            continue
        name, hp, ml, _legacy_speed, dw_raw = m.groups()
        dw_raw = dw_raw or ""
        # 面板不再写死 X，道纹段写作「呼唤，狂暴，…」。
        # 按「，」切词而非 findall：后者会把行内说明文字里的汉字+数字也当道纹。
        dw = {}
        for token in re.split(r"[，,、]", dw_raw):
            mt = re.match(r"^\s*([\u4e00-\u9fff]{2,4})(\d+)?\s*$", token.strip())
            if mt:
                dw[mt.group(1)] = int(mt.group(2)) if mt.group(2) else None
        # 成本只按当前血限、法限计价；遗留第三值不再作为属性或攻击字段使用。
        out.append({"name": name, "hp": int(hp), "mana_limit": int(ml), "dw": dw})
    return out


def audit():
    total_viol = 0
    for fname in TARGETS:
        path = f"副本/{fname}.md"
        monsters = parse_monsters(path)
        print(f"=== {fname}（{len(monsters)}只模板） ===")
        viol = 0
        for m in monsters:
            if m["name"] in SPECIAL_MONSTERS:
                print(f"  {m['name']:<8} （特殊面板，豁免模板审计）")
                continue
            cost = panel_cost(m["hp"], m["mana_limit"])
            issues = []
            if not m["dw"]:
                issues.append("模板道纹为空")
            status = "合规" if not issues else "❌" + "；".join(issues)
            if issues:
                viol += 1
            # X 为 None 表示面板未写死、发动时自选，打印时只显示道纹名
            dw_s = "+".join(f"{k}{'' if v is None else v}" for k, v in m["dw"].items())
            print(f"  {m['name']:<8} {m['hp']}/{m['mana_limit']:<5} {dw_s:<35} 模板成本{cost:<4} {status}")
        print(f"  违规 {viol}/{len(monsters)}\n")
        total_viol += viol
    for fname in sorted(EXEMPT_TARGETS):
        print(f"=== {fname}：特殊属性点机制（60×场次），豁免模板审计 ===")
    print(f"总违规: {total_viol}")
    return total_viol


if __name__ == "__main__":
    sys.exit(1 if audit() else 0)
