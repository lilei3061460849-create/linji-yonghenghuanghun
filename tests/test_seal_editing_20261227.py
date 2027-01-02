# 层级：规则层
"""E3 验收（2026-12-27）：封存母板手动编辑入口。

* 可改：血限/当前生命/法限/当前法力/速限、快照与实体属性点、道纹增删、
  遗物增删与耐久（当前/上限）调整；保存写回统一档案同一条目，手动卡不动；
* 增删必须是引擎已登记条目（道纹看 DaoWenEngine 名单、遗物看 RELIC_DEFS
  另加残韵核心/痛苦的偏爱、终音法器看 TERMINAL_ARTIFACTS），未登记新增
  整单拒绝、档案字节不变；存量旧名按差集放行不误杀；
* 删除母板不影响手动卡与跨轮回进度（进度解耦见 E4 套件）。
"""
import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import Entity, Relic
from tests.setup_support import finish_initial_daowen


def _engine(tmp_path):
    archive = tmp_path / "character_archive.json"
    return GameEngine(
        db_path=str(tmp_path / "d.db"), save_dir=str(tmp_path / "saves"),
        sealed_candidate_path=str(archive),
        death_book_path=str(tmp_path / "b.md"),
        rng_seed=1, autosave=False), archive


def _seed_archive(tmp_path, monkeypatch):
    """统一档案里放一张手动卡 + 一张带顶层/实体遗物与队友的封存母板，返回 archive 路径。"""
    from webapp import lab

    archive = tmp_path / "character_archive.json"
    monkeypatch.setenv("LINJI_CHARACTERS_FILE", str(archive))
    lab.save_sheet({
        "name": "手动陪练", "mode": "rule", "blood_points": 15, "mana_points": 4,
        "daowen": ["杀伐"], "relics": [], "consumables": [],
        "resonance": "转换", "attribute_points": 20, "energy": 3,
    })
    e, _ = _engine(tmp_path / "seed") if False else _engine(tmp_path)
    e.execute_action("setup_attributes",
                     {"name": "母板主将", "blood_points": 10, "mana_points": 6})
    finish_initial_daowen(e)
    assert e.state.player is not None
    e.state.relics.append(Relic(name="叠鳞甲", effect="测试遗物",
                                current_uses=2, max_uses=5, enabled=True))
    e.state.player.relics.append(Relic(name="缓厄沙漏", effect="测试遗物二",
                                       current_uses=1, max_uses=3, enabled=True))
    e.state.friends.append(Entity("队友友", "朋友", blood_limit=40, current_hp=40,
                                  mana_limit=5, current_mana=5))
    e._save_seal_slots({1: [e._serialize_full_character()]})
    seal_id = [x["id"] for x in e.list_archive_entries() if x["source"] == "seal"][0]
    return archive, seal_id


def test_edit_limits_daowen_relics_and_durability(tmp_path, monkeypatch):
    from webapp import lab

    archive, seal_id = _seed_archive(tmp_path, monkeypatch)
    view = lab.get_seal_motherboard(seal_id)
    snap = view["snapshot"]
    player = snap["player"]
    assert player["blood_limit"] == 60 and player["mana_limit"] == 3

    player["blood_limit"] = 123
    player["current_hp"] = 100
    player["mana_limit"] = 9
    player["current_mana"] = 9
    snap["attribute_points"] = 77
    # 道纹：加已登记的【再生】、删现有第一枚（差集删除任意）
    player["dao_wen"]["再生"] = 0
    victim = next(iter(player["dao_wen"]))
    del player["dao_wen"][victim]
    # 顶层遗物：叠鳞甲耐久 2/5 → 5/5，并新增已登记的【避风铃】
    top_relic = next(r for r in snap["relics"] if r["name"] == "叠鳞甲")
    top_relic["current_uses"] = 5
    snap["relics"].append({"name": "避风铃", "effect": "测试", "tags": [], "enabled": True})
    # 实体遗物：缓厄沙漏 1/3 → 3/4；队友血限改 41
    ent_relic = next(r for r in player["relics"] if r["name"] == "缓厄沙漏")
    ent_relic["current_uses"] = 3
    ent_relic["max_uses"] = 4
    snap["friends"][0]["blood_limit"] = 41

    saved = lab.save_seal_motherboard(seal_id, snap)
    stored = saved["snapshot"]
    assert stored["player"]["blood_limit"] == 123
    assert stored["player"]["current_hp"] == 100
    assert stored["player"]["mana_limit"] == 9 and stored["player"]["current_mana"] == 9
    assert stored["attribute_points"] == 77
    assert "再生" in stored["player"]["dao_wen"] and victim not in stored["player"]["dao_wen"]
    stored_top = {r["name"]: r for r in stored["relics"]}
    assert stored_top["叠鳞甲"]["current_uses"] == 5 and stored_top["叠鳞甲"]["max_uses"] == 5
    assert "避风铃" in stored_top
    stored_ent = {r["name"]: r for r in stored["player"]["relics"]}
    assert stored_ent["缓厄沙漏"]["current_uses"] == 3 and stored_ent["缓厄沙漏"]["max_uses"] == 4
    assert stored["friends"][0]["blood_limit"] == 41

    # 写回了同一份统一档案：手动卡仍在、母板 id 不变、引擎侧立即可读
    payload = json.loads(archive.read_text(encoding="utf-8"))
    assert {e["source"] for e in payload["archives"]} == {"manual", "seal"}
    e2, _ = _engine(tmp_path)
    assert e2.get_sealed_snapshot(seal_id)["player"]["blood_limit"] == 123
    assert [c["name"] for c in lab.list_sheets()] == ["手动陪练", "母板主将"]


