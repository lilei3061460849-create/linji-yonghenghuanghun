"""第2批余项：濒死保护统一结算（Q13/Q15/Q16/Q17/Q18）与嗜血。

各条口径见对应执行单条目：
- Q13 不朽之躯：[血限]增长于统一入口归零。
- Q15 三香通冥：生命归零不死，回终耐久-1；耐久耗尽仍归零则下回合开始命零；
  不阻止直接死亡（bypass 直判与迷失/崩溃旁路致死均不豁免）。
- Q16 染血嫁衣：溢出≥2 化身一轮攻击（攻击=溢出、次数=溢出//2、得【嗜血】），
  未灭尽敌人则彻底死亡；【嗜血】造成伤害后回复等量实际伤害。
- Q17 燃魂灯：战始声明自毁，【嗜血】至本场结束。
- Q18 冥婚契约：战始配对，致死特殊事件改由另一方承受。
"""
from engine.api import GameEngine
from engine.effect_context import make_context
from engine.models import Consumable, Entity, Relic, StatusEffect
from tests.test_f1_f2_f4_execution import finish_initial_daowen


def _setup(phase="in_combat"):
    e = GameEngine(rng_seed=42)
    assert e.execute_action("setup_attributes",
                            {"blood_points": 11, "mana_points": 8})["success"]
    finish_initial_daowen(e)
    e.state.current_region = "乱葬岗"
    e.state.phase = phase
    e.state.relics = []
    return e


def _monster(e, hp=30):
    m = Entity(name="敌", entity_type="怪物", blood_limit=hp, current_hp=hp)
    e.state.enemies.append(m)
    return m


def _hit(e, target, amount, source):
    return e.combat._apply_hostile_damage(target, amount, source=source, ctx={
        "timing": "battle", "source": "t", "source_type": "test",
        "actor": source, "target": target})


# ---- Q15 三香通冥 ----

def test_sanxiang_prevents_damage_death():
    e = _setup()
    p = e.state.player
    p.current_hp = 5
    e.state.consumables.append(
        Consumable(name="三香通冥", effect="", current_uses=1, max_uses=1))
    m = _monster(e)
    _hit(e, p, 20, m)
    assert p.is_alive and p.current_hp == 0


def test_sanxiang_bypass_still_kills():
    e = _setup()
    p = e.state.player
    p.current_hp = 5
    e.state.consumables.append(
        Consumable(name="三香通冥", effect="", current_uses=1, max_uses=1))
    m = _monster(e)
    _hit(e, p, 20, m)
    assert p.is_alive
    assert e.combat._check_hp_zero_death(p, bypass_hp_floor=True)
    assert not p.is_alive


def test_sanxiang_no_item_dies():
    e = _setup()
    p = e.state.player
    p.current_hp = 5
    m = _monster(e)
    _hit(e, p, 20, m)
    assert not p.is_alive


def test_sanxiang_exhausted_zero_dies_at_next_round_start():
    e = _setup()
    p = e.state.player
    p.current_hp = 5
    e.state.consumables.append(
        Consumable(name="三香通冥", effect="", current_uses=1, max_uses=1))
    m = _monster(e)
    _hit(e, p, 20, m)
    assert p.is_alive and p.current_hp == 0
    e.combat.round_end()  # 回终耐久耗尽毁灭
    assert p.is_alive and p.current_hp == 0, "毁灭当回终不立即命零"
    e.combat.round_start()  # 下回合开始仍归零 → 命零
    assert not p.is_alive


def test_sanxiang_exhausted_but_healed_before_round_start_survives():
    e = _setup()
    p = e.state.player
    p.current_hp = 5
    e.state.consumables.append(
        Consumable(name="三香通冥", effect="", current_uses=1, max_uses=1))
    m = _monster(e)
    _hit(e, p, 20, m)
    e.combat.round_end()
    p.heal(5)
    e.combat.round_start()
    assert p.is_alive and p.current_hp == 5


def test_sanxiang_does_not_block_forced_lethal_bypass():
    e = _setup()
    p = e.state.player
    e.state.consumables.append(
        Consumable(name="三香通冥", effect="", current_uses=3, max_uses=3))
    ctx = make_context(timing="battle", source="test", source_type="test",
                       actor=p, target=p)
    outcome = e.combat._settle_forced_lethal(p, ctx)
    assert outcome == "death" and not p.is_alive, "直接死亡不被三香阻止"


# ---- Q16 染血嫁衣 + 嗜血 ----

def test_jiayi_transform_kills_all_survives():
    e = _setup()
    p = e.state.player
    p.current_hp = 3
    e.state.artifacts_owned.append("染血嫁衣")
    m = _monster(e, hp=10)
    _hit(e, p, 8, m)
    assert p.is_alive and not m.is_alive
    assert p.has_status("嗜血")


def test_jiayi_transform_fail_dies():
    e = _setup()
    p = e.state.player
    p.current_hp = 3
    e.state.artifacts_owned.append("染血嫁衣")
    m = _monster(e, hp=500)
    _hit(e, p, 8, m)
    assert not p.is_alive


def test_shixue_heals_on_damage_dealt():
    e = _setup()
    p = e.state.player
    p.current_hp = 10
    p.add_status(StatusEffect(name="嗜血", value=0, remaining_rounds=-1, source="test"))
    m = _monster(e, hp=100)
    _hit(e, m, 7, p)
    assert p.current_hp == 17


# ---- Q17 燃魂灯战始声明 ----

def test_ranhundeng_battle_start_declaration():
    e = _setup(phase="pre_battle")
    p = e.state.player
    e.state.artifacts_owned.append("燃魂灯")
    res = e.execute_action("battle_start",
                           {"relic_choices": {"燃魂灯": p.runtime_id}})
    assert res["success"]
    assert p.has_status("嗜血")
    assert "燃魂灯" not in e.state.artifacts_owned


# ---- Q18 冥婚契约 ----

def test_minghun_cancer_transfer():
    e = _setup()
    p = e.state.player
    p.current_hp = 40
    fr = Entity(name="友", entity_type="朋友", blood_limit=30, current_hp=30)
    e.state.friends.append(fr)
    e.state.relics.append(Relic(name="冥婚契约", effect=""))
    e.state.minghun_pairs = {p.runtime_id: fr.runtime_id,
                             fr.runtime_id: p.runtime_id}
    ctx = make_context(timing="battle", source="癌变测试", source_type="mechanic",
                       actor=p, target=p, mechanic="cancer", subtype="cancer")
    p.is_cancer = True
    p.current_hp = 0
    e.combat._check_hp_zero_death(p, ctx=ctx)
    assert p.is_alive and p.current_hp == 1 and not p.is_cancer
    assert not fr.is_alive


def test_minghun_declaration_requires_holder():
    e = _setup(phase="pre_battle")
    p = e.state.player
    fr = Entity(name="友", entity_type="朋友", blood_limit=30, current_hp=30)
    e.state.friends.append(fr)
    res = e.execute_action("battle_start", {"relic_choices": {
        "冥婚契约": [[p.runtime_id, fr.runtime_id]]}})
    assert res["success"]
    assert e.state.minghun_pairs == {}
