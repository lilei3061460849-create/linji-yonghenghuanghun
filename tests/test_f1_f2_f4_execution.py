"""F 裁定执行守护（2026-10-14，见 `三类物品审计.md` F1/F2/F4）。

- F1：【猩红果实】重做为纯被动（生命可超血限），旧效果移交道纹【增殖】
  （增殖X → 目标无限血限持续X；代价原衰老X，2026-11-07 改冷却X）。
- F2：【余火印】删除（extra 整段删，不并入）；【搏命】删除，疲惫换法力并入【透支】。
  2026-11-09 单途径收束：母本【透支】只留枯竭X；流血4X／衰老2X／疲惫X 三条
  同效果途径拆为衍生道纹【燃命】【折年】【搏命】，不再有 touzhi_cost 通道参数。
- F4：镇魂铁钉/替死鬼/赶尸铃/黄符 处理器补齐。
"""
import os
import math
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.api import GameEngine
from engine.enums import TriggerTiming
from engine.models import Consumable, DaoWen, DaoWenInstance, Entity, Relic, Spell
from tests.setup_support import finish_initial_daowen


def _setup():
    engine = GameEngine(rng_seed=42)
    engine.execute_action("setup_attributes", {"blood_points": 11, "speed_points": 6, "mana_points": 8})
    finish_initial_daowen(engine)
    engine.state.current_region = "罪孽都市"
    engine.state.phase = "in_combat"
    engine.state.relics = []
    return engine


def _grant(engine, names):
    for n in names:
        engine.state.player.dao_wen[n] = DaoWenInstance(
            DaoWen(name=n, formula="", cost_type="消耗", cost_formula="X", effect_formula=""))


def _add_monster(engine, hp=100):
    m = Entity(name="靶怪", entity_type="怪物", blood_limit=hp, current_hp=hp,
               attack_count=1, attack_power=5)
    engine.state.enemies.append(m)
    return m


# ==================== F1：增殖 ====================

def test_zengzhi_cast_pays_cooldown_without_pending():
    engine = _setup()
    player = engine.state.player
    _grant(engine, ["增殖"])
    m = _add_monster(engine)
    blood0 = player.blood_limit
    r = engine.execute_action("use_daowen", {"daowen_name": "增殖", "x": 2, "target_ref": "enemy:0"})
    assert r["success"], r
    # 2026-11-07：代价由血限X改冷却X——血限不扣，【增殖】进冷却2场。
    assert player.blood_limit == blood0
    assert player.dao_wen["增殖"].cooldown_remaining == 2
    assert m.blood_limit == 100  # 战终前不涨
    assert "zengzhi_pending" not in engine.state.event_modifiers
    assert m.has_status("无限血限")


def test_zengzhi_settles_at_battle_end_and_cooldown_blocks_recast():
    engine = _setup()
    player = engine.state.player
    from engine.models import StatusEffect
    player.add_status(StatusEffect(name="疯狂", value=1, remaining_rounds=-1, source="test"))
    _grant(engine, ["增殖"])
    f = Entity("友", "朋友", blood_limit=30, current_hp=30)
    engine.state.friends = [f]
    m = _add_monster(engine)
    assert engine.execute_action(
        "use_daowen", {"daowen_name": "增殖", "x": 1, "target_ref": "friend:0"})["success"]
    assert engine.execute_action("skip", {"actor_ref": "enemy:0"})["success"]
    # 2026-11-07：代价改冷却后，同场不得重复发动【增殖】（旧血限代价可连发）。
    assert not engine.execute_action(
        "use_daowen", {"daowen_name": "增殖", "x": 2, "target_ref": "friend:0"})["success"]
    m.is_alive = False
    engine.state.enemies = []
    end = engine.execute_action("battle_end", {})
    assert end["success"], end
    assert end["result"]["zengzhi_settled"] == []
    assert f.blood_limit == 30
    assert not f.has_status("无限血限")


