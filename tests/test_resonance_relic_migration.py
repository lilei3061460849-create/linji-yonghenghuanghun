"""残韵归入遗物（Issue #150 P4）：库存＝「残韵·X」遗物件，存档边界完成旧档转换。

- 新档：setup/事件/裁定授予的残韵直接落成遗物件；使用成功后移除一件。
- 旧档：pickle 里残留的独立 resonance dict 在读档边界（__setstate__）
  转换成等量遗物件，不丢数量、不再保留第二份库存。
"""
import os
import pickle
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine            # noqa: E402
from engine.models import Entity, GameState  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402


def _resonance_relic_names(pool) -> list[str]:
    return sorted(r.name for r in pool if r.name.startswith("残韵·"))


def test_setup_choose_resonance_creates_a_relic():
    e = GameEngine(db_path="/tmp/linji_tests/mig_setup.db", rng_seed=3, autosave=False)
    e.execute_action("setup_attributes", {"name": "迁移者", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e)
    result = e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    assert result["success"], result
    assert e.state.resonance == {"反转": 1}
    assert _resonance_relic_names(e.state.relics) == ["残韵·反转"]
    # 库存与遗物件是同一份事实：读视图只来自遗物池
    assert "resonance" not in e.state.__dict__


def test_legacy_state_resonance_dict_migrates_on_unpickle():
    """旧 pickle 把 resonance 放在实例 __dict__：读档边界转成等量遗物件。"""
    legacy = GameState.__new__(GameState)
    legacy.__dict__.update({
        "relics": [],
        "resonance": {"反转": 1, "转换": 2},
    })
    restored = pickle.loads(pickle.dumps(legacy))
    assert dict(restored.resonance) == {"反转": 1, "转换": 2}
    assert _resonance_relic_names(restored.relics) == [
        "残韵·反转", "残韵·转换", "残韵·转换"]
    assert "resonance" not in restored.__dict__


def test_legacy_entity_resonance_dict_migrates_on_unpickle():
    legacy = Entity.__new__(Entity)
    legacy.__dict__.update({
        "name": "旧档守擂者",
        "relics": [],
        "resonance": {"曲解": 1},
    })
    restored = pickle.loads(pickle.dumps(legacy))
    assert dict(restored.resonance) == {"曲解": 1}
    assert _resonance_relic_names(restored.relics) == ["残韵·曲解"]
    assert "resonance" not in restored.__dict__


def test_save_load_roundtrip_keeps_resonance_as_relics(tmp_path):
    """新档存读往返：残韵只以遗物件形式存在，计数不丢。"""
    engine = GameEngine(db_path=str(tmp_path / "mig_src.db"), save_dir=str(tmp_path),
                        rng_seed=5, autosave=False)
    engine.state.resonance["反转"] = 2
    engine.state.resonance["曲解"] = 1
    assert engine.save_game("mig")["success"] is True

    restored = GameEngine(db_path=str(tmp_path / "mig_dst.db"), save_dir=str(tmp_path),
                          rng_seed=6, autosave=False)
    assert restored.load_game("mig")["success"] is True
    assert dict(restored.state.resonance) == {"反转": 2, "曲解": 1}
    assert _resonance_relic_names(restored.state.relics) == [
        "残韵·反转", "残韵·反转", "残韵·曲解"]
    assert "resonance" not in restored.state.__dict__


def test_stale_resonance_entry_in_save_payload_migrates_on_load(tmp_path):
    """模拟旧版写出的存档：实例 __dict__ 里残留独立 resonance，读档时转换。"""
    engine = GameEngine(db_path=str(tmp_path / "mig_legacy.db"), save_dir=str(tmp_path),
                        rng_seed=7, autosave=False)
    # 旧格式：resonance 是普通 dict 字段，遗物池里没有残韵件
    engine.state.__dict__["resonance"] = {"转换": 1}
    assert engine.save_game("legacy")["success"] is True

    restored = GameEngine(db_path=str(tmp_path / "mig_legacy_dst.db"), save_dir=str(tmp_path),
                          rng_seed=8, autosave=False)
    assert restored.load_game("legacy")["success"] is True
    assert dict(restored.state.resonance) == {"转换": 1}
    assert _resonance_relic_names(restored.state.relics) == ["残韵·转换"]
    assert "resonance" not in restored.state.__dict__


def test_use_resonance_consumes_exactly_one_relic(tmp_path):
    """成功后消耗一件（规则1：未生效不消耗）——以遗物件计数校验。"""
    from tests.setup_support import begin_round  # noqa: E402

    e = GameEngine(db_path=str(tmp_path / "mig_use.db"), rng_seed=9, autosave=False)
    e.execute_action("setup_attributes", {"name": "转化者", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e, "杀伐")
    e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    e.execute_action("setup_choose_region", {"region": "乱葬岗"})
    e.state.phase = "in_combat"
    from engine.models import DaoWen, DaoWenInstance, Entity as E

    monster = E(name="试炼傀儡", entity_type="怪物", blood_limit=60, current_hp=60)
    monster.dao_wen["脆弱"] = DaoWenInstance(
        DaoWen(name="脆弱", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    e.state.enemies.append(monster)
    begin_round(e)

    before = _resonance_relic_names(e.state.relics)
    assert before == ["残韵·反转"]

    # 失败路径：源道纹不存在 → 不消耗
    failed = e.execute_action("use_resonance", {
        "source_daowen": "不存在的道纹", "resonance_type": "反转", "target_ref": "enemy:0"})
    assert not failed["success"]
    assert _resonance_relic_names(e.state.relics) == before

    ok = e.execute_action("use_resonance", {
        "source_daowen": "脆弱", "resonance_type": "反转", "target_ref": "enemy:0"})
    assert ok["success"], ok
    assert dict(e.state.resonance) == {}
    assert _resonance_relic_names(e.state.relics) == []


def test_resonance_relic_is_not_offered_as_a_usable_relic(tmp_path):
    """残韵件通过【使用残韵】行动消费，不进 use_relic 的可用遗物清单。"""
    e = GameEngine(db_path=str(tmp_path / "mig_avail.db"), rng_seed=11, autosave=False)
    e.execute_action("setup_attributes", {"name": "清点者", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "曲解"})
    assert e.state.resonance == {"曲解": 1}

    actions = e.get_available_actions()["actions"]
    offered = [a.get("params_schema", {}).get("name")
               for a in actions if a.get("action_type") == "use_relic"]
    assert all(not str(name).startswith("残韵·") for name in offered if name), offered
