# 层级：实现层
"""Count declarations once per formal entry, without promoting samples or metadata."""
import json
import subprocess
import sys
from pathlib import Path

AUDIT = Path(__file__).resolve().parents[1] / "sim" / "audits" / "v2_action_usage.py"


def write_json(path, payload):
    path.write_text(json.dumps(payload), encoding="utf-8")


def report(path):
    return subprocess.run(
        [sys.executable, str(AUDIT), "--data-dir", str(path)], cwd=path,
        capture_output=True, encoding="utf-8", check=True,
    ).stdout


def test_scan_inventory_separates_domains_and_samples(tmp_path):
    shared = {"key": "sample_key", "ops": [{"op": "add_resource"}, {"op": "add_resource"}]}
    write_json(tmp_path / "abilities.json", {"entries": [shared]})
    write_json(tmp_path / "relics.json", {"relics": [{**shared, "heading": "Item"}]})
    samples = tmp_path / "samples"
    samples.mkdir()
    write_json(samples / "example.json", {"entry": {**shared, "name": "Example"}})

    assert "  add_resource: 2 Item、sample_key; 样品：Example" in report(tmp_path).splitlines()


def test_scan_nested_execution_slots_excludes_non_actions(tmp_path):
    status = {
        "op": "add_status",
        "payload": {"op": "not_an_op", "action": "not_an_action"},
        "on_threshold": [{"op": "add_mutation"}],
        "listen": [{"do": [{"action": "run_ops", "ops": [
            {"op": "gain_hp", "clawback": {"on_expire": [{"op": "lose_hp_direct"}]}},
        ]}]}],
        "on_expire": [{"op": "return_ability"}],
    }
    write_json(tmp_path / "relics.json", {"relics": [{
        "key": "slots", "heading": "Slots", "active": {"use": {"ops": [status]}},
        "on_equip": [{"op": "follow_value"}], "map_action": {"operation": "spawn_lookalikes"},
        "traits": ["item_trait"], "cost": [{"trait": "reference_not_definition"}],
    }]})
    output = report(tmp_path)
    found = {line.split(":", 1)[0].strip() for line in output.splitlines() if ": 1 Slots;" in line}
    assert found == {"add_status", "add_mutation", "gain_hp", "lose_hp_direct", "return_ability",
                     "follow_value", "run_ops", "spawn_lookalikes", "item_trait"}
    assert all(name not in output for name in ("not_an_op", "not_an_action", "reference_not_definition"))