def test_unregistered_additions_rejected_and_file_unchanged(tmp_path, monkeypatch):
    from webapp import lab

    archive, seal_id = _seed_archive(tmp_path, monkeypatch)
    before = archive.read_bytes()
    snap = lab.get_seal_motherboard(seal_id)["snapshot"]

    bad_daowen = copy.deepcopy(snap)
    bad_daowen["player"]["dao_wen"]["不存在道纹"] = 0
    with pytest.raises(ValueError, match="未登记"):
        lab.save_seal_motherboard(seal_id, bad_daowen)

    bad_relic = copy.deepcopy(snap)
    bad_relic["relics"].append({"name": "不存在遗物", "effect": "", "tags": [], "enabled": True})
    with pytest.raises(ValueError, match="未登记"):
        lab.save_seal_motherboard(seal_id, bad_relic)

    bad_artifact = copy.deepcopy(snap)
    bad_artifact["artifacts_owned"] = ["不存在法器"]
    with pytest.raises(ValueError, match="未登记"):
        lab.save_seal_motherboard(seal_id, bad_artifact)

    assert archive.read_bytes() == before, "校验拒绝不得写坏档案"


def test_invalid_numbers_rejected(tmp_path, monkeypatch):
    from webapp import lab

    _archive, seal_id = _seed_archive(tmp_path, monkeypatch)
    snap = lab.get_seal_motherboard(seal_id)["snapshot"]

    zero_blood = copy.deepcopy(snap)
    zero_blood["player"]["blood_limit"] = 0
    with pytest.raises(ValueError, match="血限"):
        lab.save_seal_motherboard(seal_id, zero_blood)

    over_durability = copy.deepcopy(snap)
    relic = next(r for r in over_durability["relics"] if r["name"] == "叠鳞甲")
    relic["current_uses"] = relic["max_uses"] + 1
    with pytest.raises(ValueError, match="耐久"):
        lab.save_seal_motherboard(seal_id, over_durability)

    negative = copy.deepcopy(snap)
    relic2 = next(r for r in negative["player"]["relics"] if r["name"] == "缓厄沙漏")
    relic2["current_uses"] = -1
    with pytest.raises(ValueError):
        lab.save_seal_motherboard(seal_id, negative)


def test_legacy_unregistered_existing_name_grandfathered(tmp_path, monkeypatch):
    """存量快照里已存在（现已下架）的名字不因无关编辑被误杀；新增仍须登记。"""
    from webapp import lab

    archive, seal_id = _seed_archive(tmp_path, monkeypatch)
    payload = json.loads(archive.read_text(encoding="utf-8"))
    for entry in payload["archives"]:
        if entry["source"] == "seal":
            entry["snapshot"]["player"]["dao_wen"]["已下架道纹"] = 0
    archive.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    snap = lab.get_seal_motherboard(seal_id)["snapshot"]
    snap["player"]["blood_limit"] = 88
    saved = lab.save_seal_motherboard(seal_id, snap)
    assert saved["snapshot"]["player"]["blood_limit"] == 88
    assert "已下架道纹" in saved["snapshot"]["player"]["dao_wen"], "存量名字保留"


def test_delete_seal_motherboard_keeps_manual_card(tmp_path, monkeypatch):
    from webapp import lab

    _archive, seal_id = _seed_archive(tmp_path, monkeypatch)
    assert lab.delete_seal_motherboard(seal_id) is True
    assert lab.delete_seal_motherboard(seal_id) is False
    sheets = lab.list_sheets()
    assert [s["name"] for s in sheets] == ["手动陪练"]

    with pytest.raises(ValueError, match="封存母板不存在"):
        lab.get_seal_motherboard(seal_id)
    with pytest.raises(ValueError, match="封存母板不存在"):
        lab.save_seal_motherboard(seal_id, {"player": {"name": "x"}})


def test_options_include_registered_terminal_artifacts():
    """E3 前端增删的候选名单必须来自引擎已登记终音法器全表（11 件）。"""
    from webapp import lab

    names = lab.options()["terminal_artifacts"]
    assert "猩红尖牙" in names and "体外心脏" in names and "教父左轮" in names
    assert len(names) == 11


def test_edit_terminal_artifacts_add_and_remove(tmp_path, monkeypatch):
    """终音法器增删：登记名可加可删并写回同一条目；手动卡不动。"""
    from webapp import lab

    archive, seal_id = _seed_archive(tmp_path, monkeypatch)
    snap = lab.get_seal_motherboard(seal_id)["snapshot"]
    assert snap["artifacts_owned"] == []

    snap["artifacts_owned"] = ["体外心脏", "猩红尖牙"]
    saved = lab.save_seal_motherboard(seal_id, snap)
    assert saved["snapshot"]["artifacts_owned"] == ["体外心脏", "猩红尖牙"]

    snap2 = lab.get_seal_motherboard(seal_id)["snapshot"]
    snap2["artifacts_owned"] = ["猩红尖牙"]
    saved2 = lab.save_seal_motherboard(seal_id, snap2)
    assert saved2["snapshot"]["artifacts_owned"] == ["猩红尖牙"]

    payload = json.loads(archive.read_text(encoding="utf-8"))
    assert {e["source"] for e in payload["archives"]} == {"manual", "seal"}
    assert [c["name"] for c in lab.list_sheets()] == ["手动陪练", "母板主将"]
