# 层级：规则层
"""
pytest 风格测试 - 出怪系统（任务单一 2026-12-29：进地区快照一次性投放）

口径变更：出怪配方式（N=随机(1,上界)、首发/增援波次）已废除。
* 进地区（生成地图）时按快照一次性投放 N 只：N＝快照时的己方人数（兜底1），
  从本地区池不重复抽（超池才重复）。
* 每只怪的点数 P＝⌈2×Σ÷人数⌉；快照存 GameState、随存档；
  局内赚点/队友死亡/中途加入/变形不重算。
* 非地图开战也按 N 只一次出齐；打完不刷新（下一场战始才再投）。
* 悬赏额外怪与"追求者"等事件怪是 N 之外加怪。
事实源：`engine/monster_points.py`（公式）、`engine/api.py::_spawn_region_monsters`（投放）。

运行方式：
    python -m pytest tests/test_monster_draw.py -v
"""
import os
from tests.setup_support import finish_initial_daowen, hand_priority_to_enemy

os.makedirs("/tmp/linji_tests", exist_ok=True)
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from engine.api import GameEngine
from engine.dice import DiceEngine
from engine.monster_points import entity_attribute_cost
from engine.monsters import generate_monster, parse_monster_pool


DUNGEON_INDEX_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "副本索引.md")


def _new_engine(db_suffix: str, region: str) -> GameEngine:
    engine = GameEngine(db_path=f"/tmp/linji_tests/test_draw_{db_suffix}.db", rng_seed=1)
    engine.execute_action("setup_attributes", {"blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": region})
    optional = set()   # 2026-10-13：【三相残韵盘】删除，无需规避
    choice = next((n for n in setup["result"]["relic_choices"] if n not in optional),
                  setup["result"]["relic_choices"][0])
    engine.execute_action("choose_discovered_relic", {"relic_name": choice})
    engine.state.energy = 0
    return engine


def _monster_count(state) -> int:
    return len([e for e in state.enemies if e.entity_type == "怪物"])


# ========================================================================
# 正常路径
# ========================================================================

