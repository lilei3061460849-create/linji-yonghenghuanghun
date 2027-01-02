# 层级：规则层
"""第三批§2：伤害分段排序删除固定序——格挡与化力按生效先后（effect_sequence）双序结算。

同一目标身上的两个可排序段：
- 格挡段（gain_shield 时以实体统一时钟打戳，取现存最早批次戳）；
- 化力段（add_status 的 effect_sequence，合并刷新时随新施加刷新）。

- 格挡先生效：先吸收，剩余伤害再由化力全额抵消（剩余为 0 时化力层数照样消耗，
  与化力条文「0伤害照样消耗1层」一致）；
- 化力先生效：先全额抵消当次伤害实例，格挡不被消耗。
"""
from engine.models import StatusEffect
from tests.test_spell_executor_semantics import _state


def _huali_charges(entity):
    return sum(int(s.value or 0) for s in entity.status_effects
               if s.name == "化力" and not s.is_expired)


def _add_huali(entity, layers=1):
    entity.add_status(StatusEffect(name="化力", remaining_rounds=-1, value=layers))


def test_shield_gained_before_huali_absorbs_first():
    _state_obj, combat, player, enemy = _state()
    player.gain_shield(6)
    _add_huali(player, 1)
    detail = combat._apply_hostile_damage(player, 10, source=enemy)
    assert detail.get("blocked_by") == "化力"
    assert detail.get("shield_absorbed") == 6
    assert detail.get("huali_absorbed") == 4
    assert player.current_hp == 100
    assert player.shield == 0
    assert _huali_charges(player) == 0


def test_huali_applied_before_shield_nullifies_first():
    _state_obj, combat, player, enemy = _state()
    _add_huali(player, 1)
    player.gain_shield(6)
    detail = combat._apply_hostile_damage(player, 10, source=enemy)
    assert detail.get("blocked_by") == "化力"
    assert detail.get("shield_absorbed") == 0
    assert detail.get("huali_absorbed") == 10
    assert player.current_hp == 100
    assert player.shield == 6
    assert _huali_charges(player) == 0


def test_shield_absorbs_all_still_consumes_huali_layer():
    _state_obj, combat, player, enemy = _state()
    player.gain_shield(6)
    _add_huali(player, 1)
    detail = combat._apply_hostile_damage(player, 4, source=enemy)
    assert player.current_hp == 100
    assert player.shield == 2
    assert _huali_charges(player) == 0
    assert detail.get("shield_absorbed") == 4


def test_shield_without_huali_settles_as_before():
    _state_obj, combat, player, enemy = _state()
    player.gain_shield(6)
    combat._apply_hostile_damage(player, 10, source=enemy)
    assert player.current_hp == 96 and player.shield == 0


def test_huali_without_shield_unchanged():
    _state_obj, combat, player, enemy = _state()
    _add_huali(player, 1)
    detail = combat._apply_hostile_damage(player, 10, source=enemy)
    assert detail.get("blocked_by") == "化力"
    assert detail.get("huali_absorbed") == 10 and player.current_hp == 100
    assert _huali_charges(player) == 0


def test_cost_damage_does_not_consume_huali():
    _state_obj, combat, player, enemy = _state()
    player.gain_shield(6)
    _add_huali(player, 1)
    combat._apply_hostile_damage(player, 10, damage_type="代价", source=enemy)
    assert _huali_charges(player) == 1
