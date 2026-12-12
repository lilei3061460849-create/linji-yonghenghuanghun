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


class SupplyOutputAuditTests(unittest.TestCase):
    def test_immortal_aging_overdraft_feeds_damage_without_depletion(self):
        c = arena('不朽之躯');p = c.state.player;t = c.state.enemies[0]
        before = p.current_hp, p.blood_limit, p.current_mana
        for _ in range(12):
            # 2026-11-09 最简比：折年 1X 法力，X=2 正好补上杀伐2 的 2 点法力。
            cast_paid(c, '折年', 2)
            cast_paid(c, '杀伐', 2, t)
        self.assertEqual((p.current_hp, p.blood_limit, p.current_mana), before)
        self.assertEqual(t.current_hp, 100000 - 12 * 4)

    def test_gear_overclock_fatigue_cycle_feeds_huifeng(self):
        # 倍速齿轮已按批次二改判为「获得法力翻倍」，不再放大速度；本用例保留
        # 【回锋刀】双向触发链，并钉死齿轮对速度循环不再生效。
        c = arena('倍速齿轮', '回锋刀');p = c.state.player;t = c.state.enemies[0]
        p.current_speed = 1
        c._remember_huifeng_target(p, 'enemy:0')
        for _ in range(12):
            cast_paid(c, '超频', 1)
            cast_paid(c, '搏命', 1)
        # 超频 +1 / 搏命 -1：齿轮不再翻倍速度，速度回到 1；超频支付法力1后
        # 由【倍速齿轮】按获得法力翻倍补回，故法力净额不变。
        self.assertEqual((p.current_speed, p.current_mana, p.speed_limit, p.current_hp),
                         (1, 20, 10, 90))
        # 2026-11-02：回锋刀双向触发，每轮"超频(加速) + 搏命(失速)"各 5 点 → 10 点。
        self.assertEqual(t.current_hp, 100000 - 12 * 10)

    def test_unbounded_hp_regen_overdraft_cup_can_feed_shaifa(self):
        c = arena('承露盏');p = c.state.player;t = c.state.enemies[0]
        p.add_status(StatusEffect('无限血限', 1, value=1, source='增殖'))
        before = p.current_hp, p.current_mana
        for _ in range(12):
            cast_paid(c, '再生', 5)
            cast_paid(c, '燃命', 5)
            cast_paid(c, '杀伐', 2, t)
            self.assertIsNone(c.check_cancer(p))
        self.assertEqual((p.current_hp, p.current_mana), before)
        self.assertEqual(t.current_hp, 100000 - 12 * 4)

    def test_self_lianji_potion_produces_health_with_infinite_hp(self):
        c = arena('增生药剂');p = c.state.player
        p.add_status(StatusEffect('无限血限', 1, value=1, source='增殖'))
        start = p.current_hp
        # 2026-11-09 最简比：连击付生命2X、打 X 段，X 段自伤换成 X 次药剂回复（X=10 → 净 +80）。
        # 本用例只锁「无限血限下确实是净回复」。
        cast_paid(c, '连击', 10, p)
        self.assertGreater(p.current_hp - start, 0)
        self.assertIsNone(c.check_cancer(p))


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
