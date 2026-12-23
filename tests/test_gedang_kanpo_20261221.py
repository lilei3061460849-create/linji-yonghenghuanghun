"""2026-12-21 用户原话落地契约：【格挡X】与【看破X】。

裁定原话：
- 【格挡X】（普通后天）：「支付法力X，就套用现有的格挡效果呀，只是加了一个持续 1 的持续时间而已」。
  现有格挡（规则正文）：抵消等量【伤害】，不吸收代价与非伤害效果，无上限。
  只是加持续1：按目标自己的回合结束递减（持续X），到期只清本效果授予且未被打掉的部分，
  不动其它来源的格挡；格挡仍不可经局外【学习】获得、不在典当池。
- 【看破X】（先天6之一）：「支付：法力X，目标可以看到所有数值，持续 X」。
  出生不自带（出生仅【阴阳】），经局外【学习】习得后占 1 页。目标是[目标]而非施法者，
  状态名为「看破」（不得占用「洞察」），持续X在目标回合结束时递减，到期失效。
"""
from __future__ import annotations

from engine.api import GameEngine
from engine.daowen import DaoWenEngine
from engine.enums import CostType
from engine.gamedata import (
    BIRTH_DAOWEN,
    INNATE_DAOWEN,
    INNATE_LEARNED_CARD_META,
    NON_DIANDANG_EXTRA_DAOWEN,
    daowen_classification,
    innate_learnability_error,
    learnability_error,
)
from engine.models import Entity, StatusEffect
from tests.setup_support import finish_initial_daowen
from tests.test_resource_daowen import _allow, _engine, _give


def _cast_on(engine, name: str, x: int, target_ref: str, **extra) -> dict:
    _allow(engine)
    params = {
        "daowen_name": name,
        "x": x,
        "target_ref": target_ref,
        "trigger_spell_choices": {},
    }
    params.update(extra)
    return engine.execute_action("use_daowen", params)


def _player_ref(engine) -> str:
    refs = engine.combat._combat_entity_refs()
    return next(ref for ref, entity in refs.items() if entity is engine.state.player)


# ---------------------------------------------------------------------------
# 一、身份、注册、占页与局外学习资格
# ---------------------------------------------------------------------------

def test_classification_and_birth_and_pages_unchanged():
    assert "看破" in INNATE_DAOWEN and "格挡" not in INNATE_DAOWEN
    assert BIRTH_DAOWEN == ("阴阳",)
    assert "格挡" in NON_DIANDANG_EXTRA_DAOWEN
    assert daowen_classification("看破") == "先天"
    assert daowen_classification("格挡") == "后天"

    # 出生不自带格挡或看破，出生只有【阴阳】且免页。
    fresh = Entity("新生儿", "轮回者", blood_limit=30, current_hp=30)
    assert set(fresh.dao_wen) == {"阴阳"}
    assert fresh.pages_used == 0
    assert "看破" not in fresh.dao_wen and "格挡" not in fresh.dao_wen

    fresh.dao_wen["看破"] = _daowen_inst("看破")
    assert fresh.pages_used == 1, "学来/后天持有的看破占1页"
    fresh.dao_wen["格挡"] = _daowen_inst("格挡")
    assert fresh.pages_used == 2, "普通后天格挡同样占1页"

    # 学习/典当资格：看破只能局外学习（不进典当），格挡两边都不能学。
    assert innate_learnability_error("看破", owned_daowen=set()) is None
    assert innate_learnability_error("看破", owned_daowen={"看破"}) is not None
    assert innate_learnability_error("格挡", owned_daowen=set()) is not None
    known = set(DaoWenEngine.list_all())
    assert learnability_error(
        "看破", owned=set(), region="龙心谷", known=known) is not None  # 先天不经典当
    assert learnability_error(
        "格挡", owned=set(), region="龙心谷", known=known) is not None

    # 契约声明：均需显式[目标]，结算类别为「无」（走格挡池与信息面，不是伤害/失血）。
    assert DaoWenEngine.requires_target("格挡") is True
    assert DaoWenEngine.requires_target("看破") is True