def test_battle_start_spawns_one_monster_per_party_member():
    """正常路径：单人开局面板 66血/3法 → Σ=11+6=17 → P=⌈2×17÷1⌉=34；
    一次性出 N=1 只，面板成本恰为 P。"""
    engine = _new_engine("single", "扭曲都市")
    r = engine.execute_action("battle_start", {})
    assert r["success"] is True
    snapshot = engine.state.region_monster_snapshot
    assert snapshot["headcount"] == 1 and snapshot["sigma"] == 17
    assert r["draw_count"] == 1 and r["monster_points"] == snapshot["points"] == 34
    assert _monster_count(engine.state) == 1
    monster = engine.state.enemies[0]
    assert -(-monster.blood_limit // 6) + monster.mana_limit * 2 == snapshot["points"]
    assert monster.blood_limit > 0


def test_snapshot_is_stored_and_survives_save_load(tmp_path):
    """快照存 GameState 随存档：赚点/存档读档后 P 与怪数不变。"""
    engine = _new_engine("snapshot_save", "罪孽都市")
    engine.execute_action("battle_start", {})
    before = dict(engine.state.region_monster_snapshot)
    names_before = [m.name for m in engine.state.enemies]
    # 局内赚点：面板抬升也不重算快照
    engine.state.player.blood_limit += 60
    engine.state.player.current_hp += 60
    engine.state.attribute_points += 30
    assert engine.state.region_monster_snapshot == before
    engine.save_dir = str(tmp_path / "saves")
    engine.save_game("snap")
    engine2 = GameEngine(
        db_path=str(tmp_path / "snap.db"), save_dir=str(tmp_path / "saves"),
        autosave=False, rng_seed=1)
    engine2.load_game("snap")
    assert engine2.state.region_monster_snapshot == before
    assert [m.name for m in engine2.state.enemies] == names_before


def test_snapshot_headcount_scales_spawn_count():
    """2 人队 → N=2 只；快照后队友死亡/加入不重算。"""
    engine = _new_engine("headcount", "龙心谷")
    from engine.models import Entity
    friend = Entity(name="队友甲", entity_type="轮回者",
                    blood_limit=36, current_hp=36, mana_limit=7, current_mana=7)
    friend._fake_panel_blood = 0
    friend._fake_panel_mana = 0
    engine.state.friends.append(friend)
    r = engine.execute_action("battle_start", {})
    snapshot = engine.state.region_monster_snapshot
    # 队友成本 = ⌈36/6⌉ + 7×2 = 20；玩家 17 → Σ=37, P=⌈74/2⌉=37
    assert snapshot["headcount"] == 2 and snapshot["sigma"] == 37
    assert r["draw_count"] == 2 and r["monster_points"] == 37
    # 队友死亡后快照不变
    friend.is_alive = False
    assert engine.state.region_monster_snapshot == snapshot


def test_region_pool_drawn_without_repetition_until_exhausted():
    """N 超过池规模才重复：8人队（Σ=8×22=176，P=44）在12种池里抽8只不重复。"""

    engine = _new_engine("no_repetition", "扭曲都市")
    from engine.models import Entity
    for index in range(7):
        member = Entity(name=f"队友{index}", entity_type="轮回者",
                        blood_limit=120, current_hp=120, mana_limit=1, current_mana=1)
        engine.state.friends.append(member)
    r = engine.execute_action("battle_start", {})
    assert r["draw_count"] == 8
    names = [e.name for e in engine.state.enemies]
    assert len(set(names)) == 8, f"池12种抽8只应不重复：{names}"
    assert all(name in {m["name"] for m in engine.monster_pool["扭曲都市"]} for name in names)


def test_drawn_monster_panel_contains_only_blood_mana_and_daowen():
    """正常路径：怪物池面板只记录血限、法限与道纹，不再解析速限/攻次/攻力。"""
    pools = parse_monster_pool(DUNGEON_INDEX_PATH)
    monsters = [monster for pool in pools.values() for monster in pool]
    assert len(monsters) == 48
    obsolete = {"speed_limit", "current_speed", "attack_count", "attack_power"}
    assert all(not obsolete & monster.keys() for monster in monsters)
    assert all({"blood_limit", "mana_limit", "dao_wen"} <= monster.keys()
               for monster in monsters)
    known = next(m for m in pools["龙心谷"] if m["name"] == "熔岩蜥")
    assert (known["blood_limit"], known["mana_limit"]) == (42, 6)
    # 当前独立面板仅余【波及】；原【加害】已转换为消耗品【灼罪钉】。
    assert known["dao_wen"] == {"波及": None}


def test_generated_monster_counts_follow_points():
    """P=50 → 道纹3（阴阳不计）、偏爱1、随机遗物1；偏爱/遗物各自不重复。"""
    pool = parse_monster_pool(DUNGEON_INDEX_PATH)["扭曲都市"]
    monster = generate_monster(dict(pool[0]), points=50, region="扭曲都市",
                               dice=DiceEngine(seed=9), roll_key="counts")
    assert len([n for n in monster.dao_wen if n != "阴阳"]) == 3
    assert len(monster.preferences) == 1
    random_relics = [r for r in monster.relics if "怪物随机遗物" in (r.tags or [])]
    assert len(random_relics) == 1


def test_forced_monster_from_event_appears_extra_next_battle():
    """正常路径：追求者·拿走口粮登记的怪物，必须在下一场[战始]时真正额外出现"""
    engine = _new_engine("forced_monster", "龙心谷")
    engine.state.attribute_points = 0
    engine.event_pool.current = "追求者"
    engine.execute_action("resolve_event", {"event": "追求者", "option_id": 2})
    assert len(engine.state.forced_monsters_next_battle) == 1

    r = engine.execute_action("battle_start", {})
    names = r["enemies"]
    assert any("追求者" in n for n in names), f"追求者应额外出现，实际{names}"
    assert _monster_count(engine.state) == r["draw_count"] + 1, \
        "额外怪物应叠加在快照投放数量之上，而不是占用/替换名额"
    assert engine.state.forced_monsters_next_battle == [], "登记项使用后应清空，不能在第三场重复出现"

    zhuiqiuzhe = next(e for e in engine.state.enemies if e.name == "追求者")
    # 返工单 #181-6：怪物追求者与其他怪一致——面板按进地区快照的 P 分配，
    # 后天道纹 ⌈P/20⌉ 条（出生自带【阴阳】不计）。
    from engine.monster_points import panel_cost, snapshot_points
    expected_points = snapshot_points(engine.state.region_monster_snapshot)
    assert panel_cost(zhuiqiuzhe.blood_limit, zhuiqiuzhe.mana_limit) == expected_points
    assert len([d for d in zhuiqiuzhe.dao_wen if d != "阴阳"]) == -(-expected_points // 20)


def test_bounty_extra_monster_joins_beyond_snapshot_count():
    """通缉悬赏榜的额外怪是快照投放之外加怪，不占 N 的名额。"""
    engine = _new_engine("bounty", "罪孽都市")
    engine.state.event_modifiers["bounty_extra_monster"] = True
    r = engine.execute_action("battle_start", {})
    assert r["success"] is True
    assert any("(悬赏额外)" in name for name in r["enemies"])
    assert _monster_count(engine.state) == r["draw_count"] + 1


# ========================================================================
# 边界条件
# ========================================================================

def test_zero_headcount_and_zero_sigma_defaults_to_one_monster_at_50_points():
    """边界：人数0且Σ0 → N=1、P=50（验收表口径）。"""
    from engine.monster_points import monster_points, build_snapshot

    class _Empty:
        player = None
        friends = ()
        employees = ()
        temp_friends = ()

    assert monster_points(0, 0) == 50
    snapshot = build_snapshot(_Empty(), region="扭曲都市", endless=False, evacuated_count=0)
    assert snapshot["points"] == 50


def test_unknown_region_draws_nothing_but_does_not_crash():
    """边界：current_region不在已知地区池中时，不应抛异常，只是不出怪"""
    engine = GameEngine(db_path="/tmp/linji_tests/test_draw_unknown.db", rng_seed=1)
    engine.execute_action("setup_attributes", {"blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine)
    engine.state.current_region = "尚未实现的地区"
    engine.state.phase = "pre_battle"
    engine.state.energy = 0
    r = engine.execute_action("battle_start", {})
    assert r["success"] is True
    assert r["draw_count"] == 0
    assert engine.state.enemies == []


def test_sigma_ignores_banked_and_fake_points():
    """Σ 只算真实面板：属性点池存点与假属性点加上的增量都不计入。"""
    engine = _new_engine("sigma_sources", "扭曲都市")
    player = engine.state.player
    assert entity_attribute_cost(player) == 17
    # 假属性点把面板抬到 180血/5法：增量部分不计入 Σ。
    player.blood_limit += 60
    player._fake_panel_blood = 60
    player.mana_limit += 2
    player._fake_panel_mana = 2
    assert entity_attribute_cost(player) == 17
    engine.state.attribute_points += 99
    snapshot = engine._region_monster_snapshot()
    assert snapshot["sigma"] == 17


# ========================================================================
# 非法配置校验
# ========================================================================

def test_parse_monster_pool_never_mixes_regions():
    """四个实装地区池互不相混，且每池严格12只"""
    pools = parse_monster_pool(DUNGEON_INDEX_PATH)
    for region in ("扭曲都市", "罪孽都市", "龙心谷", "乱葬岗"):
        assert len(pools[region]) == 12, f"{region}应有12只怪物，实际{len(pools[region])}"
    all_names = [m["name"] for region in pools.values() for m in region]
    assert len(all_names) == len(set(all_names)), "各地区的怪物名不应互相重复/串池"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