def test_zengzhi_settle_fizzles_on_dead_target_and_immortal_body():
    engine = _setup()
    _grant(engine, ["增殖"])
    m = _add_monster(engine)
    assert engine.execute_action(
        "use_daowen", {"daowen_name": "增殖", "x": 1, "target_ref": "enemy:0"})["success"]
    m.is_alive = False  # 战终前死亡 → 落空
    engine.state.enemies = []
    end = engine.execute_action("battle_end", {})
    assert end["success"]
    assert end["result"]["zengzhi_settled"] == []

    # 不朽之躯：结算时阻挡
    engine2 = _setup()
    _grant(engine2, ["增殖"])
    p2 = engine2.state.player
    engine2.state.relics = [Relic("不朽之躯", "")]
    m2 = _add_monster(engine2)
    assert engine2.execute_action(
        "use_daowen", {"daowen_name": "增殖", "x": 1, "target_ref": "player:0"})["success"]
    m2.is_alive = False
    engine2.state.enemies = []
    end2 = engine2.execute_action("battle_end", {})
    assert end2["result"]["zengzhi_settled"] == []
    assert not p2.has_status("无限血限")


def test_zengzhi_pending_void_on_escape():
    engine = _setup()
    _grant(engine, ["增殖"])
    _add_monster(engine)
    from engine.models import StatusEffect
    engine.state.player.add_status(StatusEffect(name="疯狂", value=5, remaining_rounds=-1, source="test"))
    assert engine.execute_action(
        "use_daowen", {"daowen_name": "增殖", "x": 1, "target_ref": "enemy:0"})["success"]
    assert "zengzhi_pending" not in engine.state.event_modifiers
    assert engine.execute_action("skip", {"actor_ref": "enemy:0"})["success"]
    _grant(engine, ["逃离"])          # 夹具清空过道纹：补回先天【逃离】
    esc = engine.execute_action("use_daowen",
                                {"daowen_name": "逃离", "x": 1, "target_ref": "player:0"})
    assert esc["success"], esc
    assert "zengzhi_pending" not in engine.state.event_modifiers


def test_scarlet_relic_has_no_battle_start_decision():
    """猩红重做后：战始无决策（空 choices 直接通过），戦始不扣血。"""
    engine = _setup()
    player = engine.state.player
    engine.state.relics = [Relic("猩红果实", "")]
    engine.combat.validate_battle_start_relic_choices({})
    logs = engine.combat.process_relics(TriggerTiming.BATTLE_START, {"relic_choices": {}})
    assert player.current_hp == player.blood_limit, logs
    assert not any("猩红" in log for log in logs)


# ==================== F2：透支单途径 + 三条衍生 ====================
# 多途径道纹一律收成一条途径；【透支】母本只留枯竭X→X法力，
# 生命4X／血限2X／速度X 三条同效果途径改为衍生道纹【燃命】【折年】【搏命】。

def _cast_touzhi(name="聚能", x=1, extra=None):
    engine = _setup()
    player = engine.state.player
    _grant(engine, [name])
    from tests.setup_support import grant_extra_actions
    grant_extra_actions(player, 2 * x)            # 裁定 B 后【聚能】X 付 2X 出手
    player.current_mana = 0                       # 【聚能】的"属性点"由法限与血限反推（Entity.attribute_points_total）
    _add_monster(engine)
    params = {"daowen_name": name, "x": x}
    if extra:
        params.update(extra)
    snap = {"hp": player.current_hp, "bl": player.blood_limit,
            "ml": player.mana_limit, "sp": player.current_speed}
    r = engine.execute_action("use_daowen", params)
    return engine, player, snap, r


