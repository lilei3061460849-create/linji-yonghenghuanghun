# 层级：规则层
"""Issue #95 P7：自定义资源两项「仍待核实」的端到端证明。

1. 怪物自定义遗物的**事件型触发**已接入 CombatEngine 事件分发链：
   引擎创建之后才注册（读档 restore_specs / define_resource 的真实时序）
   也必须进链；真实伤害管线发出的 DAMAGE_APPLIED 能触发、扣耐久；
   注册表清理（unregister）后不得继续触发。
2. **旧存档兼容**：缺 `base_daowen` 的旧道纹声明按条拒绝并登记错误，
   不回滚整份存档、不进注册表（无上游迁移＝按删除语义处理，读档不毁）。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import custom_resources  # noqa: E402
from engine.api import GameEngine  # noqa: E402
from engine.combat_events import CombatEventType  # noqa: E402
from engine.models import Entity, Relic  # noqa: E402
from tests.attack_support import deal_damage  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402

EVENT_SPEC = {
    "name": "伤记鳞",
    "category": "遗物",
    "settlement_category": "无",
    "uses": 5,
    "uniqueness": "测试：受到伤害后获得格挡的事件型自定义遗物",
    "trigger": {"kind": "event", "key": "damage_applied"},
    "effects": [{"verb": "shield", "target": "self", "amount": 5}],
}

# 旧存档形态：PR #137 之前的自定义道纹声明没有 base_daowen 字段。
LEGACY_DAOWEN_SPEC = {
    "name": "古纹",
    "category": "道纹",
    "settlement_category": "伤害",
    "uniqueness": "测试：缺 base_daowen 的旧档声明",
    "cost": {"type": "法力", "amount": "X"},
    "effects": [{"verb": "damage", "target": "target", "amount": "X"}],
}

MODERN_DAOWEN_SPEC = {
    "name": "今纹",
    "category": "道纹",
    "settlement_category": "伤害",
    "base_daowen": "杀伐",
    "uniqueness": "测试：带 base_daowen 的现行声明照常恢复",
    "cost": {"type": "法力", "amount": "X"},
    "effects": [{"verb": "damage", "target": "target", "amount": "X"}],
}


@pytest.fixture(autouse=True)
def _clean_registry():
    custom_resources.clear()
    yield
    custom_resources.clear()


def _engine(suffix: str) -> GameEngine:
    os.makedirs("/tmp/linji_tests", exist_ok=True)
    engine = GameEngine(db_path=f"/tmp/linji_tests/issue95_{suffix}.db", rng_seed=42)
    engine.execute_action("setup_attributes",
                          {"name": "测试", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine)
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    return engine


def _monster(engine: GameEngine, name: str = "持鳞怪") -> tuple[Entity, Relic]:
    monster = Entity(name=name, entity_type="怪物",
                     blood_limit=50, current_hp=50)
    item = Relic(name=EVENT_SPEC["name"], current_uses=5)
    monster.relics.append(item)
    engine.state.enemies.append(monster)
    return monster, item


def test_monster_event_relic_fires_via_real_damage_pipeline():
    """晚注册（引擎已创建）＋怪物持有：真实伤害管线事件触发并扣耐久。"""
    engine = _engine("late")
    custom_resources.register(EVENT_SPEC)  # 引擎创建之后注册＝读档/define 时序
    monster, item = _monster(engine)
    assert item.current_uses == 5

    player = engine.state.player
    result = deal_damage(engine.combat, player, monster, 3)
    assert result.get("selection_result", {}).get("selected", True), result
    assert monster.current_hp == 47, "伤害应真实落地"
    assert monster.shield == 5, "事件型自定义遗物应经总线触发并给出格挡"
    assert item.current_uses == 4, "触发应消耗1次耐久"

    # 注册表清理后：同一事件不得再触发（防已注销机制残留监听）
    custom_resources.clear()
    monster.shield = 0
    engine.combat._emit(CombatEventType.DAMAGE_APPLIED,
                        actor=player, target=monster, amount=1)
    assert monster.shield == 0, "已清理的机制不得继续触发"


def test_event_relic_registered_before_engine_still_works():
    """启动期先注册（load_specs 场景）后建引擎：初始化订阅路径保持有效。"""
    custom_resources.register(EVENT_SPEC)
    engine = _engine("startup")
    monster, item = _monster(engine)
    engine.combat._emit(CombatEventType.DAMAGE_APPLIED,
                        actor=None, target=monster, amount=2)
    assert monster.shield == 5
    assert item.current_uses == 4


def test_restore_specs_rejects_legacy_daowen_without_base():
    """旧档缺 base_daowen：按条拒绝并登记错误；不毁读档、不进注册表。"""
    report = custom_resources.restore_specs([dict(LEGACY_DAOWEN_SPEC)])
    assert report["restored"] == []
    assert report["errors"], "缺 base_daowen 必须登记为错误而不是静默通过"
    assert "base_daowen" in report["errors"][0]["error"]
    assert custom_resources.get(LEGACY_DAOWEN_SPEC["name"]) is None

    # 单条失败不回滚整份存档：同批的现行声明照常恢复
    mixed = custom_resources.restore_specs(
        [dict(LEGACY_DAOWEN_SPEC), dict(MODERN_DAOWEN_SPEC)])
    assert mixed["restored"] == [MODERN_DAOWEN_SPEC["name"]]
    assert len(mixed["errors"]) == 1
    assert custom_resources.get(MODERN_DAOWEN_SPEC["name"]) is not None
