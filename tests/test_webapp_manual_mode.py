# 层级：实现层
"""推演模式（`manual_both`）：演武场双方都由用户操作，B 方回合不调用 AI。

用户口径（2026-11-09）：「演武场本身就是方便推演测试的模式，让 AI 自动打
影响我测试」——所以 A 方出手后引擎把优先权交给 B 方，B 方的这一次真实行动
由界面上点选目标与道纹，结算后自动换回 A 方。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from webapp import lab, server
from tests.setup_support import begin_round, hand_priority_to_player


@pytest.fixture
def roster_file(tmp_path, monkeypatch):
    path = tmp_path / "player_characters.json"
    monkeypatch.setenv("LINJI_CHARACTERS_FILE", str(path))
    return path


def _sheet(name, **overrides):
    sheet = {
        "name": name, "mode": "rule", "blood_points": 15,
        "mana_points": 4, "daowen": ["杀伐"],
        "relics": [], "consumables": [], "resonance": "转换",
        "attribute_points": 20, "energy": 3,
    }
    sheet.update(overrides)
    return sheet


def _install_duel(roster_file, manual_both=True, **b_overrides):
    a = lab.save_sheet(_sheet("甲"))
    # B 方低 1 档法限（甲4点→法限2，乙2点→法限1）：先手按
    # 「法限→血限→当前生命」确定性判给 A 方。
    # （现口径：演武场不入副本，开局随机序列与旧版不同——原来这里靠
    #  seed 撞平局随机，先手会随引擎随机源位移而翻转，本就不该依赖。）
    b = lab.save_sheet(_sheet("乙", mana_points=2, **b_overrides))
    payload = {"a": {"id": a["id"]}, "b": {"id": b["id"]},
               "region": "罪孽都市", "width": 11, "height": 11, "seed": 9}
    if manual_both is not None:
        payload["manual_both"] = manual_both
    prepared = lab.duel(payload)
    hand_priority_to_player(prepared["engine"])
    server.SESSION["engine"] = prepared["engine"]
    server.SESSION["log"] = []
    server.SESSION["last_world"] = None
    return prepared["engine"], prepared


def _battle(engine):
    return server._battle_view(engine)


def _player_acts(engine):
    """A 方按现行规则行动一次（发动道纹），交出优先权给 B 方。

    2026-12-09 攻击流程删除后，玩家侧直伤经 use_daowen 发动【阴阳】/【杀伐】。
    """
    assert begin_round(engine, action_executor=server._execute)["success"]
    result = server._execute("use_daowen", {"daowen_name": "杀伐", "x": 1,
                                            "target_ref": "enemy:0"})
    assert result["success"], result
    return result


def test_duel_manual_flag_is_exposed_to_the_battle_view(roster_file):
    engine, prepared = _install_duel(roster_file)
    assert engine.state.event_modifiers["lab_manual_both"] is True
    assert any("推演模式" in note for note in prepared["notes"])

    snapshot = server._snapshot(engine)
    assert snapshot["manual_both"] is True
    assert snapshot["battle"]["manual_both"] is True
    # 战斗员面板带上「还剩几次出手」，推演时一眼看清谁还能动。
    assert all("actions_left" in c and "action_budget" in c
               for c in snapshot["battle"]["combatants"])


def test_duel_without_the_flag_keeps_the_ai_flow(roster_file):
    engine, _ = _install_duel(roster_file, manual_both=None)
    assert engine.state.event_modifiers.get("lab_manual_both") is False
    assert server._snapshot(engine)["manual_both"] is False


def test_turn_flips_after_each_side_acts(roster_file):
    engine, _ = _install_duel(roster_file)
    assert _battle(engine)["turn_side"] == "player_side"

    _player_acts(engine)
    assert _battle(engine)["turn_side"] == "opponent_side"

    prepared = server._ui_monster_prepare()
    assert prepared["success"], prepared
    actors = prepared["result"]["actors"]
    assert [a["actor_ref"] for a in actors] == ["enemy:0"]
    # 2026-12-09：怪物侧行动=发动道纹，prepare 公布道纹选项与目标
    assert actors[0]["daowen_options"]
    assert any(option["target_options"] for option in actors[0]["daowen_options"])

    player = engine.state.player
    hp_before = player.current_hp
    result = server._ui_monster_phase({
        "manual": True, "daowen_name": "阴阳",
        "target_ref": "player:0", })
    assert result["success"], result
    assert player.current_hp < hp_before
    # 单人排队：双方各 1 出手均已用完，本回合进入回终。
    assert engine.state.combat_subphase == "await_round_end"


def test_manual_mode_never_calls_the_ai_choice_builder(roster_file, monkeypatch):
    engine, _ = _install_duel(roster_file)
    _player_acts(engine)

    def boom(*args, **kwargs):
        raise AssertionError("推演模式不应调用 AI 的 _monster_choices")

    monkeypatch.setattr(server, "_monster_choices", boom)
    assert server._ui_monster_prepare()["success"]
    result = server._ui_monster_phase({"manual": True, "daowen_name": "阴阳",
                                       "target_ref": "player:0"})
    assert result["success"], result


def test_invalid_daowen_is_a_user_error_and_side_can_be_ended(roster_file):
    engine, _ = _install_duel(roster_file)
    _player_acts(engine)

    prepared = server._ui_monster_prepare()
    assert prepared["success"]
    # 不在 prepare 选项里的道纹：报错让用户重选，不替他挑。
    bad = server._ui_monster_phase({"manual": True, "daowen_name": "不存在的道纹"})
    assert bad["success"] is False
    assert "不存在的道纹" in bad["error"]

    # 「结束 B 方回合」走引擎的 skip（不消耗出手，优先权回到 A 方）；
    # 即使刚点过「准备 B 方行动」留下 pending，也要能结束，而不是卡死。
    skip = server._ui_end_side({"actor_ref": "enemy:0"})
    assert skip["success"], skip
    assert engine.state.pending_monster_phase == {}
    assert engine.state.combat_subphase == "await_round_end"


def test_pending_monster_phase_keeps_standard_actions_shape(roster_file):
    """B 方「准备行动」后引擎必须仍返回标准 actions 数组（2026-11-10 用户报障）。

    旧形状（顶层 action_type、没有 actions 键）让统一行动菜单读到空列表，
    界面显示「引擎当前没有可选战斗行动」；这里钉住：pending 期间
    avail=[resolve_monster_phase, skip]，且 B 方仍能结束回合（先清 pending）。"""
    engine, _ = _install_duel(roster_file)
    # A 先打一手，交出优先权（_player_acts 自带 round_start）
    _player_acts(engine)
    assert _battle(engine)["turn_side"] == "opponent_side"

    # B 准备行动：留下 pending
    assert server._ui_monster_prepare()["success"]
    actions = server._snapshot(engine)["actions"]["actions"]
    names = [a["action_type"] for a in actions]
    assert "resolve_monster_phase" in names, names
    assert "skip" in names, "pending 期间 B 方仍要能看到「结束回合」"

    # B 改主意：结束回合（先清 pending 再 skip，不卡死）
    ended = server._ui_end_side({"actor_ref": "enemy:0"})
    assert ended["success"], ended
