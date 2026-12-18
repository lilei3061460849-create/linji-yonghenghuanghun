"""【操纵】只决定选中的目标；【迟滞】增加行动代价。

夹具沿用 `tests/test_daowen_wiring.py`（直接构造合法战斗阶段），
涉及出手预算的用例自行把预算抬高，测的是控制权而不是预算。
"""
from engine.daowen import DaoWenEngine
from engine.models import Consumable, DaoWen, DaoWenInstance, StatusEffect
from tests.test_daowen_wiring import _engine, _give, _monster
from tests.setup_support import hand_priority_to_enemy


def setup(suffix, budget=3):
    """合法战斗阶段：本例只测控制权，故把出手交给敌方并由目标自己持有道纹。

    出手预算用【疯狂】补足（属于通用修正，不是本测试要验证的对象）。
    """
    e = _engine('caozuo_chizhi_' + suffix)
    p = e.state.player
    for name in ('操纵', '迟滞', '杀伐'):
        _give(p, name)
    a = _monster(e, '受术者', hp=100)
    a.speed_limit = a.current_speed = 3
    a.mana_limit = a.current_mana = 30
    _give(a, '杀伐')
    a.add_status(StatusEffect(name='疯狂', value=max(0, budget - 1),
                              remaining_rounds=-1, source='test'))
    hand_priority_to_enemy(e)  # 此夹具已直接构造 player_actions，不再重复提交回始。
    return e, p, a


def apply_caozuo(e, caster, target, x=1):
    calc = DaoWenEngine.calculate_caozuo(x, target)
    return e.combat.apply_daowen_effect('操纵', calc, caster, target)


def apply_chizhi(e, caster, target, x=1):
    calc = DaoWenEngine.calculate_chizhi(x, target)
    return e.combat.apply_daowen_effect('迟滞', calc, caster, target)


def _remaining(e, target):
    status = e.combat.caozuo_status_of(target)
    return None if status is None else status.effect_data['remaining_uses']


# ---------------------------------------------------------------- 状态本身

def test_caozuo_does_not_preselect_action_and_records_controller():
    """发动时不指定行动；状态记录控制者身份、剩余控制次数，并占用选择权字段。"""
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
    # 与【篡改】共用同一「选择权持有者」语义，而不是另起一套平行机制。
    assert status.controller_runtime_id == str(p.runtime_id)
    assert e.combat.caozuo_controller_ref(a) == str(p.runtime_id)
    assert e.combat.caozuo_controller_of(a) is p
    assert p.mana_limit == cap_before - 2, '操纵X支付法限X'


# ----------------------------------------- 端到端：仍存在的四种行动
# 攻击流程（prepare/declare/respond/resolve）已随批次删除 2026-12-09：派发层在
# 【操纵】闸门**之前**就以「未知行动类型」拒绝，控制者身份也不能让死入口复活。


def test_dead_attack_entry_rejected_before_caozuo_gate():
    """死入口：prepare_attack 一律「未知行动类型」且零副作用，本人/控制者提交都一样。"""
    e, p, a = setup('attack_dead')
    apply_caozuo(e, p, a, x=2)
    before = a.actions_used_this_round
    # 目标本人提交（旧断言是「操纵」违规；现在连闸门都到不了）
    r = e.execute_action('prepare_attack', {'actor_ref': 'enemy:0'})
    assert r['success'] is False
    assert '未知行动类型' in r['error'], r['error']
    assert '操纵' not in r['error'], '死入口不应误报为操纵违规'
    assert a.actions_used_this_round == before, '非法提交不得消耗出手'
    assert _remaining(e, a) == 2, '非法提交不得消耗【操纵】名额'
    assert e.state.pending_attack in ({}, None), '非法提交不得留下攻击快照'
    # 控制者代提交同样被派发层拒绝——不存在「控制者可绕过」的旧攻击路径
    r2 = e.execute_action('prepare_attack',
                          {'actor_ref': 'enemy:0', 'controller_ref': 'player:0'})
    assert r2['success'] is False
    assert '未知行动类型' in r2['error'], r2['error']
    assert a.actions_used_this_round == before, '非法提交不得消耗出手'
    assert _remaining(e, a) == 2, '非法提交不得消耗【操纵】名额'
    assert e.state.pending_attack in ({}, None), '非法提交不得留下攻击快照'


