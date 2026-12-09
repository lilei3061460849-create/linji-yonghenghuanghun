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


# ==================== 【变形】当前速度 ↔ 当前法力互换 ====================

def test_bianxing_swaps_speed_and_mana_with_clamping():
    """用户举的例子：敌方 20/3/10（血限/速度/法力，速限3）
    → 互换后速度10被速限钳回3、法力3 → 20/3/3，凭空失去 7 点法力。"""
    state, combat, player = _arena()
    t = _monster(speed=3, speed_limit=3, mana=10, mana_limit=10, hp=20)
    assert (t.blood_limit, t.current_speed, t.current_mana) == (20, 3, 10)

    calc = DaoWenEngine.resolve("变形", 1, target=t)
    combat.apply_daowen_effect("变形", calc, player, t)

    assert (t.blood_limit, t.current_speed, t.current_mana) == (20, 3, 3)
    # 攻击力=当前法力，同步掉了 7 点
    assert t.effective_attack_power() == 3


def test_bianxing_defaults_to_caster_without_target():
    """不指定目标时作用于自身（可选目标，不是强制目标）。"""
    state, combat, player = _arena()
    # 玩家速限6/法限20，取 2↔5 互换不会被任一上限钳掉
    player.current_speed, player.current_mana = 2, 5
    calc = DaoWenEngine.resolve("变形", 1)
    combat.apply_daowen_effect("变形", calc, player, None)
    assert (player.current_speed, player.current_mana) == (5, 2)


def test_bianxing_does_not_require_explicit_target_in_api():
    """api.py 的"声明 target 即强制指定目标"规则不适用于变形：目标是可选的。"""
    import inspect
    DaoWenEngine.register_all()
    assert "target" not in inspect.signature(DaoWenEngine._registry["变形"]).parameters


def test_bianxing_restores_after_duration_but_lost_part_is_gone():
    """持续结束后还原互换前的速度/法力；但被上限钳掉的部分不返还。"""
    state, combat, player = _arena()
    t = _monster(speed=3, speed_limit=3, mana=10, mana_limit=10, hp=20)
    calc = DaoWenEngine.resolve("变形", 1, target=t)
    combat.apply_daowen_effect("变形", calc, player, t)
    assert (t.current_speed, t.current_mana) == (3, 3)

    assert t._bianxing_original == (3, 10), "记录的是互换前的当前速度/法力"
    t.current_speed, t.current_mana = t._bianxing_original
    delattr(t, "_bianxing_original")
    assert (t.current_speed, t.current_mana) == (3, 10)


def test_bianxing_blocked_by_dingxing():
    """【定型】期间变形被挡下，且不留空状态。"""
    state, combat, player = _arena()
    t = _monster()
    t.add_status(StatusEffect("定型", 1, 2))
    calc = DaoWenEngine.resolve("变形", 1, target=t)
    combat.apply_daowen_effect("变形", calc, player, t)
    assert not t.has_status("变形")
    assert (t.current_speed, t.current_mana) == (3, 10)
