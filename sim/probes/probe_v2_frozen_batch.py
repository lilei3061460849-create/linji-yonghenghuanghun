"""Reproduce three blockers under the v1/v2 runtime freeze, not acceptance of new items.

Run from the repository with `PYTHONHASHSEED=0 python -m sim.probes.probe_v2_frozen_batch`.
Provisional effects are installed only into the particular Game instance; neither
its definitions nor its results are part of the default v2 registry or content pools.
"""
from pathlib import Path
from tempfile import TemporaryDirectory

if __name__ == "__main__" and not __package__:
    import os as _os
    import sys as _sys

    _ROOT = _os.path.dirname(_os.path.abspath(__file__))
    while _ROOT != _os.path.dirname(_ROOT) and not _os.path.isdir(_os.path.join(_ROOT, "engine")):
        _ROOT = _os.path.dirname(_ROOT)
    if _ROOT not in _sys.path:
        _sys.path.insert(0, _ROOT)

from engine.api import GameEngine
from engine.models import Entity, Relic
from engine_v2.game import Game
from engine_v2.model import Character

SOURCE = {'who': '对照', 'what': '设置相同入场状态'}


def character(uid, *, faction='A', blood=60, hp=60, mana=4):
    return Character(uid, uid, race_key='race_npc', faction_key=faction,
                     blood_limit=blood, hp=hp, mana_limit=mana, mana=mana)


def old_engine(path, first, *enemies):
    game = GameEngine(db_path=str(Path(path) / 'rulings.db'), save_dir=str(Path(path) / 'saves'), autosave=False)
    game.state.player, game.state.enemies = first, list(enemies)
    game.state.phase, game.state.combat_subphase = 'in_combat', 'player_actions'
    game.state.current_round = 1
    game.combat._bind_existing_hp_hooks()
    return game


def preference(game, holder, *, when=None, cost=None):
    spec = game.registry.install_relic({
        'key': 'audit_preference', 'name': '试验·偏爱', 'durability': 3,
        'listen': [{'on': 'round.begin', 'once_per_owner': True, 'when': when or {}, 'cost': cost or [],
                    'do': [{'action': 'run_ops', 'ops': [
                        {'op': 'add_resource', 'target': 'self', 'resource': 'mana', 'amount': 'mana_limit'},
                        {'op': 'add_mutation', 'target': 'self', 'amount': 'mana_limit'},
                    ]}]}],
    })
    return game.basic.grant_relic(holder, spec.key, **SOURCE)


def compare_preference():
    with TemporaryDirectory() as path:
        owner = Entity('持有者', '轮回者', blood_limit=60, current_hp=60, mana_limit=4, current_mana=0)
        foe = Entity('对手', '怪物', blood_limit=80, current_hp=80, mana_limit=5, current_mana=5)
        foe.relics.clear()
        old = old_engine(path, owner, foe)
        relic = Relic('痛苦的偏爱')
        old.state.relics[:] = [relic]
        old.combat.advance_target_rounds(owner, 1)
        triple = owner.current_mana, owner.mutation_count, relic.current_uses
        assert triple == (0, 0, 3)
        print('偏爱 / v1 额外回合（法、异变、耐久）:', triple)
        owner.mutation_count = owner.mutation_lost_threshold() - 1
        old.combat.round_start()
        assert not owner.is_alive and relic.current_uses == 2
        print('偏爱 / v1 普通回始致迷失（异变、耐久）:', owner.mutation_count, relic.current_uses)

    owner, foe = character('owner'), character('foe', faction='B', blood=80, hp=80, mana=5)
    game = Game([owner, foe], seed=9)
    item = preference(game, owner, when={'local_cycle': False})  # False is not a world-only filter.
    game.basic.set_cell(owner, 'mana', 0, **SOURCE)
    game.cycles.advance(owner, 1)
    triple = owner.mana, owner.mutation, item.durability
    assert triple == (4, 4, 2)
    print('偏爱 / v2 试装 local_cycle:false 额外回合:', triple)

    owner, foe = character('owner'), character('foe', faction='B', blood=80, hp=80, mana=5)
    game = Game([foe, owner], seed=9)
    item = preference(game, owner)
    game.basic.change_mutation(owner, game.special.mutation_threshold(owner) - 1, **SOURCE)
    game.begin_round()
    assert owner.is_dead and game.battle_over and item.personality == 'fearful' and item.durability == 3
    print('偏爱 / v2 普通回始致迷失、先定型而漏磨（异变、性格、耐久）:', owner.mutation, item.personality,
          item.durability)

    owner, ally, foe = character('owner'), character('ally', mana=3), character('foe', faction='B')
    game = Game([owner, ally, foe], seed=9)
    game.begin_round()
    game.basic.grant_ability(owner, 'shared_cost_group', 'acquired', **SOURCE)
    assert game.use_ability(owner, 'shared_cost_group', 1, [ally]).valid
    item = preference(game, owner, when={'actor_is_not_owner': True}, cost=[{'resource': 'relic', 'amount': 1}])
    game.begin_round()
    sheet = next(s for s in reversed(game.sheets) if s.event == 'round.begin' and s.costs)
    assert (owner.mutation, item.durability) == (0, 2)  # Took the first share but never ran the effect.
    assert [(c.payer, c.resource, c.paid) for c in sheet.costs] == [(owner, 'relic', True), (ally, 'relic', False)]
    print('偏爱 / v2 显式前付被共罪拆成:', [(c.payer.name, c.amount, c.paid) for c in sheet.costs],
          '异变', owner.mutation)