def _daowen_inst(name: str):
    from engine.models import DaoWen, DaoWenInstance
    cost_type = "消耗" if name in ("格挡", "看破") else ""
    effect = "目标可以看到所有数值，持续X" if name == "看破" else "使[目标]获得X点格挡，持续1"
    return DaoWenInstance(
        DaoWen(name=name, formula=f"{name}X", cost_type=cost_type,
               cost_formula="X" if cost_type else "", effect_formula=effect),
        x_free=True)


def test_calculators_return_real_cost_and_effect_fields():
    target = Entity("靶", "怪物", blood_limit=50, current_hp=50)
    gedang = DaoWenEngine.resolve("格挡", 4, target=target)
    assert not gedang.get("pending_ruling_text")
    assert gedang["cost_type"] == CostType.MANA.value
    assert gedang["cost"] == 4
    assert gedang["timed_shield"] == 4       # X 点格挡（1:1 抵消普通伤害）
    assert gedang["shield_duration"] == 1   # 固定持续1，不随X拉长

    kanpo = DaoWenEngine.resolve("看破", 3, target=target)
    assert not kanpo.get("pending_ruling_text")
    assert kanpo["cost_type"] == CostType.MANA.value
    assert kanpo["cost"] == 3
    assert kanpo["duration"] == 3           # 持续X随X变化


def test_kanpo_learnable_pre_battle_takes_one_page_gedang_rejected(tmp_path):
    engine = GameEngine(
        db_path=str(tmp_path / "learn.db"), rng_seed=1, autosave=False,
        sealed_candidate_path=str(tmp_path / "sealed.json"),
        death_book_path=str(tmp_path / "book.md"))
    engine.execute_action("setup_attributes", {
        "name": "学者", "blood_points": 11, "mana_points": 6})
    finish_initial_daowen(engine, prefer="杀伐")
    # 清掉夹具塞的后天【杀伐】，只留出生牌【阴阳】，严格验证看破出生不自带、学习后占1页。
    engine.state.player.dao_wen.pop("杀伐", None)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "反转"})
    setup = engine.execute_action("setup_choose_region", {"region": "扭曲都市"})
    engine.execute_action("choose_discovered_relic", {
        "relic_name": setup["result"]["relic_choices"][0]})
    player = engine.state.player
    assert set(player.dao_wen) == {"阴阳"}
    assert player.pages_used == 0

    # 格挡是普通后天：1档、2档局外学习都应拒绝，且不扣属性点、不占页。
    ap_before = engine.state.attribute_points
    bad1 = engine.execute_action("pre_battle_action", {
        "sub_action": "学习", "sub": "daowen", "tier": 1, "names": ["格挡"]})
    assert not bad1["success"]
    bad2 = engine.execute_action("pre_battle_action", {
        "sub_action": "学习", "sub": "daowen", "tier": 2, "names": ["格挡", "看破"]})
    assert not bad2["success"]
    assert "格挡" not in player.dao_wen and "看破" not in player.dao_wen
    assert player.pages_used == 0
    assert engine.state.attribute_points == ap_before

    # 看破是5个非出生先天之一：可学，学后占1页，卡面元数据与实际计算器一致。
    ok = engine.execute_action("pre_battle_action", {
        "sub_action": "学习", "sub": "daowen", "tier": 1, "names": ["看破"]})
    assert ok["success"], ok
    assert "看破" in player.dao_wen and "格挡" not in player.dao_wen
    assert "看破" in player.acquired_daowen
    assert player.pages_used == 1
    inst = player.dao_wen["看破"]
    assert INNATE_LEARNED_CARD_META["看破"] == ("消耗", "X", "目标可以看到所有数值，持续X")
    assert (inst.dao_wen.cost_type, inst.dao_wen.cost_formula) == ("消耗", "X")
    assert inst.dao_wen.effect_formula == "目标可以看到所有数值，持续X"
    assert inst.x_free


# ---------------------------------------------------------------------------
# 二、【格挡X】：支付法力X，套用现有格挡，持续1到期只清未吸收部分
# ---------------------------------------------------------------------------

