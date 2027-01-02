# 层级：实现层
"""#5: official fractional results round up; counts and remainder domains stay exact."""
import pytest

from engine_v2.arithmetic import ceil_div, ceil_sqrt
from engine_v2.acceptance import load_trials
from engine_v2.game import Game
from engine_v2.model import Character
from engine_v2.registry import Registry, eval_expr


@pytest.mark.parametrize('expression,x,value', [('X/2', 3, 2), ('X//2', 3, 2), ('-X//2', 3, -1),
                                               ('X/-2', 3, -1), ('X%2', 3, 1), ('X/2', 4, 2)])
def test_engine_expression_uses_exact_ceiling(expression, x, value):
    assert eval_expr(expression, x) == value
    print(f'{expression} (X={x}) => {value}')


def _entity(uid, **kwargs):
    return Character(uid, uid, race_key='race_microlight', faction_key=uid, hp=81, blood_limit=81,
                     mana=10, mana_limit=10, **kwargs)


def test_fractional_expression_at_target_cost_and_effect_boundaries():
    a, b = _entity('a'), _entity('b')
    game = Game([a, b], seed=24)
    spec = game.registry.install_ability({
        'key': 'trial_frac', 'name': '整除试验', 'text': '目标、代价和每段伤害走同一个表达式。',
        'timing': 'active', 'target': {'mode': 'explicit', 'count': 'X/2'},
        'cost': [{'resource': 'mana', 'expr': 'X//2'}], 'ops': [{'op': 'lose_hp', 'amount': 'X/2'}],
    })
    game.basic.grant_ability(a, spec.key, 'acquired', who='试验', what='装试验')
    game.begin_round()
    sheet = game.use_ability(a, spec.key, 3, [a, b])
    assert sheet.valid and sheet.x == 3
    assert a.mana == 8 and [effect.amount for effect in sheet.effects] == [2, 2]
    assert (a.hp, b.hp) == (79, 79)
    print(f'X={sheet.x}：两目标，各受 {sheet.effects[0].amount}，法力 10→{a.mana}')


def test_ceiling_arithmetic_and_exact_nearest_square_preset():
    big = 10**50
    assert ceil_div(big + 1, 10) == big // 10 + 1
    assert ceil_sqrt(big - 1) == 10**25 and ceil_sqrt(big + 1) == 10**25 + 1
    assert Game._fixed_hits(5, None) == [2, 2]
    assert Game._fixed_hits(6, None) == [2, 2]
    assert Game._fixed_hits(7, None) == [3, 3, 3]
    assert Game._fixed_hits(16, None) == [4, 4, 4, 4]
    print('平方：⌈√(10^50+1)⌉=', ceil_sqrt(big + 1), '；最近平方预设 D=5', Game._fixed_hits(5, None),
          '；雕塑 D=16', Game._fixed_hits(16, None))


def test_legal_monster_budget_is_an_upper_bound_and_ratios_round_up():
    game = Game([], seed=24)
    monster = game.generate_monster('m', 'm', faction_key='M', points=4)
    assert (monster.blood_limit, monster.mana_limit) == (12, 1)
    assert game.basic.panel_cost(monster) == 4
    assert game.special.birth_layers(25) == 13
    assert game.special.redemption_hp_threshold(_entity('a')) == 17
    assert game.basic.panel_cost(_entity('b')) == 34
    print('点数 P=4 的合法法限＝1；25×50%→13；81×20%→17；⌈81/6⌉+20＝34')


def test_random_total_partition_has_exact_sum_across_seeds():
    registry = Registry()
    registry.install_ability(next(e for e in load_trials() if e["key"] == "trial_random_parts"))
    for seed in (0, 7, 24, 147):
        a, b = _entity('a'), _entity('b')
        game = Game([a, b], registry=registry, seed=seed)
        game.basic.grant_ability(a, 'trial_random_parts', 'innate', who='试验', what='装试验')
        game.begin_round()
        sheet = game.use_ability(a, 'trial_random_parts', 3, [b])
        total, *cuts = [entry.value for entry in game.ledger.draws if entry.who == a.name]
        parts = [effect.amount for effect in sheet.effects]
        assert len(parts) == 3 and all(isinstance(part, int) and part >= 0 for part in parts)
        assert len(cuts) == 2 and sum(parts) == total <= 9
        print(f'试验·随机分段 seed={seed}: 总量={total} 切点={cuts} 段={parts}')
