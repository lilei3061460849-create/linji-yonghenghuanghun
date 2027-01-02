# 层级：实现层
"""运行中断点与资源不变量：有限行为探针不冒充无限运行穷举证明。"""
from engine.daowen import DaoWenEngine
from engine.models import Spell,Relic,StatusEffect
from engine.spell_execution import StepStatus,InterruptReason
from engine.spell_dsl import ActionStep
from tests.test_daowen_wiring import _engine,_give,_monster
from tests.setup_support import hand_priority_to_player


def setup(suffix):
    e=_engine('running_counter_'+suffix);p=e.state.player
    _give(p,'杀伐');_give(p,'折年');_give(p,'不死')
    a=_monster(e,'反制者',hp=10000)
    hand_priority_to_player(e)
    e.state.relics=[Relic('缓厄沙漏','')]
    p.current_mana=5
    return e,p,a


def paid_step(e,p,name,target,extra=None):
    refs=e.combat._combat_entity_refs()
    ref=next((r for r,t in refs.items() if t is target),'player:0' if target is p else 'enemy:0')
    return e.combat._execute_single_daowen_step(definition=None,
        step=ActionStep(daowen=name,target='any'),
        entry={'x':1,'target_ref':ref,**(extra or {})},
        caster=p,attacker=None,refs=refs,policy=e.combat.CAST_STEP_POLICY)


def seal_reaction(e,enemy):
    _give(enemy,'穿梭')
    enemy.dao_wen['穿梭'].dao_wen.cost_type='异变'
    enemy.spells.append(Spell(name='运行中封印',required_daowen=['穿梭'],
        trigger_condition='目标发动道纹前',effect_flow='发动穿梭X于目标'))
    expected=e.combat.prepare_daowen_trigger_spells(e.state.player)
    assert 'enemy:0' in expected,expected
    return {'enemy:0':{'运行中封印':{'use':True,'steps':[{'x':1,'target_ref':'player:0'}]}}}


def test_already_producing_loop_can_be_sealed_at_a_later_step_before_cost_output():
    e,p,a=setup('reaction')
    first=paid_step(e,p,'杀伐',a)
    assert first.status==StepStatus.COMPLETED and a.current_hp==9999
    choices=seal_reaction(e,a)
    mana=p.current_mana
    second=paid_step(e,p,'杀伐',a,{'trigger_spell_choices':choices})
    assert second.reason==InterruptReason.CASTER_UNAVAILABLE,second.to_log()
    assert p.is_alive and e.state.is_sealed_away(p)
    assert p.current_mana==mana and a.current_hp==9999
    # 用旧ref也不能令暂离者偷偷继续下一步。
    third=paid_step(e,p,'杀伐',a)
    assert third.reason==InterruptReason.CASTER_UNAVAILABLE
    assert a.current_hp==9999


def test_undying_floor_does_not_make_seal_reaction_fail():
    e,p,a=setup('undying')
    e.combat.apply_daowen_effect('不死',DaoWenEngine.resolve('不死',1,target=p),p,p)
    choices=seal_reaction(e,a)
    result=paid_step(e,p,'杀伐',a,{'trigger_spell_choices':choices})
    assert result.reason==InterruptReason.CASTER_UNAVAILABLE and p.has_status('不死')


def test_relic_supply_can_be_removed_after_prefix_and_before_later_cost():
    e,p,a=setup('relic');_give(a,'豪夺');a.current_mana=a.mana_limit=100
    # 豪夺＝支付 5X 真属性点夺 1 件遗物（不抢属性点），付不起就发不动。
    a.attribute_points=5
    assert paid_step(e,p,'折年',p).status==StepStatus.COMPLETED
    assert paid_step(e,p,'杀伐',a).status==StepStatus.COMPLETED
    blood=p.blood_limit
    # 豪夺是实际遗物转移执行器，不是测试直接把供能遗物pop掉。
    result=e.combat.apply_daowen_effect('豪夺',DaoWenEngine.resolve('豪夺',1,target=p),a,p)
    assert not e.state.side_has(p,'缓厄沙漏'),result
    assert paid_step(e,p,'折年',p).status==StepStatus.COMPLETED
    # 第2批§5甲：折年改属性点X（不再付血限）——不朽移除后血限恒定不变
    assert p.blood_limit==blood


def test_bizhong_blocks_out_of_turn_daowen_reaction_spells():
    """必中持续期间，目标主动发动道纹步骤的回合外反应法术不可用。"""
    from engine.models import StatusEffect
    e,p,a=setup('locked');seal_reaction(e,a)
    a.add_status(StatusEffect(name="必中", value=2, remaining_rounds=2, source=p.name))
    sequence=e.combat.begin_selection_sequence(p, source="test-bizhong-reaction")
    selection=e.combat.resolve_selection(
        p, a, selection_sequence=sequence, source="test-bizhong-reaction")
    assert e.combat.out_of_turn_daowen_blocked(a) is True
    assert e.combat.prepare_daowen_trigger_spells(
        p, selection_sequence=sequence, selection_result=selection)=={}


def test_instant_steps_use_the_single_derivative_channel():
    """2026-11-09：衰老通道已独立为衍生【折年】；不再有可切换的通道参数。"""
    e,p,a=setup('channel');hp=p.current_hp;blood=p.blood_limit
    execution=e.combat.build_instant_execution(p,'发动折年X于自身→发动杀伐X于目标',a,
        [{'x':1},{'x':1}],e.combat._combat_entity_refs())
    execution.run_all()
    assert len(execution.results)==2 and all(r.status==StepStatus.COMPLETED for r in execution.results)
    assert p.current_hp==hp and p.blood_limit==blood and a.current_hp==9999