def test_juneng_pays_actions_not_resources():
    """【聚能】（原【透支】母本）的现行口径（2026-12-02 用户裁定）：支付 2X 次出手，
    换取等同 20X% 属性点的法力。

    它不再有枯竭/生命/血限通道——那些是衍生道纹【燃命】【折年】【搏命】。
    本用例同时钉住：不产生 pending_exhaust_mana（旧母本的枯竭代价已不存在）。
    """
    engine, player, snap, r = _cast_touzhi()
    assert r["success"], r
    assert player.current_hp == snap["hp"]
    assert player.blood_limit == snap["bl"]
    assert player.pending_exhaust_mana == 0, "【聚能】只付出手，不产生枯竭代价"
    assert r["execution"]["effects"], "必须真的结算出手换法力"
    assert player.actions_used_this_round == 2, "代价是 2X 次出手"
    # 20X%×属性点，按法限封顶
    gain = math.ceil(player.attribute_points_total * 1 * 20 / 100)   # X=1
    assert gain > 0 and r["calculation"]["mana_gain"] == gain
    assert player.current_mana == min(gain, player.mana_limit)
    assert player.current_speed == snap["sp"]


def test_ranxue_derivative_costs_life():
    """【燃命】生命4X → X法力（原透支生命通道，汇率不变）。"""
    engine, player, snap, r = _cast_touzhi("燃命")
    assert r["success"], r
    assert player.current_hp == snap["hp"] - 4
    assert player.current_mana == 1
    assert player.blood_limit == snap["bl"]


def test_zheshou_derivative_costs_blood_limit():
    """【折年】血限X → X 法力（2026-11-09 压成最简比 1:1）。"""
    engine, player, snap, r = _cast_touzhi("折年")
    assert r["success"], r
    assert player.blood_limit == snap["bl"] - 1
    assert player.current_hp == snap["bl"] - 1
    assert player.current_mana == 1


def test_jidai_derivative_costs_speed():
    """【搏命】速度X → X法力，1:1。"""
    engine, player, snap, r = _cast_touzhi("搏命")
    assert r["success"], r
    assert player.current_speed == snap["sp"] - 1
    assert player.current_mana == 1
    types = [fx.get("type") for fx in r["execution"]["effects"]]
    assert "fatigue_cost" in types and "mana_gain" in types


def test_zheshou_heart_offsets_same_channel_cost():
    """龙心通用抵扣同类代价（衰老龙心抵【折年】的血限代价）。"""
    engine = _setup()
    player = engine.state.player
    _grant(engine, ["折年"])
    player.current_mana = 0
    engine.state.consumables = [
        Consumable("衰老龙心", "", 5, 5, kind="dragon_heart", dragon_heart_type="衰老")]
    _add_monster(engine)
    bl0 = player.blood_limit
    r = engine.execute_action("use_daowen", {"daowen_name": "折年", "x": 1,
                                             "dragon_heart_use": 1})
    assert r["success"], r
    fx = next(e for e in r["execution"]["effects"] if e["type"] == "aging_cost")
    assert fx["dragon_heart_offset"] == 1
    assert player.blood_limit == bl0, "1点代价被龙心全额抵消，血限不动"
    assert engine.state.consumables[0].current_uses == 4
    assert player.current_mana == 1


def test_legacy_channel_param_is_ignored():
    """旧多途径入口已删除：传 touzhi_cost 也只按母本【聚能】的唯一代价（出手）结算。"""
    engine, player, snap, r = _cast_touzhi(extra={"touzhi_cost": "异变"})
    assert r["success"], r
    assert player.current_hp == snap["hp"]
    assert player.blood_limit == snap["bl"]
    assert player.current_speed == snap["sp"]
    assert player.mutation_count == 0, "不得把旧通道参数当成异变代价"
    assert player.pending_exhaust_mana == 0


