# 层级：实现层
"""§七 W-07：新手术语卡恰好 15 词，且每个词都是规则正文在用的词。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_card_has_fifteen_terms_used_by_the_rules():
    card = (ROOT / "新手术语卡.md").read_text(encoding="utf-8")
    terms = [line.split("|")[1].strip() for line in card.splitlines()
             if line.startswith("| ") and not line.startswith(("| 词", "| ---"))]
    rules = (ROOT / "规则正文.md").read_text(encoding="utf-8")
    assert len(terms) == len(set(terms)) == 15
    assert [t for t in terms if t not in rules] == []
