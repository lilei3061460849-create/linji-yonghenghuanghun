#!/usr/bin/env python3
"""返工单 #181-5：怪物道纹补充来源用错（读代码常量，不读地区文档）。

复现：apply_monster_daowen 从代码 REGION_EXCLUSIVE_DAOWEN 取补充池；
文档里的「本地区怪物道纹：……」一行才是事实源，代码不应写死。

期望（修后）：
* `engine.monsters.region_monster_daowen_pools()` 从各地区文档解析
  「本地区怪物道纹：」行，四个实装地区与返工单给定初始内容一致；
* 怪物补充道纹只从该池抽取——文档独有道纹（杀伐/波及/全力/必中/连击…）
  能出现在怪物身上（乱葬岗 P=150 ⇒ 补 8 条，扫描多只必含文档独有纹）。
"""
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.abspath(__file__))
while _ROOT != os.path.dirname(_ROOT) and not os.path.isdir(os.path.join(_ROOT, "engine")):
    _ROOT = os.path.dirname(_ROOT)
sys.path.insert(0, _ROOT)

from engine.api import GameEngine
from engine.monsters import generate_monster

EXPECTED = {
    "扭曲都市": ["破碎", "全力", "必中", "弱化", "增殖", "饥饿", "扭曲", "坏死",
                 "变形", "波及"],
    "罪孽都市": ["连击", "全力", "必中", "点金", "烁金", "假钞", "典当", "交易",
                 "豪夺", "波及"],
    "龙心谷": ["庇护", "连击", "全力", "必中", "淬火", "炽热", "百炼", "锈蚀",
               "锻造", "熔化", "回炉", "重铸", "波及"],
    "乱葬岗": ["杀伐", "再生", "束缚", "庇护", "连击", "全力", "必中", "化尸",
               "勾魂", "招魂", "凋零", "立冢", "借尸", "合体", "波及"],
}


def main():
    from engine.monsters import region_monster_daowen_pools
    pools = region_monster_daowen_pools()
    parsed_ok = True
    for region, expected in EXPECTED.items():
        got = list(pools.get(region, []))
        flag = "✓" if got == expected else "✗"
        if got != expected:
            parsed_ok = False
        print(f"{flag} {region}: 文档池={got}")

    # 怪物补充道纹必须来自文档池：乱葬岗 P=150 补 ⌈150/20⌉=8 条。
    tmp = tempfile.mkdtemp(prefix="repro5_")
    e = GameEngine(db_path=os.path.join(tmp, "e.db"), rng_seed=1,
                   sealed_candidate_path=os.path.join(tmp, "s.json"),
                   death_book_path=os.path.join(tmp, "d.md"))
    r = e.execute_action("setup_attributes", {"name": "池来源复现",
                                              "blood_points": 15, "mana_points": 10})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": r["result"]["relic_choices"][0]})
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    r = e.execute_action("setup_choose_region", {"region": "乱葬岗"})
    assert r["success"], r.get("error")
    pool = e._monster_pool_for_battle()
    doc_only = {"杀伐", "再生", "束缚", "波及"}  # 代码旧池没有的文档独有纹
    seen = set()
    for seed in range(1, 61):
        monster = generate_monster(dict(pool[seed % len(pool)]), points=150,
                                   region="乱葬岗",
                                   dice=e.dice, roll_key=f"repro5:{seed}")
        seen |= set(monster.dao_wen)
    hit = sorted(seen & doc_only)
    print("60 只 P=150 乱葬岗怪物累计道纹含文档独有纹:", hit or "无")
    ok = parsed_ok and bool(hit)
    print("REPRO-5", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
