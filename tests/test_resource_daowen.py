"""资源支付、杀伐／庇护、共罪／血契、萎缩／唯一与强化的行为契约。"""
import json
import math

import pytest

from engine.api import GameEngine
from engine.daowen import DaoWenEngine, ResonanceEngine
from engine.enums import RESOURCE_TYPES, SPECIAL_COST_TYPES, normalize_payment_type
from engine.gamedata import (
    REGION_EXCLUSIVE_DAOWEN, UNIMPLEMENTED_DAOWEN,
    UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN, learnability_error,
)
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect
from tests.setup_support import grant_extra_actions


def _engine():
    engine = GameEngine(autosave=False)
    player = Entity("轮回者", "轮回者", blood_limit=80, current_hp=80,
                    mana_limit=100, current_mana=100, speed_limit=3, current_speed=3)
    first = Entity("甲", "怪物", blood_limit=60, current_hp=60,
                   mana_limit=30, current_mana=30, speed_limit=3, current_speed=3)
    second = Entity("乙", "怪物", blood_limit=60, current_hp=60,
                    mana_limit=30, current_mana=30, speed_limit=3, current_speed=3)
    engine.state.player = player
    engine.state.enemies = [first, second]
    engine.state.friends = []
    engine.state.employees = []
    engine.state.temp_friends = []
    engine.state.phase = "in_combat"
    engine.state.combat_subphase = "player_actions"
    engine.combat._bind_existing_hp_hooks()
    return engine, player, first, second


def _give(entity, name, *, fixed_x=0):
    entity.dao_wen[name] = DaoWenInstance(DaoWen(
        name=name, formula="", cost_type="", cost_formula="", effect_formula=""),
        x_value=fixed_x, x_free=not bool(fixed_x))


def _allow(engine):
    # 每个用例中的连续发动是独立行为探针；不放宽生产交替优先权。
    engine.state.duel_turn = "player_side"
    engine.state.player.actions_used_this_round = 0


def _cast(engine, name, x, *, target_ref="enemy:0", **extra):
    _allow(engine)
    params = {"daowen_name": name, "x": x, "target_ref": target_ref,
              "dodge": False, "blood_shadow": False, "trigger_spell_choices": {}}
    params.update(extra)
    return engine.execute_action("use_daowen", params)


def _pact(holder, target, multiplier=1, rounds=3):
    holder.add_status(StatusEffect(
        "血契", value=multiplier, remaining_rounds=rounds,
        source=str(target.runtime_id), effect_data={"target_id": str(target.runtime_id)}))


def _share(first, second, rounds=3):
    ids = [str(first.runtime_id), str(second.runtime_id)]
    encoded = json.dumps(ids, ensure_ascii=False)
    for entity in (first, second):
        entity.add_status(StatusEffect(
            "共罪", value=1, remaining_rounds=rounds, source=encoded,
            effect_data={"group_ids": ids}))


def test_resource_taxonomy_and_legacy_aliases():
    assert RESOURCE_TYPES == {"生命", "血限", "法力", "法限", "速度", "速限", "碎片", "假碎片"}
    assert SPECIAL_COST_TYPES == {"枯竭", "失忆", "异变", "冷却"}
    assert normalize_payment_type("流血") == "生命"
    assert normalize_payment_type("衰老") == "血限"
    assert normalize_payment_type("疲惫") == "速度"
    assert normalize_payment_type("萎缩") == "法限"
    assert "出手" not in RESOURCE_TYPES


