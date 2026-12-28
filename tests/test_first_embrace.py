"""
pytest 风格测试 - 里程碑：初拥之夜（7选1特殊事件）

2026-12-13 裁定：血影机制删除，初拥之夜对应选项一并移除，后续选项顺延。
第2批§5：【不朽之躯】选项删除，后续编号再次顺延（血翼3→2、血族尖牙4→3、真理5→4、寒冰法力6→5、血食7→6、封存血脉8→7）。

覆盖范围：choose_first_embrace 的门槛校验 + 各选项机制效果。
"""
import math
import os
import sys
from unittest.mock import patch

from tests.setup_support import begin_round, finish_initial_daowen, grant_extra_actions
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from tests.attack_support import resolve_yinyang as resolve_player_attack, ensure_innate
from engine.api import GameEngine
from engine.consumables import make_wing_item
from engine.daowen import DaoWenEngine
from engine.gamedata import learnability_error, learnable_daowen_pool
from engine.mechanisms import Phase
from engine.models import Entity, DaoWen, DaoWenInstance, Relic


def _new_engine(region="龙心谷", name="老张", speed=8, mana=6, dbsuffix="a"):
    engine = GameEngine(db_path=f"data/test_embrace_{dbsuffix}.db", rng_seed=1,
                         sealed_candidate_path=f"data/test_embrace_{dbsuffix}_sealed.json")
    blood = 25 - speed - mana
    engine.execute_action("setup_attributes",
                           {"blood_points": blood,  "mana_points": mana, "name": name})
    finish_initial_daowen(engine)
    engine.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    setup = engine.execute_action("setup_choose_region", {"region": region})
    optional = set()   # 2026-10-13：【三相残韵盘】删除，无需规避
    choice = next((n for n in setup["result"]["relic_choices"] if n not in optional),
                  setup["result"]["relic_choices"][0])
    engine.execute_action("choose_discovered_relic", {"relic_name": choice})
    engine.state.relics = []
    # 2026-10-13：遗物池删2件后随机发放漂移，本文件断言与开局遗物无关，清空钉死环境。
    engine.state.energy = 0
    engine.state.player.dao_wen["杀伐"] = DaoWenInstance(
        DaoWen(name="杀伐", formula="", cost_type="消耗", cost_formula="X", effect_formula=""))
    return engine


def _grant(engine, choice):
    engine.state.pending_first_embrace = True
    return engine.execute_action("choose_first_embrace", {"choice": choice})


def finish_round(engine):
    engine.state.combat_subphase = "await_round_end"
    return engine.execute_action("round_end", {})


def _start_battle_with_enemy(engine, hp=50):
    engine.execute_action("battle_start", {})
    engine.state.enemies.clear()
    enemy = Entity(name="怪物甲", entity_type="怪物", blood_limit=hp, current_hp=hp)
    engine.state.enemies.append(enemy)
    begin_round(engine)
    return enemy


def _resolve_full_attack(engine, attacker_name, target):
    return resolve_player_attack(engine, attacker_name, [0])


# ========================================================================
# 门槛校验
# ========================================================================

def test_choose_without_pending_rejected():
    """错误输入：没有待处理的初拥之夜时拒绝"""
    engine = _new_engine(dbsuffix="gate1")
    r = engine.execute_action("choose_first_embrace", {"choice": 1})
    assert r["success"] is False


def test_choice_out_of_range_rejected():
    """边界：choice必须在1~8之间"""
    engine = _new_engine(dbsuffix="gate2")
    engine.state.pending_first_embrace = True
    assert engine.execute_action("choose_first_embrace", {"choice": 0})["success"] is False
    assert engine.execute_action("choose_first_embrace", {"choice": 10})["success"] is False


def test_truth_is_not_available_through_regular_learning_or_discovery():
    """真理是初拥专属道纹，不进入局外学习或典当发现候选池。"""
    DaoWenEngine.register_all()
    known = DaoWenEngine.list_all()
    error = learnability_error("真理", owned=set(), region="龙心谷", known=known)
    assert error and "初拥之夜专属" in error
    assert "真理" not in learnable_daowen_pool(owned=set(), region="龙心谷", known=known)


