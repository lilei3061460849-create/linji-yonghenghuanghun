# 层级：实现层
"""Exercise the actual HTTP/resolver handshake, not just the chooser callback."""

import json
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from engine.ai_preview import ActionPreview
from engine.models import Spell
from sim.optional_actions import configure_live_settlement
from sim.win_only_ai import WinOnlyAI
from webapp import server as web


def _duel(*, player_holds=True, source_mana=1, manual_both=False):
    def sheet(name, *, source, faction="轮回者"):
        return {"mode": "free", "name": name, "blood_limit": 60, "faction": faction,
                "mana_limit": source_mana if source else 0, "daowen": ["杀伐"],
                "consumables": [] if source else ["万钧印"]}

    return {"seed": 9, "manual_both": manual_both, "direct": True,
            "a": sheet("甲", source=not player_holds),
            "b": sheet("乙", source=player_holds, faction="轮回者" if player_holds else "怪物")}


def _attack(ref="enemy:0"):
    return {"action": "use_daowen", "params": {"daowen_name": "阴阳", "x": 1,
                                                     "target_ref": ref, "hit_damages": [1]}}


def _panel(snapshot):
    a, b = snapshot["battle"]["combatants"]
    return a["hp"], b["hp"], a["actions_used"], b["actions_used"]


@pytest.fixture
def http_call(monkeypatch):
    monkeypatch.setattr(web, "SESSION", {"engine": None, "log": [], "last_world": None,
                                         "engine_shelf": {}, "settlement": None})
    with ThreadingHTTPServer(("127.0.0.1", 0), web.Handler) as server:
        def call(path, payload=None):
            request = Request(f"http://127.0.0.1:{server.server_port}{path}",
                              data=json.dumps(payload).encode() if payload is not None else None,
                              headers={"Content-Type": "application/json"})
            try:
                with urlopen(request, timeout=5) as res:
                    return res.status, json.load(res)
            except HTTPError as err:
                with err:
                    return err.code, json.load(err)

        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield call
        finally:
            # A failing assertion must not leave a fixture's live action sleeping.
            while web.SESSION["settlement"] is not None:
                _, snapshot = call("/api/snapshot")
                if prompt := snapshot.get("settlement_choice"):
                    call("/api/settlement_choice", {"id": prompt["id"], "answer": "decline"})
            server.shutdown()
            thread.join(timeout=5)


def _round(call, **kwargs):
    status, setup = call("/api/lab/duel", _duel(**kwargs))
    assert status == 200 and setup["success"], setup
    status, result = call("/api/action", {"action": "round_start", "params": {"relic_choices": {}}})
    assert status == 200 and result["success"], result
    return result["snapshot"]


@pytest.mark.parametrize("use", [True, False])
def test_web_keeps_the_same_real_turn_until_the_player_answers(http_call, use):
    initial = _round(http_call, manual_both=use)
    body = {"manual": True, "daowen_name": "阴阳", "target_ref": "player:0"} if use else {}
    status, response = http_call("/api/ui_monster_phase", body)
    assert status == 200 and response["success"] and "snapshot" not in response
    prompt = response["settlement_choice"]
    assert prompt["holder"] == "甲" and prompt["options"] == ["use", "decline"]
    assert (prompt["context"]["amount"], prompt["context"]["remaining_uses"]) == (1, 3)
    for route, payload in (("/api/action", {"action": "round_end"}), ("/api/battle/save", {}),
                           ("/api/battle/load", {}), ("/api/debug/state", None), ("/api/new", {})):
        assert http_call(route, payload)[0] == 409
    assert http_call("/api/settlement_choice", {"id": "stale", "answer": "use"})[0] == 409
    assert http_call("/api/settlement_choice", {"id": prompt["id"], "answer": "invalid"})[0] == 400
    status, paused = http_call("/api/snapshot")
    assert status == 200 and paused["settlement_choice"] == prompt
    assert _panel(paused) == _panel(initial) == (60, 60, 0, 0)
    assert paused["player"]["consumables"][0]["uses"] == 3
    answer = {"id": prompt["id"], "answer": "use" if use else "decline"}
    status, resolved = http_call("/api/settlement_choice", answer)
    assert status == 200 and resolved["success"], resolved
    snapshot = resolved["snapshot"]
    assert _panel(snapshot) == ((60, 59, 0, 1) if use else (59, 60, 0, 1))
    assert snapshot["player"]["consumables"][0]["uses"] == (2 if use else 3)
    assert http_call("/api/settlement_choice", answer)[0] == 409
    assert http_call("/api/snapshot")[1] == snapshot
    engine = web.SESSION["engine"]
    assert sum(entry["action"] == "resolve_monster_phase" for entry in engine._action_history) == 1
    assert engine.state.enemies[0].current_mana == 0  # One X=1 cost, not a replay.


