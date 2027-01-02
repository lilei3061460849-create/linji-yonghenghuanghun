# 层级：实现层
"""#75/#79: per-instance and per-holder personality, including guarded entry points."""
import json
from pathlib import Path

import pytest

from engine_v2.game import Game
from engine_v2.model import Character

SOURCE = {'who': '试验', 'what': '遗物样本'}
DATA = Path(__file__).resolve().parents[1] / 'engine_v2' / 'data' / 'samples'


def role(uid, mana=5):
    return Character(uid, uid, race_key='race_microlight', faction_key=uid,
                     blood_limit=40, hp=40, mana_limit=mana, mana=mana)


def attach(game, holder, key, durability, **opts):
    item = game.basic.grant_relic(holder, key, durability, **SOURCE, **opts)
    assert item is not None
    return item


def submit(holder, *relics):
    return {'choices': {'relics': {holder.uid: [relic.pickup_seq for relic in relics]}}}


def test_battle_end_orders_forms_by_pickup_across_holders_and_rewinds():
    a, b = role('a'), role('b', 6)
    game = Game([a, b], seed=8)
    inn = attach(game, a, 'resonance_core', 3)
    earlier = attach(game, b, 'free_crystal', 1, label='earlier')
    later = attach(game, a, 'free_crystal', 1, label='later')
    assert (inn.personality, inn.battles, inn.bound_uid) == ('paranoid', 0, 'a')
    assert [(r.personality, r.battles) for r in (earlier, later)] == [('suspicion', 0)] * 2
    game.begin_round()
    game.leave_battle(b, reason='试验战终')
    assert game.check_battle_end()
    draws = [(d.who, d.what, d.seed, d.result_index, d.value) for d in game.ledger.draws]
    assert draws == [('b', '定型：earlier', 8, 2, 'mad'), ('a', '定型：later', 8, 5, 'obsessed')]
    assert all(draw.stream == 'world' for draw in game.ledger.draws)
    assert earlier.battles == later.battles == 1 and inn.battles == 0
    print(f'战终定型（拾取 b→a，实际骰）={draws}；先天={inn.personality}/{inn.battles}/{inn.bound_uid}')
    assert game.rewind_to_round_start()['voided_draws'] == 2
    assert b.present and not game.battle_over and not game.ledger.draws
    assert [(r.personality, r.battles) for r in (earlier, later)] == [('suspicion', 0)] * 2
    assert later.durability == 1 and not game.relics.locked(a)
    game.leave_battle(b, reason='重打')
    assert [d.value for d in game.ledger.draws] == ['obsessed', 'fearful']
    print('倒回：作废2骰、猜疑回0；重打=', [d.value for d in game.ledger.draws])


@pytest.mark.parametrize('seed,form,active,passive', [
    (1, 'mad', True, False), (7, 'fearful', False, True), (11, 'obsessed', True, True),
])
def test_personalities_filter_all_activation_paths_and_charge_only_finite_durability(seed, form, active, passive):
    a, b = role('a'), role('b', 6)
    game = Game([a, b], seed=seed)
    game.registry.install_relic({
        'key': 'trial_kit', 'name': '试验遗物', 'durability': 3, 'offset_type': 'mana',
        'active': {'use': {'target': 'self', 'ops': [{'op': 'gain_hp', 'amount': 1}]}},
        'listen': [{'on': 'round.end', 'do': [{'action': 'add_effect', 'kind': 'heal',
                                             'target': 'listener_owner', 'amount': 2}]}],
    })
    item = attach(game, a, 'trial_kit', 3)
    game.begin_round()
    game.leave_battle(b, reason='试验战终')
    assert item.personality == form
    game = Game([a, role('c', 6)], registry=game.registry, seed=17)
    foe = game.characters[-1]
    game.basic.change_hp(a, -10, **SOURCE)
    game.begin_round()
    assert game.has_valid_action(a) is active
    before_actions = a.actions
    assert game.use_relic(a, item).valid is active
    assert before_actions - a.actions == int(active)  # 现行正文「主动使用不受影响」
    game.end_round()
    assert a.hp == 30 + int(active) + 2 * int(passive)
    assert item.durability == {'mad': 2, 'fearful': 3, 'obsessed': None}[form]
    game.basic.grant_ability(a, 'dmg_square', 'acquired', **SOURCE)
    game.basic.gain_action(a, 1)
    before = a.mana
    assert game.use_ability(a, 'dmg_square', 1, [foe], params={
        'offsets': [{'key': item.key, 'amount': 1}],
    }).valid
    assert before - a.mana == int(not passive)
    assert item.durability == {'mad': 2, 'fearful': 3, 'obsessed': None}[form]
    print(f'{form}: 主动={active} 被动={passive} 余耐久={item.durability} 抵扣后实付法力={before - a.mana}')