def test_juneng_is_innate_for_every_role_including_creations_and_touzhi_is_legacy_alias():
    """先天＝任何角色天生就有（2026-12-02 用户裁定）：[造物]同样持有【聚能】。"""
    player = Entity("轮回者", "轮回者", blood_limit=20, current_hp=20)
    monster = Entity("怪物", "怪物", blood_limit=20, current_hp=20)
    creation = Entity("造物", "造物", blood_limit=20, current_hp=20)

    assert "聚能" in player.dao_wen and "透支" not in player.dao_wen
    assert "聚能" in monster.dao_wen and "透支" not in monster.dao_wen
    assert "聚能" in creation.dao_wen and "透支" not in creation.dao_wen
    assert DaoWen(name="透支", formula="", cost_type="",
                  cost_formula="", effect_formula="").name == "聚能"


def test_juneng_pays_2x_actions_for_mana_only():
    engine, player, _, _ = _engine()
    _give(player, "聚能")
    grant_extra_actions(player, 3)                 # 基础 1 + 3 = 4 出手，恰好付 X=2
    # 法限 10、血限 60，共 30 点，旧速限不计。
    player.blood_limit, player.speed_limit, player.mana_limit = 60, 10, 10
    assert player.attribute_points_total == 30
    player.current_mana = 0
    player.current_speed = 0

    result = _cast(engine, "聚能", 2, target_ref="player:0")

    assert result["success"] is True, result
    assert result["calculation"]["action_cost"] == 4
    assert result["calculation"]["attribute_points"] == 30
    gain = math.ceil(30 * 2 * 20 / 100)
    assert result["calculation"]["mana_gain"] == gain
    assert "speed_gain" not in result["calculation"]
    assert player.current_mana == min(gain, player.mana_limit) == 10
    assert player.current_speed == 0
    assert player.actions_used_this_round == 4


def test_juneng_gain_is_capped_by_limits_and_zero_points_gain_nothing():
    engine, player, _, _ = _engine()
    _give(player, "聚能")
    grant_extra_actions(player, 1)
    player.blood_limit, player.speed_limit, player.mana_limit = 60, 2, 100
    player.current_mana, player.current_speed = 3, 1
    result = _cast(engine, "聚能", 1, target_ref="player:0")
    assert result["success"] is True, result
    assert result["calculation"]["attribute_points"] == 210
    assert player.current_mana == 3 + 42 and player.current_speed == 1
    assert player.actions_used_this_round == 2
    # 三维全零的角色（属性点 0）什么都换不到：模型层直接验证。
    zero = Entity("零属性", "造物", blood_limit=0, current_hp=1, speed_limit=0, mana_limit=0)
    assert zero.attribute_points_total == 0
    calc = DaoWenEngine.resolve("聚能", 3, caster=zero)
    assert calc["mana_gain"] == 0 and "speed_gain" not in calc


def test_monster_does_not_exchange_when_only_speed_is_missing():
    engine, _, monster, _ = _engine()
    monster.current_mana = monster.mana_limit
    monster.speed_limit, monster.current_speed = 10, 0
    assert engine.combat._monster_x_exchange_cap(monster, "聚能") == 0


def test_juneng_action_cost_is_not_skipped_for_monsters():
    """怪物也真实支付出手：同一条记账入口，没有 force 开关，也没有怪物豁免。"""
    engine, _, monster, _ = _engine()
    grant_extra_actions(monster, 1)

    error = engine._consume_actions_or_error(
        monster, 2, action_label="聚能X=1", action_type="use_daowen")

    assert error is None
    assert monster.actions_used_this_round == 2


def test_juneng_available_x_respects_remaining_action_budget():
    engine, player, _, _ = _engine()
    grant_extra_actions(player, 3)                 # 预算 4
    player.actions_used_this_round = 1             # 剩 3 → X=1（2 出手）可、X=2（4 出手）不可

    assert engine._max_legal_daowen_x(player, "聚能") == 1


def test_juneng_rejects_when_2x_actions_cannot_be_paid_atomically():
    engine, player, _, _ = _engine()
    _give(player, "聚能")
    player.current_mana = 0                        # 基础出手 1，付不起 X=1 的 2 出手

    result = _cast(engine, "聚能", 1, target_ref="player:0")

    assert result["success"] is False
    assert "需一次付清2次出手" in result["error"]
    assert player.current_mana == 0
    assert player.actions_used_this_round == 0