def test_truth_cannot_be_embedded_as_a_spell_step():
    """DM中断型真理必须独立发动，避免普通法术数值流程吞掉其裁定效果。"""
    engine = _new_engine(dbsuffix="truth_spell")
    _grant(engine, 4)
    player = engine.state.player
    spell = engine._build_custom_spell(player, {
        "name": "强制真理", "required_daowen": ["真理"],
        "trigger_condition": "受到伤害前", "effect_flow": "发动真理X于攻击者",
    })
    assert "error" in spell and "必须独立发动" in spell["error"]

    enemy = _start_battle_with_enemy(engine)
    with pytest.raises(ValueError, match="必须独立发动"):
        engine.combat.build_instant_execution(
            player, "发动真理X于目标", enemy, [{"x": 1}],
            engine.combat._combat_entity_refs())


def test_cannot_reselect_same_trait_1_to_6():
    """错误输入：1~6号每项限选1次，重复选择被拒绝；7号不受此限制"""
    engine = _new_engine(dbsuffix="gate3")
    r1 = _grant(engine, 1)
    assert r1["success"] is True
    r_dup = _grant(engine, 1)
    assert r_dup["success"] is False
    assert "已经选过" in r_dup["error"]

    r5 = _grant(engine, 4)
    assert r5["success"] is True
    r5_dup = _grant(engine, 4)
    assert r5_dup["success"] is False
    assert "已经选过" in r5_dup["error"]

    r8a = _grant(engine, 7)
    assert r8a["success"] is True
    r8b = _grant(engine, 7)
    assert r8b["success"] is True, "7号可重复选择"


def test_heal_30_percent_blood_limit_on_choice():
    """正常路径：无论选哪一项，都立即回复30%当前血限"""
    engine = _new_engine(dbsuffix="heal")
    player = engine.state.player
    player.current_hp = 1
    r = _grant(engine, 1)
    expected = math.ceil(player.blood_limit * 0.3)
    assert r["result"]["healed"] == min(expected, player.blood_limit - 1)


def test_option7_seal_blood_lineage_retains_trigger_right():
    """正常路径：7号封存血脉不获得血脉，也不清空pending_first_embrace（保留再次触发权）"""
    engine = _new_engine(dbsuffix="opt8")
    r = _grant(engine, 7)
    assert r["success"] is True
    assert r["result"]["trait"] == "封存血脉"
    assert engine.state.first_embrace_traits == []
    assert engine.state.pending_first_embrace is True


# ========================================================================
# 1. 血族血脉
# ========================================================================

def test_option1_blood_lineage_heals_when_damage_dealt_else_bleeds_20():
    """正常路径：本回合造成过伤害则[回终]回复等量，否则流血20"""
    engine = _new_engine(dbsuffix="bloodline")
    player = engine.state.player
    ensure_innate(player)   # only_prefer 旁路剥掉先天；阴阳是唯一直接伤害入口，补回
    _grant(engine, 1)
    enemy = _start_battle_with_enemy(engine)

    _resolve_full_attack(engine, player.name, enemy)
    player.current_hp = min(player.current_hp, player.blood_limit - 5)
    hp_before_heal = player.current_hp
    r = finish_round(engine)
    heal_effects = [e for e in r["result"]["effects"] if e["type"] == "blood_lineage_heal"]
    assert heal_effects, "本回合造成过伤害应触发回复"
    assert player.current_hp > hp_before_heal

    # 第二回合不出手，应改为流血
    begin_round(engine)
    hp_before_bleed = player.current_hp
    r2 = finish_round(engine)
    bleed_effects = [e for e in r2["result"]["effects"] if e["type"] == "blood_lineage_bleed"]
    assert bleed_effects
    assert player.current_hp == hp_before_bleed - 20


# ========================================================================
# 2. 血翼（消耗品）——原 3 号；第2批§5 删【不朽之躯】选项后编号顺延
# ========================================================================

def test_option2_grants_wing_consumable_not_relic():
    """正常路径（2026-10-23 重做）：选项2 发放消耗品【血翼】3/3，不占遗物位。"""
    engine = _new_engine(dbsuffix="wing_item")
    engine.state.pending_first_embrace = True
    r = engine.execute_action("choose_first_embrace", {"choice": 2})
    assert r["success"], r.get("error")
    wing = next((c for c in engine.state.consumables if c.name == "血翼"), None)
    assert wing is not None, [c.name for c in engine.state.consumables]
    assert (wing.current_uses, wing.max_uses) == (3, 3)
    assert "血翼" not in [x.name for x in engine.state.relics]
    assert "血翼" not in engine.state.first_embrace_traits
    assert engine.state.first_embrace_history == ["血翼"]


