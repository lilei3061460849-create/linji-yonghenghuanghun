# 层级：规则层
from engine.models import StatusEffect


def test_huali_stacks_charges_without_extending_one_round_duration():
    first = StatusEffect(name="化力", remaining_rounds=1, value=3, source="A")
    second = StatusEffect(name="化力", remaining_rounds=1, value=2, source="B")

    assert first.merge_with(second)
    assert first.value == 5
    # 2026-12-24：化力持续改为 ∞（remaining_rounds=-1），合并后仍永久，tick 不到期。
    assert first.remaining_rounds == -1
    first.tick()
    assert first.remaining_rounds == -1
