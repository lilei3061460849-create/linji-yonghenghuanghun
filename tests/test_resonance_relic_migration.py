# 层级：实现层
"""残韵核心：三种残韵合并为一件有耐久遗物，存档边界完成旧档转换。

- 新档：setup/事件/裁定统一发/回复【残韵核心】耐久；使用或衍生各消耗1点耐久。
- 旧档：pickle 里残留的独立 resonance dict（类型→数量）在读档边界
  （__setstate__）合并成核心耐久（按总量折算，封顶3），不丢数量、不再保留第二份库存。
"""
import os
import pickle
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine            # noqa: E402
from engine.models import (Entity, GameState,                             # noqa: E402
                           RESONANCE_CORE_MAX_USES, RESONANCE_CORE_NAME)
from tests.setup_support import finish_initial_daowen  # noqa: E402

import pytest
pytestmark = pytest.mark.usefixtures("roomy_death_pages")


def _core_relic(pool):
    return next((r for r in pool if r.name == RESONANCE_CORE_NAME), None)


def test_setup_choose_resonance_creates_core():
    e = GameEngine(db_path="/tmp/linji_tests/mig_setup.db", rng_seed=3, autosave=False)
    e.execute_action("setup_attributes", {"name": "迁移者", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e)
    result = e.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    assert result["success"], result
    assert e.state.resonance_core == RESONANCE_CORE_MAX_USES
    assert _core_relic(e.state.relics) is not None
    # 库存与遗物件是同一份事实：读视图只来自遗物池
    assert "resonance" not in e.state.__dict__


def test_legacy_state_resonance_dict_migrates_on_unpickle():
    """旧 pickle 把 resonance 放在实例 __dict__：读档边界合并成核心耐久。"""
    legacy = GameState.__new__(GameState)
    legacy.__dict__.update({
        "relics": [],
        "resonance": {"反转": 1, "转换": 2},
    })
    restored = pickle.loads(pickle.dumps(legacy))
    assert restored.resonance_core == 3
    assert _core_relic(restored.relics) is not None
    assert "resonance" not in restored.__dict__


def test_legacy_entity_resonance_dict_migrates_on_unpickle():
    legacy = Entity.__new__(Entity)
    legacy.__dict__.update({
        "name": "旧档守擂者",
        "relics": [],
        "resonance": {"曲解": 1},
    })
    restored = pickle.loads(pickle.dumps(legacy))
    assert restored.resonance_core == 1
    assert _core_relic(restored.relics) is not None
    assert "resonance" not in restored.__dict__


def test_save_load_roundtrip_keeps_core(tmp_path):
    """新档存读往返：核心耐久不丢。"""
    engine = GameEngine(db_path=str(tmp_path / "mig_src.db"), save_dir=str(tmp_path),
                        rng_seed=5, autosave=False)
    engine.state.resonance_core = 2
    assert engine.save_game("mig")["success"] is True

    restored = GameEngine(db_path=str(tmp_path / "mig_dst.db"), save_dir=str(tmp_path),
                          rng_seed=6, autosave=False)
    assert restored.load_game("mig")["success"] is True
    assert restored.state.resonance_core == 2
    assert "resonance" not in restored.state.__dict__


def test_stale_resonance_entry_in_save_payload_migrates_on_load(tmp_path):
    """模拟旧版写出的存档：实例 __dict__ 里残留独立 resonance，读档时合并。"""
    engine = GameEngine(db_path=str(tmp_path / "mig_legacy.db"), save_dir=str(tmp_path),
                        rng_seed=7, autosave=False)
    engine.state.__dict__["resonance"] = {"转换": 1}
    assert engine.save_game("legacy")["success"] is True

    restored = GameEngine(db_path=str(tmp_path / "mig_legacy_dst.db"), save_dir=str(tmp_path),
                          rng_seed=8, autosave=False)
    assert restored.load_game("legacy")["success"] is True
    assert restored.state.resonance_core == 1
    assert "resonance" not in restored.state.__dict__


def test_use_resonance_consumes_exactly_one_durability(tmp_path):
    """成功后消耗1点耐久（规则1：未生效不消耗）。"""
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

    assert e.state.resonance_core == 3

    # 失败路径：源道纹不存在 → 不消耗
    failed = e.execute_action("use_resonance", {
        "source_daowen": "不存在的道纹", "resonance_type": "反转", "target_ref": "enemy:0"})
    assert not failed["success"]
    assert e.state.resonance_core == 3

    ok = e.execute_action("use_resonance", {
        "source_daowen": "脆弱", "resonance_type": "反转", "target_ref": "enemy:0"})
    assert ok["success"], ok
    assert e.state.resonance_core == 2


def test_core_is_not_offered_as_a_usable_relic(tmp_path):
    """残韵核心通过【使用残韵】行动消费，不进 use_relic 的可用遗物清单。"""
    e = GameEngine(db_path=str(tmp_path / "mig_avail.db"), rng_seed=11, autosave=False)
    e.execute_action("setup_attributes", {"name": "清点者", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e)
    e.execute_action("setup_choose_resonance", {"resonance_type": "曲解"})
    assert e.state.resonance_core == 3

    actions = e.get_available_actions()["actions"]
    offered = [a.get("params_schema", {}).get("name")
               for a in actions if a.get("action_type") == "use_relic"]
    assert all(name != RESONANCE_CORE_NAME for name in offered if name), offered
