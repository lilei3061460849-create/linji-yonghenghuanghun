# 层级：实现层
"""重构2（2026-11-01）：`Entity.__setattr__` 焊死「当前值 ≤ 上限」。

不再依赖调用方自觉调用 `clamp_immortal_body`：
- current_hp ≤ 血限（豁免：【增殖】的无限血限状态；2026-12-27 遗物【猩红果实】已整件删除）
- current_mana ≤ 法限（豁免：【涌潮】的无限法限状态；遗物【苍白之花】已整件删除）
- current_speed ≤ 速限（无豁免）

封顶在实体绑定战斗引擎后无条件生效；模型层/局外构造期不施加，
避免与「先写当前值、后写上限」的初始化/反序列化顺序打架。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import Entity, Relic, StatusEffect


def _engine_with_player(name="贾凡"):
    e = GameEngine(autosave=False, rng_seed=3)
    player = Entity(name, "轮回者", blood_limit=60, current_hp=60,
                    mana_limit=30, current_mana=30, )
    e.state.player = player
    e.state.phase = "in_combat"
    e.combat._bind_hp_hook(player)          # 绑定战斗引擎＝进入上限生效上下文
    return e, player


def test_current_hp_never_exceeds_blood_limit():
    e, p = _engine_with_player()
    p.current_hp = 999
    assert p.current_hp == 60


def test_current_mana_never_exceeds_mana_limit():
    e, p = _engine_with_player()
    p.current_mana = 999
    assert p.current_mana == 30


def test_speed_fields_retired():
    e, p = _engine_with_player()
    # Issue #150 P3：速度/速限整体退役，字段不复存在。
    assert not hasattr(p, "current_speed") and not hasattr(p, "speed_limit")


def test_clamping_is_not_bypassable_by_augmented_assignment():
    e, p = _engine_with_player()
    p.current_hp += 500
    p.current_mana += 500
    assert (p.current_hp, p.current_mana) == (60, 30)


def test_zengzhi_status_exempts_hp_only():
    # 无限血限状态只放开当前生命；当前法力仍受[法限]钳制。
    e, p = _engine_with_player()
    p.add_status(StatusEffect("无限血限", -1, 1, "增殖"))
    p.current_hp = 100
    assert p.current_hp == 100, "无限血限：当前生命可超[血限]"
    p.current_mana = 100
    assert p.current_mana == 30, "豁免只作用于当前生命"


def test_yongchao_status_exempts_mana_only():
    # 无限法限状态只放开当前法力；当前生命仍受[血限]钳制。
    e, p = _engine_with_player()
    p.add_status(StatusEffect("无限法限", -1, 1, "涌潮"))
    p.current_mana = 100
    assert p.current_mana == 100, "无限法限：当前法力可超[法限]"
    p.current_hp = 100
    assert p.current_hp == 60


def test_proliferation_exempts_hp():
    e, p = _engine_with_player()
    p.add_status(StatusEffect("无限血限", -1, 1, "增殖"))
    p.current_hp = 200
    assert p.current_hp == 200


def test_heal_cannot_overheal_without_exemption():
    e, p = _engine_with_player()
    p.current_hp = 50
    detail = p.heal(50)
    assert p.current_hp == 60
    assert detail["actual_heal"] == 10 and detail["overheal"] == 40


def test_heal_no_longer_takes_allow_overflow():
    import inspect
    from engine.models import Entity as E
    params = inspect.signature(E.heal).parameters
    assert "allow_overflow" not in params, "死参数已删除"


def test_apply_heal_respects_zengzhi_exemption_out_of_combat():
    """局外（未绑定战斗引擎）也必须认同一豁免口径，否则会造出局外过疗。"""
    e = GameEngine(autosave=False, rng_seed=3)
    p = Entity("贾凡", "轮回者", blood_limit=40, current_hp=40,
               mana_limit=10, current_mana=10, )
    e.state.player = p
    p.add_status(StatusEffect("无限血限", -1, 1, "增殖"))
    e.state.apply_heal(p, 40)
    assert p.current_hp == 80


def test_apply_heal_out_of_combat_without_relic_is_capped():
    e = GameEngine(autosave=False, rng_seed=3)
    p = Entity("贾凡", "轮回者", blood_limit=40, current_hp=40,
               mana_limit=10, current_mana=10, )
    e.state.player = p
    e.state.relics = []
    e.state.apply_heal(p, 40)
    assert p.current_hp == 40
