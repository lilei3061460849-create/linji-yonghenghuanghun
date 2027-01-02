# 层级：规则层
"""第2批余项：濒死保护统一结算（Q13/Q15/Q16/Q18）。

各条口径见对应执行单条目：
- Q15 三香通冥：生命归零不死，回终耐久-1；耐久耗尽仍归零则下回合开始命零；
  不阻止直接死亡（bypass 直判与迷失/崩溃旁路致死均不豁免）。
- Q16 染血嫁衣：归零化身嫁衣鬼，D=超出致死伤取最近平方得X发一次阴阳X，
  回复=实际造成伤害，回复后>0变回人形否则直接死亡，D=0直死，
  直接死亡类不触发，无次数上限和代价。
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
    """第2批§2乙：无保护者普通归零延迟命零——当回结算结束时仍存活于0 hp，
    下个回始仍为0 时才命零；在此之前可被回复救回。"""
    e = _setup()
    p = e.state.player
    p.current_hp = 5
    m = _monster(e)
    _hit(e, p, 20, m)
    assert p.is_alive and p.current_hp == 0, "无保护普通归零：当回不命零，生命停0挂起"
    e.combat.round_start()
    assert not p.is_alive, "下回始仍为0 → 命零"


def test_zero_hp_pending_heal_revives():
    """第2批§2乙验收：归零延迟期间生命停0，期间可被回复救回（下回始仍0才命零）。"""
    e = _setup()
    p = e.state.player
    p.current_hp = 5
    m = _monster(e)
    _hit(e, p, 20, m)
    assert p.is_alive and p.current_hp == 0
    p.heal(3)
    assert p.current_hp == 3 and p.is_alive
    e.combat.round_start()
    assert p.is_alive and p.current_hp == 3, "已回复者解除延迟，不命零"


def test_sanxiang_exhausted_zero_dies_at_next_round_start():
    """第2批§2乙：第2批Q15口径下，三香耗尽毁灭时仍归零者下回始命零；
    现在普通归零本身就延迟到下回始，双重路径都应命零（幂等不重复死亡触发）。"""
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


# ---- Q16 染血嫁衣 ----

def _jiayi_setup(hp=3, monster_hp=10):
    e = _setup()
    p = e.state.player
    p.current_hp = hp
    e.state.artifacts_owned.append("染血嫁衣")
    m = _monster(e, hp=monster_hp)
    return e, p, m


def test_jiayi_yinyang_heal_survives():
    # D=8-3=5 → 最近平方4 → X=2 → 阴阳2共4伤 → 回复4 → 存活变回人形
    e, p, m = _jiayi_setup(hp=3, monster_hp=10)
    _hit(e, p, 8, m)
    assert p.is_alive and p.current_hp == 4, p.current_hp
    assert m.current_hp == 6, "阴阳2应造成4点伤害"
    assert not p.has_status("嗜血"), "不再授予【嗜血】"


def test_jiayi_zero_actual_damage_dies():
    e, p, m = _jiayi_setup(hp=3, monster_hp=50)
    m.add_status(StatusEffect(name="化力", value=99, remaining_rounds=-1, source="test"))
    _hit(e, p, 8, m)
    assert not p.is_alive, "实际伤害0 → 回复0 → 直接死亡"


def test_jiayi_d0_direct_death():
    """第2批§2乙：D=0 时嫁衣不发动；普通归零按延迟口径（下回始仍0命零）——
    嫁衣条文「否则直接死亡」中 D=0 属无发动情形，与化身失败的条目致死分开
    口径：失败分支已在§2乙按条目致死当即生效，本测锁定 D=0 的延迟行为。"""
    e, p, m = _jiayi_setup(hp=5, monster_hp=10)
    _hit(e, p, 5, m)  # 恰好归零，D=0
    assert p.is_alive and p.current_hp == 0
    e.combat.round_start()
    assert not p.is_alive


def test_jiayi_bypass_does_not_trigger():
    e, p, m = _jiayi_setup(hp=5, monster_hp=60)
    p.blood_limit = 200
    p.current_hp = 5  # 第三批§2同步口径：提上限等额抬高当前值，复原为夹具意图的5
    _hit(e, p, 20, m)  # D=15 → 最近平方16 → 阴阳4共16伤 → 回复16
    assert p.is_alive and p.current_hp == 16 and m.current_hp == 44
    assert e.combat._check_hp_zero_death(p, bypass_hp_floor=True)
    assert not p.is_alive, "直接死亡类不触发嫁衣"


def test_jiayi_no_once_limit():
    e, p, m = _jiayi_setup(hp=3, monster_hp=60)
    _hit(e, p, 8, m)   # D=5 → 回复4，hp4
    assert p.is_alive and p.current_hp == 4
    _hit(e, p, 9, m)   # 再归零 D=5 → 再次化身回复4
    assert p.is_alive and p.current_hp == 4, "无次数上限，可重复触发"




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


def test_minghun_mediocrity_transfer_and_nonlethal_no_transfer():
    e = _setup()
    p = e.state.player
    fr = Entity(name="友", entity_type="朋友", blood_limit=30, current_hp=30)
    e.state.friends.append(fr)
    e.state.relics.append(Relic(name="冥婚契约", effect=""))
    e.state.minghun_pairs = {p.runtime_id: fr.runtime_id,
                             fr.runtime_id: p.runtime_id}
    ctx = make_context(timing="battle", source="凡庸测试", source_type="mechanic",
                       actor=p, target=p, mechanic="mediocrity", subtype="mediocrity")
    # 非致死情形（生命>0）：不转接
    p.current_hp = 10
    assert e.combat._check_hp_zero_death(p, ctx=ctx) is False
    assert fr.is_alive and fr.current_hp == 30
    # 致死的特殊事件：由配对另一方承受
    p.current_hp = 0
    e.combat._check_hp_zero_death(p, ctx=ctx)
    assert p.is_alive and p.current_hp == 1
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