def test_gedang_costs_mana_x_grants_target_shield_and_requires_explicit_target():
    engine, player, first, second = _engine()
    _give(player, "格挡")
    player.current_mana = 60

    # 需显式[目标]：缺 target_ref 时拒绝且不扣法力。
    _allow(engine)
    missing = engine.execute_action("use_daowen", {
        "daowen_name": "格挡", "x": 8, "trigger_spell_choices": {}})
    assert not missing["success"]
    assert player.current_mana == 60 and first.shield == 0

    # 显式选自己（player:0）：付 8 法力，得到 8 点格挡并挂持续1，别人不加盾。
    r_self = _cast_on(engine, "格挡", 8, _player_ref(engine))
    assert r_self["success"], r_self
    assert "pending_ruling_text" not in r_self.get("calculation", {})
    assert player.current_mana == 52
    assert player.shield == 8
    assert player.get_status_effects("格挡")[0].remaining_rounds == 1
    assert first.shield == 0 and not first.has_status("格挡")

    # 也可给[目标]（另一只存活角色）加盾：效果在目标身上。
    r_other = _cast_on(engine, "格挡", 5, "enemy:0")
    assert r_other["success"], r_other
    assert player.current_mana == 47
    assert first.shield == 5 and first.get_status_effects("格挡")[0].remaining_rounds == 1
    assert player.shield == 8 and second.shield == 0


def test_gedang_duration1_expiry_removes_only_unabsorbed_granted_shield():
    engine, player, first, _second = _engine()
    _give(player, "格挡")
    # 事先已有其它来源的7点格挡（非本道纹赋予），本道纹给10点 → 合计17。
    first.gain_shield(7)
    r = _cast_on(engine, "格挡", 10, "enemy:0")
    assert r["success"] and first.shield == 17

    # 受到6点普通【伤害】：走共享盾池被吸收6点（剩余11），HP不变。
    hp_before = first.current_hp
    hit = first.take_damage(6, damage_type="普通")
    assert hit["shield_absorbed"] == 6
    assert first.shield == 11 and first.current_hp == hp_before

    # 持续1在回合结束到期：只移除这次格挡还剩的4点，留下原来其它来源的7点盾！
    end = engine.combat.round_end()
    assert not first.has_status("格挡")
    assert first.shield == 7, f"只清本效果未吸收余量，实际 shield={first.shield}"
    expired_ev = [e for e in end.get("effects", []) if e.get("type") == "gedang_expired"]
    assert len(expired_ev) == 1 and expired_ev[0]["shield_removed"] == 4


def test_gedang_broken_early_does_not_recharge_or_deduct_at_expiry():
    engine, player, first, _second = _engine()
    _give(player, "格挡")
    assert _cast_on(engine, "格挡", 5, "enemy:0")["success"]
    assert first.shield == 5

    # 被打掉全部5点盾再加3点伤害：盾到0、掉3血；格挡的5点已经吸光。
    hit = first.take_damage(8, damage_type="普通")
    assert hit["shield_absorbed"] == 5 and hit["actual_damage"] == 3
    assert first.shield == 0 and first.current_hp == first.blood_limit - 3

    # 期间从别的来源又获得6点普通格挡；到期绝不能拿已用掉的5点来扣这6点盾或血。
    first.gain_shield(6)
    hp_now = first.current_hp
    engine.combat.round_end()
    assert not first.has_status("格挡")
    assert first.shield == 6 and first.current_hp == hp_now


def test_gedang_uses_existing_shield_pool_rules_cost_and_pierce_unblocked_and_advance_round():
    engine, player, first, _second = _engine()
    _give(player, "格挡")
    assert _cast_on(engine, "格挡", 10, "enemy:0")["success"]
    hp0 = first.current_hp
    # 现有格挡不吸收代价（damage_type="代价"）与「无视格挡」伤害。
    first.take_damage(4, damage_type="代价")
    first.take_damage(3, damage_type="无视格挡")
    assert first.shield == 10, "代价和无视格挡都不得消耗格挡池"
    assert first.current_hp == hp0 - 7

    # 目标额外经历回合（advance_target_rounds）也走同一套目标回合结束递减与到期清理。
    e2, _p2, target2, _ = _engine()
    _give(_p2, "格挡")
    # 直接效果层给 target2 加盾验证清理口独立有效；这里走正常 cast 更好：
    assert _cast_on(e2, "格挡", 6, "enemy:0")["success"]
    assert target2.shield == 6
    e2.combat.advance_target_rounds(target2, 1, source="大梦")
    assert not target2.has_status("格挡") and target2.shield == 0


