# 层级：规则层
"""【铸盾X】与【看破X】契约（历史 2026-12-21 用例已按现行裁定同步）。

现行口径：
- B1：原【格挡】道纹改名为【铸盾】；「格挡」仅保留为状态/盾池名，不再是可注册道纹名。
  【铸盾X】（普通后天）支付法力X，使[目标]获得 X² 点格挡。格挡按 L 为同一池、同一生命周期：
  持有量持续2，目标回合结束递减，到期清池不扣血；铸盾不在典当池。
- B8：【看破X】（先天6之一）不占死者之页，先天来路只剩出生配置/绝境觉醒/残韵反向，
  不可经学习获得。看破支付法力X，目标可以看到所有数值，持续X；目标是[目标]而非施法者，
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
    # B1：道纹注册名由【格挡】改为【铸盾】；「格挡」仅保留为状态/盾池名。
    assert "看破" in INNATE_DAOWEN and "铸盾" not in INNATE_DAOWEN
    assert "铸盾" in DaoWenEngine.list_all() and "格挡" not in DaoWenEngine.list_all()
    assert BIRTH_DAOWEN == ("阴阳",)
    assert "铸盾" in NON_DIANDANG_EXTRA_DAOWEN
    assert daowen_classification("看破") == "先天"
    assert daowen_classification("铸盾") == "后天"

    # 出生不自带铸盾或看破，出生只有【阴阳】且免页（B8：先天一律不占页）。
    fresh = Entity("新生儿", "轮回者", blood_limit=30, current_hp=30)
    assert set(fresh.dao_wen) == {"阴阳"}
    assert fresh.pages_used == 0
    assert "看破" not in fresh.dao_wen and "铸盾" not in fresh.dao_wen

    fresh.dao_wen["看破"] = _daowen_inst("看破")
    assert fresh.pages_used == 0, "B8：看破是先天，不占死者之页"
    fresh.dao_wen["铸盾"] = _daowen_inst("铸盾")
    assert fresh.pages_used == 1, "普通后天铸盾占1页"

    # B8：先天不可学习（来路只剩出生配置/绝境觉醒/残韵反向）；铸盾是后天非先天，
    # 故 innate_learnability_error 判定其为非先天返回 None；典当口径另由 learnability_error 拦截。
    assert innate_learnability_error("看破", owned_daowen=set()) is not None
    assert innate_learnability_error("看破", owned_daowen={"看破"}) is not None
    assert innate_learnability_error("铸盾", owned_daowen=set()) is None
    known = set(DaoWenEngine.list_all())
    assert learnability_error(
        "看破", owned=set(), region="龙心谷", known=known) is not None  # 先天不经典当
    assert learnability_error(
        "铸盾", owned=set(), region="龙心谷", known=known) is not None  # NON_DIANDANG_EXTRA

    # 契约声明：均需显式[目标]，结算类别为「无」（走格挡池与信息面，不是伤害/失血）。
    assert DaoWenEngine.requires_target("铸盾") is True
    assert DaoWenEngine.requires_target("看破") is True


def _daowen_inst(name: str):
    from engine.models import DaoWen, DaoWenInstance
    cost_type = "消耗" if name in ("铸盾", "看破") else ""
    effect = "目标可以看到所有数值，持续X" if name == "看破" else "使[目标]获得X²点格挡，持续2"
    return DaoWenInstance(
        DaoWen(name=name, formula=f"{name}X", cost_type=cost_type,
               cost_formula="X" if cost_type else "", effect_formula=effect),
        x_free=True)


def test_calculators_return_real_cost_and_effect_fields():
    target = Entity("靶", "怪物", blood_limit=50, current_hp=50)
    gedang = DaoWenEngine.resolve("铸盾", 4, target=target)
    assert not gedang.get("pending_ruling_text")
    assert gedang["dao_wen"] == "铸盾"      # B1：注册名是铸盾，状态名仍为格挡
    assert gedang["cost_type"] == CostType.MANA.value
    assert gedang["cost"] == 4
    assert gedang["timed_shield"] == 16      # B1：X² 点格挡
    assert gedang["shield_duration"] == 2    # B1/L：固定持续2，不随X拉长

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
    # 出生先天随机：只断言出生牌【阴阳】在、先天不占页、看破未自带。
    # 开局流程已发放残韵核心与开局发现遗物（各占 1 页），基线页数非 0。
    pages_before = player.pages_used
    assert "阴阳" in player.dao_wen and "看破" not in player.dao_wen

    # B8：局外【学习】整条已删除；铸盾是普通后天，1档、2档学习同样拒绝，不扣点不占页。
    ap_before = engine.state.attribute_points
    bad1 = engine.execute_action("pre_battle_action", {
        "sub_action": "学习", "sub": "daowen", "tier": 1, "names": ["铸盾"]})
    assert not bad1["success"]
    bad2 = engine.execute_action("pre_battle_action", {
        "sub_action": "学习", "sub": "daowen", "tier": 2, "names": ["铸盾", "看破"]})
    assert not bad2["success"]
    assert "铸盾" not in player.dao_wen and "看破" not in player.dao_wen
    assert player.pages_used == pages_before
    assert engine.state.attribute_points == ap_before

    # 2026-12-24：局外【学习】整条删除——看破（先天）同样不可经学习获得；
    # 先天来路只剩出生配置、绝境觉醒与残韵反向。拒绝不扣点、不占页。
    ok = engine.execute_action("pre_battle_action", {
        "sub_action": "学习", "sub": "daowen", "tier": 1, "names": ["看破"]})
    assert not ok["success"] and "未知局外行动" in ok["error"], ok
    assert "看破" not in player.dao_wen and "铸盾" not in player.dao_wen
    assert player.pages_used == pages_before
    assert engine.state.attribute_points == ap_before
def test_gedang_costs_mana_x_grants_target_shield_and_requires_explicit_target():
    engine, player, first, second = _engine()
    _give(player, "铸盾")
    player.current_mana = 60

    # 需显式[目标]：缺 target_ref 时拒绝且不扣法力。
    _allow(engine)
    missing = engine.execute_action("use_daowen", {
        "daowen_name": "铸盾", "x": 8, "trigger_spell_choices": {}})
    assert not missing["success"]
    assert player.current_mana == 60 and first.shield == 0

    # B1：显式选自己（player:0）：付 8 法力，得到 8²=64 点格挡并挂持续2，别人不加盾。
    r_self = _cast_on(engine, "铸盾", 8, _player_ref(engine))
    assert r_self["success"], r_self
    assert "pending_ruling_text" not in r_self.get("calculation", {})
    assert player.current_mana == 52
    assert player.shield == 64
    assert player.get_status_effects("格挡")[0].remaining_rounds == 2
    assert first.shield == 0 and not first.has_status("格挡")

    # 也可给[目标]（另一只存活角色）加盾：效果在目标身上，5²=25 点、持续2。
    r_other = _cast_on(engine, "铸盾", 5, "enemy:0")
    assert r_other["success"], r_other
    assert player.current_mana == 47
    assert first.shield == 25 and first.get_status_effects("格挡")[0].remaining_rounds == 2
    assert player.shield == 64 and second.shield == 0


def test_gedang_duration1_expiry_removes_only_unabsorbed_granted_shield():
    # B1/L：格挡同一池同一生命周期持续2；第1次目标回终只递减到1，第2次回终清池且不扣血。
    engine, player, first, _second = _engine()
    _give(player, "铸盾")
    # 事先已有其它来源的7点格挡进入同一池，铸盾X=10 再给100点 → 合计107。
    first.gain_shield(7)
    r = _cast_on(engine, "铸盾", 10, "enemy:0")
    assert r["success"] and first.shield == 107

    # 受到6点普通【伤害】：走共享盾池被吸收6点（剩余101），HP不变。
    hp_before = first.current_hp
    hit = first.take_damage(6, damage_type="普通")
    assert hit["shield_absorbed"] == 6
    assert first.shield == 101 and first.current_hp == hp_before

    # 持续2：第1次回终只递减，盾与状态保留。
    engine.combat.round_end()
    assert first.get_status_effects("格挡")[0].remaining_rounds == 1
    assert first.shield == 101 and first.current_hp == hp_before

    # 第2次回终到期：同一池余量清零（不是伤害，不扣血）；格挡状态同步消失。
    end = engine.combat.round_end()
    assert not first.has_status("格挡")
    assert first.shield == 0, f"L 同池到期应清池，实际 shield={first.shield}"
    assert first.current_hp == hp_before, "到期清池不得扣血"
    expired_ev = [e for e in end.get("effects", []) if e.get("type") == "gedang_expired"]
    assert len(expired_ev) == 1 and expired_ev[0]["shield_after"] == 0


def test_gedang_broken_early_does_not_recharge_or_deduct_at_expiry():
    # B1：铸盾X=5 给25点格挡；全部打掉后到期不得回充，也不得扣其他来源盾或血。
    engine, player, first, _second = _engine()
    _give(player, "铸盾")
    assert _cast_on(engine, "铸盾", 5, "enemy:0")["success"]
    assert first.shield == 25

    # 被打掉全部25点盾再加3点伤害：盾到0、掉3血；本效果授予的25点已吸光。
    hit = first.take_damage(28, damage_type="普通")
    assert hit["shield_absorbed"] == 25 and hit["actual_damage"] == 3
    assert first.shield == 0 and first.current_hp == first.blood_limit - 3

    # 期间从别的来源又获得6点普通格挡进入同一池；到期不回充已用掉的25点，也不扣血。
    # L 同池生命周期下，这6点也会随持续2在第2次回终清零——那是池到期，不是重复扣账。
    first.gain_shield(6)
    hp_now = first.current_hp
    engine.combat.round_end()
    assert first.get_status_effects("格挡")[0].remaining_rounds == 1
    assert first.shield == 6 and first.current_hp == hp_now
    engine.combat.round_end()
    assert not first.has_status("格挡")
    assert first.shield == 0 and first.current_hp == hp_now


def test_gedang_uses_existing_shield_pool_rules_cost_and_pierce_unblocked_and_advance_round():
    engine, player, first, _second = _engine()
    _give(player, "铸盾")
    assert _cast_on(engine, "铸盾", 10, "enemy:0")["success"]
    hp0 = first.current_hp
    # B1：铸盾X=10 给100点格挡；现有格挡不吸收代价（damage_type="代价"）与「无视格挡」伤害。
    first.take_damage(4, damage_type="代价")
    first.take_damage(3, damage_type="无视格挡")
    assert first.shield == 100, "代价和无视格挡都不得消耗格挡池"
    assert first.current_hp == hp0 - 7

    # B1：目标额外经历回合（advance_target_rounds）同样按持续2递减并到期清理。
    e2, _p2, target2, _ = _engine()
    _give(_p2, "铸盾")
    assert _cast_on(e2, "铸盾", 6, "enemy:0")["success"]
    assert target2.shield == 36
    e2.combat.advance_target_rounds(target2, 1, source="大梦")
    assert target2.get_status_effects("格挡")[0].remaining_rounds == 1 and target2.shield == 36
    e2.combat.advance_target_rounds(target2, 1, source="大梦")
    assert not target2.has_status("格挡") and target2.shield == 0


def test_gedang_shelter_intercepts_and_wave_splits():
    engine, player, first, second = _engine()
    _give(player, "铸盾")
    player.current_mana = 100
    # 庇护：敌方选中受庇护者时消耗次数并免疫效果，不加格挡；自身对自己不被庇护拦。
    first.add_status(StatusEffect(name="庇护", value=1, remaining_rounds=-1, source="测试"))
    r_shielded = _cast_on(engine, "铸盾", 5, "enemy:0")
    assert r_shielded["success"] and r_shielded["selections"]["fully_sheltered"]
    assert first.shield == 0 and not first.has_status("格挡")
    assert first.get_status_value("庇护") == 0
    r_self = _cast_on(engine, "铸盾", 4, _player_ref(engine))
    assert r_self["success"] and player.shield == 16  # B1：4²

    # B1：波及主目标+波及标记目标为多个时按总盾量 X² 平分（ceil），每份都带持续2记账。
    e2, p2, m1, m2 = _engine()
    _give(p2, "波及")
    _give(p2, "铸盾")
    p2.current_mana = 100
    mark = e2.execute_action("use_daowen", {
        "daowen_name": "波及", "x": 2,
        "targets": [{"target_ref": "enemy:0"}, {"target_ref": "enemy:1"}]})
    assert mark["success"] and m1.has_status("波及") and m2.has_status("波及")
    r_wave = _cast_on(e2, "铸盾", 7, "enemy:0")
    assert r_wave["success"], r_wave
    spread = r_wave["execution"]["wave_spread"]
    assert spread["targets"] == [m1.name, m2.name]
    assert sum(p["amount"] for p in r_wave["execution"]["effects"] if p["type"] == "shield") >= 49
    # B1：总盾量 7²=49，平分份数 ceil(49/2)=25，每人分到25且都挂持续2的格挡状态。
    assert (m1.shield, m2.shield) == (25, 25)
    assert m1.get_status_effects("格挡")[0].remaining_rounds == 2
    assert m2.get_status_effects("格挡")[0].remaining_rounds == 2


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
