"""C6 痴迷排他：定型瞬间丢弃其他遗物（偏执保留）、锁定拦截一切获取、
失去持有解除、回归重放丢弃＋锁、被丢弃遗物落地为世界遗物地点。

裁定（2026-12-24）：统一触发（定型/获得/回归/豪夺转移进入持有栏均触发）、
丢弃落地可拾、锁定期一切拦截无例外（含第二件痴迷与偏执遗物获取）。
"""
from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import (
    Entity,
    GameState,
    Relic,
    resonance_core_relic,
    set_relic_personality,
    settle_suspicion_battles,
)


def _state_and_player():
    st = GameState(phase="in_combat", combat_subphase="player_actions")
    p = Entity("玩家", "轮回者", blood_limit=100, current_hp=80,
               mana_limit=50, current_mana=10)
    st.player = p
    st.enemies = []
    st.consumables = []
    st._test_combat = CombatEngine(st, DiceEngine(seed=11))
    st.link_entity(p)
    return st, p


def _names(st):
    return [r.name for r in st.relics]


def test_suspicion_settles_after_one_battle_only():
    """2026-12-27 裁定：【猜疑】只计 1 场就定型，不再拖 5 场。"""
    from engine.models import SUSPICION_BATTLES_TO_SETTLE
    assert SUSPICION_BATTLES_TO_SETTLE == 1
    st, p = _state_and_player()
    fresh = Relic("新获得遗物", "效果")
    fresh.personality = "猜疑"
    st.relics.append(fresh)
    logs = settle_suspicion_battles(st, lambda relic, holder: "恐惧")
    assert fresh.personality == "恐惧"
    assert logs and logs[0]["personality"] == "恐惧"


def test_suspicion_awakening_to_obsession_discards_others_keeps_paranoid_and_core():
    st, p = _state_and_player()
    core = resonance_core_relic()
    awakening = Relic("待定型遗物", "效果")
    awakening.personality = "猜疑"
    awakening.personality_battles = 4
    ordinary = Relic("普通遗物", "效果")
    paranoid = Relic("偏执遗物", "效果", personality="偏执")
    paranoid.paranoia_owner_id = p.runtime_id
    st.relics.extend([core, awakening, ordinary, paranoid])

    logs = settle_suspicion_battles(st, lambda relic, holder: "痴迷")

    assert awakening.personality == "痴迷"
    assert _names(st) == ["残韵核心", "待定型遗物", "偏执遗物"]
    assert logs and logs[0]["discarded_relics"] == ["普通遗物"]
    # 无世界上下文：flush 只清空待落地队列、不报错，丢弃已移出持有栏
    assert st.flush_pending_obsession_discards() == 0
    assert ordinary not in st.relics


def test_locked_acquisition_blocked_including_second_obsession_and_released_on_loss():
    st, p = _state_and_player()
    obsession = Relic("痴迷遗物", "效果", personality="痴迷")
    st.relics.append(obsession)
    assert st.relic_acquisition_locked(p) is True

    # 普通遗物：归口兜底拦截并按身份回滚
    ordinary = Relic("普通遗物", "效果")
    st.relics.append(ordinary)
    assert st.note_relic_gained(ordinary, holder=p) is False
    assert ordinary not in st.relics

    # 第二件痴迷同样拦截
    second = Relic("第二痴迷", "效果", personality="痴迷")
    st.relics.append(second)
    assert st.note_relic_gained(second, holder=p) is False
    assert second not in st.relics
    assert st.relic_acquisition_locked(p) is True

    # 失去持有即解除（派生排他）
    st.discard_held_relic(p, obsession)
    assert st.relic_acquisition_locked(p) is False
    gained = Relic("解锁后遗物", "效果")
    st.relics.append(gained)
    assert st.note_relic_gained(gained, holder=p) is True
    assert gained in st.relics and gained.personality == "猜疑"


def test_gaining_obsession_relic_discards_others_keeps_paranoid_and_core():
    st, p = _state_and_player()
    core = resonance_core_relic()
    ordinary = Relic("普通遗物", "效果")
    paranoid = Relic("偏执遗物", "效果", personality="偏执")
    paranoid.paranoia_owner_id = p.runtime_id
    st.relics.extend([core, ordinary, paranoid])

    obsession = Relic("新痴迷", "效果", personality="痴迷")
    st.relics.append(obsession)
    assert st.note_relic_gained(obsession, holder=p) is True

    assert _names(st) == ["残韵核心", "偏执遗物", "新痴迷"]
    assert st.relic_acquisition_locked(p) is True


def test_set_personality_to_obsession_triggers_exclusivity():
    st, p = _state_and_player()
    target = Relic("将痴迷遗物", "效果")
    ordinary = Relic("普通遗物", "效果")
    st.relics.extend([target, ordinary])
    set_relic_personality(target, "痴迷", holder=p, state=st)
    assert _names(st) == ["将痴迷遗物"]


