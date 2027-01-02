# 层级：规则层
import math
import pytest
from engine.models import Entity,StatusEffect
from tests.setup_support import opponent_passes
from tests.test_daowen_wiring import _engine,_give,_monster


def actor():
    return Entity(name='目标',entity_type='轮回者',mana_limit=10,current_mana=3,
        blood_limit=30,current_hp=30)


def st(name,rounds=5,value=1,**kw):
    return StatusEffect(name=name,remaining_rounds=rounds,value=value,**kw)



def test_direct_legacy_statuses_use_list_order_until_new_application_is_stamped():
    # 攻击面板已退役；本用例改钉「旧式 append 无戳、add_status 盖戳」的顺序语义。
    p=actor();p.status_effects.extend([st('全力'),st('龙族利爪')])
    assert [s.name for s in p.status_effects]==['全力','龙族利爪']
    assert all(s.effect_sequence==0 for s in p.status_effects)
    p.add_status(st('全力'))
    assert [s.name for s in p.status_effects]==['全力','龙族利爪','全力']
    assert p.status_effects[-1].effect_sequence>0




def test_pickle_legacy_status_adds_missing_override_metadata():
    import pickle
    p=actor();effect=st('全力');effect.__dict__.pop('effect_data');effect.__dict__.pop('effect_sequence')
    p.status_effects.append(effect)
    restored=pickle.loads(pickle.dumps(p))
    # 缺失的覆盖元数据由反序列化补默认，状态本体与顺序保留。
    assert [s.name for s in restored.status_effects]==['全力']
    assert hasattr(restored.status_effects[0],'effect_data')
    restored.add_status(st('龙族利爪'))
    assert [s.name for s in restored.status_effects]==['全力','龙族利爪']


def test_legacy_positional_status_daowen_order_keeps_its_original_slot():
    effect=StatusEffect('全力',2,1,'旧来源','buff',None,0,7)  # 2026-12-24 E：scope 字段已删，位置参数前移
    assert effect.daowen_order==7 and effect.effect_sequence==0
