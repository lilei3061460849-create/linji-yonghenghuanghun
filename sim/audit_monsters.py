#!/usr/bin/env python3
"""
地区怪物池模板审计工具（只读，不修改任何文件）

任务单一（2026-12-29）后，文档面板不再是"预算合规"对象：
* 实战怪物面板/道纹数/偏爱/遗物由**进地区快照的点数公式**决定，
  唯一事实源＝`engine/monster_points.py`（P=⌈2×Σ÷人数⌉；⌈血限/6⌉+2×法限=P）。
* 文档里的血限/法限/道纹只是**种族模板**：本审计只复核模板池可解析、
  道纹在许可池内、同池组合不重复；打印模板成本仅作参照，不再有"≤50"判定。
事件/雇佣面板（追求者/医生等）本就不走地区池，仅列参照数值。
用法: python sim/audit_monsters.py
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine.monsters import parse_monster_pool
from engine.monster_points import panel_cost

# 道纹池（正文：道纹体系两闭环=通用核心14；道纹归属规则=原始7+转化19；各地区专属8）
CORE = {"杀伐","再生","庇护","固执","连击","波及","透支","贯穿","束缚","封印"}
ORIGINAL = {"狂暴","全力","疯狂","减速","必中","自愈","飞行"}
# （A14）：【无神】【借力】【衰败】已删除；早先批次已删的
# 兴奋/眩晕/滋养/滑翔/坠落 一并不再列入（留着会让审计把已删道纹当成合法面板词条）。
TRANSFORM = {"愤怒","弱化","自食","无力","全速","急速","加速",
             "洞察","蒙蔽","寄生"}
REGION_EXCLUSIVE = {
    "扭曲都市": {"变形","畸变","僵化","增殖","坏死","爆裂","退化"},
    "罪孽都市": {"失忆","典当","豪夺","清算","赎金","假钞","消灾"},   # 2026-10-13 删【逼债】→【典当】顶替
    "龙心谷":   {"加害","龙鳞","逆鳞","裂变","背负","伤痕"},   # 2026-10-11 删【嫁祸】
}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tier1_monsters():
    """以运行时怪物面板解析器读取三个实装地区模板的血限、法限和道纹。"""
    pools = parse_monster_pool(os.path.join(ROOT, "副本索引.md"))
    return [
        {
            "name": monster["name"],
            "blood_limit": int(monster["blood_limit"]),
            "mana_limit": int(monster["mana_limit"]),
            "dao_wen": monster["dao_wen"],
            "region": region,
        }
        for region, monsters in pools.items()
        if region in REGION_EXCLUSIVE
        for monster in monsters
    ]


def audit():
    monsters = tier1_monsters()
    assert len(monsters) == 36, f"应解析36只地区池模板怪，实{len(monsters)}"
    print("文档面板＝种族模板；实战面板由进地区快照点数公式决定"
          "（engine/monster_points.py：P=⌈2×Σ÷人数⌉，⌈血限/6⌉+2×法限=P）\n")
    print(f"{'怪物':<8}{'地区':<6}{'模板面板':<13}{'道纹(数量)':<22}{'模板成本':<8}{'道纹审查'}")
    all_viol = []
    for region in ["扭曲都市", "罪孽都市", "龙心谷"]:
        seen = {}
        for m in [x for x in monsters if x["region"] == region]:
            cost = panel_cost(m["blood_limit"], m["mana_limit"])
            # 道纹审查（模板本身仍须在许可池内、同池组合不重复）
            dws = list(m["dao_wen"].items())
            n = len(dws)
            issues = []
            key = (m["mana_limit"], m["blood_limit"], tuple(sorted(dws)))
            if key in seen: issues.append(f"与{seen[key]}组合重复")
            seen[key] = m["name"]
            legal = CORE | ORIGINAL | TRANSFORM | REGION_EXCLUSIVE[region]
            for d in m["dao_wen"]:
                if d not in legal:
                    src = next((r for r, s in REGION_EXCLUSIVE.items() if d in s and r != region), None)
                    issues.append(f"【{d}】" + (f"系{src}专属" if src else "不在任何许可池"))
            # X 为 None 表示面板未写死、发动时自选，打印时只显示道纹名
            dw_str = "+".join(f"{d}{'' if v is None else v}" for d, v in dws)
            panel = f"{m['mana_limit']}法/{m['blood_limit']}血"
            print(f"{m['name']:<8}{region:<6}{panel:<13}"
                  f"{dw_str+' ('+str(n)+'条)':<22}"
                  f"{cost:<6}{'；'.join(issues) if issues else '合规'}")
            if issues:
                all_viol.append(m["name"])
        print()
    print("===== 汇总 =====")
    print(f"模板道纹违规 {len(all_viol)}/36：{all_viol if all_viol else '无，全部合规'}")

    # 事件/雇佣面板（不走地区池公式，仅列参照数值）
    print("\n===== 事件/雇佣面板（不走地区池公式，仅参照） =====")
    extra = [
        ("追求者(事件怪/员工)", 2, 96, "逆鳞+活血+固执"),
        ("医生(员工)", 1, 50, "无"),
        ("乞丐(朋友)", 3, 50, "狂暴"),
        ("岩行者(朋友)", 4, 54, "背负"),
        ("赴火者(朋友)", 3, 60, "逆鳞"),
    ]
    for name, mana_limit, blood_limit, dw in extra:
        cost = panel_cost(blood_limit, mana_limit)
        print(f"{name:<14}{mana_limit}法/{blood_limit}血 参照成本={cost} 道纹:{dw}")
    return all_viol


if __name__ == "__main__":
    sys.exit(1 if audit() else 0)
