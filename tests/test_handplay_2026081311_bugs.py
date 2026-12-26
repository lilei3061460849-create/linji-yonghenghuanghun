"""手操 2026081311 探灯贾凡复现的引擎回归锁。

1. 同名重复怪 + 封印尸体：declare_evolution 必须命中活着的那只
2. 「拒绝改造」不是拒绝类：流血/属性点照常，无所求不触发
3. 备用血泵 / 急救箱 必须走 Entity.heal（癌变记账 + 战终回吐）
4. 高爆手雷造成15点伤害并降低目标本回合出手预算

每条覆盖正常 / 边界 / 错误输入。
"""
import os
import sys

from tests.setup_support import finish_initial_daowen
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity, Relic, StatusEffect


def _engine(suffix: str, region: str = "扭曲都市") -> GameEngine:
    engine = GameEngine(db_path=f"data/test_hp1311_{suffix}.db", rng_seed=1)
    engine.execute_action("setup_attributes", {
        "name": "探灯贾凡", "blood_points": 19, "mana_points": 6,
    })
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": region})
    assert setup["success"], setup
    return engine


def _plight(name: str, hp=30, limit=120) -> Entity:
    return Entity(name=name, entity_type="怪物", blood_limit=limit, current_hp=hp)


# ========================================================================
# 1. 进化撞封印尸体
# ========================================================================

def test_evolution_skips_sealed_corpse_and_hits_living_namesake():
    """跳过同名尸体：选中活怪先付异变，满足救赎则不得继续借纹。"""
    engine = _engine("evo_happy")
    dead = _plight("孢子母体", hp=0, limit=252)
    dead.is_alive = False
    dead.removed_without_kill = True
    live = _plight("孢子母体", hp=30, limit=252)
    engine.state.enemies = [dead, live]
    engine.state.phase = "in_combat"
    r = engine.execute_action("declare_evolution", {
        "monster": "孢子母体", "daowen": "杀伐", "x": 1,
    })
    assert r["success"], r
    assert r["interrupted_by_redemption"] and r["redemption"]["type"] == "redemption"
    assert engine.state.pending_redemption["runtime_id"] == live.runtime_id
    assert live.departure_reason == "救赎" and live.mutation_count == 5
    assert id(live) in engine.combat._monster_evolved
    assert "杀伐" not in live.dao_wen and "杀伐" not in dead.dao_wen
    assert dead.mutation_count == 0 and id(dead) not in engine.combat._monster_evolved


def test_evolution_two_living_namesakes_picks_first_alive():
    """边界：两只都活着的同名怪，进化第一只活着的，第二只不动。"""
    engine = _engine("evo_bound")
    a = _plight("血肉巨囊", hp=20, limit=258)
    b = _plight("血肉巨囊", hp=20, limit=258)
    engine.state.enemies = [a, b]
    engine.state.phase = "in_combat"
    r = engine.execute_action("declare_evolution", {
        "monster": "血肉巨囊", "daowen": "杀伐", "x": 1,
    })
    assert r["success"], r
    assert r["interrupted_by_redemption"] and r["redemption"]["type"] == "redemption"
    assert engine.state.pending_redemption["runtime_id"] == a.runtime_id
    assert a.mutation_count == 5 and a.departure_reason == "救赎"
    assert id(a) in engine.combat._monster_evolved
    assert b.mutation_count == 0 and b.is_alive and id(b) not in engine.combat._monster_evolved
    assert "杀伐" not in a.dao_wen and "杀伐" not in b.dao_wen