def test_option2_cannot_be_reselected_after_consumable_is_gone():
    """血翼被消耗/移除后，历史选择仍阻止再次领取。"""
    engine = _new_engine(dbsuffix="wing_once")
    assert _grant(engine, 2)["success"]
    engine.state.consumables.clear()  # 模拟旧机制/外部效果移除已耗尽消耗品

    snapshot = engine._serialize_full_character()
    assert snapshot["first_embrace_history"] == ["血翼"]
    assert engine.state.to_dict()["first_embrace_history"] == ["血翼"]

    duplicate = _grant(engine, 2)
    assert duplicate["success"] is False
    assert "已经选过" in duplicate["error"]
    assert not any(item.name == "血翼" for item in engine.state.consumables)


def test_wing_consumable_active_use_grants_flight():
    """正常路径：主动使用获得【飞行】1回合并扣 1 点耐久（消耗品不占出手）。"""
    engine = _new_engine(dbsuffix="wing_use")
    engine.state.consumables.append(make_wing_item("血翼"))
    engine.execute_action("battle_start", {})
    begin_round(engine)
    player = engine.state.player
    r = engine.execute_action("use_relic", {"name": "血翼", "mode": "fly"})
    assert r["success"], r
    assert player.get_status_value("飞行") == 1
    assert r["result"]["uses_remaining"] == 2


def test_wing_consumable_boundary_depleted_is_unusable_but_not_destroyed():
    """边界：耐久归零后不可用，但条目仍在（不自动销毁）。"""
    engine = _new_engine(dbsuffix="wing_empty")
    wing = make_wing_item("血翼")
    wing.current_uses = 0
    engine.state.consumables.append(wing)
    engine.execute_action("battle_start", {})
    begin_round(engine)
    r = engine.execute_action("use_relic", {"name": "血翼", "mode": "fly"})
    assert r["success"] is False
    assert any(c.name == "血翼" and c.is_depleted for c in engine.state.consumables)


