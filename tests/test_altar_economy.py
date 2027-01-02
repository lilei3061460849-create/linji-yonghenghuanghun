# 层级：规则层
"""祭坛经济与动态还债阈值回归测试。"""
import tempfile

from engine.api import GameEngine
from engine.models import Entity
from tests.setup_support import finish_initial_daowen


def _engine(seed=31):
    e = GameEngine(db_path=tempfile.mktemp(suffix=".db"), rng_seed=seed)
    e.execute_action("setup_attributes", {
        "name": "甲", "blood_points": 7,  "mana_points": 10})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    setup = e.execute_action("setup_choose_region", {"region": "扭曲都市"})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": setup["result"]["relic_choices"][0]})
    return e


def _stage(e, name, option):
    e.event_pool.events[name] = {
        "name": name, "region": "扭曲都市", "desc": "测试事件",
        "options": [{"id": 1, "text": option}],
    }
    e.event_pool.current = name


def test_shard_peak_only_increases():
    e = _engine()
    assert e.state.attribute_points_peak == e.state.attribute_points
    e.state.attribute_points = 120
    assert e.state.attribute_points_peak == 120
    e.state.attribute_points = 5
    assert e.state.attribute_points_peak == 120
    assert e.state.player.attribute_points_peak == 120
    e.state.attribute_points_peak = 2
    assert e.state.attribute_points_peak == 120
    ally = Entity("测试朋友", "朋友", attribute_points=30)
    assert ally.attribute_points_peak == 30
    ally.attribute_points = -5
    assert ally.attribute_points_peak == 30
    ally.attribute_points_peak = 1
    assert ally.attribute_points_peak == 30


def test_shard_peak_survives_save_load():
    e = _engine(seed=30)
    e.save_dir = tempfile.mkdtemp(prefix="altar-peak-")
    e.state.attribute_points = 120
    saved = e.save_game("peak")
    assert saved.get("success"), saved
    e.state.attribute_points = 5
    loaded = e.load_game("peak")
    assert loaded.get("success"), loaded
    assert e.state.attribute_points == 120
    assert e.state.attribute_points_peak == 120
    assert e.state.player.attribute_points_peak == 120
    assert e.state.merchant.is_neutral is True


def test_altar_black_swan_records_debt_and_triggers_dynamic_death():
    e = _engine()
    e.state.attribute_points = 20
    assert e.state.attribute_points_peak == 28  # 25-7-10+20 起始并入
    _stage(e, "祭坛", "投资：投入X[属性点]")
    def forced_altar_loss(name, options, context=""):
        # 当前祭坛直接抽取盈亏倍数；倍率3下固定选择-3，其他随机请求选合法末项。
        selected = -3 if name == "altar_investment_multiplier" and -3 in options else options[-1]
        return {
            "selected": selected,
            "record": {
                "seed": 31, "selected": selected, "selected_index": options.index(selected),
                "context": context,
            },
        }
    e.dice.auto_roll = forced_altar_loss
    result = e.execute_action("resolve_event", {
        "event": "祭坛", "option_id": 1, "x": 20, "multiplier": 3})
    assert result.get("success"), result
    assert e.state.attribute_points == -40
    assert e.state.attribute_points_peak == 28
    assert not e.state.player.is_alive
    assert e.state.player.departure_reason == "还债"
    assert result["result"]["outcome"] == "亏损"
    assert "祭坛" not in e.event_pool.triggered, "祭坛可重复抵达，每次访问各投资一次"
    assert "祭坛" in e.event_pool.build_pool("扭曲都市"), "投资结算后祭坛应重新进入可探索事件池"


def test_non_monster_debt_threshold_causes_death_not_kill_reward():
    """朋友触及动态还债线时被吞噬离场，不按普通击杀结算。"""
    e = _engine(seed=34)
    ally = Entity("欠债朋友", "朋友", blood_limit=30, current_hp=30,
                    attribute_points=-10)
    e.state.friends.append(ally)
    results = e.combat.settle_victory_paths()
    assert not ally.is_alive
    assert ally.current_hp == 0
    assert ally.departure_reason == "还债"
    assert any(r.get("type") == "debt_death" and r.get("entity") == "欠债朋友"
               for r in results)
