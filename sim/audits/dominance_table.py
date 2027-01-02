#!/usr/bin/env python3
"""支配关系表：同类道纹两两比较，找“所有维度都不劣”的完爆对（Governing Rules 第 2 条）。

维度数据在 data/design/dominance.toml（人工录入，逐条附条文原句，脚本核对原句仍在索引里）。
只覆盖数值可比的伤害／回复／防护道纹；其余道纹与遗物效果异质，本表不下结论。
用法：python3 sim/audits/dominance_table.py [--check]
"""
import os as _os
import sys
from itertools import permutations
from pathlib import Path
try:
    import tomllib
except ImportError:  # pragma: no cover
    import tomli as tomllib

_ROOT = _os.path.dirname(_os.path.abspath(__file__))
while _ROOT != _os.path.dirname(_ROOT) and not _os.path.isdir(_os.path.join(_ROOT, "engine")):
    _ROOT = _os.path.dirname(_ROOT)
ROOT = Path(_ROOT)
OUTPUT = ROOT / "内部" / "支配关系表.md"


def load(path: Path = ROOT / "data" / "design" / "dominance.toml") -> list[dict]:
    entries = tomllib.loads(path.read_text(encoding="utf-8"))["entry"]
    index = (ROOT / "全道纹索引.md").read_text(encoding="utf-8")
    stale = [e["name"] for e in entries if e["quote"] not in index]
    if stale:
        raise ValueError(f"条文原句已变，请重新核对维度：{stale}")
    return entries


def dominates(a: dict, b: dict, *, synergy: bool = True) -> bool:
    """a 是否完爆 b：系数不低、长处不少、短处不多，且至少一项严格更好。"""
    def tags(entry, key):
        return {t for t in entry[key] if synergy or not t.startswith("配合:")}
    pa, pb, ca, cb = tags(a, "pros"), tags(b, "pros"), tags(a, "cons"), tags(b, "cons")
    if a["family"] != b["family"] or a["power"] < b["power"] or not (pa >= pb and ca <= cb):
        return False
    return a["power"] > b["power"] or pa > pb or ca < cb


def pairs(entries: list[dict], *, synergy: bool) -> list[tuple[str, str]]:
    return [(a["name"], b["name"]) for a, b in permutations(entries, 2)
            if dominates(a, b, synergy=synergy)]


def render(entries: list[dict]) -> str:
    strict = pairs(entries, synergy=True)
    weak = [p for p in pairs(entries, synergy=False) if p not in strict]
    lines = ["# 支配关系表", "",
             "> 生成物：`python3 sim/audits/dominance_table.py`；维度见 `data/design/dominance.toml`。",
             "> 只比较数值可比的道纹；是否改动由用户裁定。", "",
             "| 类 | 道纹 | X² 系数 | 长处 | 短处 |", "| --- | --- | --- | --- | --- |"]
    for e in entries:
        lines.append(f"| {e['family']} | {e['name']} | {e['power']:g} | "
                     f"{'；'.join(e['pros']) or '—'} | {'；'.join(e['cons']) or '—'} |")
    for title, rows in (("直接完爆", strict), ("仅靠配合加成才不被完爆（待裁定）", weak)):
        lines += ["", f"## {title}", ""]
        lines += [f"- {a} ⊇ {b}" for a, b in rows] or ["- 无"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    text = render(load())
    if "--check" in sys.argv:
        sys.exit(0 if OUTPUT.read_text(encoding="utf-8") == text else 1)
    OUTPUT.write_text(text, encoding="utf-8")
    print(text)