def test_wing_consumable_recharges_every_full_blood_limit_lost():
    """正常路径：每累计失去 100%[血限] 的生命，耐久+1（余数滚存）。"""
    engine = _new_engine(dbsuffix="wing_recharge")
    engine.state.consumables.append(make_wing_item("血翼"))
    engine.execute_action("battle_start", {})
    begin_round(engine)
    player = engine.state.player
    wing = next(c for c in engine.state.consumables if c.name == "血翼")
    wing.current_uses = 1
    limit = player.blood_limit
    engine.combat.pay_numeric_cost(player, "流血", limit // 2)
    assert wing.current_uses == 1, "未满一个血限不涨耐久"
    engine.combat.pay_numeric_cost(player, "流血", limit - limit // 2)
    assert wing.current_uses == 2, f"满一个血限应+1，实{wing.current_uses}"


def test_wing_consumable_recharge_caps_at_max_durability():
    """边界：耐久已满时不再增长。"""
    engine = _new_engine(dbsuffix="wing_cap")
    engine.state.consumables.append(make_wing_item("血翼"))
    engine.execute_action("battle_start", {})
    begin_round(engine)
    player = engine.state.player
    wing = next(c for c in engine.state.consumables if c.name == "血翼")
    engine.combat.pay_numeric_cost(player, "流血", player.blood_limit)
    assert wing.current_uses == wing.max_uses == 3


# ========================================================================
# 3. 血族尖牙 + 6. 血食
# ========================================================================

def test_option3_vampire_fang_enslaves_weaker_target_as_chizu():
    """正常路径：属性点4（§5），使生命低于自身的目标转化为赤族"""
    engine = _new_engine(dbsuffix="fang")
    player = engine.state.player
    _grant(engine, 3)
    enemy = _start_battle_with_enemy(engine, hp=5)
    bl_before = player.blood_limit
    ap_before = engine.state.attribute_points + engine.state.fake_attribute_points

    r = engine.execute_action("enslave_as_chizu", {"target_ref": "enemy:0"})
    assert r["success"] is True
    assert player.blood_limit == bl_before, "不再收血限（§5 改属性点4）"
    assert engine.state.attribute_points + engine.state.fake_attribute_points == ap_before - 4
    assert "怪物甲" in engine.state.chizu_names
    chizu = next(f for f in engine.state.friends if f.name == "怪物甲")
    # 2026-12-27：「赤族」不再写 entity_type，改为自带普通遗物【血之诅咒】。
    assert chizu.entity_type == "怪物", "收服不改种族字段"
    assert "血之诅咒" in [r.name for r in chizu.relics]
    assert chizu.is_chizu_of == player.name
    assert enemy not in engine.state.enemies


def test_chizu_curse_relic_is_obsession_locked_and_undiscardable():
    """【血之诅咒】性格【痴迷】：强制启用、耐久∞、本人也丢不掉（2026-12-27 裁定）。"""
    from engine.models import relic_discard_block_reason
    engine = _new_engine(dbsuffix="curse_obsession")
    _grant(engine, 3)
    _start_battle_with_enemy(engine, hp=5)
    engine.execute_action("enslave_as_chizu", {"target_ref": "enemy:0"})
    chizu = next(f for f in engine.state.friends if f.name == "怪物甲")
    curse = next(r for r in chizu.relics if r.name == "血之诅咒")
    assert curse.personality == "痴迷", "痴迷本身就是恶意"
    assert curse.enabled is True and curse.current_uses is None
    assert curse.discard_locked is True, "诅咒标了不可丢弃"
    assert "无法丢弃" in relic_discard_block_reason(curse, chizu, chizu)
    # 痴迷进栏即锁定持有者的遗物栏（持有者再也拿不到新遗物）
    assert engine.state.relic_acquisition_locked(chizu) is True
    assert curse in chizu.relics


def test_option3_error_target_not_weaker_or_missing():
    """错误输入：目标生命不低于自身，或目标不存在/已死亡"""
    engine = _new_engine(dbsuffix="fang_err")
    _grant(engine, 3)
    _start_battle_with_enemy(engine, hp=99999)
    r = engine.execute_action("enslave_as_chizu", {"target_ref": "enemy:0"})
    assert r["success"] is False

    r2 = engine.execute_action("enslave_as_chizu", {"target_ref": "enemy:99"})
    assert r2["success"] is False


def test_option6_blood_feast_kills_chizu_and_heals_equal_amount():
    """正常路径：命零一名赤族，自身获得等同其当前生命的回复"""
    engine = _new_engine(dbsuffix="feast")
    player = engine.state.player
    _grant(engine, 3)
    _grant(engine, 6)
    _start_battle_with_enemy(engine, hp=5)
    engine.execute_action("enslave_as_chizu", {"target_ref": "enemy:0"})
    chizu = next(f for f in engine.state.friends if f.name == "怪物甲")
    # 2026-11-01 重构2：current_hp 写入处封顶在[血限]，夹具须同时抬高血限。
    chizu.blood_limit = 30
    chizu.current_hp = 18
    player.current_hp = 10
    with patch.object(engine.combat, "_fire_after_life_lost",
                      wraps=engine.combat._fire_after_life_lost) as after_life_lost:
        r = engine.execute_action("blood_feast", {"target_ref": "friend:0"})
    assert r["success"] is True
    assert chizu.is_alive is False
    assert player.current_hp == 10 + 18
    assert after_life_lost.call_count == 0, "献祭命零不应再触发一笔失血反应"


def test_option7_error_without_trait_or_invalid_chizu():
    """错误输入：没有血食血脉时拒绝；指定的赤族不存在时拒绝"""
    engine = _new_engine(dbsuffix="feast_err")
    r = engine.execute_action("blood_feast", {"target_ref": "friend:99"})
    assert r["success"] is False
    _grant(engine, 6)
    r2 = engine.execute_action("blood_feast", {"target_ref": "friend:99"})
    assert r2["success"] is False


def test_chizu_curse_bleeds_20_each_round_end():
    """正常路径：血量之诅咒——持有【血之诅咒】的角色[回终]固定流血20"""
    engine = _new_engine(dbsuffix="curse")
    _grant(engine, 3)
    _start_battle_with_enemy(engine, hp=5)
    engine.execute_action("enslave_as_chizu", {"target_ref": "enemy:0"})
    chizu = next(f for f in engine.state.friends if f.name == "怪物甲")
    chizu.blood_limit = 30
    chizu.current_hp = 30
    finish_round(engine)
    assert chizu.current_hp == 10


def test_curse_bleed_follows_the_relic_not_a_race_field():
    """回终 -20 读的是遗物持有：遗物没了就不再扣（不靠 entity_type）。"""
    engine = _new_engine(dbsuffix="curse_relic_removed")
    _grant(engine, 3)
    _start_battle_with_enemy(engine, hp=5)
    engine.execute_action("enslave_as_chizu", {"target_ref": "enemy:0"})
    chizu = next(f for f in engine.state.friends if f.name == "怪物甲")
    chizu.blood_limit = 30
    chizu.current_hp = 30
    finish_round(engine)
    assert chizu.current_hp == 10, "持有【血之诅咒】时回终扣 20"

    # 强行把诅咒遗物从持有栏移出（正常途径丢不掉，这里只验判定口）
    chizu.relics[:] = [r for r in chizu.relics if r.name != "血之诅咒"]
    chizu.current_hp = 30
    finish_round(engine)
    assert chizu.current_hp == 30, "没有诅咒遗物就不再扣生命周期结算"


# ========================================================================
# 4. 真理
# ========================================================================

def test_option4_truth_is_a_daowen_and_raises_dm_interrupt_without_spending_action():
    """正常路径：选项4授予专属道纹；效果仍交DM裁定且不消耗出手。"""
    engine = _new_engine(dbsuffix="truth")
    player = engine.state.player
    result = _grant(engine, 4)
    assert result["success"] is True
    assert result["result"]["trait"] == "真理"
    assert "真理" in player.dao_wen
    assert "真理" not in [relic.name for relic in engine.state.relics]
    assert "真理眼" not in [relic.name for relic in engine.state.relics]
    assert "真理" not in engine.state.first_embrace_traits

    enemy = _start_battle_with_enemy(engine)
    available = engine.get_available_actions()["actions"]
    truth_action = next(action for action in available
                        if action.get("action_type") == "use_daowen"
                        and action.get("params_schema", {}).get("daowen_name") == "真理")
    assert "target_ref" in truth_action["params_schema"]
    assert "statement" in truth_action["params_schema"]
    # X = 陈述句数，不再是固定1
    assert "x" in truth_action["params_schema"]
    assert not any(action.get("action_type") == "use_truth_eye" for action in available)

    actions_before = player.actions_used_this_round
    hp_before, mana_before = player.current_hp, player.current_mana
    r = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "target_ref": "enemy:0", "statement": "你藏着钥匙"})
    assert r["success"] is True
    assert r["action"] == "真理X=1"
    assert r["result"]["interrupt"]["context"]["ability"] == "真理"
    assert "请DM逐句裁定是否属实" in r["result"]["interrupt"]["description"]
    assert player.dao_wen["真理"].cooldown_remaining == 2
    assert player.actions_used_this_round == actions_before
    assert (player.current_hp, player.current_mana) == (hp_before, mana_before)
    assert len(engine._pending_interrupts) == 1


