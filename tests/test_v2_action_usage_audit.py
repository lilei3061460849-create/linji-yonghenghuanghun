"""Count declarations once per formal entry, without promoting samples or metadata."""
import json

from sim.audits.v2_action_usage import inventory, references


def test_scan_inventory_separates_domains_and_samples(tmp_path):
    shared = {"key": "sample_key", "ops": [{"op": "add_resource"}, {"op": "add_resource"}]}
    (tmp_path / "abilities.json").write_text(json.dumps({"entries": [shared]}))
    (tmp_path / "relics.json").write_text(json.dumps({"relics": [{**shared, "heading": "Item"}]}))
    samples = tmp_path / "samples"
    samples.mkdir()
    (samples / "example.json").write_text(json.dumps({"entry": {**shared, "name": "Example"}}))

    ref = "op", "add_resource"
    assert inventory(tmp_path) == {ref: {("ability", "sample_key"): "sample_key", ("relic", "sample_key"): "Item"}}
    assert inventory(tmp_path, samples=True) == {ref: {("ability", "sample_key"): "Example"}}


def test_scan_nested_execution_slots_excludes_non_actions():
    entry = {
        "active": {"use": {"ops": [
            {"op": "add_status", "payload": {"op": "not_an_op", "action": "not_an_action"},
             "on_threshold": [{"op": "add_mutation"}],
             "listen": [{"do": [{"action": "run_ops", "ops": [{"op": "gain_hp", "clawback": {
                 "on_expire": [{"op": "lose_hp_direct"}],
             }}]}]}],
             "on_expire": [{"op": "return_ability"}]},
        ]}},
        "on_equip": [{"op": "follow_value"}],
        "map_action": {"operation": "spawn_lookalikes"},
        "traits": ["item_trait"],
        "cost": [{"trait": "reference_not_definition"}],
    }
    assert set(references(entry)) == {
        ("op", "add_status"), ("op", "add_mutation"), ("op", "gain_hp"),
        ("op", "lose_hp_direct"), ("op", "return_ability"), ("op", "follow_value"),
        ("action", "run_ops"), ("operation", "spawn_lookalikes"), ("trait", "item_trait"),
    }
