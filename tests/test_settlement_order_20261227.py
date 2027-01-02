# 层级：规则层
"""B6 同时结算统一口径（2026-12-27 裁定）：一律按生效先后（effect_sequence）。

- StatusEffect.ordering_key 只看生效戳；daowen_order（旧序列位置）与 X 不参与。
- 未盖戳状态排在已盖戳之后并保持列表顺序（稳定）。
- add_status 施加时由实体时钟盖递增戳。
"""
from engine.models import Entity, StatusEffect


def test_ordering_key_uses_effect_stamp_not_daowen_order():
    late = StatusEffect("甲", remaining_rounds=1, daowen_order=0, effect_sequence=9)
    early = StatusEffect("乙", remaining_rounds=1, daowen_order=7, effect_sequence=2)
    assert early.ordering_key == (0, 2)
    assert late.ordering_key == (0, 9)
    assert sorted([late, early], key=lambda s: s.ordering_key)[0] is early


def test_unstamped_statuses_sort_after_stamped_and_stably():
    a = StatusEffect("甲", remaining_rounds=1)
    b = StatusEffect("乙", remaining_rounds=1, daowen_order=0)
    stamped = StatusEffect("丙", remaining_rounds=1, effect_sequence=5)
    ordered = sorted([a, stamped, b], key=lambda s: s.ordering_key)
    assert ordered[0] is stamped
    assert ordered[1:] == [a, b]  # 同为未盖戳 → 原列表序


def test_add_status_stamps_in_application_order():
    ent = Entity("受测", "轮回者", blood_limit=50, current_hp=50)
    ent.add_status(StatusEffect("固执", value=1, remaining_rounds=1, daowen_order=9))
    ent.add_status(StatusEffect("龙鳞", value=1, remaining_rounds=-1, daowen_order=0))
    ordered = ent.ordered_statuses()
    assert [s.name for s in ordered] == ["固执", "龙鳞"]  # 先施加先结算，与序列位置无关
    assert ordered[0].effect_sequence < ordered[1].effect_sequence