def test_jidai_cannot_outpace_chaopin():
    """核心约束（原【搏命】永动护栏）：搏命 + 超频的闭环必须净亏速度。

    倍率 k=1（速度X→X法力）：卖 X 速度得 X 法力，经超频买回 X/2 速度，
    净变化恒负，不得永动。改倍率前先看这条。
    """
    from engine.daowen import DaoWenEngine
    DaoWenEngine.register_all()
    for x in (1, 2, 4, 8):
        sold = DaoWenEngine.resolve("搏命", x, target=None, caster=None)
        assert sold["cost_type"] == "速度" and sold["cost_speed"] == x
        assert sold["mana_gain"] == x
        mana = sold["mana_gain"]
        bought = 0
        while DaoWenEngine.resolve("超频", bought + 1, target=None,
                                   caster=None)["cost"] <= mana:
            bought += 1
        net = bought - sold["cost_speed"]
        assert net < 0, (f"搏命{x}卖{sold['cost_speed']}速度换{mana}法力，"
                         f"经超频买回{bought}速度，净{net:+d}——非负即可无限永动")


def test_nixingzhe_grant_is_idempotent_for_birth_daowen():
    e = GameEngine(db_path="/tmp/test_f2_nixingzhe.db", rng_seed=1)
    e.execute_action("setup_attributes", {
        "name": "贾凡", "blood_points": 11, "speed_points": 8, "mana_points": 6})
    # only_prefer=False：这个用例要看「出生自带道纹」本身，
    # 不能被夹具的"只保留偏好道纹"旁路清掉【聚能】。
    finish_initial_daowen(e, only_prefer=False)
    e.execute_action("setup_choose_resonance", {"resonance_type": "转换"})
    e.execute_action("setup_choose_region", {"region": "龙心谷"})
    e.state.phase = "pre_battle"
    e.event_pool.current = "逆行者"
    # 【聚能】出生自带（见 engine/gamedata.py::BIRTH_DAOWEN），
    # 因此「接过余火」对任何角色都走"已掌握 → 10[碎片]"这一支；
    # 旧口径断言的【透支】已被并入【聚能】，不能再要求授予一个旧名。
    assert "聚能" in e.state.player.dao_wen
    hp0 = e.state.player.current_hp
    shards0 = e.state.shards
    r = e.execute_action("resolve_event", {"event": "逆行者", "option_id": 2})
    assert r["success"], r
    assert e.state.player.current_hp == hp0 - 10
    assert e.state.shards == shards0 + 10, "已掌握时改为10碎片（条文原文）"
    assert "聚能" in e.state.player.dao_wen
    assert "透支" not in e.state.player.dao_wen, "旧名不得作为独立道纹出现"


# ==================== F4：四件处理器 ====================