def test_gedang_shelter_intercepts_and_wave_splits():
    engine, player, first, second = _engine()
    _give(player, "格挡")
    player.current_mana = 100
    # 庇护：敌方选中受庇护者时消耗次数并免疫效果，不加格挡；自身对自己不被庇护拦。
    first.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="测试"))
    r_shielded = _cast_on(engine, "格挡", 5, "enemy:0")
    assert r_shielded["success"] and r_shielded["selections"]["fully_sheltered"]
    assert first.shield == 0 and not first.has_status("格挡")
    assert first.get_status_value("庇护") == 0
    r_self = _cast_on(engine, "格挡", 4, _player_ref(engine))
    assert r_self["success"] and player.shield == 4

    # 波及：主目标+波及标记目标为多个时按数值平分（ceil），每份都带持续1记账。
    e2, p2, m1, m2 = _engine()
    _give(p2, "波及")
    _give(p2, "格挡")
    p2.current_mana = 100
    mark = e2.execute_action("use_daowen", {
        "daowen_name": "波及", "x": 2,
        "targets": [{"target_ref": "enemy:0"}, {"target_ref": "enemy:1"}]})
    assert mark["success"] and m1.has_status("波及") and m2.has_status("波及")
    r_wave = _cast_on(e2, "格挡", 7, "enemy:0")
    assert r_wave["success"], r_wave
    spread = r_wave["execution"]["wave_spread"]
    assert spread["targets"] == [m1.name, m2.name]
    assert sum(p["amount"] for p in r_wave["execution"]["effects"] if p["type"] == "shield") >= 7
    # 平分份数：ceil(7/2)=4，每人分到4且都挂 remaining_rounds=1 的格挡状态。
    assert (m1.shield, m2.shield) == (4, 4)
    assert m1.get_status_effects("格挡")[0].remaining_rounds == 1
    assert m2.get_status_effects("格挡")[0].remaining_rounds == 1


# ---------------------------------------------------------------------------
# 三、【看破X】：支付：法力X，目标可以看到所有数值，持续 X
# ---------------------------------------------------------------------------

def test_kanpo_pays_mana_x_gives_target_status_named_kanpo_for_x_rounds():
    engine, player, first, second = _engine()
    _give(player, "看破")
    player.current_mana = 50
    target_status_before = first.get_status_effects("洞察")

    r = _cast_on(engine, "看破", 3, "enemy:0")
    assert r["success"], r
    assert not r.get("calculation", {}).get("pending_ruling_text")
    assert r["calculation"]["cost"] == 3 and r["calculation"]["duration"] == 3
    assert player.current_mana == 47, "支付：法力X 即从施法者当前法力扣 X"

    # 效果是「目标可以看到所有数值」→ 挂在[目标] first 身上，不是施法者身上。
    assert first.has_status("看破")
    assert first.get_status_effects("看破")[0].remaining_rounds == 3
    assert not player.has_status("看破") and not second.has_status("看破")
    # 不得误用回蓝机制已占用的「洞察」状态名。
    assert not first.has_status("洞察")
    assert first.get_status_effects("洞察") == target_status_before

    # 持续X：第1、2次回终仍有效（剩2、剩1），第3次目标回合结束到期。
    engine.combat.round_end()
    assert first.has_status("看破")
    assert first.get_status_effects("看破")[0].remaining_rounds == 2
    engine.combat.round_end()
    assert first.has_status("看破")
    assert first.get_status_effects("看破")[0].remaining_rounds == 1
    engine.combat.round_end()
    assert not first.has_status("看破"), "持续X到期失效"


def test_kanpo_same_name_status_merges_duration_per_rule():
    engine, player, first, _second = _engine()
    _give(player, "看破")
    player.current_mana = 100
    assert _cast_on(engine, "看破", 2, "enemy:0")["success"]
    assert _cast_on(engine, "看破", 3, "enemy:0")["success"]
    # 规则正文·持续X：同名效果直接合并（数值/剩余回合相加，不另立第二份平行状态）。
    assert len(first.get_status_effects("看破")) == 1
    assert first.get_status_effects("看破")[0].remaining_rounds == 5


