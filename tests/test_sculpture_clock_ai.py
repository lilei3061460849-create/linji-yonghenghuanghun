# 层级：实现层
"""TacticalAI 自保时钟第四条：雕塑（连续两回终空蓝）。

背景：开放世界回放 CI（run 52084026427）红在首战——AI 梭哈全部法力、
次回合仍为 0，被引擎合法结算为雕塑。引擎规则无误（特殊事件·雕塑任意
角色）；问题在 AI 策略：本手若打空法力，该手即把自己送进雕塑计数。
本测试钉住 _self_preserve_bias 的雕塑时钟口径。
"""
from types import SimpleNamespace

from engine.ai_tactics import TacticalAI


def _probe(*, current_mana=4, zero_count=0):
    ai = TacticalAI.__new__(TacticalAI)
    ai._actor = SimpleNamespace(
        current_mana=current_mana, mana_limit=4, runtime_id="p1", total_healed=0,
        mutation_count=0, can_trigger_mutation_lost=lambda: False)
    ai.engine = SimpleNamespace(
        combat=SimpleNamespace(cancer_threshold_of=lambda e: 10 ** 9),
        state=SimpleNamespace(zero_mana_rounds={"p1": zero_count} if zero_count else {}))
    ai._rounds_since_damage = 0
    return ai


def _diff(mana_after, enemy_hp_after=5):
    return {"player": {"mana_after": mana_after, "healed_delta": 0, "mutation_after": 0},
            "enemies": [{"hp_after": enemy_hp_after}]}


def test_zeroing_cast_without_prior_empty_round_is_penalized_not_vetoed():
    ai = _probe(current_mana=4, zero_count=0)
    adj, fatal = ai._self_preserve_bias(_diff(mana_after=0), enemy_hp_loss=10.0)
    assert fatal is None
    assert adj == -15.0


def test_zeroing_cast_on_second_empty_round_is_vetoed():
    ai = _probe(current_mana=4, zero_count=1)
    adj, fatal = ai._self_preserve_bias(_diff(mana_after=0), enemy_hp_loss=10.0)
    assert fatal is not None
    assert "雕塑" in fatal


def test_lethal_zeroing_cast_is_not_penalized():
    ai = _probe(current_mana=4, zero_count=0)
    adj, fatal = ai._self_preserve_bias(_diff(mana_after=0, enemy_hp_after=0), enemy_hp_loss=10.0)
    assert fatal is None
    assert adj == 0.0


def test_already_empty_mana_is_not_vetoed_here():
    # 已在 0 法力：所有候选都"后法力为0"，雕塑时钟不再叠罚（守卫 me.current_mana>0）。
    ai = _probe(current_mana=0, zero_count=1)
    adj, fatal = ai._self_preserve_bias(_diff(mana_after=0), enemy_hp_loss=0.0)
    assert fatal is None
    assert adj == 0.0