def test_shaifa_is_direct_life_loss_not_attack_damage():
    engine, player, target, _ = _engine()
    _give(player, "杀伐")
    target.shield = 20
    result = _cast(engine, "杀伐", 3)
    assert result["success"] is True, result
    assert target.current_hp == 51
    assert target.shield == 20
    assert player.current_mana == 97
    effect = next(e for e in result["execution"]["effects"] if e["type"] == "target_life_loss")
    assert effect["requested"] == effect["lost"] == 9
    assert "damage_type" not in result["calculation"]


def test_shelter_blocks_external_losses_by_count_then_expires_by_charges():
    engine, player, target, _ = _engine()
    _give(player, "庇护")
    _give(player, "杀伐")
    target.shield = 20
    assert _cast(engine, "庇护", 2)["success"] is True
    assert target.shield == 20
    assert _cast(engine, "杀伐", 2)["success"] is True
    assert target.current_hp == 60 and target.get_status_value("庇护") == 1
    assert _cast(engine, "杀伐", 2)["success"] is True
    assert target.current_hp == 60 and not target.has_status("庇护")
    assert _cast(engine, "杀伐", 2)["success"] is True
    assert target.current_hp == 56


def test_shelter_does_not_block_own_resource_payment_or_direct_life_loss():
    engine, player, external, _ = _engine()
    _give(player, "庇护")
    assert _cast(engine, "庇护", 1, target_ref="player:0")["success"] is True
    payment = engine.combat.pay_resource(
        player, "生命", 3,
        ctx={"actor": player, "target": player, "source": "自付",
             "tags": {"active_payment"}})
    assert payment["actual_paid"] == 3
    assert player.current_hp == 77 and player.has_status("庇护")
    # 直接失血也不是「被敌方选中」（2026-12-02 §六）：照常失血，庇护次数不耗
    loss = engine.combat._raw_hp_loss(
        player, 4, ctx={"actor": external, "target": player, "source": "外部"})
    assert loss["lost"] == 4
    assert player.current_hp == 73 and player.get_status_value("庇护") == 1


def test_blood_pact_uses_nominal_mana_before_discount():
    engine, player, target, _ = _engine()
    _give(player, "血契")
    _give(player, "杀伐")
    assert _cast(engine, "血契", 2)["success"] is True
    player.add_status(StatusEffect("愤怒", remaining_rounds=2))
    assert _cast(engine, "杀伐", 3)["success"] is True
    # 血契支付2；杀伐名义3、愤怒实付2；目标额外支付2×3法力。
    assert player.current_mana == 96
    assert target.current_mana == 24
    assert target.current_hp == 51


def test_blood_pact_forced_shortfall_clamps_to_zero_and_life_can_kill():
    engine, _, payer, target = _engine()
    _pact(payer, target, multiplier=3)
    target.current_mana = 2
    engine.combat.pay_resource(payer, "法力", 1, ctx={"actor": payer, "source": "测试"})
    assert target.current_mana == 0

    target.current_hp = 2
    engine.combat.pay_resource(payer, "生命", 1, ctx={"actor": payer, "source": "测试"})
    assert target.current_hp == 0
    assert not target.is_alive


