"""【操纵】【迟滞】口径：逐次控制行动选择；迟滞对每次行动统一加价。"""
from engine.daowen import DaoWenEngine
from tests.test_daowen_wiring import _engine, _give, _monster


def setup(suffix):
    e = _engine('caozuo_chizhi_' + suffix)
    p = e.state.player
    _give(p, '操纵')
    _give(p, '迟滞')
    a = _monster(e, '受术者', hp=100)
    e.execute_action('round_start', {})
    return e, p, a


def apply_caozuo(e, caster, target, x=1):
    calc = DaoWenEngine.calculate_caozuo(x, target)
    return e.combat.apply_daowen_effect('操纵', calc, caster, target)


def apply_chizhi(e, caster, target, x=1):
    calc = DaoWenEngine.calculate_chizhi(x, target)
    return e.combat.apply_daowen_effect('迟滞', calc, caster, target)


def test_caozuo_does_not_preselect_action_and_records_controller():
    """发动时不指定行动；状态只记录施术者与剩余控制次数。"""
    e, p, a = setup('no_order')
    cap_before = p.mana_limit
    calc = DaoWenEngine.calculate_caozuo(2, a)
    assert 'caozuo_order' not in calc
    e.combat.apply_daowen_effect('操纵', calc, p, a)

    status = e.combat.caozuo_status_of(a)
    assert status is not None
    assert status.effect_data['caster_ref'] == str(p.runtime_id)
    assert status.effect_data['caster_name'] == p.name
    assert status.effect_data['remaining_uses'] == 2
    assert 'order' not in status.effect_data
    assert p.mana_limit == cap_before - 2, '操纵X支付法限X'


def test_caozuo_allows_controller_to_choose_each_action_type():
    """目标每次出手的行动由施术者选择；不同类型行动都消耗一个控制名额。"""
    e, p, a = setup('all_action_types')
    apply_caozuo(e, p, a, x=3)

    for action_kind, remaining in (
        ('攻击', 2),
        ('发动道纹', 1),
        ('施展自定义法术', 0),
    ):
        assert e.combat.caozuo_check(a, action_kind) is None
        status = e.combat.caozuo_status_of(a)
        if remaining:
            assert status is not None
            assert status.effect_data['remaining_uses'] == remaining
        else:
            assert status is None, '第X次行动后控制状态移除'


def test_caozuo_x_one_is_consumed_by_one_action_choice():
    """X=1时，目标完成一次行动选择后立即解除控制。"""
    e, p, a = setup('single')
    apply_caozuo(e, p, a)
    assert e.combat.caozuo_status_of(a) is not None

    assert e.combat.caozuo_check(a, '使用消耗品') is None
    assert e.combat.caozuo_status_of(a) is None


def test_chizhi_charges_every_action_extra_action():
    """迟滞：每一次行动所需出手+1，回合外闪避同样记出手。"""
    e, p, a = setup('penalty')
    apply_chizhi(e, p, a, x=2)
    assert a.action_cost_penalty == 1
    calc = DaoWenEngine.calculate_chizhi(2, a)
    assert calc['action_cost_penalty'] == 1 and calc['duration'] == 2

    # 预算只有1次时，迟滞让这一次行动也做不成（要2次出手）。
    assert e._action_budget_of(a) == 1
    err = e._consume_action_or_error(a, action_type='攻击')
    assert err and '需2次' in err['error'], err

    # 拿到第2次出手后，同一次行动扣2次。
    a.add_status(e.combat._daowen_status(
        daowen_order=None, name='疯狂', value=1, remaining_rounds=1,
        source='测试', effect_data={}))
    assert e._action_budget_of(a) == 2
    a.actions_used_this_round = 0
    assert e._consume_action_or_error(a, action_type='攻击') is None
    assert a.actions_used_this_round == 2, '迟滞下每次行动要花2次出手'

    # 回合外防御：闪避本不占出手，迟滞下同样要付（怪物在非死斗中不记出手，
    # 故用轮回者验这一条）。
    apply_chizhi(e, a, p, x=1)
    assert p.action_cost_penalty == 1
    budget = e._action_budget_of(p)
    p.actions_used_this_round = budget
    assert e.combat.charge_reaction_penalty(p, '闪避') is not None
    p.actions_used_this_round = budget - 1
    assert e.combat.charge_reaction_penalty(p, '闪避') is None
    assert p.actions_used_this_round == budget