def _world_engine(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "obsession.db"),
                        save_dir=str(tmp_path), rng_seed=19)
    engine.state.player = Entity("P", "轮回者", blood_limit=30, current_hp=30)
    engine.state.phase = "pre_battle"
    assert engine.execute_action("world_initialize", {"width": 7, "height": 7})["success"]
    return engine


def _give(engine, name, personality=""):
    relic = Relic(name=name, effect="测试效果", personality=personality)
    engine.state.relics.append(relic)
    engine.state.note_relic_gained(relic, initial=True, holder=engine.state.player)
    return relic


def test_obsession_pickup_replay_discards_meanwhile_gained_and_lands_it(tmp_path):
    """回归重放：痴迷遗物被重新拾取时，失去持有期间新得的遗物被丢弃并落地。"""
    engine = _world_engine(tmp_path)
    _give(engine, "痴迷遗物", personality="痴迷")

    # 丢弃痴迷遗物（解除锁定）后获得另一件遗物
    result = engine.execute_action("discard_relic", {"name": "痴迷遗物"})
    assert result["success"], result
    assert engine.state.relic_acquisition_locked(engine.state.player) is False
    _give(engine, "中途遗物")

    # 世界推进：站在原地重新拾取痴迷遗物 → 重放丢弃＋锁
    assert engine.execute_action("world_wait", {"turns": 1})["success"]
    held = engine.state.relics
    assert any(r.name == "痴迷遗物" and r.personality == "痴迷" for r in held)
    assert all(r.name != "中途遗物" for r in held), "回归重放应丢弃期间新得遗物"
    assert engine.state.relic_acquisition_locked(engine.state.player) is True

    # 被丢弃的中途遗物已落地为世界遗物地点（可再拾取）
    locations = engine.state.world_state["map"]["locations"]
    landed = [loc for loc in locations.values()
              if loc.get("kind") == "relic" and loc.get("relic_name") == "中途遗物"]
    assert landed and landed[0].get("active") is True


def test_choose_discovered_blocked_while_locked_and_allowed_after_loss(tmp_path):
    engine = _world_engine(tmp_path)
    player = engine.state.player
    obsession = _give(engine, "痴迷遗物", personality="痴迷")
    engine.state.relics_pool = [Relic(name="候选遗物", effect="效果")]
    engine.state.pending_relic_choices = ["候选遗物"]
    engine.state.pending_relic_source = ""

    result = engine.execute_action(
        "choose_discovered_relic", {"relic_name": "候选遗物"})
    assert result["success"] is False and "痴迷" in result["error"]
    assert engine.state.pending_relic_choices == ["候选遗物"], "拦截时选择不消耗"
    assert all(r.name != "候选遗物" for r in engine.state.relics)

    engine.state.discard_held_relic(player, obsession)
    engine.state.pending_relic_choices = ["候选遗物"]
    result = engine.execute_action(
        "choose_discovered_relic", {"relic_name": "候选遗物"})
    assert result["success"], result
    assert any(r.name == "候选遗物" for r in engine.state.relics)


def test_haoduo_steal_obsession_exclusivity_and_return_replay():
    st, p = _state_and_player()
    cb = st._test_combat

    victim_obsession = Relic("痴迷遗物", "效果", personality="痴迷")
    victim_other = Relic("受害者普通遗物", "效果")
    st.relics.extend([victim_obsession, victim_other])

    thief = Entity("豪夺者", "轮回者", blood_limit=100, current_hp=100)
    thief_other = Relic("夺取者普通遗物", "效果")
    thief_paranoid = Relic("夺取者偏执遗物", "效果", personality="偏执")
    thief_paranoid.paranoia_owner_id = thief.runtime_id
    thief.relics.extend([thief_other, thief_paranoid])

    assert cb._steal_one_relic(thief, p, 2, relic_name="痴迷遗物") == "痴迷遗物"
    # 夺取方：痴迷入栏即排他——普通遗物被丢弃、偏执保留
    assert [r.name for r in thief.relics] == ["夺取者偏执遗物", "痴迷遗物"]
    # 受害方失去持有即解除锁定
    assert st.relic_acquisition_locked(p) is False
    assert victim_obsession not in st.relics

    # 被夺期间受害方新得遗物；锁定期间再次豪夺普通遗物被拦截
    meanwhile = Relic("期间新得", "效果")
    st.relics.append(meanwhile)
    assert st.note_relic_gained(meanwhile, holder=p) is True
    assert cb._steal_one_relic(p, thief, 1, relic_name="夺取者偏执遗物") == ""  # 偏执不可夺
    assert cb._steal_one_relic(thief, p, 1, relic_name="期间新得") == ""  # 夺取方锁定

    # 到期归还：回归重放——受害方期间新得与原有普通遗物均被丢弃，重新锁定
    info = thief.stolen_relics.pop("痴迷遗物")
    returned = cb._return_stolen_relic(thief, thief.relics, "痴迷遗物", info)
    assert returned == "痴迷遗物"
    assert _names(st) == ["痴迷遗物"], _names(st)
    assert st.relic_acquisition_locked(p) is True
    assert all(r.name != "痴迷遗物" for r in thief.relics)