def test_web_requires_a_fresh_answer_for_each_hit_in_one_action(http_call):
    _round(http_call, source_mana=2)
    _, opening = http_call("/api/ui_monster_phase", {})
    first = opening["settlement_choice"]
    status, continued = http_call("/api/settlement_choice", {"id": first["id"], "answer": "use"})
    assert status == 200 and "snapshot" not in continued
    second = continued["settlement_choice"]
    assert second["id"] != first["id"] and second["context"]["remaining_uses"] == 2
    assert http_call("/api/settlement_choice", {"id": first["id"], "answer": "use"})[0] == 409
    _, finished = http_call("/api/settlement_choice", {"id": second["id"], "answer": "decline"})
    assert finished["success"], finished
    assert _panel(finished["snapshot"]) == (58, 58, 0, 1)
    assert finished["snapshot"]["player"]["consumables"][0]["uses"] == 2


def test_lab_battle_start_spell_uses_the_same_resumable_settlement(http_call, monkeypatch):
    payload = _duel(manual_both=True)
    setup = web.lab.duel(payload)["engine"]
    source = setup.state.enemies[0]
    source.spells.append(Spell("开场试法", ["阴阳"], "战始", "发动阴阳X于任意目标", automatic=True))
    saved = {"player": setup._serialize_entity_full(source)}
    monkeypatch.setattr(web.lab, "_seal_snapshot_from_archive", lambda _id: saved)
    payload["b"] = {"kind": "seal", "archive_id": "fixture"}

    status, opening = http_call("/api/lab/duel", payload)
    assert status == 200 and opening["success"] and "snapshot" not in opening
    prompt = opening["settlement_choice"]
    assert web.SESSION["engine"] is None  # The replacement arena isn't published half opened.
    assert http_call("/api/lab/duel", payload)[0] == 409
    assert http_call("/api/snapshot")[1] == {"started": False, "log": [], "settlement_choice": prompt}

    status, resolved = http_call("/api/settlement_choice", {"id": prompt["id"], "answer": "use"})
    assert status == 200 and resolved["success"], resolved
    snapshot = resolved["snapshot"]
    assert _panel(snapshot)[:2] == (60, 59)
    assert snapshot["player"]["consumables"][0]["uses"] == 2
    assert snapshot["battle"]["round_started"] is False
    assert any("万钧印：已选择用" in note for note in resolved["notes"])
    assert sum(a["action"] == "battle_start" for a in web.SESSION["engine"]._action_history) == 1


def test_web_monster_holder_defaults_to_use_without_prompt(http_call):
    initial = _round(http_call, player_holds=False)
    assert initial["battle"]["turn_side"] == "player_side"
    status, result = http_call("/api/action", _attack())
    assert status == 200 and result["success"] and "settlement_choice" not in result, result
    assert _panel(result["snapshot"]) == (59, 60, 1, 0)
    monster, = web.SESSION["engine"].state.enemies
    assert monster.consumables[0].current_uses == 2


def test_simulator_uses_monster_policy_only_in_the_live_resolver():
    engine = web.lab.duel(_duel(player_holds=False))["engine"]
    configure_live_settlement(engine)
    assert engine.execute_action("round_start", {"relic_choices": {}})["success"]
    attack = _attack()["params"]
    assert ActionPreview(engine).preview("use_daowen", attack)["result"]["success"]
    with WinOnlyAI(engine)._swap_world():
        assert engine.execute_action("use_daowen", attack)["success"]
        assert engine.state.enemies[0].current_hp == 59
        assert engine.state.enemies[0].consumables[0].current_uses == 3
    holder, = engine.state.enemies
    assert (engine.state.player.current_hp, holder.current_hp, holder.consumables[0].current_uses) == (60, 60, 3)
    assert engine.execute_action("use_daowen", attack)["success"]
    assert (engine.state.player.current_hp, holder.current_hp, holder.consumables[0].current_uses) == (59, 60, 2)


def test_simulator_does_not_submit_a_player_reply():
    engine = web.lab.duel(_duel())["engine"]
    configure_live_settlement(engine)
    assert engine.execute_action("round_start", {"relic_choices": {}})["success"]
    prepared = engine.execute_action("prepare_monster_phase", {})["result"]
    assert engine.execute_action("resolve_monster_phase", {
        "token": prepared["token"], "choices": web._monster_choices(prepared["actors"]),
    })["success"]
    assert engine.state.player.current_hp == 59 and engine.state.consumables[0].current_uses == 3
