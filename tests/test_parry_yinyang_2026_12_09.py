"""2026-12-09 用户裁定：【招架】逐击结算、【阴阳】自选每击伤害、【太极】删除。

- 招架 X：支付 X 点法力（不返还）；每击原始伤害 d、目标当前法力 m：
  d=0 → 消耗1层、不受伤；0<d<m → 完全免疫、不消耗层；d≥m → 消耗1层，承受 d−m。
- 阴阳 X：支付 X 法力，X 次伤害，每击由施法者自选（非负整数），总和 ≤ X²；未指定时每击 X。
- 太极：已删除，不在道纹注册表、不由任何角色持有。
"""
import pytest

from engine.api import GameEngine
from engine.combat import CombatEngine
from engine.daowen import DaoWenEngine
from engine.gamedata import MARTIAL_DAOWEN, MONSTER_DEFAULT_MARTIAL
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect

DaoWenEngine.register_all()


# ---- 招架：逐击纯函数 -------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    (0, (0, True, True)),     # 0 伤害：消耗1层，免疫（0 伤）
    (8, (0, False, True)),    # 0<8<10：完全免疫，不消耗层
    (10, (0, True, False)),   # 10-10=0：消耗1层
    (12, (2, True, False)),   # 12-10=2：消耗1层，承受2
])
def test_parry_hit_adjust_matches_ruling_table(raw, expected):
    assert CombatEngine.parry_hit_adjust(raw, 10) == expected


# ---- 招架：引擎内逐击结算 ----------------------------------------------------

def _duel():
    engine = GameEngine(autosave=False)
    player = Entity("轮回者", "轮回者", blood_limit=200, current_hp=200,
                    mana_limit=200, current_mana=10, speed_limit=4, current_speed=4)
    monster = Entity("靶怪", "怪物", blood_limit=100, current_hp=100,
                     mana_limit=50, current_mana=3, speed_limit=2, current_speed=2)
    engine.state.player = player
    engine.state.friends = []
    engine.state.employees = []
    engine.state.temp_friends = []
    engine.state.enemies = [monster]
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.state.current_round = 2
    engine.combat._bind_existing_hp_hooks()
    return engine, player, monster


def _pre_parry(target, layers):
    target.add_status(StatusEffect(name="招架", remaining_rounds=-1, value=layers, source="招架"))


def _layers(target):
    return next((s.value for s in target.status_effects if s.name == "招架"), 0)


def test_pre_parry_8_damage_immune_and_keeps_layers():
    engine, player, _ = _duel()
    _pre_parry(player, 1)
    player.current_mana = 10
    hp = player.current_hp
    out = engine.combat._apply_hostile_damage(player, 8, source=None)
    assert player.current_hp == hp
    assert _layers(player) == 1
    assert out["actual_damage"] == 0


def test_pre_parry_0_damage_consumes_a_layer_and_removes_at_zero():
    engine, player, _ = _duel()
    _pre_parry(player, 1)
    player.current_mana = 10
    engine.combat._apply_hostile_damage(player, 0, source=None)
    assert not player.has_status("招架")


def test_pre_parry_10_damage_consumes_layer_and_takes_nothing():
    engine, player, _ = _duel()
    _pre_parry(player, 1)
    player.current_mana = 10
    hp = player.current_hp
    engine.combat._apply_hostile_damage(player, 10, source=None)
    assert player.current_hp == hp
    assert not player.has_status("招架")


def test_pre_parry_12_damage_consumes_layer_and_takes_two():
    engine, player, _ = _duel()
    _pre_parry(player, 1)
    player.current_mana = 10
    hp = player.current_hp
    engine.combat._apply_hostile_damage(player, 12, source=None)
    assert player.current_hp == hp - 2
    assert not player.has_status("招架")


# ---- 阴阳：每击自选 ---------------------------------------------------------

def test_yinyang_default_is_x_per_hit_and_totals_x_squared():
    calc = DaoWenEngine.resolve("阴阳", 3, target=None, caster=None)
    assert calc["hit_damages"] == [3, 3, 3]
    assert calc["hits"] == 3 and calc["cost"] == 3


def test_yinyang_allocation_rules():
    assert DaoWenEngine.yinyang_allocation_error(2, [5, 0]) is not None   # 总和5>X²=4
    assert DaoWenEngine.yinyang_allocation_error(2, [4, 0]) is None       # 总和恰为4
    assert DaoWenEngine.yinyang_allocation_error(2, [1, 1, 1]) is not None  # 击数≠X
    assert DaoWenEngine.yinyang_allocation_error(2, [-1, 2]) is not None  # 负数
    assert DaoWenEngine.yinyang_allocation_error(2, [1.5, 1]) is not None  # 非整数


def test_yinyang_rejects_bad_allocation_in_calculation():
    with pytest.raises(ValueError):
        DaoWenEngine.resolve("阴阳", 2, target=None, caster=None, hit_damages=[5, 0])


# ---- 太极：删除 -------------------------------------------------------------

def test_taiji_is_removed_from_registry_and_from_every_default_holder():
    assert "太极" not in DaoWenEngine._registry
    assert MARTIAL_DAOWEN == ()
    assert MONSTER_DEFAULT_MARTIAL == ()
    monster = Entity("靶怪", "怪物", blood_limit=10, current_hp=10)
    assert "太极" not in monster.dao_wen
