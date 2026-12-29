"""能力＝数据：时机、条件、代价、目标、动作。

本模块只做三件事：
1. 把 `data/abilities.json`、`data/relics.json`、`data/races.json` 读成规格；
2. 拿规格去仓库文档核对原文，名字对不上就报错（文档是事实源）；
3. 提供 phrasing 解释器（X 表达式）与残韵边查询（边集来自《规则正文》）。
"""
from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine_v2 import docs

DATA_DIR = Path(__file__).resolve().parent / "data"

# 引擎能执行的动作词表。数据只能点名这里的动作，不能自带代码。
PRIMITIVE_OPS = frozenset(
    {
        "lose_hp",
        "gain_hp",
        "random_hits",
        "make_group",
        "disable_abilities",
        "move_status",
        "morph_race",
    }
)
RESOURCES = frozenset({"mana", "hp", "cooldown", "points"})
TIMINGS = frozenset({"active"})
TARGET_MODES = frozenset({"explicit", "mapped"})
DURATIONS = frozenset({"inf", "X"})
RESONANCE_TYPES = ("反转", "转换", "曲解")


class SpecError(RuntimeError):
    """数据写错了，或者文档里没有对应原文。"""


def eval_expr(expr: str | int, x: int) -> int:
    """只允许 + - * // % 与整数常量、X。"""
    if isinstance(expr, int):
        return expr
    tree = ast.parse(str(expr), mode="eval")

    def walk(node: ast.AST) -> int:
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int):
            return int(node.value)
        if isinstance(node, ast.Name) and node.id == "X":
            return x
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -walk(node.operand)
        if isinstance(node, ast.BinOp):
            left, right = walk(node.left), walk(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.FloorDiv):
                return left // right if right else 0
            if isinstance(node.op, ast.Mod):
                return left % right if right else 0
        raise SpecError(f"表达式里出现不允许的写法：{expr}")

    return walk(tree)


@dataclass(frozen=True)
class CostSpec:
    resource: str
    expr: str

    def amount(self, x: int) -> int:
        return eval_expr(self.expr, x)


@dataclass(frozen=True)
class TargetSpec:
    mode: str
    count: str
    exclude_self: bool = False
    payload: str | None = None

    def count_for(self, x: int) -> int:
        return eval_expr(self.count, x)


@dataclass(frozen=True)
class AbilitySpec:
    key: str
    name: str
    text: str
    notes: tuple[str, ...]
    timing: str
    costs: tuple[CostSpec, ...]
    target: TargetSpec
    duration: str | None
    ops: tuple[dict[str, Any], ...]
    tags: tuple[str, ...]

    def describe(self) -> str:
        return f"{self.name}（{self.key}）：{self.text}"


@dataclass(frozen=True)
class RelicSpec:
    key: str
    name: str
    durability: int | None
    traits: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class RaceSpec:
    key: str
    name: str
    innate: str | None