def test_actor_chooses_daowen_and_controller_selects_target():
    """本人选道纹；选中目标须由施法者确认。"""
    e, p, a = setup('daowen')
    apply_caozuo(e, p, a, x=2)
    blocked = e.execute_action('use_daowen', {
        'actor_ref': 'enemy:0', 'daowen_name': '杀伐', 'x': 1,
        'target_ref': 'player:0', 'dodge': False, 'blood_shadow': False,
        'trigger_spell_choices': {}})
    assert blocked['success'] is False and '操纵' in blocked['error']
    assert _remaining(e, a) == 2

    hp_before = p.current_hp
    ok = e.execute_action('use_daowen', {
        'actor_ref': 'enemy:0', 'controller_ref': 'player:0',
        'daowen_name': '杀伐', 'x': 1,
        'target_ref': 'player:0', 'dodge': False, 'blood_shadow': False,
        'trigger_spell_choices': {}})
    assert ok['success'], ok
    assert p.current_hp < hp_before, '本人发动的道纹必须真的结算'
    assert _remaining(e, a) == 1


def test_targetless_item_and_skip_do_not_consume_selection():
    e, p, a = setup('item')
    apply_caozuo(e, p, a, x=1)
    item = Consumable('回复药', '回复10点生命', 1, 1)
    a.consumables = [item]
    a.current_hp = 50
    ok = e.execute_action('use_relic', {'actor_ref': 'enemy:0', 'name': '回复药'})
    assert ok['success'] and a.current_hp == 60
    assert item.current_uses == 0 and _remaining(e, a) == 1
    assert e.execute_action('skip', {'actor_ref': 'enemy:0'})['success']
    assert _remaining(e, a) == 1


def test_active_relic_target_consumes_one_selection():
    e, p, a = setup('targeted_item')
    apply_caozuo(e, p, a, x=1)
    a.relics = [Consumable('灼罪钉', '', 1, 1)]
    params = {'actor_ref': 'enemy:0', 'name': '灼罪钉', 'target_ref': 'player:0'}
    assert not e.execute_action('use_relic', params)['success']
    assert _remaining(e, a) == 1 and a.relics[0].current_uses == 1
    result = e.execute_action('use_relic', dict(params, controller_ref='player:0'))
    assert result['success'], result
    assert p.has_status('加害') and _remaining(e, a) is None


def test_zero_hits_count_as_selections_and_controllers_queue():
    e, p, a = setup('multi')
    _give(a, '阴阳')
    second = _monster(e, '第二施术者', hp=80)
    apply_caozuo(e, p, a, x=1)
    apply_caozuo(e, second, a, x=2)
    params = {'actor_ref': 'enemy:0', 'daowen_name': '阴阳', 'x': 2,
              'target_ref': 'player:0', 'hit_damages': [0, 0], 'dodge': False,
              'blood_shadow': False, 'trigger_spell_choices': {}}
    invalid = e.execute_action('use_daowen', dict(params, controller_ref='player:0'))
    assert not invalid['success'] and _remaining(e, a) == 1
    result = e.execute_action('use_daowen', dict(params, controller_refs=['player:0', 'enemy:1']))
    assert result['success'], result
    assert e.combat.caozuo_controller_of(a) is second and _remaining(e, a) == 1


def test_no_target_summon_is_actor_choice():
    e, p, a = setup('summon')
    _give(a, '召唤')
    apply_caozuo(e, p, a, x=1)
    result = e.execute_action('use_daowen', {'actor_ref': 'enemy:0', 'daowen_name': '召唤', 'x': 1,
                                           'dodge': False, 'blood_shadow': False, 'trigger_spell_choices': {}})
    assert result['success'], result
    assert _remaining(e, a) == 1


