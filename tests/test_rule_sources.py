# 层级：实现层
"""拆分后多事实源的提取与非法配置校验。"""
from pathlib import Path
import pytest

from engine.rule_sync import RuleSync

ROOT = Path(__file__).resolve().parents[1]


def _sync(tmp_path=None):
    if tmp_path is None:
        return RuleSync(db_path="data/test_rule_sources.db")
    return RuleSync(rule_files=[], rules_dir=str(tmp_path), db_path=str(tmp_path / "sync.db"))


def test_project_rules_are_extracted_from_their_authoritative_documents():
    """正常路径：法术、物品、副本和怪物分别来自裁定后的事实源。"""
    sync = _sync()
    facts = sync.extract_project_rules()
    assert [entry["name"] for entry in facts["event_daowen"]] == ["真理"]
    # 强化进入转化道纹后通用正文16条；副本定义41条，另有龙心谷3条支付待定草案。
    # 2026-11-01：新增【操纵】【迟滞】两条通用道纹 → 17 → 19；
    # 2026-11-02：篡改由荒疫移入通用，定义搬进通用正文 → 19 → 20。
    # 2026-11-02 效果正文补全：净化属荒疫古城专属，条文只留在副本定义与
    # 规则正文·副本专属道纹节，通用区不再重复一份 → 20 → 19。
    # 2026-12-01：新增【太极】【日灼】【月蚀】三条通用正文条目 → 20 → 23。
    # 2026-12-06：阴阳取代日灼/月蚀（-2+1）；太极、招架改为衍生道纹、不再计入通用道纹 → 21。
    # 2026-12-07：【逃离】条文补进通用正文（先天道纹，条文只留通用区）→ 22。
    from engine.gamedata import INNATE_DAOWEN
    assert set(INNATE_DAOWEN) <= {row["name"] for row in facts["common_daowen"]}
    # 2026-12-21 用户裁定：注册表 85→87（新增【格挡】【看破】，逃离→传送、封印→穿梭改名不换数）；
    # 原 10 张衍生池牌全部转为普通后天道纹，其定义行不再按 is_derivative 从通用正文剔除（24−0+10+格挡+看破=36）。
    # D03–D07 合并重复条文（飞行/聚能战斗行动节副本删除；聚能、先天与情境类重复定义行不再双计）→ 34。
    # 第2批§5甲：删【虚耗】通用正文条目 → 33。
    # 第2批§1：道纹条文事实源改《全道纹索引》（引擎生成），common_daowen 改为全量 86 条
    # （先天+通用+普通后天+副本专属），旧「通用正文去重计数」口径废止。
    assert len(facts["common_daowen"]) == 92  # 2026-12-27 新增【慈悲】
    assert len(facts["dungeon_daowen"]) == 55
    # 2026-11-30（Issue #150）：法术大全补回【镇魔印】条目（引擎 SPELL_FLOWS 与
    # BUILTIN_SPELL_DAOWEN 一直有它，只有《死者之书》缺条文，本测试的下一条
    # 断言早就要求它在 spells 里）。10 → 11。
    # 第三批D11（6552490）：【空间放逐】按裁定删除（法术大全整段清源）→ 11 → 10。
    assert len(facts["spells"]) == 10  # 2026-09-16：删「血溅五步」（无引擎流程的空名字）
    assert len(facts["dungeons"]) == 8
    assert len(facts["monsters"]) == 48  # 36 + 乱葬岗12(已实现)
    diff = sync.diff_project_daowen()
    in_file_only = diff["in_file_only"]
    assert in_file_only == [], "通用或已实现副本正文不得定义未登记的道纹"
    # 2026-11-02：龙心谷三纹实装，草案清单清空。
    assert set(diff["draft_only"]) == set()
    # diff 的范围是「通用＋已实现副本」；草案和种族道纹有自己的事实源，不能为使
    # 双向列表为空而被误搬进通用正文。除此之外不允许出现新的 engine-only 缺口。
    from engine.gamedata import (RACE_EXCLUSIVE_DAOWEN, UNIMPLEMENTED_DAOWEN,
                                 UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN)
    # 2026-12-06：衍生道纹（太极、招架等）的事实源是 engine/derivatives.py，
    # 条文写在《规则正文·衍生道纹》节，不参与通用道纹抽取，故属已声明缺口。
    from engine import derivatives as derivative_rules
    draft_names = ({row["name"] for row in facts["dungeon_daowen"]
                    if row.get("status") != "已实现"} | set(UNIMPLEMENTED_DAOWEN)
                   | set(derivative_rules.DERIVED_DAOWEN))
    race_names = {name for names in RACE_EXCLUSIVE_DAOWEN.values() for name in names}
    # 2026-11-30（Issue #150）：出生自带的【聚能】条文已补进通用正文
    # （规则正文「道纹体系」节），不再靠白名单解释缺口。
    # 归属上已移出通用区的【共罪】按「副本未开放」登记，属已声明缺口。
    unimplemented_region = set(UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN)
    assert set(diff["in_engine_only"]) <= (draft_names | race_names
                                           | unimplemented_region)

    spell_names = {spell["name"] for spell in facts["spells"]}
    assert {item["kind"] for item in facts["items"]} == {"relic"}
    assert {item["category"] for item in facts["items"]} == {"遗物"}
    item_names = {item["name"] for item in facts["items"]}
    assert "副本地图的遗物来源" not in item_names
    assert {"先发制人", "咎由自取", "血炼周天", "镇魔印"} <= spell_names
    assert {"血誓戒", "冥婚契约", "归潮梭", "灾厄轮盘"} <= item_names
    assert "遗忘书屋" not in item_names, "事件不得再被误识别为遗物"