def test_gongzui_shares_resources_in_both_directions_but_not_special_mechanisms():
    engine, player, first, second = _engine()
    _give(player, "共罪")
    result = _cast(engine, "共罪", 2, dodge_targets=[
        {"target_ref": "enemy:0", "dodge": False, "blood_shadow": False},
        {"target_ref": "enemy:1", "dodge": False, "blood_shadow": False},
    ])
    assert result["success"] is True, result
    # 共罪改支付流血（生命）5X，X=2 → 10 点生命，不再扣法力。
    assert player.current_hp == 70 and player.current_mana == 100
    assert player.get_status_value("共罪") == 1
    assert first.get_status_value("共罪") == second.get_status_value("共罪") == 1

    # 2026-11-02：三个名额各扣 ceil(M/3)，不再随机分配余数。
    before = (player.current_mana, first.current_mana, second.current_mana)
    engine.combat.pay_resource(first, "法力", 5, ctx={"actor": first, "source": "测试"})
    losses = [before[0] - player.current_mana, before[1] - first.current_mana,
              before[2] - second.current_mana]
    assert losses == [2, 2, 2]
    before = (player.current_mana, first.current_mana, second.current_mana)
    engine.combat.pay_resource(second, "法力", 4, ctx={"actor": second, "source": "测试"})
    losses = [before[0] - player.current_mana, before[1] - first.current_mana,
              before[2] - second.current_mana]
    assert losses == [2, 2, 2]

    engine.combat.pay_numeric_cost(first, "枯竭", 4, ctx={"actor": first, "source": "测试"})
    assert first.pending_exhaust_mana == 4
    assert player.pending_exhaust_mana == second.pending_exhaust_mana == 0


def test_gongzui_blood_pact_cross_is_observed_without_recursive_exemption():
    engine, _, first, second = _engine()
    _share(first, second)
    _pact(first, second)
    engine.combat.pay_resource(first, "生命", 5, ctx={"actor": first, "source": "测试"})
    total_lost = 120 - first.current_hp - second.current_hp
    # 首次5按共罪拆成 3×ceil(5/3)=3×2=6；血契回声5再按共罪拆成 3×2=6。
    # 回声本身是派生支付（trigger_blood_pact=False），不能让份额继续续链——
    # 向上取整后每份必≥1，续链就是无界级联（旧随机余数只是碰巧有0才停下）。
    assert total_lost == 12
    assert first.current_hp < 60 and second.current_hp < 60


def test_weisuo_blocks_every_current_speed_gain_but_not_loss():
    engine, player, target, _ = _engine()
    _give(player, "萎缩")
    target.current_speed = 1
    assert _cast(engine, "萎缩", 2)["success"] is True
    assert player.current_mana == 96
    assert engine.combat._gain_speed(target, 3) == 0
    target.current_speed += 2
    assert target.current_speed == 1
    assert engine.combat._lose_current_speed(target, 1) == 1
    assert target.current_speed == 0
    assert engine.combat._gain_speed(target, 1) == 0


def test_unique_history_covers_instant_spell_and_normal_activation():
    engine, player, target, _ = _engine()
    _give(player, "杀伐")
    _give(player, "唯一")
    execution = engine.combat.build_instant_execution(
        player, "发动杀伐X于目标", target, [{"x": 1, "dodge": False}],
        engine.combat._combat_entity_refs())
    step = execution.run_all()[0]
    assert step.status.value == "completed"
    assert player.has_used_daowen("杀伐")

    assert _cast(engine, "唯一", 1, target_ref="player:0")["success"] is True
    mana = player.current_mana
    result = _cast(engine, "杀伐", 1)
    assert result["success"] is False
    assert "已经用过【杀伐】" in result["error"]
    assert player.current_mana == mana
    # 未用过的道纹不被唯一误伤。
    assert DaoWenEngine.resolve("再生", 1, target=player, caster=player)["dao_wen"] == "再生"


def test_qianghua_grants_extra_attack_without_original_attack_and_ruohua_reverses_it():
    engine, player, target, _ = _engine()
    _give(player, "强化")
    _give(player, "弱化")
    target.current_mana = 0
    target.attack_power = 0
    result = _cast(engine, "强化", 2)
    assert result["success"] is True, result
    assert player.current_mana == 98 and player.current_hp == 76
    assert target.current_mana == 0
    assert target.effective_attack_power() == 4
    status = next(s for s in target.status_effects if s.name == "强化")
    assert status.value == 4 and status.remaining_rounds == -1
    assert "额外攻击力" in result["calculation"]["summary"]

    assert _cast(engine, "弱化", 1)["success"] is True
    assert target.effective_attack_power() == 3


