"""M2：通用丢弃遗物——不占出手、落地可拾取、偏执落地仍只认原主。

丢弃痴迷遗物＝解除排他：排他（锁定遗物栏）由持有栏中的痴迷遗物派生，
丢弃即移除该遗物，派生排他随之解除（本测断言丢弃后不再持有痴迷遗物）。
"""
from engine.api import GameEngine
from engine.models import Entity, Relic, can_operate_relic


def _world_engine(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "discard.db"),
                        save_dir=str(tmp_path), rng_seed=19)
    engine.state.player = Entity("P", "轮回者", blood_limit=30, current_hp=30)
    engine.state.phase = "pre_battle"
    assert engine.execute_action("world_initialize", {"width": 7, "height": 7})["success"]
    return engine


def _give_relic(engine, name="测试遗物", personality="", **kw):
    relic = Relic(name=name, effect="测试效果", **kw)
    if personality:
        relic.personality = personality
    engine.state.relics.append(relic)
    engine.state.note_relic_gained(relic, initial=True, holder=engine.state.player)
    return relic


def test_discard_lands_relic_and_player_can_pick_it_back(tmp_path):
    engine = _world_engine(tmp_path)
    player = engine.state.player
    _give_relic(engine)
    status = engine.execute_action("world_status")
    self_pos = status["result"]["self"]["position"]

    result = engine.execute_action("discard_relic", {"name": "测试遗物"})
    assert result["success"], result
    assert all(r.name != "测试遗物" for r in engine.state.relics), "丢弃后应移出持有栏"
    assert result["result"]["landed_position"] == self_pos, "应落在持有者所在格"

    locations = engine.state.world_state["map"]["locations"]
    landed = [loc for loc in locations.values()
              if loc.get("kind") == "relic" and loc.get("relic_name") == "测试遗物"]
    assert len(landed) == 1 and landed[0]["active"] is True

    # 世界推进后站在原地即可重新拾取（拾取在时间推进时结算）
    assert engine.execute_action("world_wait", {"turns": 1})["success"]
    assert any(r.name == "测试遗物" for r in engine.state.relics), "落地遗物应可被重新拾取"


def test_discard_paranoia_relic_keeps_owner_binding_after_pickup(tmp_path):
    engine = _world_engine(tmp_path)
    player = engine.state.player
    relic = _give_relic(engine, name="偏执遗物", personality="偏执")
    owner_id = player.runtime_id
    relic.paranoia_owner_id = owner_id

    result = engine.execute_action("discard_relic", {"name": "偏执遗物"})
    assert result["success"], result
    assert engine.execute_action("world_wait", {"turns": 1})["success"]

    back = next(r for r in engine.state.relics if r.name == "偏执遗物")
    assert back.personality == "偏执"
    assert back.paranoia_owner_id == owner_id, "偏执绑定应随落地保留，只认原主"
    other = Entity("外人", "朋友", blood_limit=10, current_hp=10)
    assert can_operate_relic(back, other, player) is False
    assert can_operate_relic(back, player, player) is True


def test_discard_without_world_just_removes_relic(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "noworld.db"),
                        save_dir=str(tmp_path), rng_seed=3)
    engine.state.player = Entity("P", "轮回者", blood_limit=30, current_hp=30)
    _give_relic(engine)
    result = engine.execute_action("discard_relic", {"name": "测试遗物"})
    assert result["success"], result
    assert "landed_position" not in result["result"]
    assert all(r.name != "测试遗物" for r in engine.state.relics)


def test_discard_obsession_relic_releases_holding(tmp_path):
    engine = _world_engine(tmp_path)
    _give_relic(engine, name="痴迷遗物", personality="痴迷")
    result = engine.execute_action("discard_relic", {"name": "痴迷遗物"})
    assert result["success"], result
    assert all(getattr(r, "personality", "") != "痴迷" for r in engine.state.relics), \
        "丢弃痴迷遗物后持有栏不再有痴迷遗物，派生排他随之解除"
    locations = engine.state.world_state["map"]["locations"]
    landed = [loc for loc in locations.values() if loc.get("relic_name") == "痴迷遗物"]
    assert landed and landed[0].get("relic_personality") == "痴迷"
