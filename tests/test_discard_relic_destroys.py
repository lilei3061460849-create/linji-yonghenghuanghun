# 层级：规则层
"""通用丢弃遗物——不占出手、丢弃即销毁、偏执不可丢弃。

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


def test_discard_destroys_relic_and_nothing_lands(tmp_path):
    engine = _world_engine(tmp_path)
    _give_relic(engine)
    before = dict(engine.state.world_state["map"]["locations"])

    result = engine.execute_action("discard_relic", {"name": "测试遗物"})
    assert result["success"], result
    assert all(r.name != "测试遗物" for r in engine.state.relics), "丢弃后应移出持有栏"
    assert engine.state.world_state["map"]["locations"] == before, "丢弃即销毁，不生成世界地点"
    assert engine.execute_action("world_wait", {"turns": 1})["success"]
    assert all(r.name != "测试遗物" for r in engine.state.relics)


def test_paranoia_relic_cannot_be_discarded_even_by_its_bound_owner(tmp_path):
    """【偏执】＝无法丢弃：连绑定主人本人也丢不掉（2026-12-27 用户裁定）。"""
    engine = _world_engine(tmp_path)
    player = engine.state.player
    relic = _give_relic(engine, name="偏执遗物", personality="偏执")
    owner_id = player.runtime_id
    relic.paranoia_owner_id = owner_id

    result = engine.execute_action("discard_relic", {"name": "偏执遗物"})
    assert result["success"] is False
    assert "无法丢弃" in result["error"]
    assert any(r.name == "偏执遗物" for r in engine.state.relics), "偏执遗物必须仍在持有栏"
    assert relic.personality == "偏执"
    assert relic.paranoia_owner_id == owner_id, "偏执绑定不因丢弃被清空"
    other = Entity("外人", "朋友", blood_limit=10, current_hp=10)
    assert can_operate_relic(relic, other, player) is False
    assert can_operate_relic(relic, player, player) is True


def test_discard_locked_flag_survives_save_round_trip():
    """「不可丢弃」标记是遗物自己的字段，必须跟着 to_dict / 旧档重建一起活下来。"""
    from engine.models import _coerce_relic
    curse = Relic(name="血之诅咒", effect="[回终]支付生命20",
                  tags=["赤族"], personality="痴迷", discard_locked=True)
    payload = curse.to_dict()
    assert payload["discard_locked"] is True
    back = _coerce_relic(payload)
    assert back.discard_locked is True
    assert back.personality == "痴迷"
    # 普通遗物默认不带这个标记
    assert Relic(name="普通遗物", effect="效果").discard_locked is False


def test_discard_without_world_just_removes_relic(tmp_path):
    engine = GameEngine(db_path=str(tmp_path / "noworld.db"),
                        save_dir=str(tmp_path), rng_seed=3)
    engine.state.player = Entity("P", "轮回者", blood_limit=30, current_hp=30)
    _give_relic(engine)
    result = engine.execute_action("discard_relic", {"name": "测试遗物"})
    assert result["success"], result
    assert all(r.name != "测试遗物" for r in engine.state.relics)


def test_discard_obsession_relic_releases_holding(tmp_path):
    engine = _world_engine(tmp_path)
    _give_relic(engine, name="痴迷遗物", personality="痴迷")
    result = engine.execute_action("discard_relic", {"name": "痴迷遗物"})
    assert result["success"], result
    assert all(getattr(r, "personality", "") != "痴迷" for r in engine.state.relics), \
        "丢弃痴迷遗物后持有栏不再有痴迷遗物，派生排他随之解除"