def test_learning_pools_and_resonance_edges_match_new_nodes():
    known = set(DaoWenEngine.list_all())
    assert "萎缩" in REGION_EXCLUSIVE_DAOWEN["扭曲都市"]
    assert "唯一" in REGION_EXCLUSIVE_DAOWEN["荒疫古城"]
    assert "血契" not in UNIMPLEMENTED_DAOWEN
    assert UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN["血契"] == "永夜庭"
    assert "永夜庭" in learnability_error("血契", owned=set(), region="扭曲都市", known=known)
    assert "尚未接入运行时" not in learnability_error(
        "血契", owned=set(), region="扭曲都市", known=known)

    assert any(edge == ("超频", "反转", "萎缩")
               for edges in ResonanceEngine.CLOSED_LOOPS.values() for edge in edges)
    # 2026-11-02 四面体大改：重演/原初/感染占位撤销；强化↔弱化仍是反转边。
    assert any(edge == ("强化", "反转", "弱化")
               for edges in ResonanceEngine.CLOSED_LOOPS.values() for edge in edges)
    # 2026-11-08：【重演】转正为荒疫古城·四面体二的真实节点；「尘封」仍不存在。
    assert any("重演" in edge
               for edges in ResonanceEngine.CLOSED_LOOPS.values() for edge in edges)
    assert not any("尘封" in edge
                   for edges in ResonanceEngine.CLOSED_LOOPS.values() for edge in edges)


def test_upper_limit_payment_clamps_current_value_and_save_defaults():
    engine, player, _, _ = _engine()
    engine.combat.pay_resource(player, "法限", 3, ctx={"actor": player, "source": "测试"})
    assert player.mana_limit == 97 and player.current_mana == 97
    legacy = Entity("旧档", "轮回者")
    legacy.__setstate__({"name": "旧档", "entity_type": "轮回者"})
    assert legacy.daowen_use_history == set()
    # 旧唯一代价字段 spent_unique 已删除（2026-11-02 清理死字段）；
    # 【唯一】是道纹效果，判定只看 Entity.daowen_use_history + 状态。
    instance = DaoWenInstance(DaoWen("杀伐", "", "", "", ""))
    assert instance.can_use() is True
    assert not hasattr(instance, "spent_unique")


def test_juneng_counts_setup_and_training_not_temporary_panel_changes():
    engine = GameEngine(autosave=False)
    assert engine.execute_action("setup_attributes", {"mana_points": 10, "blood_points": 15})["success"]
    player = engine.state.player
    assert player.attribute_points_total == 25
    player.blood_limit += 60
    player.mana_limit += 10
    assert DaoWenEngine.resolve("聚能", 1, caster=player)["mana_gain"] == 5
    assert engine._pre_battle_xiuxing({"tier": 1})["success"]
    assert player.attribute_points_total == 26
    assert DaoWenEngine.resolve("聚能", 1, caster=player)["mana_gain"] == 6
    assert engine._redeem_attribute_points({"blood_points": 1})["success"]
    assert player.attribute_points_total == 26


def test_mana_verb_reports_actual_gain_after_mana_cap():
    """统一法力动词的delta/gained必须反映封顶后的实际变化，而非请求量。"""
    from engine.mechanisms.verbs import apply_verb

    engine, player, _, _ = _engine()
    for before, requested, expected in ((100, 5, 0), (98, 5, 2), (90, 5, 5)):
        player.current_mana = before
        result = apply_verb(engine.combat, "mana", {
            "target": player, "delta": requested,
        })
        assert result["delta"] == expected
        assert result["gained"] == expected
        assert result["lost"] == 0
        assert result["current_mana"] == before + expected
