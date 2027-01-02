# 层级：规则层
"""【再生】临时生命最先被消耗、战终只清剩余（可扣到0）、【慈悲】永久回复，
及遗物【猩红果实】【苍白之花】整件删除。

对应条文：
- 再生X：支付X法力，目标生命+X²，持续∞。临时生命最先被消耗，到期只清还剩下的。
- 慈悲X：支付X法力，目标生命+X，永久。（后天道纹，与再生为转换边）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine  # noqa: E402
from engine.daowen import DaoWenEngine, ResonanceEngine  # noqa: E402
from engine.gamedata import NON_DIANDANG_EXTRA_DAOWEN, daowen_classification  # noqa: E402
from engine.models import Entity  # noqa: E402
from tests.setup_support import finish_initial_daowen  # noqa: E402

DB_DIR = "/tmp/linji_tests"
os.makedirs(DB_DIR, exist_ok=True)


def _engine(seed=11):
    e = GameEngine(db_path=f"{DB_DIR}/regen_cibei.db", rng_seed=seed)
    e.execute_action("setup_attributes",
                     {"name": "贾凡", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(e, prefer="再生")
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    e.execute_action("setup_choose_region", {"region": "罪孽都市"})
    return e


def _cast(e, name, x, target=None):
    p = e.state.player
    tgt = target or p
    if name not in p.dao_wen:
        from engine.models import DaoWen, DaoWenInstance
        p.dao_wen[name] = DaoWenInstance(DaoWen(
            name=name, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    calc = DaoWenEngine.resolve(name, x, target=tgt)
    return e.combat.apply_daowen_effect(name, calc, p, tgt)


# ---------------------------------------------------------------------------
# 数值契约与分类
# ---------------------------------------------------------------------------

def test_cibei_calculate_is_permanent_x_heal():
    calc = DaoWenEngine.resolve("慈悲", 3, target=Entity("靶", "怪物"))
    assert calc["target_heal"] == 3
    assert calc["cost"] == 3 and calc["cost_type"] == "消耗"
    assert calc.get("cibei_permanent") == 3
    assert "永久" in calc["summary"]
    assert daowen_classification("慈悲") == "后天"
    assert "慈悲" in NON_DIANDANG_EXTRA_DAOWEN


def test_zaisheng_calculate_marks_borrowed_square_and_infinite_duration():
    calc = DaoWenEngine.resolve("再生", 4, target=Entity("靶", "怪物"))
    assert calc["target_heal"] == 16
    assert calc["regen_borrowed"] == 16
    assert calc["duration"] == -1  # 持续∞


def test_regen_cibei_conversion_edge_bidirectional():
    edges = {tuple(e[:3]) if len(e) >= 3 else tuple(e) for e in ResonanceEngine.FREE_EDGES}
    assert ("再生", "转换", "慈悲") in edges


# ---------------------------------------------------------------------------
# 结算：台账、战终扣回
# ---------------------------------------------------------------------------

def test_regen_cast_heals_and_records_borrowed_actual_amount():
    """被血限截断时只记实际加上去的量（不是名义 X²）。"""
    e = _engine()
    p = e.state.player
    p.blood_limit = 60
    p.current_hp = 55
    _cast(e, "再生", 4)  # 名义+16，实际只加上5
    assert p.current_hp == 60
    assert int(getattr(p, "_regen_borrowed_total", 0)) == 5
    assert any(s.name == "再生" and not s.is_expired for s in p.status_effects)


def test_battle_end_deducts_regen_borrowed_keeps_other_damage():
    e = _engine()
    p = e.state.player
    p.blood_limit = 60
    p.current_hp = 10
    p.healed_this_battle = 0
    _cast(e, "再生", 2)  # +4 → 14，台账4
    assert p.current_hp == 14
    e._action_battle_end({})
    assert p.current_hp == 10, "战终应扣回再生实际量，回到发动前生命"
    assert p.is_alive


def test_damage_consumes_regen_first_and_battle_end_clears_only_remainder():
    """G4：临时生命最先被消耗，战终只清还剩下的，不额外扣真实生命。"""
    e = _engine()
    p = e.state.player
    p.blood_limit = 60
    p.current_hp = 10
    p.healed_this_battle = 0
    _cast(e, "再生", 2)  # +4 → 14
    p.current_hp = 4     # 失去10：先吃掉4点临时生命
    assert int(p._regen_borrowed_total) == 0
    e._action_battle_end({})
    assert p.current_hp == 4
    assert p.is_alive


def test_partial_consumption_clears_only_remaining_regen():
    e = _engine()
    p = e.state.player
    p.blood_limit = 60
    p.current_hp = 10
    p.healed_this_battle = 0
    _cast(e, "再生", 3)  # +9 → 19
    p.current_hp = 15    # 失去4：临时生命剩5
    assert int(p._regen_borrowed_total) == 5
    e._action_battle_end({})
    assert p.current_hp == 10


def test_cibei_heal_is_permanent_at_battle_end():
    """慈悲的+X不随战终扣回。"""
    e = _engine()
    p = e.state.player
    p.blood_limit = 60
    p.current_hp = 10
    p.healed_this_battle = 0
    _cast(e, "慈悲", 5)  # +5 → 15
    assert p.current_hp == 15
    assert int(getattr(p, "_cibei_permanent_total", 0)) == 5
    e._action_battle_end({})
    assert p.current_hp == 15, "慈悲是永久回复，战终不得扣回"
    assert p.is_alive


# ---------------------------------------------------------------------------
# 遗物删除守护
# ---------------------------------------------------------------------------

def test_deleted_relics_are_gone_from_defs_and_overflow_rules():
    from engine.events import EVENT_RELICS
    from engine.models import PASSIVE_DURABILITY
    assert "猩红果实" not in EVENT_RELICS and "苍白之花" not in EVENT_RELICS
    assert "猩红果实" not in PASSIVE_DURABILITY and "苍白之花" not in PASSIVE_DURABILITY
    names = [n for n, _ in GameEngine.RELIC_DEFS]
    assert "猩红果实" not in names and "苍白之花" not in names


def test_greenhouse_no_longer_offers_deleted_relics():
    e = _engine()
    opts = e.event_pool.events["血肉温室"]["options"]
    texts = " ".join(o["text"] for o in opts)
    assert "猩红果实" not in texts and "苍白之花" not in texts
    assert "活性土壤" in texts