def test_zhenhun_nail_shackles_and_optional_zero_mana():
    engine = _setup()
    engine.state.consumables = [Consumable("镇魂铁钉", "束缚", 3, 3)]
    m = _add_monster(engine)
    # 让靶怪显式持有一个先天道纹与一个后天道纹，用于区分束缚口径。
    from engine.models import DaoWen, DaoWenInstance
    if "化力" not in m.dao_wen:
        m.dao_wen["化力"] = DaoWenInstance(DaoWen(name="化力", formula="化力X", cost_type="消耗", cost_formula="X", effect_formula=""), x_value=1)
    if "杀伐" not in m.dao_wen:
        m.dao_wen["杀伐"] = DaoWenInstance(DaoWen(name="杀伐", formula="杀伐X", cost_type="消耗", cost_formula="X", effect_formula=""), x_value=1)
    r = engine.execute_action("use_relic", {"name": "镇魂铁钉", "target_ref": "enemy:0"})
    assert r["success"], r
    assert m.has_status("束缚")
    assert engine.state.consumables[0].current_uses == 2
    # 2026-12-13 裁定：束缚X「目标无法使用先天道纹，持续X」。
    # 它不夺走出手，也不禁止施法与消耗品，所以目标仍然可以行动；后天道纹也不被禁止。
    assert engine.combat.can_act(m)
    engine.state.duel_turn = "opponent_side"  # 交替出手：轮到怪物侧才能提交它的道纹
    blocked_innate = engine.execute_action("use_daowen", {
        "actor_ref": f"enemy:{engine.state.enemies.index(m)}",
        "daowen_name": "化力", "x": 1, "target_ref": "player:0"})
    assert blocked_innate["success"] is False and "束缚" in blocked_innate["error"]
    # 后天道纹不受束缚限制（2026-12-13 裁定）。这里不要求杀伐最终成功（可能因其他条件失败），
    # 只要求失败原因不是束缚。
    not_blocked = engine.execute_action("use_daowen", {
        "actor_ref": f"enemy:{engine.state.enemies.index(m)}",
        "daowen_name": "杀伐", "x": 1, "target_ref": "player:0"})
    assert not (not_blocked.get("success") is False and "束缚" in str(not_blocked.get("error", "")))
    # 非轮回者目标拒绝法力归零
    r = engine.execute_action(
        "use_relic", {"name": "镇魂铁钉", "target_ref": "enemy:0", "zero_mana": True})
    assert not r["success"]

    # 轮回者目标：额外-1耐久，法力归零
    engine2 = _setup()
    engine2.state.consumables = [Consumable("镇魂铁钉", "束缚", 3, 3)]
    foe = Entity("敌对轮回者", "轮回者", blood_limit=60, current_hp=60,
                 mana_limit=7, current_mana=7, speed_limit=5, current_speed=5, attack_count=1, attack_power=5)
    engine2.state.enemies = [foe]
    r = engine2.execute_action(
        "use_relic", {"name": "镇魂铁钉", "target_ref": "enemy:0", "zero_mana": True})
    assert r["success"], r
    assert foe.current_mana == 0 and foe.current_speed == 5
    assert r["result"]["mana_lost"] == 7
    for invalid in ({"zero_mana": True}, {"zero_speed": True}, {"zero_mana": "false"}):
        assert not engine2.execute_action("use_relic", {
            "name": "镇魂铁钉", "target_ref": "enemy:0", **invalid})["success"]
    assert engine2.state.consumables[0].current_uses == 1


def test_tishigui_transfers_lethal_damage_to_attacker():
    engine = _setup()
    player = engine.state.player
    player.current_hp = 10
    engine.state.consumables = [Consumable("替死鬼", "转移致死伤", 1, 1)]
    m = _add_monster(engine)
    d = engine.combat._apply_hostile_damage(player, 50, "普通", m)
    assert player.current_hp == 10
    assert m.current_hp == 50
    assert engine.state.consumables[0].current_uses == 0
    assert d["tishigui_transfer"]["transferred"] == 50

    # 非致死不触发
    engine2 = _setup()
    p2 = engine2.state.player
    p2.current_hp = 60
    engine2.state.consumables = [Consumable("替死鬼", "转移致死伤", 1, 1)]
    m2 = _add_monster(engine2)
    d2 = engine2.combat._apply_hostile_damage(p2, 50, "普通", m2)
    assert p2.current_hp == 10
    assert "tishigui_transfer" not in d2
    assert engine2.state.consumables[0].current_uses == 1


def test_ganshi_bell_summons_two_and_dissolves_at_battle_end():
    engine = _setup()
    engine.state.consumables = [Consumable("赶尸铃", "召唤", 1, 1)]
    _add_monster(engine)
    r = engine.execute_action("use_relic", {"name": "赶尸铃"})
    assert r["success"], r
    assert [(t.blood_limit, t.attack_power, t.attack_count) for t in engine.state.temp_friends] == [
        (36, 1, 4), (36, 1, 4)]
    assert all(t.entity_type == "造物" for t in engine.state.temp_friends)
    engine.state.enemies[0].is_alive = False
    engine.state.enemies = []
    assert engine.execute_action("battle_end", {})["success"]
    assert engine.state.temp_friends == []

    # 局外拒绝
    engine2 = _setup()
    engine2.state.phase = "pre_battle"
    engine2.state.consumables = [Consumable("赶尸铃", "召唤", 1, 1)]
    r = engine2.execute_action("use_relic", {"name": "赶尸铃"})
    assert not r["success"]


