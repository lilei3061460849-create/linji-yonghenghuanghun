# 层级：实现层
"""战斗界面契约（2026-12-09 攻击流程删除后的替代覆盖）。

旧文件锁定的逐击攻击状态机（declare/respond/auto、伤害预算、目标中途命零、
一次出手内优先权、应对窗口消耗品、必中锁被动行动）随攻击流程整体删除
（PR #154 引擎侧、PR #155 webapp 侧）。替代覆盖：

- 攻击 UI 入口不再存在：`_ui_attack_*` 服务端函数与 `/api/ui_attack_*`
  端点已移除，`prepare_attack` 不在引擎行动注册表里；
- 玩家侧伤害经统一行动菜单发动道纹（use_daowen，如【阴阳】/【杀伐】），
  出手预算=单次行动门禁（替代旧「伤害预算」）；
- B 方=推演怪物阶段面板：必须从 prepare 公布的道纹选项里点选，不替用户挑
  （非法道纹报错，替代旧响应顺序与资源预算门禁）；
- 受击消耗品走阵营中立 `auto_use_consumables`
  （tests/test_webapp_lab_faction.py 钉住归属）；
- 【必中】封锁回合外发动道纹的引擎口径见 tests/test_bizhong_daowen_paths.py。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from webapp import lab, server
from tests.setup_support import begin_round


@pytest.fixture
def duel(tmp_path, monkeypatch):
    monkeypatch.setenv("LINJI_CHARACTERS_FILE", str(tmp_path / "chars.json"))
    a = lab.save_sheet({"name": "甲", "mode": "free", "blood_limit": 90,
                         "mana_limit": 2,
                        "daowen": [], "relics": [], "consumables": []})
    b = lab.save_sheet({"name": "乙", "mode": "free", "blood_limit": 200,
                         "mana_limit": 2,
                        "daowen": [], "relics": [], "consumables": []})
    prepared = lab.duel({"a": {"id": a["id"]}, "b": {"id": b["id"]},
                         "manual_both": True, "seed": 4})
    engine = prepared["engine"]
    server.SESSION["engine"] = engine
    server.SESSION["log"] = []
    server.SESSION["last_world"] = None
    # 此夹具验证玩家侧行动菜单，不验证属性先手；明确使用 A 方优先权。
    assert begin_round(engine, action_executor=server._execute)["success"]
    return engine


def test_attack_ui_entry_points_are_removed(duel):
    """攻击 UI 的服务端入口已删除；prepare_attack 不在引擎行动表里。"""
    engine = duel
    for name in ("_ui_attack_prepare", "_ui_attack_declare", "_ui_attack_respond",
                 "_ui_attack_auto", "_ui_attack", "_attack_view"):
        assert not hasattr(server, name), f"{name} 应随攻击流程删除"

    prepared = server._execute("prepare_attack", {"actor_ref": "player:0"})
    assert prepared["success"] is False
    assert "未知行动类型" in prepared["error"]

    names = [a["action_type"] for a in server._snapshot(engine)["actions"]["actions"]]
    assert "prepare_attack" not in names
    assert "attack_declare_hit" not in names
    # 快照不再暴露逐击草稿
    assert "pending_attack" not in server._snapshot(engine)["battle"]


def test_player_battle_action_is_daowen_with_round_budget(duel):
    """玩家侧战斗行动=发动道纹；单次行动预算（替代旧「伤害预算」）。"""
    engine = duel
    player = engine.state.player
    actions = [a["action_type"]
               for a in server._snapshot(engine)["actions"]["actions"]]
    assert "use_daowen" in actions, actions

    first = server._execute("use_daowen", {"daowen_name": "杀伐", "x": 1,
                                           "target_ref": "enemy:0"})
    assert first["success"], first
    assert engine.state.enemies[0].current_hp < 200
    # 出手预算=本回合 1 次：第二次被引擎门禁挡住（不是提交错误）
    second = server._execute("use_daowen", {"daowen_name": "杀伐", "x": 1,
                                            "target_ref": "enemy:0"})
    assert second["success"] is False
    assert "乙" in second["error"]          # 单人排队：已轮到下一人
    # 行动耗尽 → 出手权交给队列中的下一人
    assert engine.state.turn_side == "opponent_side"


def test_manual_monster_panel_requires_a_prepare_option_daowen(duel):
    """B 方点选面板必须落在 prepare 公布的道纹选项里，不替用户挑。"""
    engine = duel
    server._execute("use_daowen", {"daowen_name": "杀伐", "x": 1,
                                   "target_ref": "enemy:0"})
    assert engine.state.turn_side == "opponent_side"

    prepared = server._ui_monster_prepare()
    assert prepared["success"], prepared
    options = prepared["result"]["actors"][0]["daowen_options"]
    assert options, "怪物侧应总有可用道纹（出厂自带）"
    available = {o["name"] for o in options}

    # 没点选道纹 → 报错并列出可选项（旧「不使用道纹=空组」路径已随攻击删除）
    missing = server._ui_monster_phase({"manual": True})
    assert missing["success"] is False
    assert "道纹" in missing["error"]

    # 非法道纹 → 同样报错让用户重选
    bad = server._ui_monster_phase({"manual": True, "daowen_name": "不存在的道纹"})
    assert bad["success"] is False
    assert "不存在的道纹" in bad["error"]

    # 合法点选【阴阳】→ 造成伤害并换回 A 方（召唤会拉出新单位、优先权留在 B 侧，
    # 故这里固定选直伤道纹）
    assert "阴阳" in available
    hp_before = engine.state.player.current_hp
    ok = server._ui_monster_phase({"manual": True, "daowen_name": "阴阳",
                                   "target_ref": "player:0", })
    assert ok["success"], ok
    assert engine.state.player.current_hp < hp_before
    # 双方各 1 出手均已用完：本回合进入回终
    assert engine.state.combat_subphase == "await_round_end"
