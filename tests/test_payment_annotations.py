# 层级：规则层
"""支付术语、法力标注与【再生】合并的回归护栏。"""
from pathlib import Path
import re

from engine.daowen import DaoWenEngine, ResonanceEngine

ROOT = Path(__file__).resolve().parent.parent




def test_self_feed_is_not_a_registered_daowen_and_path_points_to_rebirth():
    DaoWenEngine.register_all()
    assert "自食" not in DaoWenEngine._registry
    # 2026-11-02 三组：全力 曲解 → 弱化（原「全力→曲解→再生」已撤边），
    # 但「自食」这个旧名依然不在注册表里。
    paths = ResonanceEngine.get_available_resonance("全力")
    assert any(
        path["resonance_type"] == "曲解" and path["target_daowen"] == "弱化"
        for path in paths
    )





def test_rule_docs_do_not_use_legacy_payment_labels():
    for filename in ("规则正文.md", "全道纹索引.md", "法术索引.md", "物品索引.md", "副本/巴别塔.md", "副本/永夜庭.md", "副本/荒疫古城.md", "副本/沉沦海.md", "副本/龙心谷.md", "副本/罪孽都市.md", "副本/扭曲都市.md", "副本/乱葬岗.md"):
        text = (ROOT / filename).read_text(encoding="utf-8")
        assert "消耗：" not in text, f"{filename} 仍含旧标签「消耗：」"
        # G10：规则正文的「特殊机制代价：枯竭/失忆/异变/冷却」是现行术语，不算旧标签。
        assert "代价：" not in text.replace("特殊机制代价：", ""), f"{filename} 仍含旧标签「代价：」"


def test_dungeon_daowen_mana_costs_are_not_left_as_bare_consumption_values():
    dungeon_files = (
        "副本/巴别塔.md", "副本/永夜庭.md", "副本/荒疫古城.md",
        "副本/沉沦海.md", "副本/龙心谷.md", "副本/罪孽都市.md",
        "副本/扭曲都市.md", "副本/乱葬岗.md",
    )
    for filename in dungeon_files:
        text = (ROOT / filename).read_text(encoding="utf-8")
        assert not re.search(r"(?m)^\s*\d+\.[^:\n]+X[^:\n]*：消耗\d+X", text), (
            f"{filename} 仍有未明确标注为法力的道纹消耗值"
        )


def test_spell_index_examples_follow_rebirth_square_healing():
    spell_index = (ROOT / "法术索引.md").read_text(encoding="utf-8")
    rules_text = (ROOT / "全道纹索引.md").read_text(encoding="utf-8")
    # 再生母本：2026-12-27 新条文「目标生命+X²，持续∞。临时生命最先被消耗，到期只清还剩下的」（法术索引仍沿用 X² 示例口径）。
    assert "回复X²点生命" in spell_index
    assert "目标生命+X²" in rules_text
    assert "临时生命最先被消耗，到期只清还剩下的" in rules_text
    assert "回复4X点生命" not in spell_index
    # 第2批§5甲后【疯长】合法使用「回复4X点生命」（属性点X换 4X 回复），改为只约束再生母本行。
    rebirth_line = next(line for line in rules_text.splitlines() if line.startswith("再生"))
    assert "回复4X点生命" not in rebirth_line
    assert "恢复3X生命" not in spell_index