def test_denial_destroys_exact_instance_and_exclusion_skips_later_dropped_items():
    a, b = role('a'), role('b', 6)
    game = Game([a, b], seed=79)  # 两次独立世界骰均为否认
    left = attach(game, a, 'free_crystal', 1)
    right = attach(game, b, 'free_crystal', 1)
    game.begin_round()
    game.leave_battle(b, reason='试验战终')
    assert left.personality == right.personality == 'denial'
    assert not a.relics and not b.relics and not game.relics.ground

    game.rewind_to_round_start()
    assert a.relics == [left] and b.relics == [right]
    assert left.personality == right.personality == 'suspicion'

    game = Game([a, b], registry=game.registry, seed=11)  # 第一件定型为痴迷
    core = attach(game, a, 'resonance_core', 3)
    another = attach(game, a, 'free_crystal', 1)
    game.begin_round()
    game.leave_battle(b, reason='试验战终')
    assert a.relics == [left, core] and game.relics.ground == [another]
    assert another.personality == 'suspicion' and another.battles == 0
    assert not game.can_gain_relic(a) and not game.relics.pick_up(a, another)
    assert game.basic.grant_relic(a, 'merfolk_blood', None, **SOURCE) is None
    assert game.relics.discard(a, left) and game.can_gain_relic(a)
    assert game.relics.pick_up(a, another) and game.relics.pick_up(a, left)
    assert game.relics.ground == [another] and a.relics == [core, left]
    assert game.relics.locked(a) and left.personality == 'obsessed' and left.enabled
    print('排他：先定型件留栏、后拾件落地保持猜疑；丢弃解锁，回旧主复原性格并再次排他')


def test_paranoid_guard_for_all_controls_and_owner_may_toggle():
    a, b = role('a'), role('b', 6)
    game = Game([a, b], seed=3)
    relic = attach(game, a, 'resonance_core', 3)
    seal = game.registry.install_ability(json.loads((DATA / 'relic_controls.json').read_text())['entry']).key
    for owner, keys in ((a, ('shift_relic_state',)), (b, ('shift_relic_state', 'borrow_item', seal))):
        for key in keys:
            game.basic.grant_ability(owner, key, game.ability_origin(game.registry.abilities[key]), **SOURCE)
    game.begin_round()
    assert not game.relics.discard(a, relic)
    state = b.actions, b.hp, b.mana, b.points
    for key in ('shift_relic_state', 'borrow_item', seal):
        assert not game.use_ability(b, key, 1, [a], params=submit(a, relic)).valid
        assert (b.actions, b.hp, b.mana, b.points) == state
    own = game.use_ability(a, 'shift_relic_state', 1, [a], params=submit(a, relic))
    assert own.valid and not relic.usable and a.hp == 28 and a.actions == 0
    print('偏执：丢弃/外部豪夺、封印、明灭均拒绝、外部零扣费；原主支付生命12切换')


def test_seal_and_loan_restore_the_actual_instance_and_its_previous_form():
    a, b = role('a'), role('b', 6)
    game = Game([a, b], seed=1)
    item = attach(game, a, 'free_crystal', 1)
    game.begin_round()
    game.leave_battle(b, reason='试验战终')
    assert item.personality == 'mad'

    b = role('b', 6)
    game = Game([a, b], registry=game.registry, seed=3)
    seal = game.registry.install_ability(json.loads((DATA / 'relic_controls.json').read_text())['entry']).key
    for key in (seal, 'borrow_item'):
        game.basic.grant_ability(b, key, 'acquired', **SOURCE)
    game.begin_round()
    assert game.use_ability(b, seal, 1, [a], params=submit(a, item)).valid and item.sealed
    game.begin_round()
    assert not game.use_ability(b, 'borrow_item', 1, [a], params=submit(a, item)).valid and b.points == 25
    game.close_turn(a)
    assert not item.sealed
    sheet = game.use_ability(b, 'borrow_item', 1, [a], params=submit(a, item))
    assert sheet.valid and b.points == 20 and b.relics == [item] and not a.relics
    assert item.personality == 'suspicion' and item.battles == 0
    game.close_turn(b)
    assert a.relics == [item] and not b.relics and item.borrowed_from is None
    assert item.personality == 'mad' and item.battles == 1
    print('易手：旧主 mad/1 → 夺取者 suspicion/0 → 到期原实例归原主 mad/1')


def test_staged_race_swap_preserves_special_innate_item_and_original_identity():
    a, b = role('a'), role('b', 6)
    game = Game([a, b], seed=3)
    game.registry.install_relic({'key': 'special_birth', 'name': '专属件', 'durability': 7, 'traits': ['innate_relic']})
    core = attach(game, a, 'resonance_core', 1)
    special = attach(game, a, 'special_birth', 7)
    game.page_limit = 1
    assert game.has_free_page(a)
    game.basic.grant_ability(b, 'morph_race', 'acquired', **SOURCE)
    game.begin_round()
    game.basic.gain_action(b, 1)
    for name in ('龙族', '鲛族'):
        assert game.use_ability(b, 'morph_race', 1, [a], params={'races': {a.name: name}}).valid
        assert a.relics[1] is special and special.usable
        assert game.innate_relic(a).personality == 'paranoid'
    assert core.displaced and core not in game.relics.ground
    for status in list(a.statuses):
        game.end_status(status)
    assert game.innate_relic(a) is core and a.relics == [core, special] and core.durability == 1
    assert (special.personality, special.battles, special.bound_uid) == ('paranoid', 0, a.uid)
    print(f'变形换回：种族件同一实例={game.innate_relic(a) is core}、耐久={core.durability}、专属持有={special in a.relics}')


def test_personality_data_agrees_with_authoritative_rules():
    game = Game([])
    from engine.models import RELIC_PERSONALITIES, SUSPICION_BATTLES_TO_SETTLE

    labels = game.registry.relic_personalities
    assert [labels[key] for key in game.registry.relic_forms] == list(RELIC_PERSONALITIES)
    assert game.registry.suspicion_battles == SUSPICION_BATTLES_TO_SETTLE == 1