def test_legacy_truth_eye_action_alias_routes_to_the_new_daowen():
    """兼容旧客户端的 use_truth_eye action 名称，但统一按新道纹结算。"""
    engine = _new_engine(dbsuffix="truth_alias")
    _grant(engine, 4)
    _start_battle_with_enemy(engine)
    result = engine.execute_action("use_truth_eye", {
        "target_ref": "enemy:0", "statement": "旧客户端兼容"})
    assert result["success"] is True
    assert result["action"] == "真理X=1"
    assert result["result"]["interrupt"]["context"]["ability"] == "真理"
    assert engine.state.player.dao_wen["真理"].cooldown_remaining == 2


def test_option4_cooldown_blocks_reuse_and_decrements_per_battle_end():
    """边界：冷却期内再次发动应拒绝；冷却随每次[战终]递减，归零后可再次使用"""
    engine = _new_engine(dbsuffix="truth_cd")
    _grant(engine, 4)
    _start_battle_with_enemy(engine)
    engine.execute_action("use_daowen", {
        "daowen_name": "真理", "target_ref": "enemy:0", "statement": "第一次"})
    engine.submit_ruling(interrupt_type="自定义", ruling_text="属实")

    r_again = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "target_ref": "enemy:0", "statement": "立刻再来"})
    assert r_again["success"] is False, "冷却期内应拒绝"

    engine.state.enemies.clear()
    engine.state.monster_reinforcements.clear()   # 夹具只打这一场
    engine.execute_action("battle_end", {})
    assert engine.state.player.dao_wen["真理"].cooldown_remaining == 1
    engine.state.phase = "in_combat"  # 构造下一场已结束的合法战终状态
    engine.execute_action("battle_end", {})
    assert engine.state.player.dao_wen["真理"].cooldown_remaining == 0

    engine.state.phase = "in_combat"
    engine.state.enemies.clear()
    engine.state.enemies.append(Entity(name="怪物乙", entity_type="怪物", blood_limit=10, current_hp=10))
    r_ok = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "target_ref": "enemy:0", "statement": "冷却结束"})
    assert r_ok["success"] is True


