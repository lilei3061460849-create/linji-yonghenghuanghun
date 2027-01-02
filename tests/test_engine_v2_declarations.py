# 层级：实现层
"""#11: public declarations, verdicts from the program, and genuinely unknown cases."""
import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from engine_v2.declarations import DeclarationPending
from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry, SpecError

SOURCE = {'who': '试验', 'what': '声明样本'}
SAMPLE = Path(__file__).resolve().parents[1] / 'engine_v2/data/samples/declarations.json'


def make_game(**spec_changes):
    a = Character('a', '甲', race_key='race_microlight', faction_key='a',
                  blood_limit=40, hp=20, mana_limit=6, mana=6)
    b = Character('b', '乙', race_key='race_microlight', faction_key='b',
                  blood_limit=42, hp=42, mana_limit=5, mana=5)
    game = Game([a, b], seed=12)
    spec = game.registry.install_ability({**json.loads(SAMPLE.read_text())['entry'], **spec_changes})
    game.basic.grant_ability(a, spec.key, 'acquired', **SOURCE)
    game.begin_round()
    return game, a, b, spec.key


def choices(*texts, key='case', **extra):
    return {'choices': {'declarations': {key: list(texts)}, **extra}}


def test_judgment_at_declared_timing_only_unknown_items_interrupt():
    game, a, b, key = make_game()
    selected = choices('我的生命是999', '首见情形甲', '我在场', '首见情形乙',
                       declaration_verdicts={'d1': False, 'd2': False, 'd3': True})
    sheet = game.use_ability(a, key, 4, [b], params=selected)
    assert sheet.valid and (a.hp, a.mana, a.actions) == (20, 2, 0)
    published = game.declarations.records
    assert len(published) == 4 and all(d.origin_sid == sheet.sid for d in published)
    assert all(d.verdict is None and d.judge_sid is None for d in published)
    assert not game.declarations.pending
    assert any('公开' in line and published[0].text in line for line in game.log)
    selected['choices']['declarations']['case'][0] = '不可能改写已公开的文字'
    assert game.declarations.records[0].text == '我的生命是999'
    with pytest.raises(FrozenInstanceError):
        published[0].text = '不可能改写记录'
    with pytest.raises(ValueError):
        game.submit_declaration_rulings({published[1].did: True})

    game.close_turn(a)
    assert game.declarations.records == published
    assert a.present and a.hp == 20
    game.end_round()
    known_a, unknown_a, known_b, unknown_b = game.declarations.records
    assert [(d.verdict, d.verdict_source) for d in game.declarations.records] == [
        (True, 'rule'), (None, None), (False, 'rule'), (None, None),
    ]
    assert {d.judge_sid for d in game.declarations.records} == {
        s.sid for s in game.sheets if s.event == 'round.end'
    }
    assert game.declarations.pending == (unknown_a, unknown_b)
    assert a.hp == 21  # 两个规则结果各结算一次；未知没有触发错误惩罚。
    checkpoint = game.ledger.checkpoint()
    for attempt in (game.begin_round, lambda: game.force_skip_if_stuck(b), lambda: game.open_turn(b),
                    lambda: game.use_ability(a, key, 1, [b], params=choices('我在场')), game.end_round):
        with pytest.raises(DeclarationPending) as error:
            attempt()
        assert error.value.declarations == (unknown_a, unknown_b)
    for invalid in ({known_a.did: False}, {unknown_a.did: 1}, {unknown_a.did: True, 'invalid-id': True}, {}):
        with pytest.raises(ValueError):
            game.submit_declaration_rulings(invalid)
    assert game.ledger.checkpoint() == checkpoint and game.round_no == 1

    assert game.submit_declaration_rulings({unknown_a.did: True})[0].verdict_source == 'submitted'
    assert a.hp == 23 and game.declarations.pending == (unknown_b,)
    with pytest.raises(DeclarationPending):
        game.begin_round()
    game.submit_declaration_rulings({unknown_b.did: False})
    with pytest.raises(ValueError):
        game.submit_declaration_rulings({unknown_b.did: True})
    assert a.hp == 22 and not game.declarations.pending
    assert known_b.verdict is False
    assert len([c for c in game.ledger.changes if c.what == '声明裁定']) == 4
    assert {d.judge_round for d in game.declarations.records} == {1}
    assert [s.label for s in game.sheets if s.event == 'declaration.judged'] == [
        f'声明 {d.did} 裁定' for d in (known_a, known_b, unknown_a, unknown_b)
    ]
    game.begin_round()
    assert game.round_no == 2