def test_evolution_payment_to_50_collapses_instead_of_borrowing():
    """异变45→50：2026-12-24 J2 起怪物达阈值【崩溃】命零，借纹不再进行
    （旧口径为「超出救赎上限仍借纹」，已被 J2 取代）。"""
    engine = _engine("evo_no_redemption")
    live = _plight("孢子母体", hp=30, limit=252)
    live.mutation_count = 45
    engine.state.enemies = [live]
    engine.state.phase = "in_combat"
    result = engine.execute_action("declare_evolution", {
        "monster": live.name, "daowen": "杀伐", "x": 1})
    assert result["success"] and result["collapsed"] is True
    assert result["interrupted_by_collapse"] is True
    assert live.mutation_count == 50 and not live.is_alive
    assert live._death_ctx["subtype"] == "collapse"
    assert "杀伐" not in live.dao_wen
    assert not engine.state.pending_redemption


def test_evolution_only_corpses_rejected():
    """错误输入：场上只剩同名尸体，拒绝且不改状态。"""
    engine = _engine("evo_invalid")
    dead = _plight("孢子母体", hp=0, limit=252)
    dead.is_alive = False
    dead.removed_without_kill = True
    engine.state.enemies = [dead]
    engine.state.phase = "in_combat"
    r = engine.execute_action("declare_evolution", {
        "monster": "孢子母体", "daowen": "杀伐", "x": 1,
    })
    assert r["success"] is False
    assert "找不到存活" in r["error"]
    assert "杀伐" not in dead.dao_wen


# ========================================================================
# 2. 拒绝改造 ≠ 拒绝类
# ========================================================================

def test_refuse_gaizao_applies_bleed_and_attribute_points_without_wushi():
    """正常路径：医生「拒绝改造」失去生命6（现行代价名：生命）、+8属性点，不记无事发生。"""
    engine = _engine("doc_happy")
    p = engine.state.player
    p.current_hp = 56
    engine.state.attribute_points = 97
    engine.event_pool.current = "医生"
    r = engine.execute_action("resolve_event", {"event": "医生", "option_id": 2})
    assert r["success"], r
    applied = r["result"]["applied"]
    assert "生命6" in applied
    assert any("属性点" in a for a in applied)
    assert "无事发生" not in applied
    assert p.current_hp == 50
    assert engine.state.attribute_points == 105


def _resolve_reject(engine, event, option_id):
    """结算一次真拒绝；扭曲都市事件后会附赠一次【发现】，需先选掉才能继续。"""
    engine.event_pool.current = event
    r = engine.execute_action("resolve_event", {"event": event, "option_id": option_id})
    assert r["success"], r
    bonus = r.get("result", {}).get("附赠发现")
    if bonus and bonus.get("等待选择"):
        picked = engine.execute_action(
            "choose_discovered_item", {"item_name": bonus["候选"][0]})
        assert picked["success"], picked
    return r


def test_true_refuse_still_wushi_and_wusuoqiu():
    """边界：真拒绝「拒绝：无事发生」仍记无事发生；持无所求则+1属性点入池。"""
    engine = _engine("doc_bound")
    engine.state.relics.append(Relic(name="无所求", effect=""))
    pool = engine.state.attribute_points
    engine.event_pool.current = "祭坛"
    r = engine.execute_action("resolve_event", {"event": "祭坛", "option_id": 2})
    assert r["success"], r
    assert "无事发生" in r["result"]["applied"]
    assert any("无所求" in a for a in r["result"]["applied"])
    assert engine.state.attribute_points == pool + 1


def test_wusuoqiu_points_redeem_at_standard_rate():
    """无所求给出属性点入池；按现行兑换口径 2 点=1 法限。"""
    engine = _engine("wusuoqiu_redeem")
    engine.state.relics.append(Relic(name="无所求", effect=""))
    p = engine.state.player
    ml, pool = p.mana_limit, engine.state.attribute_points
    r = _resolve_reject(engine, "祭坛", 2)
    assert any("无所求" in a for a in r["result"]["applied"])
    assert engine.state.attribute_points == pool + 1
    assert p.mana_limit == ml
    # 再拒绝一次攒够 2 点；只使用现行血限/法限兑换字段。
    _resolve_reject(engine, "无名碑林", 2)
    assert engine.state.attribute_points == pool + 2
    rr = engine.execute_action("redeem_attribute_points", {"allocations": {"mana_points": 2}})
    assert rr["success"], rr
    assert p.mana_limit == ml + 1


