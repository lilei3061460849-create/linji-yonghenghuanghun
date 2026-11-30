"""支付术语、法力标注与【再生】合并的回归护栏。"""
from pathlib import Path
import re

from engine.daowen import DaoWenEngine, ResonanceEngine

ROOT = Path(__file__).resolve().parent.parent
MANA_DAOWEN = (
    "杀伐", "庇护", "波及",
    "弱化",
    "变形", "定型", "超频", "坏死",
    "烁金", "假钞",
    "勾魂", "招魂", "净化",
)


def test_rebirth_cost_channels_and_healing_are_unified():
    mana = DaoWenEngine.calculate_zaisheng(3)
    assert mana["cost"] == 3
    assert mana["target_heal"] == 12
    assert "支付：法力3" in mana["summary"]

    # 2026-11-09：攻击力通道已拆为衍生道纹【献锋】。
    attack = DaoWenEngine.resolve("献锋", 3)
    assert attack["cost_attack"] == 3        # 1:4，且只是本回合减益
    assert attack["target_heal"] == 12
    assert "支付：本回合攻击力3" in attack["summary"]


def test_self_feed_is_not_a_registered_daowen_and_path_points_to_rebirth():
    DaoWenEngine.register_all()
    assert "自食" not in DaoWenEngine._registry
    # 2026-11-02 四面体三：全力 曲解 → 弱化（原「全力→曲解→再生」已撤边），
    # 但「自食」这个旧名依然不在注册表里。
    paths = ResonanceEngine.get_available_resonance("全力")
    assert any(
        path["resonance_type"] == "曲解" and path["target_daowen"] == "弱化"
        for path in paths
    )


def test_mana_costs_are_explicit_in_the_daowen_index():
    index = (ROOT / "全道纹索引.md").read_text(encoding="utf-8")
    rows = {
        line.split("|")[1].strip(): line
        for line in index.splitlines()
        if line.startswith("| ") and line.count("|") >= 6
    }
    for name in MANA_DAOWEN:
        assert name in rows, f"索引缺少道纹：{name}"
        assert "支付：法力" in rows[name], f"{name} 的法力支付未明确标注：{rows[name]}"


def test_rule_docs_do_not_use_legacy_payment_labels():
    for filename in ("规则正文.md", "全道纹索引.md", "法术索引.md", "物品索引.md", "副本/巴别塔.md", "副本/永夜庭.md", "副本/荒疫古城.md", "副本/沉沦海.md", "副本/龙心谷.md", "副本/罪孽都市.md", "副本/扭曲都市.md", "副本/乱葬岗.md"):
        text = (ROOT / filename).read_text(encoding="utf-8")
        assert "消耗：" not in text, f"{filename} 仍含旧标签「消耗：」"
        assert "代价：" not in text, f"{filename} 仍含旧标签「代价：」"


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


def test_spell_index_examples_follow_rebirth_four_x_healing():
    spell_index = (ROOT / "法术索引.md").read_text(encoding="utf-8")
    # 条文原文是「为[目标]回复4X点生命」（规则正文·道纹体系），法术索引的
    # 代数示例必须与条文同措辞，不能改成"回复4X生命"这种省略写法。
    assert "回复4X点生命" in spell_index
    assert "[回复] 8 点生命" in spell_index
    assert "[回复] 6 点生命" not in spell_index
    assert "恢复3X生命" not in spell_index
