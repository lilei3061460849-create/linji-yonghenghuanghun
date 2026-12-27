"""第三批§2：同时进场按先手。

同一回始窗口内多名实体同时进场（【穿梭】延迟回场 / 增援波次）时，
进场顺序按先手三项——[法限]→[血限]→当前生命，数值大者先（规则正文·战斗行动）；
三项全平则稳定保持原队列顺序。未到期的条目不进场、不受影响。
"""
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import Entity, GameState


def _combat():
    state = GameState(phase="in_combat", combat_subphase="player_actions", current_round=1)
    state.player = Entity("P", "轮回者", blood_limit=100, current_hp=100,
                          mana_limit=20, current_mana=20)
    return state, CombatEngine(state, DiceEngine(seed=1))


def _monster(name, mana_limit, blood_limit, current_hp=None):
    return Entity(name, "怪物", blood_limit=blood_limit,
                  current_hp=blood_limit if current_hp is None else current_hp,
                  mana_limit=mana_limit, current_mana=mana_limit)


def _queue_reentry(state, monster, return_round=2):
    state.delayed_monster_reentries.append({
        "monster": monster, "return_round": return_round, "delay_rounds": 1,
        "home": "enemies", "index": 0})


def test_seal_reentries_enter_in_priority_order():
    state, combat = _combat()
    low = _monster("甲后进", mana_limit=5, blood_limit=50)
    high_mana = _monster("乙先进", mana_limit=30, blood_limit=10)
    mid = _monster("丙居中", mana_limit=20, blood_limit=80)
    for m in (low, high_mana, mid):
        _queue_reentry(state, m)
    result = combat.round_start()
    entered = [e["entity"] for e in result["effects"] if e.get("type") == "seal_reentry"]
    assert entered == ["乙先进", "丙居中", "甲后进"]


def test_entry_priority_ties_fall_through_stats_then_stable():
    state, combat = _combat()
    # 法限同为20：血限大者先；再平则当前生命大者先；三项全平保持队列序。
    a = _monster("全平先队列", mana_limit=20, blood_limit=50, current_hp=50)
    b = _monster("血高", mana_limit=20, blood_limit=80, current_hp=10)
    c = _monster("命高", mana_limit=20, blood_limit=50, current_hp=49)
    d = _monster("全平后队列", mana_limit=20, blood_limit=50, current_hp=50)
    for m in (a, b, c, d):
        _queue_reentry(state, m)
    result = combat.round_start()
    entered = [e["entity"] for e in result["effects"] if e.get("type") == "seal_reentry"]
    assert entered == ["血高", "全平先队列", "全平后队列", "命高"]


def test_wave_reinforcements_enter_in_priority_order():
    state, combat = _combat()
    def _def(name, mana_limit, blood_limit):
        return {"name": name, "arrive_round": 2, "blood_limit": blood_limit,
                "mana_limit": mana_limit, "dao_wen": {}, "relics": []}
    state.monster_reinforcements = [
        _def("低先序", mana_limit=3, blood_limit=90),
        _def("高先序", mana_limit=40, blood_limit=10),
        _def("中先序", mana_limit=15, blood_limit=60),
    ]
    result = combat.round_start()
    spawned = [e["entity"] for e in result["effects"] if e.get("type") == "wave_spawn"]
    assert spawned == ["高先序", "中先序", "低先序"]
    assert [e.name for e in state.enemies] == ["高先序", "中先序", "低先序"]


def test_not_due_entries_do_not_enter():
    state, combat = _combat()
    due = _monster("到期", mana_limit=10, blood_limit=50)
    later = _monster("未到期", mana_limit=99, blood_limit=99)
    _queue_reentry(state, due, return_round=2)
    _queue_reentry(state, later, return_round=99)
    result = combat.round_start()
    entered = [e["entity"] for e in result["effects"] if e.get("type") == "seal_reentry"]
    assert entered == ["到期"]
    assert [e["monster"].name for e in state.delayed_monster_reentries] == ["未到期"]
