import math
import pytest
from engine.models import Entity,StatusEffect
from tests.setup_support import opponent_passes
from tests.test_daowen_wiring import _engine,_give,_monster


def actor():
    return Entity(name='目标',entity_type='轮回者',mana_limit=10,current_mana=3,
        speed_limit=8,current_speed=3,blood_limit=30,current_hp=30)


def st(name,rounds=5,value=1,**kw):
    return StatusEffect(name=name,remaining_rounds=rounds,value=value,**kw)



def test_direct_legacy_statuses_use_list_order_until_new_application_is_stamped():
    p=actor();p.status_effects.extend([st('全力'),st('龙族利爪')])
    assert p.effective_attack_power()==6
    p.add_status(st('全力'))
    assert p.effective_attack_power()==10




def test_pickle_legacy_status_adds_missing_override_metadata():
    import pickle
    p=actor();effect=st('全力');effect.__dict__.pop('effect_data');effect.__dict__.pop('effect_sequence')
    p.status_effects.append(effect)
    restored=pickle.loads(pickle.dumps(p))
    assert restored.effective_attack_power()==10
    restored.add_status(st('龙族利爪'))
    assert restored.effective_attack_power()==6


def test_legacy_positional_status_daowen_order_keeps_its_original_slot():
    effect=StatusEffect('全力',2,1,'旧来源','battle','buff',None,0,7)
    assert effect.daowen_order==7 and effect.effect_sequence==0
