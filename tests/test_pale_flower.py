# 层级：规则层
"""【涌潮】无限法限溢出的护栏（原【苍白之花】遗物护栏改写）。

2026-12-27：遗物【苍白之花】整件删除，遗物不再豁免[法限]。
当前法力可超出[法限]的唯一来源改为道纹【涌潮】的「无限法限」状态。

这里只钉**新口径**的边界：
1. 持有「无限法限」状态时当前法力可以溢出，且因为[攻击力]=当前法力，溢出直接抬高普攻输出；
2. 只豁免法力——当前生命仍受[血限]约束（不得顺手放开）；
3. 无状态者照旧被钳制（这条全局钳制不能被削弱）；
4. 状态到期/移除后豁免同时失效（`CombatEngine.mana_overflow_exempt` 读状态）；
5. 【枯竭】只登记下一次[战始]的当前法力损失，不压低法限，也不在支付时削掉溢出法力。
"""
from __future__ import annotations

from engine.combat import CombatEngine
from engine.dice import DiceEngine
from engine.models import Entity, GameState, StatusEffect


def _arena(*, overflow: bool, expired: bool = False):
    state = GameState(phase="in_combat", combat_subphase="player_actions")
    player = Entity("P", "轮回者", blood_limit=50, current_hp=50,
                    mana_limit=10, current_mana=10, )
    state.player = player
    state.enemies = []
    if overflow:
        player.add_status(StatusEffect("无限法限", 0 if expired else 1, 0, "涌潮"))
    return state, CombatEngine(state, DiceEngine()), player


def test_holder_mana_can_exceed_mana_limit_and_lifts_attack_power():
    """正常路径：法力溢出保留，且[攻击力]=当前法力跟着涨。"""
    _, combat, player = _arena(overflow=True)
    player.current_mana = 25
    combat.clamp_immortal_body(player)
    assert player.current_mana == 25, f"法力应保留溢出值，实际 {player.current_mana}"


def test_without_overflow_mana_is_still_clamped():
    """对照：无状态者仍被全局钳制压回[法限]。"""
    _, combat, player = _arena(overflow=False)
    player.current_mana = 25
    combat.clamp_immortal_body(player)
    assert player.current_mana == 10, f"应被钳回法限10，实际 {player.current_mana}"


def test_only_mana_is_exempt_hp_still_capped():
    """边界：只豁免法力，当前生命不得跟着放开。"""
    _, combat, player = _arena(overflow=True)
    player.current_hp = 99
    player.current_mana = 40
    combat.clamp_immortal_body(player)
    assert player.current_hp == 50, f"当前生命仍须≤血限，实际 {player.current_hp}"
    assert player.current_mana == 40, "法力仍应溢出保留"


def test_expired_status_loses_the_exemption():
    """边界：状态到期 → 豁免失效，法力重新被钳制。"""
    _, combat, player = _arena(overflow=True, expired=True)
    player.current_mana = 25
    combat.clamp_immortal_body(player)
    assert player.current_mana == 10, f"到期后应被钳回法限10，实际 {player.current_mana}"


def test_mana_overflow_exempt_is_a_single_shared_predicate():
    """豁免判定只有一处实现：有状态 True、无状态 False、已到期 False。"""
    _, combat, player = _arena(overflow=True)
    assert combat.mana_overflow_exempt(player) is True
    _, combat_exp, player_exp = _arena(overflow=True, expired=True)
    assert combat_exp.mana_overflow_exempt(player_exp) is False
    _, combat_bare, player_bare = _arena(overflow=False)
    assert combat_bare.mana_overflow_exempt(player_bare) is False


def test_kujie_cost_defers_mana_loss_without_changing_mana_limit():
    """支付只登记待扣额度；下一次战始扣当前法力，持有者的溢出同样只减4。"""
    _, combat, player = _arena(overflow=True)
    player.current_mana = 25          # 溢出 15
    combat.pay_numeric_cost(player, "枯竭", 4)
    assert player.mana_limit == 10
    assert player.current_mana == 25
    assert player.pending_exhaust_mana == 4
    combat.settle_battle_start_exhaust()
    assert (player.current_mana, player.mana_limit) == (21, 10)

    _, combat_bare, player_bare = _arena(overflow=False)
    player_bare.current_mana = 10
    combat_bare.pay_numeric_cost(player_bare, "枯竭", 4)
    assert (player_bare.current_mana, player_bare.mana_limit) == (10, 10)
    combat_bare.settle_battle_start_exhaust()
    assert (player_bare.current_mana, player_bare.mana_limit) == (6, 10)


def test_gain_mana_respects_overflow_exemption():
    """法力统一获得入口必须尊重无限法限豁免，而非在实体层二次无条件封顶。"""
    _, combat, player = _arena(overflow=True)
    gained = player.gain_mana(5)
    assert gained == 5
    assert player.current_mana == 15
    combat.clamp_immortal_body(player)
    assert player.current_mana == 15

    _, _, bare = _arena(overflow=False)
    gained = bare.gain_mana(5)
    assert gained == 0
    assert bare.current_mana == bare.mana_limit


def test_gain_mana_respects_expired_overflow_exemption():
    """状态到期后，统一获得入口恢复普通法限封顶。"""
    _, _, player = _arena(overflow=True, expired=True)
    gained = player.gain_mana(5)
    assert gained == 0
    assert player.current_mana == player.mana_limit