def test_same_text_and_x_items_have_separate_ids_and_can_receive_opposite_verdicts():
    game, a, b, key = make_game(target={'mode': 'explicit', 'count': 'X'})
    assert not game.use_ability(a, key, 3, [a, b], params=choices('一样', '一样', '一样')).valid
    assert not game.declarations.records and (a.actions, a.mana) == (1, 6)
    sheet = game.use_ability(a, key, 3, [a, b], params=choices('一样', '一样'))
    assert sheet.valid and sheet.x == 2 and a.mana == 4
    game.end_round()
    first, second = game.declarations.pending
    result = game.submit_declaration_rulings({second.did: False, first.did: True})
    assert [(d.did, d.verdict) for d in result] == [(first.did, True), (second.did, False)]
    assert first.did != second.did and first.text == second.text and a.hp == 21


def test_exact_precedent_answers_all_identical_cases_but_not_other_targets():
    game, a, b, key = make_game()
    game.basic.gain_action(a, 1)
    for _ in range(2):
        assert game.use_ability(a, key, 1, [b], params=choices('首次出现')).valid
    game.end_round()
    first, second = game.declarations.pending
    with pytest.raises(ValueError, match='相反'):
        game.submit_declaration_rulings({first.did: False, second.did: True})
    assert game.declarations.pending == (first, second) and a.hp == 20
    assert [(d.did, d.verdict_source) for d in game.submit_declaration_rulings({first.did: True})] == [
        (first.did, 'submitted'), (second.did, 'precedent'),
    ]
    assert a.hp == 24 and not game.declarations.pending
    game.begin_round()
    game.basic.gain_action(a, 1)
    assert game.use_ability(a, key, 1, [b], params=choices('首次出现')).valid
    assert game.use_ability(a, key, 1, [a], params=choices('首次出现')).valid
    game.end_round()
    exact, different = game.declarations.records[-2:]
    assert (exact.verdict, exact.verdict_source) == (True, 'precedent')
    assert (different.verdict, different.verdict_source) == (None, None)
    assert game.declarations.pending == (different,) and a.hp == 26


def test_rewind_clears_occurrences_rulings_and_effects_but_not_applicable_precedent():
    game, a, b, key = make_game()
    asked = choices('我的生命是999', '从未遇到过', '还没答的')
    assert game.use_ability(a, key, 3, [b], params=asked).valid
    game.end_round()
    second, third = game.declarations.pending
    game.submit_declaration_rulings({second.did: False})
    assert a.hp == 21 and a.mana == 3 and game.declarations.pending == (third,)
    undone = game.rewind_to_round_start()
    assert a.hp == 20 and a.mana == 3 and not game.declarations.records
    assert not game.declarations.pending and game.round_no == 1
    assert len([c for c in undone['undone'] if c.what == '声明裁定']) == 2
    assert any(c.what == '确认声明先例' for c in undone['kept'])
    assert not any(c.what == '声明裁定' for c in game.ledger.changes)
    with pytest.raises(ValueError):
        game.submit_declaration_rulings({third.did: True})
    assert game.use_ability(a, key, 3, [b], params=asked).valid
    game.end_round()
    first, repeated, new_unknown = game.declarations.records
    assert (first.verdict, repeated.verdict, repeated.verdict_source) == (True, False, 'precedent')
    assert new_unknown.did != third.did and new_unknown.verdict is None and a.hp == 21
    with pytest.raises(ValueError):
        game.submit_declaration_rulings({third.did: True})


