# 层级：规则层
"""遗物统一：持有者、操作者、启用状态与耐久分别结算。"""
import pytest

from engine.daowen import DaoWenEngine
from engine.models import Consumable, Entity, Relic
from tests.test_resource_daowen import _engine, _give, _cast


def test_mingmie_reduces_x_before_payment_including_legacy_durable_items():
    engine, player, target, _ = _engine()
    _give(player, '明灭')
    target.relics = [Relic('普通')]
    target.consumables = [Consumable('储能电池', '', 2, 3)]
    result = _cast(engine, '明灭', 5, relic_names=['普通', '储能电池'])
    assert result['success'], result
    assert result['calculation']['x'] == 2 and player.current_hp == 80 - 24
    assert not target.relics[0].enabled and not target.consumables[0].enabled
    assert target.consumables[0].current_uses == 2


def test_mingmie_empty_target_rejects_without_payment():
    engine, player, target, _ = _engine()
    target.relics.clear()
    result = _cast(engine, '明灭', 2, relic_names=[])
    assert not result['success'] and player.current_hp == 80 and player.actions_used_this_round == 0


@pytest.mark.parametrize('name', ['重铸', '回炉'])
def test_recast_does_not_charge_for_protected_relic(name):
    engine, player, target, _ = _engine()
    _give(player, name)
    target.relics = [Relic('甲', current_uses=1, max_uses=3, personality='偏执', paranoia_owner_id=target.runtime_id)]
    result = _cast(engine, name, 1, item_name='甲')
    assert not result['success'] and '偏执' in result['error']
    assert player.current_mana == 100 and player.actions_used_this_round == 0
    assert target.relics[0].current_uses == 1


def test_durability_effects_apply_once_across_both_containers_and_respect_owner():
    engine, player, target, _ = _engine()
    normal = Relic('普通', current_uses=2, max_uses=3)
    protected = Consumable('偏执物', '', 2, 3, eternal=True)
    target.relics = [normal, Relic('永久')]
    target.consumables = [normal, protected]
    def apply(name, actor):
        calc = DaoWenEngine.resolve(name, 1, target=target)
        engine.combat.apply_daowen_effect(name, calc, actor, target)
    apply('炽热', player)
    assert (normal.current_uses, protected.current_uses) == (1, 2)
    apply('淬火', player)
    assert (normal.current_uses, protected.current_uses) == (2, 2)
    apply('炽热', target)
    assert (normal.current_uses, protected.current_uses) == (1, 1)
    apply('熔化', player)
    assert [r.name for r in target.relics] == ['永久'] and target.consumables == [protected]
    assert target.relics[0].current_uses is None


def test_holder_can_toggle_and_use_protected_relic_but_outsider_cannot_rust_it():
    engine, player, target, _ = _engine()
    _give(player, '明灭')
    item = Relic('储能电池', current_uses=2, max_uses=3, enabled=False, personality='偏执', paranoia_owner_id=player.runtime_id)
    engine.state.relics = [item]
    player.current_mana = 0
    assert not engine.execute_action('use_relic', {'name': item.name})['success']
    assert _cast(engine, '明灭', 1, target_ref='player:0', relic_names=[item.name])['success']
    assert player.current_hp == 68 and item.enabled
    engine.state.turn_side = "player_side"  # 本用例隔离遗物所有权，不测试交替优先权
    calc = DaoWenEngine.resolve('锈蚀', 1, target=player)
    engine.combat.apply_daowen_effect('锈蚀', calc, target, player)
    # B3 新口径：战斗中主动使用遗物占 1 次出手（上面的明灭已用掉本回合唯一出手）；
    # 本用例只验证偏执所有权与锈蚀拦截，故重置出手预算。
    player.actions_used_this_round = 0
    result = engine.execute_action('use_relic', {'name': item.name})
    assert result['success'], result
    assert item.current_uses == 1 and player.current_mana > 0


def test_mingmie_duplicate_names_only_toggle_the_selected_copy():
    engine, player, target, _ = _engine()
    _give(player, '明灭')
    target.relics = [Relic('甲', current_uses=1, max_uses=3), Relic('甲', personality='偏执', paranoia_owner_id=target.runtime_id)]
    options = engine.combat.daowen_extra_choice_schema(player, '明灭')['relic_names']['options']['enemy:0']
    assert len(options) == 1
    result = _cast(engine, '明灭', 1, relic_names=options)
    assert result['success'], result
    assert [item.enabled for item in target.relics] == [False, True]
    assert all(item.name == '甲' for item in target.relics)


def test_haoduo_never_targets_protected_relic():
    """2026-12-11 裁定：豪夺是外部操作——候选池先剔除【偏执】，只剩它时整次发动不成立。"""
    engine, player, target, _ = _engine()
    _give(player, '豪夺')
    engine.state.attribute_points = 50
    target.consumables = []
    target.relics = [Relic('甲', personality='偏执', paranoia_owner_id=target.runtime_id)]
    result = _cast(engine, '豪夺', 1, relic_name='甲')
    assert not result['success'] and '豪夺' in result['error'], result
    assert engine.state.attribute_points == 50 and target.relics[0].enabled

    # 混合持有：显式指定偏执件同样拒绝，指定普通件才成立
    target.relics.append(Relic('乙'))
    assert not _cast(engine, '豪夺', 1, relic_name='甲')['success']
    result = _cast(engine, '豪夺', 1, relic_name='乙')
    assert result['success'], result
    assert engine.state.attribute_points == 45
    # 夺取结算把乙移交给夺取者；偏执的甲必须仍留在目标身上且未被记账
    assert [r.name for r in target.relics] == ['甲']
    assert target.relics[0].enabled and '甲' not in target.stolen_relics
    assert '乙' in [r.name for r in engine.state.relics]


def test_seal_one_relic_skips_protected_relic():
    """封印（抵扣旧路径）是外部操作：不落账到【偏执】遗物，只剩它时无封印目标。"""
    engine, player, target, _ = _engine()
    target.relics = [Relic('甲', personality='偏执', paranoia_owner_id=target.runtime_id), Relic('乙')]
    sealed = engine.combat._seal_one_relic(target, 2)
    assert sealed == '乙'
    assert '甲' not in target.sealed_relics and target.sealed_relics['乙'] == 2

    target.relics = [Relic('丙', personality='偏执', paranoia_owner_id=target.runtime_id)]
    assert engine.combat._seal_one_relic(target, 2) == ''
    assert '丙' not in target.sealed_relics


