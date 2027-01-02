# 层级：实现层
"""#69：自用的合法边与另授者的满页选择分开。"""
import pytest

from engine_v2.game import Game
from engine_v2.model import Character


MISSING = object()
SOURCE = {"who": "试验", "what": "残韵样本"}


def setup(case, *, include_relic=False, innate_target=False, monster=False):
    a = Character('a', 'a', race_key='race_microlight', faction_key='a',
                  blood_limit=35, hp=35, mana_limit=5, mana=5)
    b = Character('b', 'b', race_key='race_monster' if monster else 'race_microlight', faction_key='b',
                  blood_limit=35, hp=35, mana_limit=5, mana=5)
    game = Game([a, b], seed=5)
    game.page_limit = 1
    game.basic.grant_ability(a, 'dmg_square', 'acquired', **SOURCE)
    responder = a if case == 'self' else b
    if responder is b:
        game.basic.grant_ability(b, 'transfer_status', 'acquired', **SOURCE)
    if include_relic:
        game.page_limit = 2
        game.basic.grant_relic(responder, 'free_crystal', 1, **SOURCE)
    if not innate_target:
        game.basic.grant_ability(responder, 'random_volley', 'innate', **SOURCE)
    relic = game.basic.grant_relic(responder, 'resonance_core', 3, **SOURCE)
    game.begin_round()
    if responder is a:
        game.basic.gain_action(a, 1, what='试验出手')
    new_key = 'random_volley' if innate_target else 'heal_square'
    name = game.registry.abilities[new_key].name
    game.set_policy(lambda owner, _, options: next((edge for edge in options if edge[1] == name), None)
                    if owner is responder else None)
    return game, a, b, responder, relic


@pytest.mark.parametrize('case,reply,learned', [
    ('replace', {'action': 'replace', 'ability': 'transfer_status'}, True),
    ('decline', {'action': 'decline'}, False),
    ('missing', MISSING, False),
    ('absent', {'action': 'replace', 'ability': 'absent'}, False),
    ('innate', {'action': 'replace', 'ability': 'random_volley'}, False),
    ('malformed', {'action': 'replace', 'ability': ['transfer_status']}, False),
])
def test_other_target_swaps_even_when_extra_gain_does_not_apply(case, reply, learned):
    game, a, b, responder, relic = setup(case)
    assert not game.has_free_page(responder)
    params = {'choices': {'resonance_overflow': {responder.uid: reply}}} if reply is not MISSING else None
    sheet = game.use_ability(a, 'dmg_square', 1, [b], params=params)
    assert sheet.valid and sheet.ability.key == 'heal_square'
    assert not a.has_ability('dmg_square') and a.has_ability('heal_square')
    assert responder.has_ability('heal_square') == learned
    assert responder.has_ability('transfer_status') != learned
    assert responder.has_ability('random_volley') and relic.durability == 2
    assert game.acquired_count(responder) == 1 and responder.actions == 0
    print(f'{case}: 单据={sheet.ability.key} 持有者={a.ability_keys()} 插手者={responder.ability_keys()} 耐久={relic.durability}')


def test_self_full_page_excludes_acquired_edge_even_with_other_gain_reply():
    game, a, b, _, relic = setup('self', include_relic=True)
    sheet = game.use_ability(a, 'dmg_square', 1, [b], params={
        'choices': {'resonance_overflow': {a.uid: {'action': 'replace', 'ability': 'dmg_square'}}},
    })
    assert sheet.valid and sheet.ability.key == 'dmg_square' and not sheet.interferences
    assert a.has_ability('dmg_square') and not a.has_ability('heal_square')
    assert relic.durability == 3 and a.actions == 1 and b.hp == 34
    print(f'self: 单据={sheet.ability.key} 持有者={a.ability_keys()} 耐久={relic.durability}')


def test_self_full_page_can_learn_an_innate_target():
    game, a, b, _, relic = setup('self', innate_target=True)
    sheet = game.use_ability(a, 'dmg_square', 1, [b])
    assert sheet.valid and sheet.ability.key == 'random_volley'
    assert a.has_ability('dmg_square') and a.ability('random_volley').origin == 'innate'
    assert relic.durability == 2 and game.acquired_count(a) == 1


def test_pages_count_relics_when_extra_gain_checks_capacity():
    game, a, b, _, relic = setup('missing', include_relic=True)
    assert game.acquired_count(b) == 1 and not game.has_free_page(b)
    sheet = game.use_ability(a, 'dmg_square', 1, [b])
    assert sheet.valid and a.has_ability('heal_square') and not b.has_ability('heal_square')
    assert relic.durability == 2


def test_monster_extra_gain_has_no_page_requirement():
    game, a, b, _, relic = setup('missing', monster=True)
    sheet = game.use_ability(a, 'dmg_square', 1, [b])
    assert sheet.valid and a.has_ability('heal_square') and b.has_ability('heal_square')
    assert b.has_ability('transfer_status') and relic.durability == 2


def test_held_destination_is_excluded_for_the_target():
    game, a, b, _, relic = setup('missing')
    game.basic.grant_ability(a, 'heal_square', 'acquired', **SOURCE)
    sheet = game.use_ability(a, 'dmg_square', 1, [b])
    assert sheet.valid and sheet.ability.key == 'dmg_square' and not sheet.interferences
    assert a.has_ability('dmg_square') and relic.durability == 3