def test_rewind_unjudges_prior_round_declaration_without_erasing_its_publication():
    spec = {'key': 'case', 'on': 'sheet.before', 'judge': 'turn.end', 'judge_owner': True,
            'confirmed': {'我在场': False}}
    game, a, b, key = make_game(declarations=[spec])
    orig = game.use_ability(a, key, 1, [b], params=choices('我在场'))
    assert orig.valid
    published, = game.declarations.records
    game.end_round()
    game.begin_round()
    game.close_turn(b)
    assert game.declarations.records == (published,) and a.hp == 20
    game.close_turn(a)
    assert game.declarations.records[0].judge_round == 2 and a.hp == 19
    game.rewind_to_round_start()
    assert game.declarations.records == (published,) and a.hp == 20
    game.close_turn(a)
    assert game.declarations.records[0].verdict is False and a.hp == 19


def test_activating_relic_records_at_its_window_and_missing_text_costs_nothing():
    game, a, b, _ = make_game()
    spec = game.registry.install_relic({
        'key': 'trial_relic_claim', 'name': '试验遗物', 'durability': 3,
        'active': {'use': {'target': 'self', 'ops': [], 'declarations': [
            {'key': 'relic_case', 'on': 'sheet.before', 'judge': 'sheet.after', 'confirmed': {'试验': True}},
        ]}},
    })
    item = game.basic.grant_relic(a, spec.key, spec.durability, **SOURCE)
    assert not game.use_relic(a, item).valid and not game.declarations.records
    assert (a.actions, item.durability) == (1, 3)
    sheet = game.use_relic(a, item, params=choices('试验', key='relic_case'))
    d, = game.declarations.records
    assert sheet.valid and d.verdict is True and d.origin_sid == d.judge_sid == sheet.sid
    assert (a.actions, item.durability) == (0, 2)
    changes = game.ledger.changes
    published = next(c.seq for c in changes if c.what == '公开声明')
    assert next(c.seq for c in changes if c.field_name == 'relic.durability') < published
    assert published < next(c.seq for c in changes if c.what == '声明裁定')


def test_event_declarations_use_subject_when_owner_is_required():
    game, a, b, _ = make_game()
    specs = Registry.declaration_specs([
        {'key': 'event_case', 'on': 'turn.begin', 'judge': 'turn.end', 'judge_owner': True,
         'confirmed': {'试验': False}},
    ], '试验', event='turn.begin')
    sheet = game.open_event('turn.begin', subject=a, declarations=specs, params=choices('试验', key='event_case'))
    assert sheet.valid
    assert game.open_event('turn.end', subject=b, actor=a) is None
    judge = game.open_event('turn.end', subject=a, actor=b)
    d, = game.declarations.records
    assert d.origin_sid == sheet.sid and d.judge_sid == judge.sid and d.verdict is False


def test_end_of_battle_waits_for_pending_judgment_at_leave():
    specs = [{'key': 'case', 'on': 'sheet.open', 'judge': 'leave'}]
    game, a, b, key = make_game(declarations=specs)
    assert game.use_ability(a, key, 1, [b], params=choices('首见')).valid
    assert game.leave_battle(b)
    pending, = game.declarations.pending
    assert not game.battle_over and not game.check_battle_end()
    game.submit_declaration_rulings({pending.did: True})
    assert game.battle_over and a.hp == 22 and not b.present and game.round_no == 1
    assert len([line for line in game.log if '清除持续效果，法力复原' in line]) == 1


@pytest.mark.parametrize('texts', [None, [''], ['  '], [False], ['多', '了'], '不是列表'])
def test_incomplete_publication_is_rejected_before_costs(texts):
    game, a, b, key = make_game()
    sheet = game.use_ability(a, key, 1, [b], params={'choices': {'declarations': {'case': texts}}})
    assert not sheet.valid and not game.declarations.records
    assert (a.actions, a.mana, a.hp) == (1, 6, 20)


@pytest.mark.parametrize('invalid', [
    {'on': 'unknown'}, {'judge': 'unknown'}, {'on': 'sheet.before', 'judge': 'sheet.open'},
    {'confirmed': {'说法': 1}}, {'count': 'a b'}, {'count': 'unknown'}, {'reuse': 1},
])
def test_bad_declaration_specs_fail_on_install(invalid):
    with pytest.raises(SpecError):
        Registry.declaration_specs([{'key': 'test', 'on': 'sheet.open', 'judge': 'round.end', **invalid}], '试验')
