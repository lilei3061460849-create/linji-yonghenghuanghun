# 层级：规则层
"""自定义资源（v1）：声明 → 注册 → 真结算。

覆盖四类资源的正常路径、边界与错误输入，并证明「不改代码、只改数据」：
`data/custom_resources/examples/` 下的 5 份 JSON 覆盖三类道纹/遗物/法器/消耗品，
全部由同一个 `define_resource` 入口吃进去。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine import custom_resources  # noqa: E402
from engine.api import GameEngine  # noqa: E402
from engine.daowen import DaoWenEngine  # noqa: E402
from engine.mechanisms import MECHANISMS  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "data" / "custom_resources" / "examples"


def _engine(phase: str = "in_combat") -> GameEngine:
    engine = GameEngine(rng_seed=42)
    engine.execute_action("setup_attributes",
                          {"blood_points": 11,  "mana_points": 8})
    finish_initial_daowen(engine)
    engine.state.current_region = "罪孽都市"
    engine.state.relics = []
    engine.state.phase = phase
    if phase == "in_combat":
        engine.state.combat_subphase = "player_actions"
        engine.state.player.current_mana = 100
    return engine


def _enemy(engine, name: str = "靶怪", hp: int = 100):
    from engine.models import Entity
    monster = Entity(name=name, entity_type="怪物", blood_limit=hp, current_hp=hp,
                     mana_limit=10)  # 法限容器（当前法力仍由用例自设）
    engine.state.enemies.append(monster)
    return monster


@pytest.fixture(autouse=True)
def _clean_registry():
    custom_resources.clear()
    yield
    custom_resources.clear()


# ==================== 正常路径 ====================

def test_define_daowen_registers_and_resolves_with_x(monkeypatch):
    """道纹：声明即注册，X 直接进伤害；扣法力、占出手。"""
    engine = _engine()
    enemy = _enemy(engine)
    spec = json.loads((EXAMPLES / "dao_wen_shifeng.json").read_text(encoding="utf-8"))
    result = engine.execute_action("define_resource", {"spec": spec})
    assert result["success"], result
    assert "试锋" in engine.state.player.dao_wen

    before_mana = engine.state.player.current_mana
    before_actions = engine.state.player.actions_used_this_round
    hit = engine.execute_action("use_daowen", {
        "daowen_name": "试锋", "x": 3, "target_ref": "enemy:0"})
    assert hit["success"], hit
    assert enemy.current_hp == 100 - 9
    assert engine.state.player.current_mana == before_mana - 3
    assert engine.state.player.actions_used_this_round == before_actions + 1


def test_define_relic_triggers_passively_on_round_start():
    """遗物：编译成机制，回始自动触发，不占出手。"""
    engine = _engine()
    _enemy(engine)
    spec = json.loads((EXAMPLES / "relic_canzhu.json").read_text(encoding="utf-8"))
    assert engine.execute_action("define_resource", {"spec": spec})["success"]
    assert any(r.name == "残烛" for r in engine.state.relics)

    # 从0开始验证固定+2，而不是只验证法力被封顶后的结果。
    limit = engine.state.player.mana_limit
    engine.state.player.current_mana = 0
    engine.state.combat_subphase = "await_round_start"
    logs = engine.execute_action("round_start", {"relic_choices": {}})
    assert logs["success"], logs
    assert engine.state.player.current_mana == 2, logs
    assert engine.state.player.current_mana <= limit
    assert engine.state.player.actions_used_this_round == 0


def test_define_artifact_activates_via_action():
    """法器：主动激活，默认不占出手；用内联测试声明，不依赖演示道具。"""
    engine = _engine()
    _enemy(engine)
    engine.state.player.current_hp = 40
    spec = {
        "name": "测试法器", "category": "法器", "settlement_category": "回血",
        "uniqueness": "覆盖自定义法器的主动激活入口",
        "summary": "为自身回复3点生命",
        "costs_action": False,
        "effects": [{"verb": "heal", "target": "self", "amount": 3}],
    }
    assert engine.execute_action("define_resource", {"spec": spec})["success"]
    assert engine.state._relic_active(engine.state.player, "测试法器")

    before = engine.state.player.actions_used_this_round
    used = engine.execute_action("activate_resource", {"name": "测试法器"})
    assert used["success"], used
    assert engine.state.player.current_hp == 43
    assert engine.state.player.actions_used_this_round == before


def test_define_consumable_uses_declared_effects_and_durability():
    """消耗品：走 consume_item，按声明结算，扣耐久，不占出手。"""
    engine = _engine()
    _enemy(engine)
    engine.state.player.current_hp = 40
    spec = json.loads((EXAMPLES / "consumable_huichun.json").read_text(encoding="utf-8"))
    assert engine.execute_action("define_resource", {"spec": spec})["success"]

    item = next(c for c in engine.state.relics if c.name == "回春散")
    before = engine.state.player.actions_used_this_round
    used = engine.execute_action("use_relic", {"name": "回春散"})
    assert used["success"], used
    assert engine.state.player.current_hp == 55
    assert item.current_uses == 1
    assert engine.state.player.actions_used_this_round == before


def test_examples_load_without_code_changes():
    """数据驱动：整个目录一次载入，四类资源各至少一件。"""
    registered = custom_resources.load_specs(EXAMPLES)
    categories = {resource.category for resource in registered}
    assert categories == {"道纹", "遗物"}
    assert len(registered) == 4


def test_custom_resource_batch_rejects_all_items_without_partial_registration_or_grant():
    engine = _engine()
    monster = _enemy(engine)
    valid = {
        "name": "批量残烛", "category": "遗物", "settlement_category": "无", "uniqueness": "测试批量原子性",
        "summary": "回始获得2点法力",
        "trigger": {"kind": "phase", "key": "round_start"},
        "effects": [{"verb": "mana", "target": "self", "amount": 2}],
    }
    invalid = {
        "name": "批量坏器", "category": "法器", "settlement_category": "无", "uniqueness": "测试批量原子性",
        "effects": [{"verb": "not_a_verb", "target": "self", "amount": 2}],
    }

    result = engine.execute_action("define_resource", {
        "specs": [valid, invalid], "recipient_ref": monster.runtime_id})

    assert not result["success"]
    assert custom_resources.get("批量残烛") is None
    assert custom_resources.get("批量坏器") is None
    assert not any(r.name == "批量残烛" for r in monster.relics)
    assert not any(r.name == "批量残烛" for r in engine.state.relics)


def test_custom_resource_batch_rejects_duplicate_names_before_registration():
    engine = _engine()
    first = {
        "name": "重名资源", "category": "遗物", "settlement_category": "无", "uniqueness": "测试批内重名",
        "trigger": {"kind": "phase", "key": "round_start"},
        "effects": [{"verb": "mana", "target": "self", "amount": 1}],
    }
    second = dict(first, summary="第二份同名声明")
    result = engine.execute_action("define_resource", {"specs": [first, second]})
    assert not result["success"]
    assert custom_resources.get("重名资源") is None
    assert not any(r.name == "重名资源" for r in engine.state.relics)


def test_custom_relic_can_be_granted_to_and_trigger_on_monster():
    engine = _engine()
    monster = _enemy(engine)
    spec = {
        "name": "怪物残烛", "category": "遗物", "settlement_category": "无", "uniqueness": "测试怪物持有路径",
        "summary": "回始获得2点法力",
        "trigger": {"kind": "phase", "key": "round_start"},
        "effects": [{"verb": "mana", "target": "self", "amount": 2}],
    }
    result = engine.execute_action("define_resource", {
        "spec": spec, "recipient_ref": monster.runtime_id})
    assert result["success"], result
    assert any(r.name == "怪物残烛" for r in monster.relics)
    assert not any(r.name == "怪物残烛" for r in engine.state.relics)

    monster.current_mana = 0
    engine.combat._dispatch_phase("round_start", target=monster)
    assert monster.current_mana == 2


def test_custom_passive_artifact_triggers_only_for_monster_holder():
    engine = _engine()
    monster = _enemy(engine)
    spec = {
        "name": "怪物潮铃", "category": "法器", "settlement_category": "无", "uniqueness": "测试怪物法器持有路径",
        "trigger": {"kind": "phase", "key": "round_start"},
        "effects": [{"verb": "mana", "target": "self", "amount": 2}],
    }
    result = engine.execute_action("define_resource", {
        "spec": spec, "recipient_ref": monster.runtime_id})
    assert result["success"], result
    assert engine.state._relic_active(monster, "怪物潮铃")
    assert "怪物潮铃" not in engine.state.artifacts_owned

    monster.current_mana = 0
    engine.combat._dispatch_phase("round_start", target=monster)
    assert monster.current_mana == 2


def test_monster_resource_rejects_non_object_declaration_without_crashing():
    engine = _engine()
    monster = _enemy(engine)
    result = engine.execute_action("define_resource", {
        "specs": [None], "recipient_ref": monster.runtime_id})
    assert not result["success"]
    assert "对象" in result["error"]


def test_custom_active_artifact_can_be_activated_by_monster_holder():
    engine = _engine()
    monster = _enemy(engine)
    monster.current_hp = 40
    spec = {
        "name": "怪物疗匣", "category": "法器", "settlement_category": "回血", "uniqueness": "测试怪物主动法器路径",
        "effects": [{"verb": "heal", "target": "self", "amount": 7}],
    }
    result = engine.execute_action("define_resource", {
        "spec": spec, "recipient_ref": monster.runtime_id})
    assert result["success"], result
    engine.state.turn_side = "opponent_side"
    used = engine.execute_action("activate_resource", {
        "name": "怪物疗匣", "owner_ref": monster.runtime_id})
    assert used["success"], used
    assert monster.current_hp == 47


# ==================== 边界 ====================

def test_daowen_is_in_battle_only_unless_out_of_combat_true():
    """边界：默认局内；声明 out_of_combat=True 才允许局外发动。"""
    spec = json.loads((EXAMPLES / "dao_wen_shifeng.json").read_text(encoding="utf-8"))
    engine = _engine("pre_battle")
    assert engine.execute_action("define_resource", {"spec": spec})["success"]
    denied = engine.execute_action("use_daowen", {
        "daowen_name": "试锋", "x": 1, "target_ref": "enemy:0"})
    assert not denied["success"] and "局外发动须条文明示" in denied["error"]

    from engine.models import Entity
    engine.state.enemies.append(Entity(name="路人", entity_type="怪物",
                                       blood_limit=10, current_hp=10,
                                       ))
    spec_out = dict(spec, name="试锋", out_of_combat=True)
    custom_resources.clear()
    engine.state.player.dao_wen.pop("试锋", None)
    assert engine.execute_action("define_resource", {"spec": spec_out})["success"]
    allowed = engine.execute_action("use_daowen", {
        "daowen_name": "试锋", "x": 1, "target_ref": "enemy:0"})
    assert allowed["success"], allowed
    assert engine.state.player.actions_used_this_round == 0


def test_relic_with_x_is_rejected():
    """边界：遗物不得含 X —— 即使只是把 2 写成 2*X。"""
    spec = {
        "name": "违规遗物", "category": "遗物", "settlement_category": "无",
        "uniqueness": "测试用",
        "trigger": {"kind": "phase", "key": "round_start"},
        "effects": [{"verb": "mana", "target": "self", "amount": "X"}],
    }
    with pytest.raises(custom_resources.CustomResourceError):
        custom_resources.register(spec)


def test_triggered_consumable_cannot_be_used_manually():
    """边界：被动型消耗品只能由触发结算，手动使用应被拒绝且不扣耐久。"""
    engine = _engine()
    _enemy(engine)
    spec = {
        "name": "余烬粉", "category": "消耗品", "settlement_category": "无", "uses": 2,
        "summary": "受到伤害后获得 5 点格挡",
        "trigger": {"kind": "phase", "key": "round_end"},
        "effects": [{"verb": "shield", "target": "self", "amount": 5}],
    }
    assert engine.execute_action("define_resource", {"spec": spec})["success"]
    item = next(c for c in engine.state.relics if c.name == "余烬粉")
    denied = engine.execute_action("use_relic", {"name": "余烬粉"})
    assert not denied["success"]
    assert "被动触发型" in denied["error"]
    assert item.current_uses == 2


# ==================== 错误输入 ====================

@pytest.mark.parametrize("bad_spec, keyword", [
    ({"name": "缺基", "category": "道纹", "settlement_category": "伤害", "uniqueness": "x",
      "cost": {"type": "法力", "amount": "X"},
      "effects": [{"verb": "damage", "amount": "X"}]}, "base_daowen"),
    ({"name": "三字名", "category": "道纹", "settlement_category": "伤害", "base_daowen": "杀伐", "uniqueness": "x",
      "cost": {"type": "法力", "amount": "X"},
      "effects": [{"verb": "damage", "amount": "X"}]}, "二字"),
    ({"name": "缺X", "category": "道纹", "settlement_category": "伤害", "base_daowen": "杀伐", "uniqueness": "x",
      "cost": {"type": "法力", "amount": 1},
      "effects": [{"verb": "damage", "amount": 3}]}, "X"),
    ({"name": "怪词", "category": "道纹", "settlement_category": "伤害", "base_daowen": "杀伐", "uniqueness": "x",
      "cost": {"type": "法力", "amount": "X"},
      "effects": [{"verb": "not_a_verb", "amount": "X"}]}, "未注册"),
    ({"name": "非法时机", "category": "遗物", "settlement_category": "无", "uniqueness": "x", "trigger": 1,
      "effects": [{"verb": "mana", "target": "self", "amount": 2}]}, "trigger"),
    ({"name": "无可比", "category": "法器", "settlement_category": "无",
      "effects": [{"verb": "mana", "target": "self", "amount": 2}]}, "uniqueness"),
    ({"name": "零耐久", "category": "消耗品", "settlement_category": "回血", "uses": 0,
      "effects": [{"verb": "heal", "target": "self", "amount": 1}]}, "uses"),
])
def test_illegal_declarations_are_rejected(bad_spec, keyword):
    """错误：非法声明必须被校验器拒绝，不得静默降级。"""
    with pytest.raises(custom_resources.CustomResourceError) as excinfo:
        custom_resources.register(bad_spec)
    assert keyword in str(excinfo.value)


def test_builtin_name_collision_is_rejected():
    """错误：与内建资源重名必须拒绝（命名全宇宙唯一）。"""
    engine = _engine()
    spec = {"name": "杀伐", "category": "道纹", "settlement_category": "伤害", "base_daowen": "杀伐", "uniqueness": "重名测试",
            "cost": {"type": "法力", "amount": "X"},
            "effects": [{"verb": "damage", "amount": "X"}]}
    result = engine.execute_action("define_resource", {"spec": spec})
    assert not result["success"] and "重名" in result["error"]


def test_expression_engine_rejects_code_execution():
    """错误：数值表达式只能算数，不能执行任意代码。"""
    for expression in ("__import__('os').system('true')", "open('/tmp/x')", "X.real"):
        with pytest.raises(custom_resources.CustomResourceError):
            custom_resources.evaluate(expression, 1)


def test_custom_daowen_requires_existing_non_derived_base():
    spec = json.loads((EXAMPLES / "dao_wen_shifeng.json").read_text(encoding="utf-8"))
    from engine import derivatives
    # 2026-12-21：连击等原衍生池 10 牌已是普通后天，不再是衍生母本禁区。
    assert not derivatives.is_derivative("连击")
    for invalid_base, expected in (("不存在", "不存在"),):
        invalid = dict(spec, name="试验", base_daowen=invalid_base)
        with pytest.raises(custom_resources.CustomResourceError, match=expected):
            custom_resources.register(invalid)
    custom_resources.register(spec)
    invalid = dict(spec, name="试验", base_daowen="试锋")
    with pytest.raises(custom_resources.CustomResourceError, match="衍生道纹"):
        custom_resources.register(invalid)


def test_custom_daowen_is_indexed_as_derivative_of_its_base():
    spec = json.loads((EXAMPLES / "dao_wen_shifeng.json").read_text(encoding="utf-8"))
    custom_resources.register(spec)
    from engine import derivatives
    assert derivatives.is_derivative("试锋")
    assert derivatives.parent_of("试锋") == "杀伐"
    assert "试锋" in derivatives.pool_of("杀伐")
    assert "试锋" not in derivatives.pool_of("再生")
    from engine.daowen import ResonanceEngine
    for resonance in ("转换", "反转", "曲解"):
        assert ResonanceEngine.find_transformations("试锋", resonance) == []


def test_resources_survive_registry_rebuild():
    """注册表重建（register_all）后自定义道纹仍在——不需要改核心代码。"""
    spec = json.loads((EXAMPLES / "dao_wen_shifeng.json").read_text(encoding="utf-8"))
    custom_resources.register(spec)
    DaoWenEngine.register_all()
    assert "试锋" in DaoWenEngine._registry


def test_clear_unregisters_mechanisms():
    """回归：清理自定义资源必须同时摘掉机制，不能留下幽灵触发。"""
    spec = json.loads((EXAMPLES / "relic_canzhu.json").read_text(encoding="utf-8"))
    custom_resources.register(spec)
    assert any(name.startswith("自定义遗物·") for name in MECHANISMS.names())
    custom_resources.clear()
    assert not any(name.startswith("自定义遗物·") for name in MECHANISMS.names())


def test_durable_trigger_uses_only_its_owner_after_load(tmp_path):
    engine = _engine()
    engine.save_dir = str(tmp_path)
    monster = _enemy(engine)
    spec = {"name": "归主铃", "category": "消耗品", "settlement_category": "无", "uses": 2,
            "trigger": {"kind": "phase", "key": "round_start"},
            "effects": [{"verb": "mana", "target": "self", "amount": 2}]}
    assert engine.execute_action("define_resource", {
        "spec": spec, "recipient_ref": monster.runtime_id})["success"]
    assert custom_resources.get("归主铃").spec["category"] == "遗物"
    assert engine.save_game("holder")["success"]
    custom_resources.clear()
    assert engine.load_game("holder")["success"]
    monster = engine.state.enemies[0]
    item = engine.state._relic_object(monster, "归主铃")
    monster.current_mana = 0
    for enabled, expected in [(False, 2), (True, 1), (True, 0), (True, 0)]:
        item.enabled = enabled
        engine.combat._dispatch_phase("round_start", target=monster)
        assert item.current_uses == expected
        assert monster.current_mana == (2 - expected) * 2


def test_active_custom_relic_respects_seal_and_action_cost():
    engine = _engine()
    _enemy(engine)
    spec = {"name": "迟铃", "category": "遗物", "settlement_category": "无", "uniqueness": "付出出手测试",
            "costs_action": True,
            "effects": [{"verb": "mana", "target": "self", "amount": 2}]}
    assert engine.execute_action("define_resource", {"spec": spec})["success"]
    engine.state.sealed_relics["迟铃"] = 1
    assert not engine.execute_action("activate_resource", {"name": "迟铃"})["success"]
    player = engine.state.player
    assert player.actions_used_this_round == 0
    engine.state.sealed_relics.clear()
    assert engine.execute_action("use_relic", {"name": "迟铃"})["success"]
    assert player.actions_used_this_round == 1
    assert engine.state._relic_object(player, "迟铃").current_uses is None