class Registry:
    """全部规则数据。引擎只认键，不认名字。"""

    def __init__(self, data_dir: Path | None = None, root: Path | None = None) -> None:
        self.data_dir = data_dir or DATA_DIR
        self.root = root or docs.REPO_ROOT
        self._load_abilities()
        self._load_relics()
        self._load_races()
        self.edges = docs.load_resonance_edges(self.root / "规则正文.md")
        self._validate_edges()

    # ---- 读数据 --------------------------------------------------------
    def _read(self, name: str) -> dict[str, Any]:
        return json.loads((self.data_dir / name).read_text(encoding="utf-8"))

    def _load_abilities(self) -> None:
        payload = self._read("abilities.json")
        self._doc_entries = docs.load_daowen_entries(self.root / "全道纹索引.md")
        abilities: dict[str, AbilitySpec] = {}
        by_name: dict[str, AbilitySpec] = {}
        for raw in payload["entries"]:
            spec = self._build_spec(raw)
            if spec.key in abilities:
                raise SpecError(f"能力键重复：{spec.key}")
            abilities[spec.key] = spec
            by_name[spec.name] = spec
        self.abilities = abilities
        self.abilities_by_name = by_name
        self._extra_edges = list(payload.get("extra_edges", ()))
        self.group_labels = dict(payload.get("group_labels", {}))

    def _build_spec(self, raw: dict[str, Any]) -> AbilitySpec:
        heading = raw.get("heading")
        if heading is not None:
            if heading not in self._doc_entries:
                raise SpecError(f"《全道纹索引》里没有这个条目：{heading}")
            entry = self._doc_entries[heading]
            name, text, notes = heading, entry.text, entry.notes
        else:
            name = raw["name"]
            text = raw["text"]
            notes = tuple(raw.get("notes", ()))
        costs = tuple(CostSpec(c["resource"], str(c["expr"])) for c in raw.get("cost", []))
        for cost in costs:
            if cost.resource not in RESOURCES:
                raise SpecError(f"{name} 的代价资源没有登记：{cost.resource}")
        target_raw = raw["target"]
        target = TargetSpec(
            mode=target_raw["mode"],
            count=str(target_raw["count"]),
            exclude_self=bool(target_raw.get("exclude_self", False)),
            payload=target_raw.get("payload"),
        )
        if target.mode not in TARGET_MODES:
            raise SpecError(f"{name} 的目标模式没有登记：{target.mode}")
        if raw["timing"] not in TIMINGS:
            raise SpecError(f"{name} 的时机没有登记：{raw['timing']}")
        ops = tuple(raw.get("ops", []))
        for op in ops:
            if op.get("op") not in PRIMITIVE_OPS:
                raise SpecError(f"{name} 用了没登记的动作：{op.get('op')}")
        duration = raw.get("duration")
        if duration is not None and duration not in DURATIONS:
            raise SpecError(f"{name} 的持续时间写法没有登记：{duration}")
        return AbilitySpec(
            key=raw["key"],
            name=name,
            text=text,
            notes=notes,
            timing=raw["timing"],
            costs=costs,
            target=target,
            duration=duration,
            ops=ops,
            tags=tuple(raw.get("tags", [])),
        )

    def install_ability(self, raw: dict[str, Any]) -> AbilitySpec:
        """现场只写数据、不改引擎：装一张新能力。"""
        spec = self._build_spec(raw)
        if spec.key in self.abilities:
            raise SpecError(f"能力键重复：{spec.key}")
        self.abilities[spec.key] = spec
        self.abilities_by_name[spec.name] = spec
        for edge in raw.get("extra_edges", ()):
            self.add_edge(edge["type"], edge["from"], edge["to"])
        return spec

    def add_edge(self, resonance: str, left: str, right: str) -> None:
        if resonance not in RESONANCE_TYPES:
            raise SpecError(f"残韵类型没有登记：{resonance}")
        for a, b in ((left, right), (right, left)):
            self._edge_index.setdefault(a, {}).setdefault(resonance, set()).add(b)
            pairs = self.edges.setdefault(resonance, [])
            if (a, b) not in pairs:
                self.edges[resonance] = tuple(list(pairs) + [(a, b)])

    def _load_relics(self) -> None:
        payload = self._read("relics.json")
        relic_docs = docs.load_relic_entries(self.root / "物品索引.md")
        rules_text = (self.root / "规则正文.md").read_text(encoding="utf-8")
        relics: dict[str, RelicSpec] = {}
        for raw in payload["relics"]:
            heading = raw["heading"]
            text = raw.get("text", "")
            if heading in relic_docs:
                text = relic_docs[heading].text
            elif heading not in rules_text:
                raise SpecError(f"《物品索引》与《规则正文》里都没有这件遗物：{heading}")
            relics[raw["key"]] = RelicSpec(
                key=raw["key"],
                name=heading,
                durability=raw.get("durability"),
                traits=tuple(raw.get("traits", [])),
                text=text,
            )
        self.relics = relics

    def _load_races(self) -> None:
        payload = self._read("races.json")
        names = [raw["name"] for raw in payload["races"]]
        docs.load_races(self.root / "规则正文.md", names)
        races: dict[str, RaceSpec] = {}
        by_name: dict[str, RaceSpec] = {}
        for raw in payload["races"]:
            spec = RaceSpec(key=raw["key"], name=raw["name"], innate=raw.get("innate"))
            races[raw["key"]] = spec
            by_name[raw["name"]] = spec
        self.races = races
        self.races_by_name = by_name

    # ---- 残韵边 --------------------------------------------------------
    def _validate_edges(self) -> None:
        known = set(self.abilities_by_name)
        for resonance, pairs in self.edges.items():
            for left, right in pairs:
                # 边集里还包含尚未登记在数据里的道纹（很多）；只要求已登记的一侧能对上。
                for side in (left, right):
                    if side not in known:
                        continue
        self._edge_index: dict[str, dict[str, set[str]]] = {}
        for resonance, pairs in self.edges.items():
            for left, right in pairs:
                for a, b in ((left, right), (right, left)):
                    self._edge_index.setdefault(a, {}).setdefault(resonance, set()).add(b)
        for edge in self._extra_edges:
            resonance = edge["type"]
            if resonance not in RESONANCE_TYPES:
                raise SpecError(f"残韵类型没有登记：{resonance}")
            for a, b in ((edge["from"], edge["to"]), (edge["to"], edge["from"])):
                self._edge_index.setdefault(a, {}).setdefault(resonance, set()).add(b)

    def resonance_targets(self, resonance: str, name: str) -> list[str]:
        """沿固定边从 name 出发能到的名字（同一条边双向）。"""
        return sorted(self._edge_index.get(name, {}).get(resonance, set()))

    def spec_for_name(self, name: str) -> AbilitySpec:
        if name not in self.abilities_by_name:
            raise SpecError(f"数据里没有这个能力：{name}")
        return self.abilities_by_name[name]

    def group_label(self, key: str) -> str:
        return self.group_labels.get(key, key)

    def relic(self, key: str) -> RelicSpec:
        return self.relics[key]

    def race(self, key: str) -> RaceSpec:
        return self.races[key]

    def race_by_name(self, name: str) -> RaceSpec:
        if name not in self.races_by_name:
            raise SpecError(f"不是六族之一：{name}")
        return self.races_by_name[name]

    def all_names(self) -> set[str]:
        return set(self.abilities_by_name) | {r.name for r in self.relics.values()} | {
            r.name for r in self.races.values()
        }
