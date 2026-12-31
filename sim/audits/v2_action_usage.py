"""Inventory declarative v2 actions by distinct entry, not by occurrences.

Run with `python -m sim.audits.v2_action_usage [--data-dir PATH]`. This scans data,
not runtime-generated actions, fixtures installed from Python, or historical logs.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from engine_v2.registry import DATA_DIR, LISTENER_ACTIONS, PRIMITIVE_OPS

FAMILIES = ("op", "action", "operation", "trait")


def references(value: Any) -> Iterator[tuple[str, str]]:
    if isinstance(value, list):
        for child in value:
            yield from references(child)
    elif isinstance(value, dict):
        for field, child in value.items():
            if field in FAMILIES and field != "trait" and isinstance(child, str):
                yield field, child
            elif field == "traits":
                yield from (("trait", name) for name in child)
            else:
                yield from references(child)


def entries(path: Path) -> Iterator[tuple[str, dict]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    for field in ("entries", "entry", "relics"):
        rows = payload.get(field, [])
        for row in [rows] if isinstance(rows, dict) else rows:
            yield ("relic" if field == "relics" else "ability"), row


def inventory(data: Path, *, samples: bool = False) -> dict:
    users = defaultdict(dict)
    paths = (data / "samples").rglob("*.json") if samples else data.glob("*.json")
    for path in sorted(paths):
        for domain, entry in entries(path):
            name = entry.get("heading", entry.get("name", entry["key"]))
            for ref in references(entry):
                users[ref][domain, entry["key"]] = name
    return users


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    data = parser.parse_args().data_dir
    formal, samples = inventory(data), inventory(data, samples=True)
    all_refs = (formal.keys() | samples.keys() | {("op", op) for op in PRIMITIVE_OPS}
                | {("action", action) for action in LISTENER_ACTIONS})
    for family in FAMILIES:
        names = sorted(name for kind, name in all_refs if kind == family)
        counts = [len(formal.get((family, name), ())) for name in names]
        print(f"{family}: {counts.count(0)} unused, {counts.count(1)} single, {sum(n > 1 for n in counts)} shared")
        for name in names:
            key = family, name
            found = sorted(formal.get(key, {}).values())
            examples = sorted(samples.get(key, {}).values())
            print(f"  {name}: {len(found)} {'、'.join(found) or '—'}; 样品：{'、'.join(examples) or '—'}")


if __name__ == "__main__":
    main()