def test_truth_cooldown_round_trips_through_game_save(tmp_path):
    """存档往返后，真理的战斗场数冷却保存在专属道纹实例上。"""
    engine = _new_engine(dbsuffix="truth_save")
    engine.save_dir = str(tmp_path)
    _grant(engine, 4)
    _start_battle_with_enemy(engine)
    used = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "target_ref": "enemy:0", "statement": "存档冷却"})
    assert used["success"] is True
    assert engine.state.player.to_dict()["daowen_cooldowns"]["真理"]["battles"] == 2
    assert engine.save_game("truth")["success"] is True

    restored = GameEngine(db_path=str(tmp_path / "restored.db"), save_dir=str(tmp_path),
                          rng_seed=1, sealed_candidate_path=str(tmp_path / "sealed.json"))
    loaded = restored.load_game("truth")
    assert loaded["success"] is True
    assert restored.state.player.dao_wen["真理"].cooldown_remaining == 2
    assert len(restored._pending_interrupts) == 1


def test_legacy_truth_eye_save_migrates_relic_and_cooldown(tmp_path):
    """旧存档里的真理眼遗物与全局冷却迁为真理道纹实例。"""
    engine = _new_engine(dbsuffix="truth_legacy")
    engine.save_dir = str(tmp_path)
    engine.state.grant_relic("真理眼", "旧版效果", tag="血族")
    engine.state.truth_eye_cooldown = 1
    assert engine.save_game("legacy_truth")["success"] is True

    restored = GameEngine(db_path=str(tmp_path / "legacy_restored.db"), save_dir=str(tmp_path),
                          rng_seed=1, sealed_candidate_path=str(tmp_path / "sealed_legacy.json"))
    loaded = restored.load_game("legacy_truth")
    assert loaded["success"] is True
    assert "真理" in restored.state.player.dao_wen
    assert restored.state.player.dao_wen["真理"].cooldown_remaining == 1
    assert all(relic.name != "真理眼" for relic in restored.state.relics)
    assert restored.state.truth_eye_cooldown == 0
    assert "真理" not in restored.state.first_embrace_traits


def test_truth_dm_lie_ruling_kills_target_through_unified_death_entry():
    """【真理】DM 裁定（2026-11-17 用户裁定）：任一句判定为说谎 → 目标立即命零。

    - 发动只产生 DM 中断，不再附带"无法开口"选项，结果里没有 silence_rounds；
    - 裁定属实：目标存活；
    - 裁定说谎：目标经统一死亡判定入口命零（current_hp=0、is_alive=False，
      且走的是 _check_hp_zero_death，而不是只改文案或直接翻 is_alive）。
    """
    engine = _new_engine(dbsuffix="truth_lie")
    _grant(engine, 4)
    enemy = _start_battle_with_enemy(engine, hp=50)
    result = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "target_ref": "enemy:0", "statement": "你藏着钥匙"})
    assert result["success"] is True
    assert "silence_rounds" not in result["result"]
    interrupt = result["result"]["interrupt"]
    assert [option["id"] for option in interrupt["options"]] == ["truth", "lie"]
    assert "无法开口" not in interrupt["description"]

    # 裁定属实：无事发生
    truth = engine.submit_ruling(interrupt_type="自定义", ruling_text="属实",
                                 ruling_data={"verdict": "truth"})
    assert truth["success"] is True
    assert truth["truth_verdict"]["lied"] is False
    assert enemy.is_alive and enemy.current_hp == 50

    # 再次发动（冷却归零以便复现）并裁定说谎：走统一死亡入口
    engine.state.player.dao_wen["真理"].cooldown_remaining = 0
    again = engine.execute_action("use_daowen", {
        "daowen_name": "真理", "target_ref": "enemy:0", "statement": "你把钥匙丢了"})
    assert again["success"] is True
    calls = []
    original = engine.combat._check_hp_zero_death

    def _spy(entity, ctx=None, *, bypass_hp_floor=False):
        calls.append((entity, bypass_hp_floor))
        return original(entity, ctx=ctx, bypass_hp_floor=bypass_hp_floor)

    engine.combat._check_hp_zero_death = _spy
    try:
        lie = engine.submit_ruling(interrupt_type="自定义", ruling_text="第二句说谎",
                                   ruling_data={"verdict": "lie"})
    finally:
        engine.combat._check_hp_zero_death = original
    assert lie["success"] is True
    assert lie["truth_verdict"]["lied"] is True and lie["truth_verdict"]["died"] is True
    assert calls == [(enemy, True)]
    assert enemy.current_hp == 0 and enemy.is_alive is False
    assert engine._pending_interrupts == []