def test_wusuoqiu_does_not_fire_on_non_reject_option(monkeypatch):
    """边界：非拒绝类选项不给属性点（无所求只认真拒绝）。"""
    engine = _engine("wusuoqiu_nonreject")
    engine.state.relics.append(Relic(name="无所求", effect=""))
    # 2026-12-21：起始额并入池；此处钉死池值，排除开局噪声。
    engine.state.attribute_points = 100
    pool = engine.state.attribute_points
    engine.event_pool.current = "祭坛"
    # 祭坛倍率现由骰子从 [-multiplier, multiplier] 掷出（净变化=本金×随机倍数）；
    # 钉死随机倍数为 -1（亏损1倍），净变化严格为 -1（若【无所求】误触发会额外+1抵消成 pool）。
    orig_auto_roll = engine.dice.auto_roll

    def _fixed_altar_roll(pool_name, options, context=""):
        if pool_name == "altar_investment_multiplier":
            engine.dice.create_pool(pool_name, list(options))
            return engine.dice.resolve_pool(pool_name, list(options).index(-1) + 1)
        return orig_auto_roll(pool_name, options, context=context)

    monkeypatch.setattr(engine.dice, "auto_roll", _fixed_altar_roll)
    r = engine.execute_action("resolve_event", {"event": "祭坛", "option_id": 1, "x": 1, "multiplier": 1})
    assert r["success"], r
    assert engine.state.attribute_points == pool - 1, "非拒绝选项不得给属性点，本金亏损照扣"
    assert not any("无所求" in a for a in r["result"].get("applied", [])), "无所求不得在非拒绝选项触发"


def test_wusuoqiu_points_accumulate_in_pool():
    """正常路径：多次真拒绝的属性点累加进池，跨事件保留。"""
    engine = _engine("wusuoqiu_accum")
    engine.state.relics.append(Relic(name="无所求", effect=""))
    base = engine.state.attribute_points
    # 祭坛2＝拒绝：无事发生；无名碑林2＝拒绝：无事发生
    # （遗忘书屋只有 1=《禁忌法典》/2=《自我剖析》/3=拒绝 三个选项，旧 option 4 已不存在）
    for event, oid in (("祭坛", 2), ("无名碑林", 2)):
        _resolve_reject(engine, event, oid)
    assert engine.state.attribute_points == base + 2, "两次真拒绝应累计2点属性点"


def test_wusuoqiu_does_not_fire_on_refuse_gaizao():
    """错误对照：持无所求选拒绝改造，不得白给属性点。"""
    engine = _engine("doc_invalid")
    engine.state.relics.append(Relic(name="无所求", effect=""))
    engine.state.attribute_points = 10
    pool = engine.state.attribute_points
    engine.event_pool.current = "医生"
    r = engine.execute_action("resolve_event", {"event": "医生", "option_id": 2})
    assert r["success"], r
    # 「拒绝改造」本身不是真拒绝（不触发无所求），但选项自带收益8属性点照发。
    assert engine.state.attribute_points == pool + 8, "拒绝改造不是真拒绝，但自带8属性点收益"
    assert not any("无所求" in a for a in r["result"]["applied"])


# ========================================================================
# 3. 工具回血走 heal()
# ========================================================================

def test_blood_pump_goes_through_heal():
    """正常路径：备用血泵 +20 计入 total_healed / healed_this_battle。"""
    engine = _engine("pump_happy")
    p = engine.state.player
    p.current_hp = 30
    engine.state.consumables.append(Consumable(
        name="备用血泵", effect="使自身获得20点［回复］", current_uses=3, max_uses=3))
    r = engine.execute_action("use_relic", {"name": "备用血泵"})
    assert r["success"], r
    assert p.current_hp == 50
    assert r["result"]["healed"] == 20
    assert p.healed_this_battle == 20
    assert p.total_healed >= 20


