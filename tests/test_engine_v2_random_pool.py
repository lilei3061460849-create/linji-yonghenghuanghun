# 层级：实现层
"""随机池先过滤，台账保留真实种子及过滤后位置，倒回撤销候选。"""
from random import Random

import pytest

from engine_v2.acceptance import demo_random_pools
from engine_v2.game import Game
from engine_v2.registry import SpecError


def test_data_trials_execute_and_preserve_scope():
    demo_random_pools()


def test_filter_precedes_seeded_draws_and_invalid_request_spends_none():
    game = Game([], seed=801)
    original = ['held', 'left', 'left', 'right', 'forgotten']
    if_eligible = {'left', 'right'}.__contains__
    assert game.basic.random_pool(original, who='试验', what='池', count=3, eligible=if_eligible) == []
    assert not game.ledger.draws
    generator = Random(801)
    pool = ['left', 'right']
    expected = []
    for _ in range(2):
        option = generator.choice(pool)
        index = pool.index(option)
        expected.append((option, index + 1, len(pool)))
        pool.pop(index)
    picks = game.basic.random_pool(original, who='试验', what='池', count=2, eligible=if_eligible)
    assert picks == [option for option, _, _ in expected]
    assert [(d.value, d.result_index, d.pool_size) for d in game.ledger.draws] == expected
    assert [d.seed for d in game.ledger.draws] == [801, 801]
    assert original == ['held', 'left', 'left', 'right', 'forgotten']


def test_implicit_seed_is_the_actual_seed_used_by_rng():
    game = Game([])
    n = game.basic.random_int(-3, 41, who='试验', what='区间')
    draw, = game.ledger.draws
    assert n == draw.value == Random(draw.seed).randint(-3, 41)
    assert draw.seed == game.seed and (draw.result_index, draw.pool_size) == (n + 4, 45)


def test_pool_options_from_voided_sheet_are_unavailable():
    game = Game([], seed=2)
    game.begin_round()
    sheet = game.open_event('round.begin', ops=[{'op': 'random_pool', 'key': 'a', 'pool': ['x', 'y']}])
    option, = sheet.random_pools['a']
    with pytest.raises(ValueError, match='从当前候选池'):
        game.choose_from_pool(sheet, 'a', 'z')
    assert game.choose_from_pool(sheet, 'a', option) == option
    with pytest.raises(ValueError, match='从当前候选池'):
        game.choose_from_pool(sheet, 'a', option)
    assert game.rewind_to_round_start()['voided_draws'] == 1
    with pytest.raises(ValueError, match='从当前候选池'):
        game.choose_from_pool(sheet, 'a', option)


@pytest.mark.parametrize('options', [{'pool': ['a', 'a']}, {'pool': [{'id': 'a'}]},
                                     {'count': True}, {'exclude_held': 'whatever'}])
def test_pool_schema_rejects_invalid_data(options):
    game = Game([])
    with pytest.raises(SpecError, match='随机池'):
        game.registry._validate_ops([{'op': 'random_pool', 'key': 'a', 'pool': ['a'], **options}], '试验')
