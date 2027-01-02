# 层级：规则层
"""
pytest 风格测试 - 地区化与无尽远征（任务单一 2026-12-29）

规则：
* 只开放 4 个实装地区（扭曲都市/罪孽都市/龙心谷/乱葬岗）；按阶进入的门禁废除
  （unlocked_tier 字段保留但不再作条件）。
* 无尽是选地区时的开关：本轮回已撤离地区数≥3 才开放；未满足时提示
  "尚未满足远征条件"。地图按所选地区，怪物池＝全部实装地区合并。
* 无尽每只怪 P＝Σ×已撤离地区数（不除以人数）；进地区快照，Σ 0 按 25。
* 无尽里的撤离不计数；撤离登记"本轮回已撤离地区"，同地区只算一次。

事实源：
* `engine/api.py::unlocked_regions / _monster_pool_for_battle /
  _continue_after_evacuation`
* `engine/monster_points.py::endless_points`
* `engine/monsters.py::merge_monster_pools`

运行方式：
    python -m pytest tests/test_progression_endless.py -v
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.makedirs("/tmp/linji_tests", exist_ok=True)

import pytest

from engine.api import GameEngine
from engine.models import GameState
from engine.monster_points import endless_points
from engine.monsters import merge_monster_pools
from tests.setup_support import finish_initial_daowen


def _new_engine(sealed_path: Path, seed: int = 1,
                region: str = "扭曲都市", speed_points: int = 8,
                select_region: bool = True) -> GameEngine:
    """构造一个已完成开局配置的引擎：默认进入 pre_battle 阶段（已选地区）。"""
    e = GameEngine(db_path=str(sealed_path.parent / f"{sealed_path.stem}.db"),
                   rng_seed=seed,
                   sealed_candidate_path=str(sealed_path))
    e.execute_action("setup_attributes",
                     {"name": "测试者", "blood_points": 25 - speed_points - 6,
                      "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    if not select_region:
        return e
    setup = e.execute_action("setup_choose_region", {"region": region})
    e.execute_action("choose_discovered_relic",
                     {"relic_name": setup["result"]["relic_choices"][0]})
    return e


def _selectable_regions(e: GameEngine) -> list[str]:
    actions = e.get_available_actions()["actions"]
    choice = next(a for a in actions if a["action_type"] == "setup_choose_region")
    return list(choice["params_schema"]["region"])


# --------------------------------------------------------------------------- 事实源单测

def test_endless_points_multiply_by_evacuated_count():
    """无尽每只怪 P＝Σ×已撤离地区数（不除以人数）；Σ 0 按 25；撤离5按公式级传数。"""
    assert endless_points(50, 3) == 150
    assert endless_points(50, 5) == 250
    assert endless_points(51, 2) == 102
    assert endless_points(0, 3) == 75


def test_merge_monster_pools_deduplicates():
    p1 = [{"name": "a", "blood_limit": 1}, {"name": "b", "blood_limit": 2}]
    p2 = [{"name": "b", "blood_limit": 99}, {"name": "c", "blood_limit": 3}]
    merged = merge_monster_pools({"r1": p1, "r2": p2})
    assert [m["name"] for m in merged] == ["a", "b", "c"], "同名怪只保留先出现的一份"


def test_legacy_energy_budget_is_not_part_of_game_state():
    """局外精力资源已删除；局外行动由各自规则和开放世界时间结算。"""
    state = GameState()
    assert not hasattr(state, "energy")
    assert not hasattr(state, "energy_budget")


# --------------------------------------------------------------------------- 引擎集成测试

def test_all_implemented_regions_selectable_from_start(tmp_path):
    """门禁废除：开局（unlocked_tier=1）即可选全部实装地区（含乱葬岗）。"""
    sealed = tmp_path / "regions.json"
    e = _new_engine(sealed, select_region=False)
    e.state.unlocked_tier = 1
    assert set(_selectable_regions(e)) == set(e.monster_pool.keys())
    assert set(e.monster_pool.keys()) == {"扭曲都市", "罪孽都市", "龙心谷", "乱葬岗"}


def test_endless_requires_three_evacuated_regions(tmp_path):
    """无尽开关：已撤离地区数<3 时拒绝并提示"尚未满足远征条件"（不写"解锁"）。"""
    sealed = tmp_path / "endless_gate.json"
    e = _new_engine(sealed, select_region=False)
    r = e.execute_action("setup_choose_region", {"region": "扭曲都市", "endless": True})
    assert not r["success"] and "尚未满足远征条件" in r["error"]
    assert e.state.endless_mode is False
    # 撤离 2 个地区仍不够
    e._continue_after_evacuation("扭曲都市")
    e._continue_after_evacuation("罪孽都市")
    r2 = e.execute_action("setup_choose_region", {"region": "扭曲都市", "endless": True})
    assert not r2["success"] and "尚未满足远征条件" in r2["error"]
    # 撤离第 3 个地区后开放
    e._continue_after_evacuation("龙心谷")
    setup = e.execute_action("setup_choose_region", {"region": "龙心谷", "endless": True})
    assert setup["success"] is True and e.state.endless_mode is True


def test_evacuated_regions_counted_once_per_cycle(tmp_path):
    """同地区撤离 3 次只算 1；无尽里的撤离不计数。"""
    sealed = tmp_path / "evac_once.json"
    e = _new_engine(sealed, select_region=False)
    e._continue_after_evacuation("扭曲都市")
    e._continue_after_evacuation("扭曲都市")
    e._continue_after_evacuation("扭曲都市")
    assert e.state.evacuated_regions_this_cycle == ["扭曲都市"]
    # 无尽里的撤离不登记
    e.state.endless_mode = True
    e._continue_after_evacuation("罪孽都市")
    assert e.state.evacuated_regions_this_cycle == ["扭曲都市"]


def test_endless_uses_merged_pool_and_scaled_points(tmp_path):
    """无尽：地图按所选地区；怪物池＝全部实装地区合并；P＝Σ×已撤离地区数。"""
    sealed = tmp_path / "endless_draw.json"
    e = _new_engine(sealed, region="扭曲都市")
    for region in ("扭曲都市", "罪孽都市", "龙心谷"):
        e._continue_after_evacuation(region)
    setup = e.execute_action("setup_choose_region", {"region": "龙心谷", "endless": True})
    assert setup["success"] is True
    assert e.state.current_region == "龙心谷", "无尽地图按所选地区"
    assert e._monster_pool_for_battle() == merge_monster_pools(e.monster_pool), \
        "无尽模式战始出怪池应合并所有已实装地区"
    snapshot = e._region_monster_snapshot()
    # Σ=17（单人 66血/3法），已撤离 3 → P=51
    assert snapshot["points"] == 51
    r = e.execute_action("battle_start", {})
    assert r["success"] is True
    assert r["draw_count"] == 1 and r["monster_points"] == 51
    for m in e.state.enemies:
        assert -(-m.blood_limit // 6) + m.mana_limit * 2 == 51


def test_evacuation_preserves_team_and_returns_to_region_choice(tmp_path):
    """撤离 1 个地区后队伍保留（面板/道纹/遗物/属性点/终音法器/队友），回选地区。"""
    sealed = tmp_path / "evac_team.json"
    e = _new_engine(sealed, region="扭曲都市")
    player = e.state.player
    player.blood_limit = 200
    player.dao_wen["测试道纹"] = player.dao_wen.get("阴阳")
    relics_before = [r.name for r in e.state.relics]
    artifacts_before = list(e.state.artifacts_owned)
    points_before = e.state.attribute_points
    result = e._continue_after_evacuation("扭曲都市")
    assert result["evacuated_regions_this_cycle"] == ["扭曲都市"]
    assert e.state.phase == "setup" and e.state.current_region == ""
    assert player.blood_limit == 200, "面板保留"
    assert "测试道纹" in player.dao_wen, "道纹保留"
    assert [r.name for r in e.state.relics] == relics_before, "遗物保留"
    assert e.state.artifacts_owned == artifacts_before, "终音法器保留"
    assert e.state.attribute_points == points_before, "属性点保留"
    # 回选地区重新生成：快照重算（同一地区再进也重算）
    setup = e.execute_action("setup_choose_region", {"region": "罪孽都市"})
    assert setup["success"] is True
    assert e.state.region_monster_snapshot == {}, "换地区后快照作废待重算"


def test_end_current_cycle_seals_and_resets_evacuation_counter(tmp_path):
    """主动结束本次轮回才封存；新轮回者已撤离地区计数归零。"""
    sealed = tmp_path / "end_cycle.json"
    e = _new_engine(sealed, region="扭曲都市")
    for region in ("扭曲都市", "罪孽都市", "龙心谷"):
        e._continue_after_evacuation(region)
    r = e.execute_action("end_current_cycle", {})
    assert r["success"] is True and r["result"]["seal"]["sealed_name"] == "测试者"
    # 封存槽落盘（数据格式不变）
    data = json.loads(sealed.read_text(encoding="utf-8"))
    assert any(entry.get("source") == "seal" for entry in data.get("archives") or [])
    # 新轮回者：计数归零
    e2 = _new_engine(sealed, region="扭曲都市", select_region=False)
    assert e2.state.evacuated_regions_this_cycle == []
    assert e2.state.endless_mode is False


def test_finalize_victory_seal_no_progression_payload(tmp_path):
    """封存不再推进阶级/无尽：不写 progression 段、返回值无 progression 键。"""
    sealed = tmp_path / "no_prog.json"
    e = _new_engine(sealed, region="扭曲都市")
    seal = e._finalize_victory_seal()
    assert "progression" not in seal
    assert not (sealed.parent / "progression.json").exists()


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
