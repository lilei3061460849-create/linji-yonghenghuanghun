#!/usr/bin/env python3
"""
怪物面板合规审计工具（只读，不修改任何文件）
现行口径：一阶怪物面板预算为 50 点，道纹数量单独审查。
面板成本：⌈血限/6⌉ + 2×法限；不再给已删除的速度、攻击次数或攻击力计价；成本不得超过 50。
（历史记录：2026-09-14 曾将上限调至35点，后恢复为60点并调整36只面板；该历史预算已由当前50点口径覆盖。）
道纹审查：数量=3 / 同池组合唯一 / 池许可（通用核心+原始+转化+本副本专属）
（**道纹总值配额已废止**，；面板亦不再写死 X，X 由 AI 发动时自选）。
事件/雇佣面板（追求者/医生等）经裁定⑤豁免属性点约束，仅列参照数值。
用法: python sim/audit_monsters.py
"""
import sys, os, math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from engine.monsters import parse_monster_pool

# 道纹池（正文：道纹体系两闭环=通用核心14；道纹归属规则=原始7+转化19；各副本专属8）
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

TIER1_MONSTER_ATTRIBUTE_BUDGET = 50
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tier1_monsters():
    """以运行时怪物面板解析器读取一阶怪物的血限、法限和道纹。"""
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


def panel_cost(blood_limit, mana_limit):
    """成本＝⌈血限/6⌉＋2×法限；现行面板不含速度、攻次或攻力字段。"""
    return math.ceil(blood_limit / 6) + 2 * mana_limit


def audit():
    monsters = tier1_monsters()
    assert len(monsters) == 36, f"应解析36只一阶池怪，实{len(monsters)}"
    attr_cap = TIER1_MONSTER_ATTRIBUTE_BUDGET
    print(f"解析到36只一阶副本池怪，属性点上限={attr_cap}（⌈血限/6⌉+2×法限）\n")
    print(f"{'怪物':<8}{'副本':<6}{'面板':<13}{'道纹(数量)':<22}"
          f"{'成本':<6}{'判定':<8}{'道纹审查'}")
    all_viol = []
    for region in ["扭曲都市", "罪孽都市", "龙心谷"]:
        seen = {}
        for m in [x for x in monsters if x["region"] == region]:
            cost = panel_cost(m["blood_limit"], m["mana_limit"])
            verdict = "合规" if cost <= attr_cap else f"超{cost-attr_cap}"
            if cost > attr_cap: all_viol.append(m["name"])
            # 道纹审查
            dws = list(m["dao_wen"].items())
            n = len(dws)
            issues = []

            # 「道纹总值」配额已废止（它本是"怪物不支付法力"的
            # 补丁，改付法力后由[法限]预算承担约束）。此处不再审查总值，
            # 且面板已不写 X，dw 的值为 None，求和会直接抛 TypeError。
            if n != 3: issues.append(f"数量{n}≠3")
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
                  f"{cost:<6}{verdict:<8}{'；'.join(issues) if issues else '合规'}")
        print()
    print("===== 汇总 =====")
    print(f"面板违规 {len(all_viol)}/36：{all_viol if all_viol else '无，全部合规'}")

    # 事件/雇佣面板（裁定⑤：豁免属性点约束，仅列参照数值）
    print("\n===== 事件/雇佣面板（裁定⑤豁免属性点，仅参照） =====")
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
