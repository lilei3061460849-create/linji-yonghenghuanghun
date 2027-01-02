# 层级：规则层
"""演武场复制体不产页；上限文案读残韵核心当前上限。"""
from engine.models import Entity, resonance_core_cap
from webapp import lab


def _die(engine):
    dead = Entity(name="复制体", entity_type="员工", blood_limit=10, current_hp=0)
    engine.state.employees.append(dead)
    engine.combat._check_hp_zero_death(dead, bypass_hp_floor=True)
    assert not dead.is_alive
    return engine.state.pending_death_pages + engine.state.page_records


def test_lab_engine_produces_no_death_page():
    assert _die(lab._new_engine({"seed": 1})) == []


def test_normal_engine_produces_a_death_page():
    engine = lab._new_engine({"seed": 1})
    engine.combat.produce_death_pages = True
    assert _die(engine)


def test_resonance_core_cap_follows_the_relic():
    from engine.models import GameState, resonance_core_relic
    state = GameState()
    relic = resonance_core_relic()
    relic.max_uses = 6
    state.relics.append(relic)
    assert resonance_core_cap(state) == 6