def test_draft_rules_are_visible_to_docs_but_not_runtime_monster_source():
    """边界：草案及其物品可被审计，但草案怪物不进入现行怪物源。"""
    facts = _sync().extract_project_rules()
    status = {entry["name"]: entry["status"] for entry in facts["dungeons"]}
    assert status["乱葬岗"] == "已实现"  # 乱葬岗已转已实现
    assert status["巴别塔"] == "未实现"
    assert {monster["region"] for monster in facts["monsters"]} == {
        "扭曲都市", "罪孽都市", "龙心谷", "乱葬岗",
    }


def test_duplicate_or_empty_item_entries_are_rejected(tmp_path):
    """错误输入：重名物品和空效果正文均由提取器拒绝。"""
    sync = _sync(tmp_path)
    duplicate = tmp_path / "duplicate.md"
    duplicate.write_text(
        "# 物品索引\n\n## 遗物\n\n### 重名\n效果甲\n\n### 重名\n效果乙\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="重复条目"):
        sync.extract_items_from_file("duplicate.md")

    empty = tmp_path / "empty.md"
    empty.write_text("# 物品索引\n\n## 遗物\n\n### 空条目\n", encoding="utf-8")
    with pytest.raises(ValueError, match="缺少效果正文"):
        sync.extract_items_from_file("empty.md")


def test_spell_without_required_fields_is_rejected(tmp_path):
    """错误输入：缺少所需道纹或生效流程的法术配置必须拒绝。"""
    sync = _sync(tmp_path)
    invalid = tmp_path / "spells.md"
    # 节名必须是「## 法术大全」——rule_sync.extract_spells_from_file 只认这个
    # 标题（真实的 死者之书.md 用的也是它）。旧夹具写成「## 可学法术」，解析器
    # 根本不会进入法术节，于是永远抛不出 ValueError，用例假失败。
    invalid.write_text(
        "# 死者之书\n\n## 法术大全\n\n### 空法术\n\n触发条件：回始\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="缺少所需道纹或生效流程"):
        sync.extract_spells_from_file("spells.md")
