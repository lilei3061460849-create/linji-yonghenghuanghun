# 层级：实现层
"""§七 W-05：支配关系表脚本。"""
import pytest

from sim.audits import dominance_table as dt


def test_table_is_fresh():
    assert dt.OUTPUT.read_text(encoding="utf-8") == dt.render(dt.load())


def test_equal_entries_do_not_dominate_each_other():
    a = {"family": "伤害", "power": 1.0, "pros": ["甲"], "cons": []}
    assert not dt.dominates(a, dict(a))
    assert dt.dominates(a, {**a, "pros": []})


def test_stale_quote_is_rejected(tmp_path):
    bad = tmp_path / "d.toml"
    bad.write_text('[[entry]]\nname="杀伐"\nquote="不存在的原句"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="条文原句已变"):
        dt.load(bad)
