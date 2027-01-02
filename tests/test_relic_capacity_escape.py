# 层级：规则层
"""遗物发现/替换/放弃：强制发现仍需选择，但不再受启用槽上限约束。

2026-12-10：启用槽上限/免费配装删除。遗物默认启用，状态由明灭负责。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine                                    # noqa: E402
from engine.models import Entity, Relic, RESONANCE_CORE_NAME        # noqa: E402
from tests.setup_support import finish_initial_daowen                # noqa: E402


def _game_relic_names(engine) -> set:
    """本文件只关心"游戏遗物"的发现/替换/放弃；残韵库存件不参与计数。"""
    return {r.name for r in engine.state.relics
            if not r.name.startswith("残韵·") and r.name != RESONANCE_CORE_NAME}


def _engine_at_capacity():
    """构造「已有遗物 + 有强制遗物发现待选」的现场（不再有启用槽上限）。"""
    e = GameEngine(db_path="/tmp/linji_tests/relic_escape.db", rng_seed=7)
    e.execute_action("setup_attributes",
                     {"name": "贾凡", "blood_points": 11, 
                      "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    setup = e.execute_action("setup_choose_region", {"region": "龙心谷"})
    first = setup["result"]["relic_choices"][0]
    e.execute_action("choose_discovered_relic", {"relic_name": first})

    # 页满不再影响遗物获得（遗物不占页）。
    from tests.test_load_capacity import _grant
    e.state.player.dao_wen.clear()
    for i in range(9):
        _grant(e.state.player, f"占页{i}")
    e.state.player.blood_limit = 30
    assert len(_game_relic_names(e)) == 1

    # 造一次「必须选1件」的强制发现（局外阶段，故不豁免）
    e.state.phase = "pre_battle"
    pool = e.state.relics_pool
    fresh = [r.name for r in pool
             if r.name not in {x.name for x in e.state.relics}][:2]
    assert len(fresh) == 2, "测试前置：遗物池里至少要有 2 件未持有的"
    e.state.pending_relic_choices = list(fresh)
    e.state.pending_relic_source = "测试强制发现"
    return e, first, fresh


# ---------- 正常路径 ----------


def test_relic_discovery_never_hits_a_page_deadlock():
    """待选门禁仍在（必须先选），但选择本身永不被页数/启用槽拒绝。"""
    e, held, fresh = _engine_at_capacity()

    blocked = e.execute_action("battle_start", {})
    assert blocked["success"] is False
    assert "必须先从发现候选中选择1件遗物" in blocked["error"]

    pick = e.execute_action("choose_discovered_relic", {"relic_name": fresh[0]})
    assert pick["success"] is True, pick
    owned = _game_relic_names(e)
    assert owned == {held, fresh[0]}, "奖励必须真的到手"
    # 2026-12-10：无启用槽上限，新遗物默认启用。
    assert {r.name for r in e.state.relics
            if r.enabled and not r.name.startswith("残韵·") and r.name != RESONANCE_CORE_NAME} == {held, fresh[0]}
    assert e.state.pending_relic_choices == []


def test_discard_clears_pending_and_lets_the_game_proceed():
    """脱困出口一：放弃本次发现——不取遗物，待选列表清空。"""
    e, _, fresh = _engine_at_capacity()
    owned_before = {r.name for r in e.state.relics}

    r = e.execute_action("discard_discovered_relic", {})

    assert r["success"] is True, r
    assert sorted(r["result"]["discarded_choices"]) == sorted(fresh)
    assert e.state.pending_relic_choices == [], "待选列表必须被清空"
    assert {x.name for x in e.state.relics} == owned_before, "放弃不得改动持有"

    # 门禁不再拦：battle_start 的报错换成别的（不再是那条强制选择）
    after = e.execute_action("battle_start", {})
    assert "必须先从发现候选中选择1件遗物" not in after.get("error", "")


def test_replace_swaps_one_for_one():
    """脱困出口二：替换——总数不变。"""
    e, held, fresh = _engine_at_capacity()

    r = e.execute_action("choose_discovered_relic",
                         {"relic_name": fresh[0], "replace": held})

    assert r["success"] is True, r
    assert r["result"]["replaced"] == held
    owned = _game_relic_names(e)
    assert fresh[0] in owned and held not in owned, owned
    assert len(owned) == 1, "替换后总种数不变"
    assert e.state.pending_relic_choices == [], "选择完成后待选列表应清空"


# ---------- 边界条件 ----------


def test_replace_still_works_when_there_is_spare_quota():
    """有余量时也允许替换（通用能力）。"""
    e, held, fresh = _engine_at_capacity()
    e.state.player.dao_wen.pop("占页0")  # 释放一页，不通过加血限扩容。
    r = e.execute_action("choose_discovered_relic",
                         {"relic_name": fresh[0], "replace": held})
    assert r["success"] is True
    assert _game_relic_names(e) == {fresh[0]}


def test_discard_without_pending_is_rejected():
    """没有待选发现时，放弃是无效动作。"""
    e, _, _ = _engine_at_capacity()
    e.state.pending_relic_choices = []
    r = e.execute_action("discard_discovered_relic", {})
    assert r["success"] is False
    assert "没有待选择的遗物发现" in r["error"]


# ---------- 错误输入 ----------


def test_replace_with_unowned_relic_is_rejected_and_changes_nothing():
    """replace 指向未持有的遗物：拒绝，且不得动任何持有物。"""
    e, held, fresh = _engine_at_capacity()
    before = {x.name for x in e.state.relics}

    r = e.execute_action("choose_discovered_relic",
                         {"relic_name": fresh[0], "replace": "根本不存在"})

    assert r["success"] is False
    assert "未持有" in r["error"]
    assert {x.name for x in e.state.relics} == before, "拒绝时不得半改状态"
    assert e.state.pending_relic_choices == fresh, "拒绝时待选列表必须保留"
