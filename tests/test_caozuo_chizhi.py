"""【操纵】真实控制权转移 + 【迟滞】行动加价。

【操纵X】的正式条文（《规则正文·道纹体系》）：
「支付：法限X。控制[目标]接下来X次出手的行动选择，包括【太极】（攻击行动）、发动其他道纹、
施展自定义法术、使用消耗品与跳过。」

因此本文件测的不是「次数递减」，而是：
1. 被操纵者的行动**必须由控制者提交**，目标本人越权会被拒绝；
2. 覆盖五种已确认行动（攻击行动/道纹/自定义法术/消耗品/跳过），
   并逐一证明「本人提交＝被拒且零副作用」「控制者提交＝真的结算」；
3. 名额只在行动真正被接受时扣；非法提交不白扣；
4. 控制者离场后控制权回到目标本人，状态失效。

夹具沿用 `tests/test_daowen_wiring.py`（直接构造合法战斗阶段），
涉及出手预算的用例自行把预算抬高，测的是控制权而不是预算。
"""
from engine.daowen import DaoWenEngine
from engine.models import Consumable, DaoWen, DaoWenInstance, StatusEffect
from tests.test_daowen_wiring import _engine, _give, _monster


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
    e.execute_action('round_start', {})
    # 【操纵】是「替目标选行动」，被控制者必须真的有机会行动：交给敌方优先权。
    e.state.duel_turn = 'opponent_side'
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


# ------------------------------------------------------- 端到端：五种行动

def test_target_cannot_choose_for_itself_attack():
    """攻击：被操纵的目标本人提交 prepare_attack 必须被拒，且不消耗名额。"""
    e, p, a = setup('attack_self')
    apply_caozuo(e, p, a, x=2)
    before = a.actions_used_this_round
    r = e.execute_action('prepare_attack', {'actor_ref': 'enemy:0'})
    assert r['success'] is False
    assert '操纵' in r['error'] and p.name in r['error']
    assert a.actions_used_this_round == before, '非法提交不得消耗出手'
    assert _remaining(e, a) == 2, '非法提交不得消耗【操纵】名额'
    assert e.state.pending_attack in ({}, None), '非法提交不得留下攻击快照'


def test_controller_chooses_attack_for_target_end_to_end():
    """攻击：控制者提交 prepare→逐击→resolve，目标真的挨打，名额只扣一次。"""
    e, p, a = setup('attack_controller')
    apply_caozuo(e, p, a, x=3)
    prep = e.execute_action('prepare_attack',
                            {'actor_ref': 'enemy:0', 'controller_ref': 'player:0'})
    assert prep['success'], prep
    assert _remaining(e, a) == 3, 'prepare 阶段还不该扣名额'

    declared = e.execute_action('attack_declare_hit', {
        'token': prep['result']['token'], 'target_ref': 'player:0', 'damage': 5})
    assert declared['success'], declared
    hp_before = p.current_hp
    responded = e.execute_action('attack_respond_hit', {
        'token': prep['result']['token'], 'choice': 'tank'})
    assert responded['success'], responded
    assert p.current_hp <= hp_before
    assert _remaining(e, a) == 2, '一次攻击行动只扣1次名额'

    # 继续走完剩余击数，名额不再因逐击重复扣。
    while e.state.pending_attack:
        token = e.state.pending_attack['token']
        if e.state.pending_attack.get('declared'):
            r = e.execute_action('attack_respond_hit', {'token': token, 'choice': 'tank'})
        elif int(e.state.pending_attack.get('hit_index', 0)) < int(
                e.state.pending_attack['options']['hit_count']):
            r = e.execute_action('attack_declare_hit', {
                'token': token, 'target_ref': 'player:0', 'damage': 0})
        else:
            r = e.execute_action('resolve_attack', {'token': token, 'hits': []})
        assert r['success'], r
    assert _remaining(e, a) == 2


def test_controller_chooses_daowen_for_target():
    """道纹：目标本人提交被拒；控制者提交则真的发动并扣名额。"""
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
    assert p.current_hp < hp_before, '控制者替目标发动的道纹必须真的结算'
    assert _remaining(e, a) == 1


def test_controller_chooses_consumable_for_target():
    """消耗品：目标本人用物品被拒；控制者提交则真的生效。"""
    e, p, a = setup('item')
    apply_caozuo(e, p, a, x=1)
    item = Consumable('回复药', '回复10点生命', 1, 1)
    a.consumables = [item]
    a.current_hp = 50

    blocked = e.execute_action('consume_item', {'actor_ref': 'enemy:0', 'name': '回复药'})
    assert blocked['success'] is False and '操纵' in blocked['error']
    assert item.current_uses == 1 and a.current_hp == 50

    ok = e.execute_action('consume_item', {
        'actor_ref': 'enemy:0', 'controller_ref': 'player:0', 'name': '回复药'})
    assert ok['success'], ok
    assert item.current_uses == 0, '控制者提交的消耗品必须真的使用'
    assert _remaining(e, a) is None, 'X=1 用完后状态移除'


def test_controller_chooses_skip_for_target():
    """跳过：目标本人 skip 被拒；控制者 skip 结束其回合。"""
    e, p, a = setup('skip')
    apply_caozuo(e, p, a, x=1)
    blocked = e.execute_action('skip', {'actor_ref': 'enemy:0'})
    assert blocked['success'] is False and '操纵' in blocked['error']
    ok = e.execute_action('skip', {'actor_ref': 'enemy:0', 'controller_ref': 'player:0'})
    assert ok['success'], ok
    assert _remaining(e, a) is None


def test_controller_chooses_custom_spell_for_target():
    """自定义法术：瞬发施法逐步结算，每一步都由控制者提交才成立。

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
    assert p.current_hp < hp_before, '控制者替目标施放的法术必须真的结算'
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
    assert e.combat.caozuo_check(a, '跳过') is None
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