def _huangfu_setup(spell_trigger="瞬发"):
    engine = _setup()
    player = engine.state.player
    player.spells.append(Spell(
        name="试火", required_daowen=["杀伐"], trigger_condition=spell_trigger,
        effect_flow="发动杀伐X于目标", rank=1, trigger=spell_trigger))
    engine.state.consumables = [Consumable("黄符", "刻印用法术", 1, 1)]
    return engine


def test_huangfu_imprint_and_deliver_and_command_cast():
    engine = _huangfu_setup()
    player = engine.state.player
    player.current_mana = 10
    r = engine.execute_action("use_relic", {"name": "黄符", "imprint_spell": "试火"})
    assert r["success"], r
    assert player.current_mana == 9  # 刻印耗法力=阶级
    assert engine.state.consumables[0].current_uses == 1  # 刻印不耗耐久

    engine.state.phase = "in_combat"
    f = Entity("阿友", "朋友", blood_limit=40, current_hp=40, mana_limit=10, current_mana=10,
               speed_limit=5, current_speed=5, attack_count=2, attack_power=3)
    engine.state.friends = [f]
    m = _add_monster(engine)
    r = engine.execute_action("use_relic", {"name": "黄符", "target_ref": "friend:0"})
    assert r["success"], r
    assert [sp.name for sp in f.spells] == ["试火"]
    assert (f.runtime_id, "试火") in engine.state.huangfu_grants()

    r = engine.execute_action("command_ally", {
        "ally_ref": "friend:0", "instruction": "发动 试火 打 靶怪",
        "spell_steps": [{"x": 1, "dodge": False, "trigger_spell_choices": {}}]})
    assert r["success"], r
    assert m.current_hp < 100
    assert f.current_mana == 8  # 1黄符能源 + 1杀伐步骤消耗
    assert "杀伐" in f.dao_wen  # 最后空档尚未结束，暂停栈仍保留临时授予
    assert engine.execute_action("skip", {"actor_ref": "enemy:0"})["success"]
    assert "杀伐" not in f.dao_wen  # 施法结束后临时授予已收回


def test_huangfu_rejects_unlearned_reactive_and_double_imprint():
    engine = _huangfu_setup()
    engine.state.player.current_mana = 10
    r = engine.execute_action("use_relic", {"name": "黄符", "imprint_spell": "不存在"})
    assert not r["success"]

    engine2 = _huangfu_setup(spell_trigger="受到伤害前")
    engine2.state.player.current_mana = 10
    r = engine2.execute_action("use_relic", {"name": "黄符", "imprint_spell": "试火"})
    assert not r["success"] and "瞬发" in r["error"]

    engine3 = _huangfu_setup()
    engine3.state.player.current_mana = 10
    assert engine3.execute_action("use_relic", {"name": "黄符", "imprint_spell": "试火"})["success"]
    r = engine3.execute_action("use_relic", {"name": "黄符", "imprint_spell": "试火"})
    assert not r["success"]


def test_huangfu_grant_expires_at_battle_end():
    engine = _huangfu_setup()
    engine.state.player.current_mana = 10
    assert engine.execute_action("use_relic", {"name": "黄符", "imprint_spell": "试火"})["success"]
    engine.state.phase = "in_combat"
    f = Entity("阿友", "朋友", blood_limit=40, current_hp=40, mana_limit=10, current_mana=10,
               speed_limit=5, current_speed=5, attack_count=2, attack_power=3)
    engine.state.friends = [f]
    m = _add_monster(engine)
    assert engine.execute_action("use_relic", {"name": "黄符", "target_ref": "friend:0"})["success"]
    assert f.spells and engine.state.huangfu_grants()
    m.is_alive = False
    engine.state.enemies = []
    assert engine.execute_action("battle_end", {})["success"]
    assert f.spells == [] and engine.state.huangfu_grants() == set()
