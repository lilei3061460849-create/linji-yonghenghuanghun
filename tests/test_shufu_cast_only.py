"""【束缚】禁止目标发动一切道纹（含以攻击行动发动的【太极】）的回归测试。

2026-12-06 用户裁定：【束缚】不设太极豁免；受束缚角色仍可施法流程、闪避与使用物品，
但临时主动发动【招架】（道纹）与【太极】攻击都被拒绝。
"""

from engine.daowen import DaoWenEngine
from engine.models import Consumable, Entity, StatusEffect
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


def test_shufu_calculation_forbids_all_daowen_including_taiji():
    target = Entity(name="目标", entity_type="轮回者")
    calc = DaoWenEngine.calculate_shufu(3, target=target)
    assert calc["duration"] == 3
    assert "无法发动道纹" in calc["effect"] and "太极" in calc["effect"]
    assert "无法发动道纹" in calc["summary"]
    assert "持续3" in calc["summary"]


def test_bound_actor_can_take_other_actions_and_is_not_cast_only(tmp_path):
    engine, player, _target = _bound_engine(tmp_path)
    assert engine.combat.can_act(player)
    for action_type in ("cast", "define_spell", "focus", "consume_item"):
        assert engine.combat.can_act(player, action_type=action_type)
    available = engine.get_available_actions()
    action_types = {action["action_type"] for action in available["actions"]}
    assert "cast" in action_types
    assert "binding_restriction" not in available
    # 【太极】也是道纹：受【束缚】时 prepare 直接拒绝，零副作用。
    assert engine.execute_action("prepare_attack", {"actor_ref": "player:0"})["success"] is False


def test_bound_actor_cannot_activate_innate_daowen_directly(tmp_path):
    engine, _player, _target = _bound_engine(tmp_path)
    direct = engine.execute_action("use_daowen", {
        "daowen_name": "杀伐", "x": 1, "target_ref": "enemy:0",
    })
    assert not direct["success"], direct
    assert "无法发动道纹" in direct["error"]

    via_cast = engine.execute_action("cast", {
        "kind": "daowen", "daowen_name": "杀伐", "x": 1,
        "target_ref": "enemy:0",
    })
    assert not via_cast["success"], via_cast
    assert "无法发动道纹" in via_cast["error"]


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
    engine, player, _target = _bound_engine(tmp_path, "responses")
    engine.state.consumables = [Consumable("应急药", "回复1", 1, 1)]
    pending = {
        "options": {
            "actor_ref": "enemy:0",
            "target_options": [{
                "ref": "player:0", "name": player.name,
                # 招架是【庇护】衍生道纹：不持有就不能宣告（旧夹具默认值已过时）
                "can_dodge": True, "can_parry": False, "can_blood_shadow": True,
                "blood_shadow_cost_share_target_options": [], "spell_options": {},
            }],
        },
        "hit_index": 0,
        "declared": {"target_ref": "player:0", "damage": 1},
    }
    engine.state.pending_attack = pending
    options = engine._attack_defender_options(pending, "player:0")
    assert options["can_tank"] is True
    assert options["can_dodge"] is True
    assert options["can_blood_shadow"] is True
    # 【招架】是【庇护】的衍生道纹（2026-12-06）：作为道纹受【束缚】限制，不能临时主动发动；
    # 闪避、血影与道具不是道纹，照常可用。
    assert "parry_via_spell" not in options
    assert options.get("can_parry") is False
    assert options["can_use_item"] is True
    assert options["item_options"][0]["name"] == "应急药"


def test_shackling_item_status_only_blocks_innate_daowen(tmp_path):
    engine, player, target = _bound_engine(tmp_path, "item_status")
    player.status_effects.clear()
    target.entity_type = "轮回者"
    target.add_status(StatusEffect(
        name="束缚", remaining_rounds=2, value=1, source="镇魂铁钉"))
    assert engine.combat.can_act(target)
    assert engine.combat.can_act(target, action_type="cast")