def test_medkit_overheal_counts_double_for_cancer():
    """边界：满血急救箱实回复0，过量25按原值计入累计恢复（双倍机制已删，DM裁定2026-08-18）。"""
    engine = _engine("kit_bound")
    p = engine.state.player
    assert p.current_hp == p.blood_limit == 114  # 19血限点×6
    engine.state.consumables.append(Consumable(
        name="急救箱", effect="使自身获得[回复25]", current_uses=2, max_uses=2))
    r = engine.execute_action("use_relic", {"name": "急救箱"})
    assert r["success"]
    assert p.current_hp == 114  # 满血时实回复0，当前生命仍等于血限
    assert r["result"]["healed"] == 0
    assert p.total_healed == 25  # 过量按原值计入（双倍机制已删）


def test_missing_pump_does_not_heal():
    """错误输入：没有血泵时拒绝，生命/累计恢复不变。"""
    engine = _engine("pump_invalid")
    p = engine.state.player
    p.current_hp = 30
    r = engine.execute_action("use_relic", {"name": "备用血泵"})
    assert r["success"] is False
    assert p.current_hp == 30
    assert p.total_healed == 0


# ========================================================================
# 4. 高爆手雷减出手次数
# ========================================================================

def test_grenade_reduces_only_the_current_action_budget():
    """正常路径：手雷降低本回合出手预算，不再读取或改写攻击面板。"""
    engine = _engine("nade_happy")
    m = Entity(name="畸变行者", entity_type="怪物", blood_limit=210, current_hp=210)
    engine.state.enemies = [m]
    engine.state.current_round = 2
    engine.combat.reset_monster_activation()
    engine.state.consumables.append(Consumable(
        name="高爆手雷", effect="造成阴阳4，并使其本回合出手次数-1",
        current_uses=2, max_uses=2))
    r = engine.execute_action("use_relic", {"name": "高爆手雷", "target": "畸变行者"})
    assert r["success"], r
    assert m.current_hp == 194  # 第2批§2：手雷阴阳4（总和16）
    assert m.has_status("手雷减攻")
    assert engine.combat.single_round_action_count(m) == 0
    assert engine.combat.prepare_monster_phase()["actors"] == []


def test_grenade_does_not_sculpt_monster():
    """边界：怪物挨手雷后仍存活；只验证手雷伤害，不依赖攻击面板。"""
    engine = _engine("nade_bound")
    m = Entity(name="眼树", entity_type="怪物", blood_limit=198, current_hp=198)
    engine.state.enemies = [m]
    engine.state.current_round = 2
    engine.combat.reset_monster_activation()
    engine.state.consumables.append(Consumable(
        name="高爆手雷", effect="造成阴阳4，并使其本回合出手次数-1",
        current_uses=2, max_uses=2))
    r2 = engine.execute_action("use_relic", {"name": "高爆手雷", "target": "眼树"})
    assert r2["success"], r2
    assert m.current_hp == 182  # 第2批§2：手雷阴阳4（总和16）
    assert engine.combat.single_round_action_count(m) == 0
    assert engine.combat.prepare_monster_phase()["actors"] == []
    assert m.is_alive and not m.is_sculptured


def test_grenade_missing_target_refunds_durability():
    """错误输入：找不到目标不扣耐久。"""
    engine = _engine("nade_invalid")
    engine.state.enemies = []
    item = Consumable(name="高爆手雷", effect="...", current_uses=2, max_uses=2)
    engine.state.consumables.append(item)
    r = engine.execute_action("use_relic", {"name": "高爆手雷", "target": "没有这只怪"})
    assert r["success"] is False
    assert item.current_uses == 2


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-v"]))
