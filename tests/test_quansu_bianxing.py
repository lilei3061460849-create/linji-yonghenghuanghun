"""【破碎】（原【全速】）与【变形】。

2026-12-07 用户裁定：【全速】改名为【破碎】，效果从「攻击次数锁定＝[速限]」
整体换成「使目标接下来受到的每次伤害额外复制X次，持续1」，支付法力X。
旧状态覆盖（models.effective_attack_count 的「全速」分支）与 effect_overrides
里的攻击次数域登记一并删除；本文件的旧断言改为「不再存在攻击次数覆盖」＋
【破碎】复制结算的两组检查。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.daowen import DaoWenEngine
from engine.models import Entity, GameState, StatusEffect


def _arena():
    state = GameState(phase="in_combat", combat_subphase="player_actions")
    player = Entity("轮回者", "轮回者", blood_limit=200, current_hp=200,
                    mana_limit=20, current_mana=20, speed_limit=6, current_speed=6,
                    attack_count=6, attack_power=20)
    state.player = player
    state.friends = []
    state.employees = []
    state.enemies = []
    state.current_round = 2
    return state, CombatEngine(state, DiceEngine()), player


def _monster(name="靶怪", speed=3, speed_limit=3, mana=10, mana_limit=10, hp=100):
    return Entity(name, "怪物", blood_limit=hp, current_hp=hp,
                  mana_limit=mana_limit, current_mana=mana,
                  speed_limit=speed_limit, current_speed=speed,
                  attack_count=speed, attack_power=mana)


# ==================== 【破碎】：伤害复制（取代旧【全速】）====================

def test_posui_replaces_quansu_registry_entry():
    """【全速】已从注册表消失，改名为【破碎】；不再有攻击次数锁定的计算键。"""
    from engine.daowen import DaoWenEngine as D
    D.register_all()
    assert "破碎" in D._registry and "全速" not in D._registry
    calc = D.resolve("破碎", 2)
    assert calc["damage_copy_times"] == 2
    assert calc["duration"] == 1
    assert calc["cost_type"] == "消耗" and calc["cost"] == 2      # 法力X
    assert "attack_count_to_speed_limit" not in calc
    # 新【迟滞】仍是另一条道纹：只做出手加价。
    chizhi = D.resolve("迟滞", 1)
    assert chizhi["action_cost_penalty"] == 1


def test_posui_no_longer_locks_attack_count_to_speed_limit():
    """旧【全速】的攻击次数覆盖已废止：被削速的角色不会因此补满。"""
    state, combat, player = _arena()
    player.current_speed = 2
    calc = DaoWenEngine.resolve("破碎", 2, target=player)
    combat.apply_daowen_effect("破碎", calc, player, player)
    assert player.effective_attack_count() == 2
    assert not player.has_status("全速")
    assert player.has_status("破碎")


def test_posui_copies_each_incoming_damage_x_more_times():
    """原伤害100、X=3 → 共承受 4 次 100（复制份数值与原伤害完全相同）。"""
    state, combat, player = _arena()
    m = _monster(hp=1000)
    state.enemies.append(m)
    calc = DaoWenEngine.resolve("破碎", 3, target=m)
    combat.apply_daowen_effect("破碎", calc, player, m)
    assert m.get_status_value("破碎") == 3

    detail = combat._apply_hostile_damage(m, 100, source=player)
    assert detail["actual_damage"] == 100
    copies = detail["posui"]["effects"]
    assert detail["posui"]["copies"] == 3
    assert [c["amount"] for c in copies] == [100, 100, 100]
    assert m.current_hp == 1000 - 400          # 1 份原件 + 3 份复制
    assert m.current_hp != 1000 - 103          # 不是【灼罪钉】式的"每次+1"


def test_posui_layers_are_single_window_and_copied_life_loss_is_recorded():
    """层数在入口一次性消费（不是逐次递减的次数量）；复制份计入失血账。"""
    state, combat, player = _arena()
    m = _monster(hp=1000)
    state.enemies.append(m)
    combat.apply_daowen_effect("破碎", DaoWenEngine.resolve("破碎", 2, target=m), player, m)
    first = combat._apply_hostile_damage(m, 50, source=player)
    assert first["posui"]["copies"] == 2 and len(first["posui"]["effects"]) == 2
    assert not m.has_status("破碎")            # 窗口已结束
    before_hp = m.current_hp
    second = combat._apply_hostile_damage(m, 50, source=player)
    assert "posui" not in second               # 不再复制
    assert m.current_hp == before_hp - 50
    assert any(record.get("subtype") == "damage_copy"
               for record in getattr(m, "_hp_loss_events", []))


def test_bianxing_uses_all_program_identities_and_expires_without_rewriting_resources():
    from engine.enums import EntityType
    state, combat, player = _arena()
    target = _monster()
    state.enemies.append(target)
    choices = combat.daowen_extra_choice_schema(player, "变形")["identity"]["options"]
    assert set(choices) == {kind.value for kind in EntityType}
    assert {"怪物", "轮回者", "微光者", "造物", "员工", "朋友", "赤族", "鲛族"} <= set(choices)
    for identity in choices:
        calc = DaoWenEngine.resolve("变形", 2, target=target, identity=identity)
        combat.apply_daowen_effect("变形", calc, player, target)
        assert target.entity_type == identity
        assert target.to_dict()["entity_type"] == identity
        assert target.base_entity_type == "怪物"
        target.tick_status_effects()
        assert target.entity_type == identity
        target.current_mana = 4
        target.tick_status_effects()
        assert target.entity_type == "怪物"
        assert (target.current_speed, target.current_mana) == (3, 4)


def test_bianxing_validates_before_spending_and_roundtrips():
    from tests.test_resource_daowen import _engine, _cast, _give
    engine, player, target, _ = _engine()
    _give(player, "变形")
    for params in ({}, {"identity": "不存在的身份"}, {"identity": "造物", "target_ref": ""}):
        assert not _cast(engine, "变形", 1, **params)["success"]
        assert player.current_mana == 100 and player.actions_used_this_round == 0
    result = _cast(engine, "变形", 2, identity="造物")
    assert result["success"], result
    assert player.current_mana == 98 and target.entity_type == "造物"
    restored = engine._deserialize_entity_full(engine._serialize_entity_full(target))
    assert restored.entity_type == "造物"
    restored.status_effects.clear()
    assert restored.entity_type == "怪物"


def test_bianxing_follows_transferred_status_not_original_target():
    state, combat, player = _arena()
    target = _monster()
    state.enemies.append(target)
    calc = DaoWenEngine.resolve("变形", 1, target=target, identity="员工")
    combat.apply_daowen_effect("变形", calc, player, target)
    player.add_status(target.status_effects.pop())
    assert (target.entity_type, player.entity_type) == ("怪物", "员工")
    player.tick_status_effects()
    assert player.entity_type == "轮回者"
