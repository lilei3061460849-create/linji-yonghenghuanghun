"""供能收支探针：隔离真实支付/效果；不是完整法术手操或无限运行证明。"""
import unittest
from engine.models import Entity, GameState, Relic, StatusEffect
from engine.combat import CombatEngine
from engine.daowen import DaoWenEngine
from engine.dice import DiceEngine


def arena(*relics):
    state = GameState(phase='in_combat', current_round=10)
    state.player = Entity('P', '轮回者', blood_limit=100, current_hp=90,
                          mana_limit=100, current_mana=20, speed_limit=10, current_speed=2)
    state.enemies = [Entity('T', '轮回者', blood_limit=100000, current_hp=100000)]
    state.relics = [Relic(name, '') for name in relics]
    return CombatEngine(state, DiceEngine(seed=1))


def cast_paid(combat, name, x, target=None, **kwargs):
    """仅拼合真实支付与效果入口，不绕称为execute_action或完整施法。"""
    p = combat.state.player
    target = target if target is not None else p
    calc = DaoWenEngine.resolve(name, x, caster=p, target=target, **kwargs)
    kind = calc['cost_type']
    # API pays mana before this effect entry; numeric costs are paid inside it.
    if kind in ('法力', '消耗') and not p.spend_mana(calc['cost']):
        raise ValueError('法力不足')
    return combat.apply_daowen_effect(name, calc, p, target)





class CancerBoundaryTests(unittest.TestCase):
    """仅验证现行增殖与有限回复；永生尚无可调用实现。"""
    def test_finite_healing_under_proliferation_does_not_trigger_cancer(self):
        c = arena();p = c.state.player
        p.add_status(StatusEffect('无限血限', 1, value=1, source='增殖'))
        c.state.apply_heal(p, 300, ctx={
            'timing': 'test', 'source': '有限回复探针', 'source_type': 'test',
            'actor': p, 'target': p, 'mechanic': 'heal', 'amount': 300})
        self.assertEqual(p.total_healed, 300)
        self.assertEqual(p.current_hp, 390)
        self.assertIsNone(c.check_cancer(p))
        self.assertTrue(p.is_alive)

    def test_cancer_progress_is_not_erased_when_proliferation_expires(self):
        c = arena();p = c.state.player
        p.add_status(StatusEffect('无限血限', 1, value=1, source='增殖'))
        c.state.apply_heal(p, 300, ctx={
            'timing': 'test', 'source': '有限回复探针', 'source_type': 'test',
            'actor': p, 'target': p, 'mechanic': 'heal', 'amount': 300})
        p.tick_status_effects()  # 单独检查状态到期后的癌变判定，不冒充完整回终。
        self.assertFalse(p.has_status('无限血限'))
        self.assertEqual(p.total_healed, 300)
        self.assertIsNotNone(c.check_cancer(p))
        self.assertFalse(p.is_alive)
