# 层级：规则层
import json
import math

import pytest

from engine.api import GameEngine
from engine.daowen import DaoWenEngine, ResonanceEngine
from engine.enums import RESOURCE_TYPES, SPECIAL_COST_TYPES, normalize_payment_type
from engine.gamedata import (
    REGION_EXCLUSIVE_DAOWEN, UNIMPLEMENTED_DAOWEN, INNATE_DAOWEN,
    UNIMPLEMENTED_REGION_EXCLUSIVE_DAOWEN, learnability_error, daowen_classification,
)
from engine.models import DaoWen, DaoWenInstance, Entity, StatusEffect
from tests.setup_support import grant_extra_actions


def _engine():
    engine = GameEngine(autosave=False)
    player = Entity("轮回者", "轮回者", blood_limit=80, current_hp=80,
                    mana_limit=100, current_mana=100, )
    first = Entity("甲", "怪物", blood_limit=60, current_hp=60,
                   mana_limit=30, current_mana=30, )
    second = Entity("乙", "怪物", blood_limit=60, current_hp=60,
                    mana_limit=30, current_mana=30, )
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
    engine.state.turn_side = "player_side"
    engine.state.player.actions_used_this_round = 0


def _cast(engine, name, x, *, target_ref="enemy:0", **extra):
    _allow(engine)
    params = {"daowen_name": name, "x": x, "target_ref": target_ref,
                "trigger_spell_choices": {}}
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





def test_juneng_is_innate_but_not_granted_at_birth_and_touzhi_is_legacy_alias():
    """2026-12-21：聚能仍是先天类别，但出生只自带【阴阳】；旧名【透支】仍只作读入别名。"""
    player = Entity("轮回者", "轮回者", blood_limit=20, current_hp=20)
    monster = Entity("怪物", "怪物", blood_limit=20, current_hp=20)
    creation = Entity("造物", "造物", blood_limit=20, current_hp=20)

    assert "聚能" in INNATE_DAOWEN and daowen_classification("聚能") == "先天"
    for role in (player, monster, creation):
        assert "聚能" not in role.dao_wen and "透支" not in role.dao_wen
        assert set(role.dao_wen) == {"阴阳"}
    assert DaoWen(name="透支", formula="", cost_type="",
                  cost_formula="", effect_formula="").name == "聚能"


def test_juneng_pays_2x_actions_for_mana_only():
    engine, player, _, _ = _engine()
    _give(player, "聚能")
    grant_extra_actions(player, 3)                 # 基础 1 + 3 = 4 出手，恰好付 X=2
    # 法限 10、血限 60，共 30 点，旧速限不计。
    player.blood_limit, player.mana_limit = 60, 10
    assert player.attribute_points_total == 30
    player.current_mana = 0

    result = _cast(engine, "聚能", 2, target_ref="player:0")

    assert result["success"] is True, result
    assert result["calculation"]["action_cost"] == 4
    assert result["calculation"]["attribute_points"] == 30
    gain = math.ceil(30 * 2 * 20 / 100)
    assert result["calculation"]["mana_gain"] == gain
    assert "speed_gain" not in result["calculation"]
    assert player.current_mana == min(gain, player.mana_limit) == 10
    assert player.actions_used_this_round == 4


def test_juneng_gain_is_capped_by_limits_and_zero_points_gain_nothing():
    engine, player, _, _ = _engine()
    _give(player, "聚能")
    grant_extra_actions(player, 1)
    player.blood_limit, player.mana_limit = 60, 100
    player.current_mana = 3
    result = _cast(engine, "聚能", 1, target_ref="player:0")
    assert result["success"] is True, result
    assert result["calculation"]["attribute_points"] == 210
    assert player.current_mana == 3 + 42
    assert player.actions_used_this_round == 2
    # 三维全零的角色（属性点 0）什么都换不到：模型层直接验证。
    zero = Entity("零属性", "造物", blood_limit=0, current_hp=1,  mana_limit=0)
    assert zero.attribute_points_total == 0
    calc = DaoWenEngine.resolve("聚能", 3, caster=zero)
    assert calc["mana_gain"] == 0 and "speed_gain" not in calc


def test_monster_does_not_exchange_when_only_speed_is_missing():
    engine, _, monster, _ = _engine()
    monster.current_mana = monster.mana_limit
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
    # 第2批§2乙：共罪生命代价归零只挂起停0，下回始仍0才命零。
    assert target.current_hp == 0 and target.is_alive, "归零挂起存活（§2乙延迟）"
    engine.combat.round_start()
    assert not target.is_alive, "下回始仍0则命零"


def test_gongzui_shares_resources_in_both_directions_but_not_special_mechanisms():
    engine, player, first, second = _engine()
    _give(player, "共罪")
    result = _cast(engine, "共罪", 2, targets=[
        {"target_ref": "enemy:0",  },
        {"target_ref": "enemy:1",  },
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





def test_unique_history_covers_instant_spell_and_normal_activation():
    engine, player, target, _ = _engine()
    _give(player, "杀伐")
    _give(player, "唯一")
    execution = engine.combat.build_instant_execution(
        player, "发动杀伐X于目标", target, [{"x": 1, }],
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
    result = _cast(engine, "强化", 2)
    assert result["success"] is True, result
    assert player.current_mana == 98 and player.current_hp == 76
    assert target.current_mana == 0
    status = next(s for s in target.status_effects if s.name == "强化")
    assert status.value == 4 and status.remaining_rounds == -1
    assert "造成的伤害增加" in result["calculation"]["summary"]

    assert _cast(engine, "弱化", 1)["success"] is True
    assert any(s.name == "弱化" for s in target.status_effects)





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


def test_juneng_converts_current_panel_not_setup_snapshot():
    engine = GameEngine(autosave=False)
    assert engine.execute_action("setup_attributes", {"mana_points": 10, "blood_points": 15})["success"]
    player = engine.state.player
    # 血限 15×6=90 → ⌈90/6⌉=15，法限 10//2=5 → 2×5=10，面板折算 25。
    assert (player.blood_limit, player.mana_limit) == (90, 5)
    assert player.attribute_points_total == 25
    # 2026-12-21 修行已删：未花出的起始属性点并入池；面板折算看面板本身，不看池内余点。
    assert engine.state.attribute_points == 20
    # 正文「属性点按面板折算计算」：面板变化（血限 +60、法限 +10）同步反映在属性点折算与聚能上。
    player.blood_limit += 60   # 90 → 150 → ⌈150/6⌉ = 25 点
    player.mana_limit += 10    # 5 → 15 → 2×15 = 30 点
    assert player.attribute_points_total == 25 + 30 == 55
    player.mana_limit = 100
    expected_total = math.ceil(player.blood_limit / 6) + 2 * player.mana_limit
    assert player.attribute_points_total == expected_total
    assert DaoWenEngine.resolve("聚能", 1, caster=player)["mana_gain"] == math.ceil(
        expected_total * 20 / 100)
    # 用池内未分配点兑 2 点法限（+1 法限）与 1 点血限（+6 血限），面板折算也同步增加。
    player.blood_limit = 60
    player.mana_limit = 10
    before = player.attribute_points_total
    assert before == 30
    assert player.earned_attribute_points == 25
    r1 = engine._redeem_attribute_points({"mana_points": 2})
    assert r1["success"], r1
    assert player.mana_limit == 11 and player.attribute_points_total == before + 2
    r2 = engine._redeem_attribute_points({"blood_points": 1})
    assert r2["success"], r2
    assert player.blood_limit == 66 and player.attribute_points_total == before + 3
