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

# Use the sim script bootstrap only for direct execution, not for `python -m`.
if __name__ == "__main__" and not __package__:
    import os as _os
    import sys as _sys

    _ROOT = _os.path.dirname(_os.path.abspath(__file__))
    while _ROOT != _os.path.dirname(_ROOT) and not _os.path.isdir(_os.path.join(_ROOT, "engine")):
        _ROOT = _os.path.dirname(_ROOT)
    if _ROOT not in _sys.path:
        _sys.path.insert(0, _ROOT)

from engine_v2.registry import DATA_DIR, LISTENER_ACTIONS, PRIMITIVE_OPS

FAMILIES = ("op", "action", "operation", "trait")


def op_references(ops: list[dict[str, Any]]) -> Iterator[tuple[str, str]]:
    for op in ops:
        yield "op", op["op"]
        yield from listener_references(op.get("listen", []))
        for phase in ("on_expire", "on_threshold"):
            yield from op_references(op.get(phase, []))
        if isinstance(clawback := op.get("clawback"), dict):
            yield from op_references(clawback.get("on_expire", []))


def listener_references(listeners: list[dict[str, Any]]) -> Iterator[tuple[str, str]]:
    for listener in listeners:
        for action in listener.get("do", []):
            yield "action", action["action"]
            if action["action"] == "run_ops":
                yield from op_references(action.get("ops", []))


def references(entry: dict[str, Any]) -> Iterator[tuple[str, str]]:
    """Scan executable declaration slots, not arbitrary payload or cost metadata."""
    yield from op_references(entry.get("ops", []))
    yield from op_references(entry.get("on_equip", []))
    yield from listener_references(entry.get("listen", []))
    for mode in entry.get("active", {}).values():
        yield from op_references(mode.get("ops", []))
    if (map_action := entry.get("map_action")) is not None:
        yield "operation", map_action["operation"]
    yield from (("trait", name) for name in entry.get("traits", []))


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