def test_spell_checks_each_selected_target():
    """自定义法术：瞬发施法逐步结算，只校验步骤选中目标的决定者。

    目标本人提交第一步会被【操纵】拒绝（零副作用）；控制者提交同一步则真的结算。
    """
    e, p, a = setup('spell')
    apply_caozuo(e, p, a, x=2)
    flow = '发动杀伐X于任意目标'
    steps = [{'x': 1, 'target_ref': 'player:0', 'dodge': False}]

    hp_before = p.current_hp
    blocked = e.execute_action('cast', {
        'actor_ref': 'enemy:0', 'flow': flow, 'steps': steps})
    # 施法逐步结算：第一步被【操纵】拒绝，法术在该步中断（已结算步骤保留）。
    # 契约层面的成功不代表这次选择被接受，故同时锁住「没有任何效果落地」。
    assert p.current_hp == hp_before, '越权提交不得结算任何效果'
    assert a.actions_used_this_round == 0
    assert _remaining(e, a) == 2
    assert '操纵' in str(blocked.get('result', {}).get('step_results', blocked)) \
        or '操纵' in str(blocked)

    ok = e.execute_action('cast', {
        'actor_ref': 'enemy:0', 'controller_ref': 'player:0',
        'flow': flow, 'steps': steps})
    assert ok['success'], ok
    assert p.current_hp < hp_before, '本人施放的法术必须真的结算'
    assert _remaining(e, a) == 1


def test_define_spell_is_player_only_and_does_not_silently_ignore_submitter():
    """错误输入：define_spell 只对轮回者开放，不得因为传了别人的 actor_ref 就静默改人。"""
    e, p, a = setup('define_guard')
    apply_caozuo(e, p, a, x=1)
    r = e.execute_action('define_spell', {
        'actor_ref': 'enemy:0', 'controller_ref': 'player:0',
        'spell': {'name': '血刃', 'required_daowen': ['杀伐'],
                  'trigger_condition': '战始', 'effect_flow': '发动杀伐X于任意目标'}})
    assert r['success'], 'define_spell 定义的是轮回者自己'
    assert _remaining(e, a) == 1, '轮回者自己的定义不该消耗敌方的【操纵】名额'


# ------------------------------------------------- 边界：失效与不白扣

def test_controller_leaving_releases_control():
    """控制者离场后，状态随即失效，控制权回到目标本人。"""
    e, p, a = setup('leave')
    apply_caozuo(e, p, a, x=2)
    p.is_alive = False
    assert e.combat.caozuo_controller_of(a) is None
    assert e.combat.plan_selections(a, 1, {}) == []
    assert e.combat.caozuo_status_of(a) is None


def test_second_controller_does_not_override_but_queues():
    """多名施法者先后施加：第一条生效，后一条保留为后续投入而非覆盖。

    规则没有授权"后来者覆盖先来者"，也没有授权合并次数；
    这里只保证不静默吞掉第二次施法已经支付的代价。
    """
    e, p, a = setup('queue')
    other = _monster(e, '同伴施术者', hp=80)
    _give(p, '操纵')
    apply_caozuo(e, p, a, x=1)
    m2 = _monster(e, '第二施术者', hp=80)
    _give(m2, '操纵')
    e.combat.apply_daowen_effect('操纵', DaoWenEngine.calculate_caozuo(1, a), m2, a)
    statuses = a.get_status_effects('操纵')
    assert len(statuses) == 2
    assert e.combat.caozuo_controller_of(a) is p
    assert other is not None


# --------------------------------------------------------------- 迟滞

def test_chizhi_charges_every_action_extra_action():
    """迟滞：每一次行动所需出手+1，回合外闪避同样记出手。"""
    e, p, a = setup('penalty')
    apply_chizhi(e, p, a, x=2)
    assert a.action_cost_penalty == 1
    calc = DaoWenEngine.calculate_chizhi(2, a)
    assert calc['action_cost_penalty'] == 1 and calc['duration'] == 2

    # 预算只有1次时，迟滞让这一次行动也做不成（要2次出手）。
    a.status_effects = [s for s in a.status_effects if s.name != '疯狂']
    assert e._action_budget_of(a) == 1
    err = e._consume_action_or_error(a, action_type='攻击')
    assert err and '需2次' in err['error'], err

    # 拿到第2次出手后，同一次行动扣2次。
    a.add_status(StatusEffect(name='疯狂', value=1, remaining_rounds=1, source='测试'))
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


def test_caozuo_registered_daowen_is_not_dangling():
    """静态：夹具体系必须能真的算出【操纵】，避免测试与注册表脱节。"""
    calc = DaoWenEngine.resolve('操纵', 3)
    assert calc['manipulation_uses'] == 3
    assert DaoWenInstance is not None and DaoWen is not None
