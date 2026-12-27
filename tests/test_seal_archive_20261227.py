"""E1/E2/E4/E5 验收（2026-12-27 整合执行单 E 节）：

* E1 统一档案：手动角色卡与通关封存母板同住一份 data/character_archive.json
  （source 标签区分），AI 封存写入同一份立即可见，演武场列表显示全部；
* E2 母板只读调用：stage_sealed_opponent 深拷贝造复制体、永不消耗/回写，
  同一母板可调用 N 次、可按 archive_id 指定任意一张；
* E4 进度解耦：阶级/无尽进度在兄弟 progression.json 里记死，
  删光母板不回退；
* E5 快照还原：队伍 + 终音法器按引擎现有规则还原生效（sim staging 与 lab B 侧）。
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import Entity
from engine.monsters import set_progression_enabled
from tests.setup_support import finish_initial_daowen


@pytest.fixture(autouse=True)
def _progression_off_after():
    yield
    set_progression_enabled(False)


def _engine(tmp_path, archive_name="character_archive.json"):
    archive = tmp_path / archive_name
    return GameEngine(
        db_path=str(tmp_path / "d.db"), save_dir=str(tmp_path / "saves"),
        sealed_candidate_path=str(archive),
        death_book_path=str(tmp_path / "b.md"),
        rng_seed=1, autosave=False), archive


def _engine_with_player(tmp_path, name="挑战者"):
    e, archive = _engine(tmp_path)
    e.execute_action("setup_attributes",
                     {"name": name, "blood_points": 10, "mana_points": 6})
    finish_initial_daowen(e)
    return e, archive


def _make_snapshot(base, name, *, artifacts=(), team=False):
    """用真引擎造一份完整封存快照（_serialize_full_character 原产）。"""
    base.mkdir(parents=True, exist_ok=True)
    e, _ = _engine(base)
    e.execute_action("setup_attributes",
                     {"name": name, "blood_points": 10, "mana_points": 6})
    finish_initial_daowen(e)
    assert e.state.player is not None and e.state.player.name == name, "夹具 setup 必须成功"
    if team:
        e.state.friends.append(Entity(
            "队友友", "朋友", blood_limit=40, current_hp=40,
            mana_limit=5, current_mana=5))
        e.state.employees.append(Entity(
            "员工工", "员工", blood_limit=30, current_hp=30,
            mana_limit=0, current_mana=0, is_deployed=True))
    snap = e._serialize_full_character()
    snap["artifacts_owned"] = list(artifacts)
    return snap


def _seal_ids(engine):
    return [e["id"] for e in engine.list_archive_entries() if e["source"] == "seal"]


# ---------------------------------------------------------------- E2 母板只读


def test_stage_twice_never_consumes_motherboard(tmp_path):
    """同一母板调用 N 次：档案文件字节不变、复制体互不影响、母板快照完好。"""
    from sim.duel_pvp import stage_sealed_opponent

    e, archive = _engine_with_player(tmp_path)
    snap = _make_snapshot(tmp_path / "seed", "母板甲")
    e._save_seal_slots({1: [snap]})
    before = archive.read_bytes()

    leader1 = stage_sealed_opponent(e)
    assert leader1 is not None and leader1.name == "母板甲"
    leader1.current_hp = 1
    leader1.dao_wen.clear()

    leader2 = stage_sealed_opponent(e)
    assert leader2 is not None and leader2 is not leader1
    assert leader2.current_hp == leader2.blood_limit, "第二次调用应是全新复制体"
    assert leader2.dao_wen, "复制体的道纹不应被第一次调用的修改污染"

    assert archive.read_bytes() == before, "调用母板绝不回写档案（不 pop、不落盘）"
    stored = e.get_sealed_snapshot(_seal_ids(e)[0])
    assert stored["player"]["current_hp"] == stored["player"]["blood_limit"]


def test_stage_by_archive_id_selects_any_motherboard(tmp_path):
    """按 archive_id 指定任意一张；队首默认仍可取（调用不消耗队列）。"""
    from sim.duel_pvp import stage_sealed_opponent

    e, _archive = _engine_with_player(tmp_path)
    snap_a = _make_snapshot(tmp_path / "seed_a", "母板甲")
    snap_b = _make_snapshot(tmp_path / "seed_b", "母板乙")
    e._save_seal_slots({1: [snap_a, snap_b]})
    id_a, id_b = _seal_ids(e)

    leader_b = stage_sealed_opponent(e, archive_id=id_b)
    assert leader_b is not None and leader_b.name == "母板乙"

    leader_head = stage_sealed_opponent(e)
    assert leader_head is not None and leader_head.name == "母板甲", "队首母板仍在（未被消耗）"

    leader_second = stage_sealed_opponent(e, tier=1, index=1)
    assert leader_second is not None and leader_second.name == "母板乙"

    assert stage_sealed_opponent(e, archive_id="不存在的id") is None
    assert stage_sealed_opponent(e, tier=9) is None


def test_stage_restores_team_and_terminal_artifacts(tmp_path):
    """E5：快照队伍（朋友/员工）与终音法器按现有规则还原到对手通道。"""
    from sim.duel_pvp import stage_sealed_opponent

    e, _archive = _engine_with_player(tmp_path)
    snap = _make_snapshot(tmp_path / "seed_team", "母板丙",
                          artifacts=("猩红尖牙",), team=True)
    e._save_seal_slots({1: [snap]})

    leader = stage_sealed_opponent(e)
    assert leader is not None and leader.name == "母板丙"
    enemy_names = {x.name for x in e.state.enemies}
    assert {"母板丙", "队友友", "员工工"} <= enemy_names
    assert e.state.enemies[0].entity_type == "轮回者" or leader in e.state.enemies
    assert "猩红尖牙" in e.state.opponent_artifacts_owned


# ---------------------------------------------------------------- E1 立即可见


def test_seal_visible_immediately_to_fresh_reader_and_copy_isolated(tmp_path):
    """封存写入统一档案后新实例立即可读；get 接口返回深拷贝，改它不污染母板。"""
    e, archive = _engine(tmp_path)
    snap = _make_snapshot(tmp_path / "seed", "母板丁")
    e._save_seal_slots({1: [snap]})

    e2, _ = _engine(tmp_path)
    entries = e2.list_archive_entries()
    assert [x["source"] for x in entries] == ["seal"]
    assert entries[0]["name"] == "母板丁" and entries[0]["tier"] == 1

    fetched = e2.get_sealed_snapshot(entries[0]["id"])
    fetched["player"]["name"] = "被改掉的名字"
    fetched["player"]["blood_limit"] = 1
    again = e2.get_sealed_snapshot(entries[0]["id"])
    assert again["player"]["name"] == "母板丁"
    assert again["player"]["blood_limit"] == snap["player"]["blood_limit"]


def test_manual_cards_and_seals_share_one_archive_file(tmp_path, monkeypatch):
    """手动卡（webapp characters）与封存母板（engine）同住一份文件、互不覆盖。"""
    from webapp import characters as roster

    archive = tmp_path / "character_archive.json"
    monkeypatch.setenv("LINJI_CHARACTERS_FILE", str(archive))

    card = roster.save_character({"name": "手动卡", "blood_limit": 50, "mana_limit": 5,
                                  "daowen": ["杀伐"], "relics": []})
    e, _ = _engine(tmp_path)
    e._save_seal_slots({1: [_make_snapshot(tmp_path / "seed", "母板己")]})

    assert [c["name"] for c in roster.list_characters()] == ["手动卡"]
    listed = e.list_archive_entries()
    assert {x["source"] for x in listed} == {"manual", "seal"}
    payload = json.loads(archive.read_text(encoding="utf-8"))
    assert len(payload["archives"]) == 2

    # 删手动卡不伤母板；删母板不伤手动卡。
    assert roster.delete_character(card["id"]) is True
    assert [x["source"] for x in e.list_archive_entries()] == ["seal"]
    e._save_seal_slots({})
    assert roster.list_characters() == []


# ---------------------------------------------------------------- E4 进度解耦


def test_delete_all_motherboards_keeps_progression(tmp_path):
    """删光母板（档案文件可删除）后，兄弟进度文件里的阶级不回退。"""
    set_progression_enabled(True)
    e, archive = _engine(tmp_path)
    e.state.unlocked_tier = 3
    e._save_progression(slots={1: [_make_snapshot(tmp_path / "seed", "母板庚")]})
    assert (tmp_path / "progression.json").exists()

    e._save_seal_slots({})
    assert _seal_ids(e) == []
    prog = json.loads((tmp_path / "progression.json").read_text(encoding="utf-8"))
    assert prog["progression"]["unlocked_tier"] == 3

    e2, _ = _engine(tmp_path)
    assert e2.state.unlocked_tier == 3, "删母板后新实例仍读到已解锁阶级"


def test_legacy_candidates_file_loads_and_migrates_on_write(tmp_path):
    """旧封存文件 {"candidates":…, "progression":…} 读入兼容，写回迁移为统一格式。"""
    set_progression_enabled(True)
    e, archive = _engine(tmp_path)
    snap = _make_snapshot(tmp_path / "seed", "母板辛")
    archive.write_text(json.dumps({
        "candidates": {"2": [snap]},
        "progression": {"unlocked_tier": 2, "endless_mode": False, "endless_cycle": 0},
    }, ensure_ascii=False), encoding="utf-8")

    e2, _ = _engine(tmp_path)
    assert e2.state.unlocked_tier == 2, "旧文件内联 progression 回落读取"
    assert e2._load_seal_slots()[2][0]["player"]["name"] == "母板辛"

    e2._save_seal_slots(e2._load_seal_slots())
    payload = json.loads(archive.read_text(encoding="utf-8"))
    seals = [x for x in payload["archives"] if x["source"] == "seal"]
    assert len(seals) == 1 and seals[0]["tier"] == 2 and seals[0]["id"]
    assert "candidates" not in payload and "progression" not in payload
    prog = json.loads((tmp_path / "progression.json").read_text(encoding="utf-8"))
    assert prog["progression"]["unlocked_tier"] == 2


# ---------------------------------------------------------------- 演武场 lab


def test_lab_lists_seals_and_stages_seal_as_b_side(tmp_path, monkeypatch):
    """E1/E5（webapp 面）：列表显示封存母板；duel kind="seal" 按 id 调用复制体，
    队伍/终音法器还原生效，母板文件不变。"""
    from webapp import lab

    archive = tmp_path / "character_archive.json"
    monkeypatch.setenv("LINJI_CHARACTERS_FILE", str(archive))

    saved = lab.save_sheet({
        "name": "陪练卡", "mode": "rule", "blood_points": 15, "mana_points": 4,
        "daowen": ["杀伐"], "relics": [], "consumables": [],
        "resonance": "转换", "attribute_points": 20, "energy": 3,
    })
    e, _ = _engine(tmp_path)
    snap = _make_snapshot(tmp_path / "seed", "母板壬",
                          artifacts=("猩红尖牙",), team=True)
    e._save_seal_slots({1: [snap]})
    seal_id = _seal_ids(e)[0]
    before = archive.read_bytes()

    sheets = lab.list_sheets()
    by_source = {s.get("source"): s for s in sheets}
    assert "manual" in by_source and "seal" in by_source
    seal_summary = by_source["seal"]
    assert seal_summary["id"] == seal_id and seal_summary["name"] == "母板壬"
    assert seal_summary["tier"] == 1 and seal_summary["blood_limit"] > 0

    prepared = lab.duel({"a": {"id": saved["id"]},
                         "b": {"kind": "seal", "archive_id": seal_id},
                         "region": "扭曲都市", "seed": 3})
    engine = prepared["engine"]
    enemy_names = {x.name for x in engine.state.enemies}
    assert {"母板壬", "队友友", "员工工"} <= enemy_names
    assert "猩红尖牙" in engine.state.opponent_artifacts_owned
    assert archive.read_bytes() == before, "演武场调用母板不回写档案"

    with pytest.raises(ValueError, match="封存母板不存在"):
        lab.duel({"a": {"id": saved["id"]},
                  "b": {"kind": "seal", "archive_id": "没有这张"},
                  "region": "扭曲都市", "seed": 3})


def test_resonance_core_starts_full_for_lab_sheets(tmp_path, monkeypatch):
    """E7：按角色卡造实体时残韵核心开局满耐久 3/3（与引擎标准物件同口径）。"""
    from webapp import lab

    monkeypatch.setenv("LINJI_CHARACTERS_FILE", str(tmp_path / "character_archive.json"))
    e, _ = _engine(tmp_path)
    sheet = lab.normalize_sheet({
        "name": "残韵卡", "mode": "rule", "blood_points": 15, "mana_points": 4,
        "daowen": ["杀伐"], "relics": [], "consumables": [], "resonance": "转换",
    })
    entity = lab._entity_from_sheet(e, sheet)
    assert entity.resonance_core == 3
