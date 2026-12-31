"""从仓库现有文档读原文：能力条文、残韵边集、种族清单。

引擎代码里不写任何道纹／遗物／种族的名字；名字只出现在
`engine_v2/data/*.json`（数据）和仓库文档（事实源）里。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DAOWEN_INDEX = REPO_ROOT / "全道纹索引.md"
RELIC_INDEX = REPO_ROOT / "物品索引.md"
RULES_TEXT = REPO_ROOT / "规则正文.md"


@dataclass(frozen=True)
class DocEntry:
    name: str
    text: str
    notes: tuple[str, ...]
    origin: str = ""
    acquisition: str = ""


def _iter_sections(path: Path, markers: tuple[str, ...] = ("### ",)) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    current_name: str | None = None
    current_body: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        if (marker := next((mark for mark in markers if raw.startswith(mark)), None)) is not None:
            if current_name is not None:
                sections.append((current_name, current_body))
            current_name = raw[len(marker):].strip()
            current_body = []
            continue
        if raw.startswith("## ") and current_name is not None:
            sections.append((current_name, current_body))
            current_name = None
            current_body = []
            continue
        if current_name is not None:
            current_body.append(raw)
    if current_name is not None:
        sections.append((current_name, current_body))
    return sections


def load_daowen_entries(path: Path = DAOWEN_INDEX) -> dict[str, DocEntry]:
    """道纹名 →（原文行、注）。原文行必须由名字开头。"""
    entries: dict[str, DocEntry] = {}
    for name, body in _iter_sections(path):
        text_line = None
        notes: list[str] = []
        metadata = {}
        for line in body:
            stripped = line.strip()
            if not stripped:
                continue
            if text_line is None and stripped.startswith(name):
                text_line = stripped
                continue
            if stripped.startswith("> 注"):
                notes.append(stripped[1:].strip())
            if stripped.startswith("> 分类："):
                metadata = dict(part.strip().split("：", 1) for part in stripped[2:].split("｜") if "：" in part)
        if text_line is None:
            continue
        entries[name] = DocEntry(name=name, text=text_line, notes=tuple(notes),
                                 origin=metadata.get("来源", ""), acquisition=metadata.get("修习途径", ""))
    return entries


def load_relic_entries(path: Path = RELIC_INDEX) -> dict[str, DocEntry]:
    entries: dict[str, DocEntry] = {}
    for name, body in _iter_sections(path, ("### ", "#### ")):
        text = ""
        for line in body:
            stripped = line.strip()
            if stripped:
                text = stripped
                break
        if text:
            entries[name] = DocEntry(name=name, text=text, notes=())
    return entries


def load_resonance_edges(path: Path = RULES_TEXT) -> dict[str, tuple[tuple[str, str], ...]]:
    """从《规则正文·残韵作用》读自由链边集。

    类型名由文档自己给出（每行形如「某类：A⇄B、C⇄D」），引擎不写死类型名。
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    start = None
    for i, line in enumerate(lines):
        if "自由链边集" in line:
            start = i
            break
    if start is None:
        raise RuntimeError("规则正文里找不到自由链边集")
    edges: dict[str, list[tuple[str, str]]] = {}
    pattern = re.compile(r"^([^：\s]{1,6})：(.+)$")
    for line in lines[start: start + 40]:
        stripped = line.strip()
        match = pattern.match(stripped)
        if not match:
            continue
        kind, body = match.group(1), match.group(2)
        if "⇄" not in body:
            continue
        bucket = edges.setdefault(kind, [])
        for chunk in re.split(r"[、；]", body):
            chunk = chunk.strip().strip("。")
            if "⇄" not in chunk:
                continue
            left, right = (part.strip() for part in chunk.split("⇄", 1))
            if left and right and (left, right) not in bucket:
                bucket.append((left, right))
    return {key: tuple(value) for key, value in edges.items()}


@dataclass(frozen=True)
class RaceDoc:
    key: str
    name: str


def load_races(path: Path = RULES_TEXT, names: list[str] | None = None) -> list[RaceDoc]:
    """校验数据里的种族名确实出现在《规则正文·种族》清单里。"""
    text = path.read_text(encoding="utf-8")
    section_start = text.find("## 种族（即身份）")
    if section_start < 0:
        raise RuntimeError("规则正文里找不到种族章节")
    section = text[section_start: section_start + 1200]
    races: list[RaceDoc] = []
    for name in names or []:
        if f"**{name}**" not in section and f"｜{name}" not in section and f"{name}｜" not in section:
            raise RuntimeError(f"种族清单里没有 {name}")
        races.append(RaceDoc(key=name, name=name))
    return races