# ========================================================================
# 5. 寒冰法力
# ========================================================================

def test_option5_frost_mana_reduces_target_action_count_per_10_points():
    """正常路径：持有者对任意目标(含自身)累计施加满10点消耗法力，使其本回合出手次数-1"""
    # 杀伐 x=10 要付 10 法力 → 法限须 ≥10（mana_points=20 → 法限10，速4 血1，共25）
    engine = _new_engine(dbsuffix="ice", speed=4, mana=20)
    player = engine.state.player
    _grant(engine, 5)
    enemy = _start_battle_with_enemy(engine, hp=1000)
    r = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 10, "target": "怪物甲"})
    assert r["success"] is True
    assert enemy.mana_inflicted_this_round == 10
    assert enemy.get_status_value("无力") == 1


def test_option5_boundary_below_10_does_not_stack():
    """边界：不足10点时不叠加【无力】，跨越多个10的倍数一次性叠加对应层数"""
    # 提高法限分配，使单次施放能一次性跨越多个10点门槛
    # 法点必须偶数（向下取偶后 21 非法）：20 点 → 法限10
    engine = _new_engine(dbsuffix="ice_bound", speed=2, mana=20)
    player = engine.state.player
    grant_extra_actions(player, 1)  # 基础1出手；夹具额外补1手以验证同回合累计。
    # 本条要在同回合花掉 5+25=30 法力；25 点开局预算最多给到法限12，
    # 直接抬法限（本条测的是【无力】按累计法力叠层，与法限定价无关）。
    player.mana_limit = player.current_mana = 40
    _grant(engine, 5)
    enemy = _start_battle_with_enemy(engine, hp=1000)
    first = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 5, "target": "怪物甲"})
    assert first["success"], first
    assert enemy.get_status_value("无力") == 0, "未满10点不应叠加"
    skipped = engine.execute_action("skip", {"actor_ref": "enemy:0"})
    assert skipped["success"], skipped
    second = engine.execute_action("use_daowen", {"daowen_name": "杀伐", "x": 25, "target": "怪物甲"})
    assert second["success"], second
    # 累计5+25=30，跨越3个10 => 3层
    assert enemy.mana_inflicted_this_round == 30
    assert enemy.get_status_value("无力") == 3


def test_immortal_body_removed_from_all_factsources():
    """第三批§5：不朽之躯须从引擎选项、事件事实源与物品索引三处同时消失。"""
    from pathlib import Path

    from engine.rules_source import special_events

    root = Path(__file__).resolve().parents[1]
    assert "不朽之躯" not in (root / "物品索引.md").read_text(encoding="utf-8")
    lines = special_events.rule_lines("chu_yong_zhi_ye")
    assert all("不朽之躯" not in line for line in lines)
    option_lines = [line for line in lines if line[:2] in
                    ("1.", "2.", "3.", "4.", "5.", "6.", "7.", "8.")]
    assert len(option_lines) == 7
    names = [value[0] for value in GameEngine.FIRST_EMBRACE_OPTIONS.values()]
    assert "不朽之躯" not in names and len(names) == 7