def compare_clock():
    with TemporaryDirectory() as path:
        p = Entity('书主', '轮回者', blood_limit=151, current_hp=100, mana_limit=5, current_mana=5)
        e = Entity('另一持有人', '怪物', blood_limit=151, current_hp=100, mana_limit=5, current_mana=5)
        e.relics.clear()
        old = old_engine(path, p, e)
        old_items = [Relic('蚀界残钟'), Relic('蚀界残钟')]
        old.state.relics[:] = old_items[:1]
        e.relics[:] = old_items[1:]
        old.state.current_round = 3
        old.combat.round_end()
        result = e.blood_limit, e.current_hp, [r.current_uses for r in old_items]
        assert result == (136, 85, [2, 2])
        print('残钟 / v1 双持回终（血限、命、两耐久）:', result)

    p = character('owner', blood=151, hp=100, mana=5)
    e = character('foe', faction='B', blood=151, hp=100, mana=5)
    game = Game([p, e], seed=9)
    for _ in range(3):
        game.begin_round()
    spec = game.registry.install_relic({
        'key': 'audit_clock', 'name': '试验·残钟', 'durability': 3,
        'listen': [{'on': 'round.end', 'once_per_owner': True, 'do': [{'action': 'run_ops', 'ops': [
            {'op': 'add_panel', 'target': 'all', 'field': 'blood_limit', 'amount': '-mana*round_no'},
        ]}]}],
    })
    items = [game.basic.grant_relic(c, spec.key, **SOURCE) for c in game.characters]
    game.end_round()
    result = e.blood_limit, e.hp, [r.durability for r in items]
    assert result == (121, 70, [2, 2])
    print('残钟 / v2 全场监听试装双持回终:', result)


def check_spell_subject():
    p, e = character('owner', hp=20), character('foe', faction='B')
    game = Game([p, e], seed=9)
    game.begin_round()
    key = game.registry.spec_for_name('再生').key
    game.basic.grant_ability(p, key, 'acquired', **SOURCE)
    game.define_spell(p, '试验·本人失血后再生', [{'ability': key, 'x': 2}],
                      trigger={'event': 'hp.loss', 'subject_is_owner': True})
    game.basic.change_hp(e, -1, **SOURCE)
    assert (e.hp, p.hp, p.mana) == (59, 20, 4)
    print('法术 / v2 对手失血不触发（持有人命、法）:', p.hp, p.mana)
    game.basic.change_hp(p, -1, **SOURCE)
    assert (p.hp, p.mana) == (23, 2)
    print('法术 / v2 本人失血才触发（持有人命、法）:', p.hp, p.mana)


if __name__ == '__main__':
    compare_preference()
    compare_clock()
    check_spell_subject()
