# 层级：规则层
"""事件拒绝选项 → 残韵核心耐久+1（DM 裁定 2026-09-10，用户：「用其他道纹解决」）。

口径：真拒绝（_is_reject_option_text：含 REJECT_OPTION_KEYWORDS 或「拒绝：」前缀）
且结算成功 → 残韵核心耐久+1（封顶3）。三种残韵合并后不再随机类型。
带代价的「拒绝改造」类选项不算拒绝。
"""
import tempfile

import pytest

from engine.api import GameEngine
from tests.setup_support import finish_initial_daowen


def _engine(seed=5, region="扭曲都市"):
    e = GameEngine(db_path=tempfile.mktemp(suffix=".db"), rng_seed=seed)
    e.execute_action("setup_attributes", {
        "name": "甲", "blood_points": 7,  "mana_points": 10})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    setup = e.execute_action("setup_choose_region", {"region": region})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": setup["result"]["relic_choices"][0]})
    return e


def _stage_event(e, options):
    e.event_pool.events["测试事件"] = {
        "name": "测试事件", "region": "扭曲都市", "desc": "测试",
        "options": [{"id": i + 1, "text": t} for i, t in enumerate(options)],
    }
    e.event_pool.current = "测试事件"


def test_reject_grants_core_durability():
    e = _engine()
    e.state.resonance_core = 1
    _stage_event(e, ["拒绝：什么都不要"])
    r = e.execute_action("resolve_event", {"event": "测试事件", "option_id": 1})
    assert r.get("success")
    assert e.state.resonance_core == 2
    assert any("残韵核心耐久+1" in a for a in r["result"]["applied"])


def test_reject_grant_deterministic_per_seed():
    """同 seed 同选项 → 同一条奖励文案（合并后不含随机类型）。"""
    msgs = set()
    for _ in range(2):
        e = _engine(seed=77)
        e.state.resonance_core = 1
        _stage_event(e, ["拒绝：什么都不要"])
        r = e.execute_action("resolve_event", {"event": "测试事件", "option_id": 1})
        msgs.add(next(a for a in r["result"]["applied"] if "拒绝奖励" in a))
    assert len(msgs) == 1, f"同 seed 应得到同一文案：{msgs}"


def test_reject_reward_caps_at_three():
    """耐久封顶3：已满时拒绝奖励不溢出。"""
    e = _engine()
    e.state.resonance_core = 3
    _stage_event(e, ["拒绝：什么都不要"])
    r = e.execute_action("resolve_event", {"event": "测试事件", "option_id": 1})
    assert r.get("success")
    assert e.state.resonance_core == 3


def test_region_events_share_the_same_reject_reward_rule():
    """罪孽都市与龙心谷的专属事件也必须走全局拒绝→残韵核心耐久+1规则。"""
    cases = (
        ("罪孽都市", "地下角斗场", 3),  # 拒绝下注：无事发生
        ("龙心谷", "断桥余烬", 3),      # 绕桥而行：无事发生
    )
    for region, event_name, option_id in cases:
        e = _engine(seed=17, region=region)
        e.event_pool.current = event_name
        e.state.resonance_core = 1
        r = e.execute_action("resolve_event", {
            "event": event_name, "option_id": option_id,
        })
        assert r.get("success"), (region, event_name, r)
        assert e.state.resonance_core == 2, (region, event_name, r)
        assert any("拒绝奖励" in a for a in r["result"]["applied"])


def test_costly_decline_is_not_reject():
    """「拒绝改造」等带代价选项不算拒绝 → 不授予残韵核心耐久。"""
    e = _engine()
    player = e.state.player
    blood_before, hp_before = player.blood_limit, player.current_hp
    before = e.state.resonance_core
    _stage_event(e, ["拒绝改造自己：血限+6，失去1精力"])
    r = e.execute_action("resolve_event", {"event": "测试事件", "option_id": 1})
    assert r.get("success")
    assert (player.blood_limit, player.current_hp) == (blood_before + 6, hp_before + 6)
    assert e.state.resonance_core == before, "带代价选项不得触发拒绝奖励"
    assert not any("拒绝奖励" in a for a in r["result"]["applied"])
