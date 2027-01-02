# 层级：规则层
"""①：属性点面板折算（⌈血限/6⌉ + 2×法限）与【逃离】不吞已命零怪物奖励。"""
from __future__ import annotations

import math

import pytest

from engine.api import GameEngine
from engine.models import DaoWen, DaoWenInstance, Entity
from engine.daowen import DaoWenEngine
from tests.setup_support import begin_round, finish_initial_daowen


def _make_engine(tmp_path) -> GameEngine:
    engine = GameEngine(
        db_path=str(tmp_path / "ap.db"), save_dir=str(tmp_path / "saves"),
        autosave=False, rng_seed=7,
        sealed_candidate_path=str(tmp_path / "sealed.json"),
        death_book_path=str(tmp_path / "death.md"),
    )
    engine.execute_action("setup_attributes", {"blood_points": 10, "mana_points": 12})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": "罪孽都市"})
    engine.execute_action("choose_discovered_relic", {
        "relic_name": setup["result"]["relic_choices"][0],
    })
    engine.state.energy = 0
    assert engine.execute_action("battle_start", {"relic_choices": {}}).get("success")
    assert begin_round(engine, priority="player_side").get("success")
    player = engine.state.player
    player.blood_limit = player.current_hp = 200
    player.mana_limit = player.current_mana = 100
    player.relics.clear()
    return engine


@pytest.mark.parametrize("blood,mana,expected", [
    (0, 0, 0), (1, 0, 1), (3, 0, 1), (6, 0, 1), (7, 0, 2),
    (12, 0, 2), (60, 10, 30), (66, 10, 31),
])
def test_attribute_points_total_uses_ceiling_formula_for_non_players(blood, mana, expected):
    e = Entity(name="怪", entity_type="怪物", blood_limit=blood, current_hp=blood,
               mana_limit=mana, current_mana=mana)
    e.earned_attribute_points = 999  # 即便有记账字段，面板折算也只认血限/法限
    assert e.attribute_points_total == expected


def test_escape_rewards_killed_monsters_via_force_disengage(tmp_path):
    e = _make_engine(tmp_path)
    a = Entity(name="已宰", entity_type="怪物", blood_limit=60, current_hp=0,
               mana_limit=6, current_mana=6, is_alive=False)
    b = Entity(name="活着", entity_type="怪物", blood_limit=60, current_hp=60,
               mana_limit=6, current_mana=6)
    c = Entity(name="逃掉的", entity_type="怪物", blood_limit=60, current_hp=60,
               mana_limit=6, current_mana=6, is_departed=True)
    e.state.enemies.clear()
    e.state.enemies.extend([a, b, c])
    expected_a = math.ceil(a.attribute_points_total * 0.2)
    assert expected_a == math.ceil((10 + 12) * 0.2) == 5
    pool_before = e.state.attribute_points
    e.combat._grant_kill_reward(a, e.state.player)  # 命零当场由击杀者获得
    assert e.state.attribute_points == pool_before + expected_a

    res = e._force_disengage(reason="逃离")
    assert e.state.phase == "pre_battle"
    assert e.state.enemies == []
    assert e.state.attribute_points == pool_before + expected_a
    assert res["attribute_point_reward"] == expected_a
    assert [d["name"] for d in res["death_rewards"]] == ["已宰"]
    assert "已命零" in res["note"]


def test_escape_via_daowen_taoliu_end_to_end(tmp_path):
    e = _make_engine(tmp_path)
    p = e.state.player
    dead = Entity(name="尸体怪", entity_type="怪物", blood_limit=60, current_hp=0,
                  mana_limit=6, current_mana=6, is_alive=False)
    live = Entity(name="拦路怪", entity_type="怪物", blood_limit=60, current_hp=60,
                  mana_limit=30, current_mana=30)
    e.state.enemies.clear()
    e.state.enemies.extend([dead, live])
    p.dao_wen["传送"] = DaoWenInstance(
        DaoWen(name="传送", formula="", cost_type="消耗", cost_formula="X",
               effect_formula=""), x_value=0, x_free=True)
    e.state.turn_side = "player_side"
    p.actions_used_this_round = 0
    p.current_mana = 100
    expected_dead = math.ceil(dead.attribute_points_total * 0.2)
    pool_before = e.state.attribute_points
    e.combat._grant_kill_reward(dead, p)

    ref = next(ref for ref, ent in e.combat._combat_entity_refs().items() if ent is p)
    r = e.execute_action("use_daowen", {
        "actor_ref": "player:0", "daowen_name": "传送", "x": 60,
        "target_ref": ref, "trigger_spell_choices": {},
    })
    assert r.get("success"), r
    assert e.state.phase == "pre_battle"
    assert e.state.attribute_points == pool_before + expected_dead
    # 活着的拦路怪没被击杀，不产生属性点奖励。
    assert sum(d["name"] == "拦路怪" for d in e.state.enemies) == 0
    disengage_entries = [
        eff["disengage"] for eff in r["execution"]["effects"]
        if isinstance(eff, dict) and eff.get("escaped") and "disengage" in eff
    ]
    assert disengage_entries and disengage_entries[0]["attribute_point_reward"] == expected_dead


def test_escape_with_no_kills_keeps_legacy_note_and_zero_reward(tmp_path):
    e = _make_engine(tmp_path)
    pool_before = e.state.attribute_points
    res = e._force_disengage(reason="逃离")
    assert res["attribute_point_reward"] == 0
    assert res["death_rewards"] == []
    assert e.state.attribute_points == pool_before
    assert res["note"] == "本场战斗结束，未击败任何怪物，不产生击杀属性点奖励"


def test_battle_end_and_juneng_read_same_panel_conversion(tmp_path):
    e = _make_engine(tmp_path)
    p = e.state.player
    p.blood_limit, p.mana_limit, p.current_mana = 36, 4, 0
    p.earned_attribute_points = 1  # 旧的记账值不应再屏蔽面板折算
    # ⌈36/6⌉ + 2×4 = 14
    assert p.attribute_points_total == 14
    calc = DaoWenEngine.resolve("聚能", 1, caster=p)
    assert calc["mana_gain"] == math.ceil(14 * 20 / 100) == 3