def test_kanpo_target_sees_all_numeric_values_while_active_and_none_after_expiry():
    engine, player, first, second = _engine()
    _give(player, "看破")
    _give(first, "杀伐", fixed_x=7)
    first.dao_wen["杀伐"].cooldown_remaining = 2
    player.current_mana = 50
    second.reversible_cost_layers["血限"] = 4

    # 普通 to_dict 不暴露道纹当前 X（只给道纹名映射）。
    assert first.to_dict()["dao_wen"].get("杀伐") == "杀伐"
    # 未发动前任何人都没有看破视野：目标本身也读不到（两者本就没有状态）。
    assert engine.get_visible_values(first) == {}
    assert engine.combat.visible_values_for(player) == {}

    # 玩家对 first 发动看破：first 是「目标」，获得「可以看到所有数值」的看破状态；
    # 施法者 player 没拿看破状态，自然也不因这一次效果得到看破视野。
    assert _cast_on(engine, "看破", 2, "enemy:0")["success"]
    visible = engine.get_visible_values(first)
    assert engine.get_visible_values(first.runtime_id) == visible
    assert engine.get_visible_values(first.name) == visible
    assert visible, "看破持续期间目标应读到全员数值"
    expected_ids = {e.runtime_id for e in (player, first, second)}
    assert set(visible) == expected_ids

    snap_first = visible[first.runtime_id]
    snap_second = visible[second.runtime_id]
    assert snap_first["current_hp"] == first.current_hp
    assert snap_first["blood_limit"] == first.blood_limit
    assert snap_first["current_mana"] == first.current_mana
    assert snap_first["mana_limit"] == first.mana_limit
    assert snap_first["daowen_values"]["杀伐"] == 7, "看破应能看到目标道纹的当前数值 X"
    assert snap_first["daowen_cooldowns"]["杀伐"] == 2
    assert snap_second["reversible_cost_layers"].get("血限") == 4
    assert snap_first["shield"] == first.shield

    # 纯读接口无副作用：调用后状态不变；数值随实时变化而更新。
    first.shield = 99
    assert engine.get_visible_values(first)[first.runtime_id]["shield"] == 99
    first.shield = 0
    assert engine.get_visible_values(player) == {}, "施法者不是本次[目标]时不获得看破视野"

    # 持续 X=2：两次回终后看破到期，数值可见性随之失效。
    engine.combat.round_end()
    assert first.has_status("看破")
    assert engine.get_visible_values(first)
    engine.combat.round_end()
    assert not first.has_status("看破")
    assert engine.get_visible_values(first) == {}
    assert engine.combat.visible_values_for(first) == {}


def test_kanpo_on_caster_self_grants_self_visibility():
    engine, player, _first, _second = _engine()
    _give(player, "看破")
    player.current_mana = 30
    assert _cast_on(engine, "看破", 1, _player_ref(engine))["success"]
    assert player.has_status("看破")
    assert player.get_status_effects("看破")[0].remaining_rounds == 1
    assert engine.get_visible_values(player), "目标为自己时自己可看所有数值"
    engine.combat.round_end()
    assert not player.has_status("看破")
    assert engine.get_visible_values(player) == {}


def test_kanpo_shelter_intercepts_and_requires_explicit_target():
    engine, player, first, _second = _engine()
    _give(player, "看破")
    player.current_mana = 50
    _allow(engine)
    missing = engine.execute_action("use_daowen", {
        "daowen_name": "看破", "x": 2, "trigger_spell_choices": {}})
    assert not missing["success"] and player.current_mana == 50

    first.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="测试"))
    r = _cast_on(engine, "看破", 3, "enemy:0")
    assert r["success"] and r["selections"]["fully_sheltered"]
    assert not first.has_status("看破") and engine.get_visible_values(first) == {}
    assert player.current_mana == 47, "被庇护免疫效果但代价照付（与道纹通则一致）"
