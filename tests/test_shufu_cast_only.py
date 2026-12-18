"""【束缚】禁止目标发动先天道纹（2026-12-13 用户裁定）。

束缚只禁止发动先天道纹，不禁止后天道纹、施法流程、闪避与使用物品。
"""

from engine.daowen import DaoWenEngine
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity, StatusEffect
from tests.monster_phase_support import resolve_monster_phase
from tests.test_reincarnator_basic_attack import _engine


def _bound_engine(tmp_path, suffix="innate_only"):
    engine = _engine(
        f"shufu_{tmp_path.name}_{suffix}",
        blood_points=1, speed_points=8, mana_points=16,
    )
    player = engine.state.player
    player.add_status(StatusEffect(
        name="束缚", remaining_rounds=2, value=1, source="测试束缚"))
    target = Entity(
        name="靶尸", entity_type="怪物", blood_limit=200, current_hp=200,
        speed_limit=0, current_speed=0, mana_limit=1, current_mana=1,
    )
    engine.state.enemies[:] = [target]
    return engine, player, target


def test_shufu_calculation_forbids_only_innate_daowen():
    target = Entity(name="目标", entity_type="轮回者")
    calc = DaoWenEngine.calculate_shufu(3, target=target)
    assert calc["duration"] == 3
    # 2026-12-13 用户裁定：束缚只禁止发动先天道纹，不禁止后天道纹。
    assert "无法发动先天道纹" in calc["effect"]
    assert "无法发动先天道纹" in calc["summary"]
    assert "持续3" in calc["summary"]


def test_bound_actor_can_take_other_actions_and_is_not_cast_only(tmp_path):
    engine, player, _target = _bound_engine(tmp_path)
    assert engine.combat.can_act(player)
    for action_type in ("cast", "define_spell", "focus", "use_relic"):
        assert engine.combat.can_act(player, action_type=action_type)
    available = engine.get_available_actions()
    action_types = {action["action_type"] for action in available["actions"]}
    assert "cast" in action_types
    assert "binding_restriction" not in available
    # （旧「束缚时 prepare_attack 直接拒绝」随2026-12-09攻击流程删除，
    #  道纹直发被拒由 test_bound_actor_cannot_activate_innate_daowen_directly 锁定。）


def test_bound_actor_cannot_activate_innate_daowen_directly(tmp_path):
    engine, player, _target = _bound_engine(tmp_path)
    # 化力是先天道纹，应被束缚阻止。
    player.dao_wen["化力"] = player.dao_wen.get("化力") or DaoWenEngine.register_all() or player.dao_wen.get("化力")
    # 确保持有先天道纹
    if "化力" not in player.dao_wen:
        from engine.models import DaoWen, DaoWenInstance
        player.dao_wen["化力"] = DaoWenInstance(DaoWen(name="化力", formula="", cost_type="消耗", cost_formula="X", effect_formula=""), x_value=1)
    direct = engine.execute_action("use_daowen", {
        "daowen_name": "化力", "x": 1, "target_ref": "enemy:0",
    })
    assert not direct["success"], direct
    assert "无法发动先天道纹" in direct["error"]


def test_bound_actor_can_still_activate_acquired_daowen(tmp_path):
    """2026-12-13 裁定：束缚只禁先天道纹，后天道纹可正常发动。"""
    engine, player, target = _bound_engine(tmp_path, "acquired")
    # 杀伐不是先天道纹，束缚下应可发动
    result = engine.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1, "target_ref": "enemy:0",
    })
    assert result["success"], result


def test_bound_actor_can_still_cast_spell_flow(tmp_path):
    engine, player, target = _bound_engine(tmp_path, "spell_flow")
    result = engine.execute_action("cast", {
        "flow": "发动杀伐X于目标",
        "steps": [{"x": 1, "dodge": False, "trigger_spell_choices": {}}],
        "target_ref": "enemy:0",
    })
    assert result["success"], result
    assert target.current_hp < 200
    assert player.has_status("束缚")


def test_bound_target_keeps_passive_attack_responses_and_items(tmp_path):
    """2026-12-09 攻击流程删除：防守方逐击选项窗口（_attack_defender_options /
    pending_attack）随之废止。受束缚的受击方仍可闪避与使用道具（都不是道纹）。
    2026-12-10：招架已删除，原“招架被束缚拒绝”分支移除。"""
    engine, player, target = _bound_engine(tmp_path, "responses")
    engine.state.consumables = [Consumable("应急药", "回复1", 1, 1)]
    # 闪避不是道纹：受束缚的受击方照常可闪
    dodged = engine.combat.resolve_attack(
        target, player, dodge=True, allocated_damage=5)
    assert dodged.get("dodge_success") is True, dodged
    # 道具不是道纹：受束缚照常可用（不消耗出手）
    used = engine.execute_action("use_relic", {"name": "应急药"})
    assert used.get("success"), used


def test_shackling_item_status_only_blocks_innate_daowen(tmp_path):
    engine, player, target = _bound_engine(tmp_path, "item_status")
    player.status_effects.clear()
    target.entity_type = "轮回者"
    target.add_status(StatusEffect(
        name="束缚", remaining_rounds=2, value=1, source="镇魂铁钉"))
    assert engine.combat.can_act(target)
    assert engine.combat.can_act(target, action_type="cast")
