from engine.models import StatusEffect


def test_huali_stacks_charges_without_extending_one_round_duration():
    first = StatusEffect(name="化力", remaining_rounds=1, value=3, source="A")
    second = StatusEffect(name="化力", remaining_rounds=1, value=2, source="B")

    assert first.merge_with(second)
    assert first.value == 5
    assert first.remaining_rounds == 1
    assert first.tick() is False
    assert first.remaining_rounds == 0
